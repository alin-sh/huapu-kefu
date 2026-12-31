// 华谱科仪智能客服 · 客服工作台
// 管理员/客服专员登录后进入此页：
//   - 实时接收新工单（SSE 推送 + 声音提醒 + 高亮闪烁）
//   - 接单、回复、关闭工单
//   - 按优先级排队处理
(function () {
    "use strict";

    const TOKEN_KEY = "huapu_auth_token";
    const state = {
        token: localStorage.getItem(TOKEN_KEY) || "",
        user: null,
        leads: [],
        stats: { pending: 0, handling: 0, closed: 0, rating_avg: 0 },
        agents: [],
        currentId: 0,
        currentVersion: -1,
        filter: "pending",
        es: null,
        seenLeadIds: new Set(),
        firstLoad: true,
        embedded: /[?&]embed=1/.test(location.search),
    };

    function el(id) { return document.getElementById(id); }

    function headers() {
        const h = { "Content-Type": "application/json" };
        if (state.token) h["Authorization"] = `Bearer ${state.token}`;
        return h;
    }

    function esc(s) {
        return String(s == null ? "" : s)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    /* ---------- 页内确认框 ----------
       替代浏览器原生 confirm：原生弹窗样式不可控、会被自动化流程
       挡住，而且和企业客服工作台的整体风格不搭。
    */
    function confirmDialog(title, text) {
        const box = el("wbConfirm");
        if (!box) return Promise.resolve(window.confirm(text || title || "确认操作？"));
        const titleNode = el("wbConfirmTitle");
        const textNode = el("wbConfirmText");
        const okBtn = el("wbConfirmOk");
        const cancelBtn = el("wbConfirmCancel");
        if (titleNode) titleNode.textContent = title || "确认操作";
        if (textNode) textNode.textContent = text || "";
        box.hidden = false;
        return new Promise((resolve) => {
            function finish(v) {
                box.hidden = true;
                okBtn?.removeEventListener("click", onOk);
                cancelBtn?.removeEventListener("click", onCancel);
                box.removeEventListener("click", onMask);
                document.removeEventListener("keydown", onKey);
                resolve(v);
            }
            function onOk() { finish(true); }
            function onCancel() { finish(false); }
            function onMask(e) { if (e.target === box) finish(false); }
            function onKey(e) { if (e.key === "Escape") finish(false); }
            okBtn?.addEventListener("click", onOk);
            cancelBtn?.addEventListener("click", onCancel);
            box.addEventListener("click", onMask);
            document.addEventListener("keydown", onKey);
            okBtn?.focus();
        });
    }

    /* ---------- 登录 ---------- */
    async function login() {
        const username = (el("wbUser").value || "").trim();
        const password = el("wbPass").value || "";
        const err = el("wbGateErr");
        err.textContent = "";
        if (!username || !password) {
            err.textContent = "请输入账号和密码。";
            return;
        }
        try {
            const resp = await fetch("/api/auth/account-login", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ username, password }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok) {
                err.textContent = data.msg || data.message || "登录失败。";
                return;
            }
            state.token = data.token || "";
            localStorage.setItem(TOKEN_KEY, state.token);
            state.user = data.user || {};
            await enterWorkbench();
        } catch (e) {
            err.textContent = "登录失败，请稍后重试。";
        }
    }

    /* ---------- 进入工作台 ---------- */
    async function enterWorkbench() {
        const resp = await fetch("/api/auth/me", { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.authenticated) {
            showGate("请先登录客服工作台", "工作台仅对客服专员与管理员开放。", true);
            return;
        }
        state.user = data.user || {};
        if (!state.user.is_staff) {
            showGate("无坐席权限", "当前账号不是客服专员或管理员，无法进入工作台。", false);
            return;
        }
        el("wbGate").hidden = true;
        el("wbMain").hidden = false;
        el("wbUserName").textContent = state.user.nickname || state.user.username || "—";
        el("wbUserRole").textContent = state.user.role === "admin" ? "管理员" : "客服专员";
        // 管理员才能改优先级
        if (state.user.role !== "admin") {
            el("wbPrioritySelect").disabled = true;
            el("wbPrioritySelect").title = "只有管理员可以调整优先级";
        }
        await loadAgents();
        await loadLeads();
        openStream();
    }

    function showGate(title, text, showForm) {
        el("wbGate").hidden = false;
        el("wbMain").hidden = true;
        el("wbGateTitle").textContent = title;
        el("wbGateText").textContent = text;
        el("wbGateForm").style.display = showForm ? "flex" : "none";
    }

    /* ---------- 加载工单列表 ---------- */
    async function loadLeads() {
        const resp = await fetch("/api/workbench/leads?limit=100", { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (resp.status === 401) {
            showGate("登录已失效", "请重新登录后继续。", true);
            return;
        }
        if (resp.status === 403) {
            showGate("无坐席权限", "当前账号不是客服专员或管理员。", false);
            return;
        }
        if (!resp.ok || !data.ok) return;
        state.leads = data.items || [];
        state.stats = data.stats || state.stats;
        renderStats();
        renderQueue();
        // 首次进入自动打开第一个待处理会话，管理员一进来就能直接看到客户提问
        if (!state.currentId) {
            const first = filteredLeads()[0] || state.leads[0];
            if (first) selectLead(Number(first.id));
        }
    }

    function renderStats() {
        el("statPending").textContent = state.stats.pending ?? 0;
        el("statHandling").textContent = state.stats.handling ?? 0;
        el("statClosed").textContent = state.stats.closed ?? 0;
        const avg = Number(state.stats.rating_avg || 0);
        el("statRating").textContent = avg > 0 ? avg.toFixed(1) : "—";
    }

    /* ---------- 坐席列表（用于指派） ---------- */
    async function loadAgents() {
        const resp = await fetch("/api/workbench/agents", { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        state.agents = data.items || [];
        const select = el("wbAssignSelect");
        if (!select) return;
        const current = select.value;
        select.innerHTML = '<option value="">指派客服…</option>';
        state.agents.forEach((a) => {
            const opt = document.createElement("option");
            opt.value = a.username;
            const role = a.role === "admin" ? "管理员" : "客服专员";
            opt.textContent = `${a.nickname || a.username}（${role}）`;
            select.appendChild(opt);
        });
        select.value = current;
    }

    /* ---------- 渲染队列 ---------- */
    function statusText(s) {
        return { pending: "待处理", handling: "处理中", closed: "已关闭" }[s] || s || "";
    }

    function priorityText(p) {
        return { 0: "", 1: "加急", 2: "VIP" }[Number(p)] || "";
    }

    function waitSeconds(iso) {
        if (!iso) return 0;
        const t = new Date(String(iso).replace(" ", "T")).getTime();
        if (!t) return 0;
        return Math.max(0, Math.floor((Date.now() - t) / 1000));
    }

    function formatWait(sec) {
        if (sec < 60) return `${sec} 秒`;
        const m = Math.floor(sec / 60);
        if (m < 60) return `${m} 分钟`;
        return `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
    }

    function filteredLeads() {
        if (state.filter === "all") return state.leads;
        return state.leads.filter((x) => x.status === state.filter);
    }

    function renderQueue(freshIds) {
        const list = el("wbQueueList");
        const items = filteredLeads();
        if (!items.length) {
            list.innerHTML = '<div class="wb-empty">暂无工单</div>';
            return;
        }
        list.innerHTML = items.map((it) => {
            const wait = waitSeconds(it.created_at);
            const urgent = wait > 900; // 超过 15 分钟标红
            const p = priorityText(it.priority);
            const pcls = Number(it.priority) === 2 ? "p2" : (Number(it.priority) === 1 ? "p1" : "");
            const fresh = freshIds && freshIds.has(it.id) ? " fresh" : "";
            const active = Number(it.id) === Number(state.currentId) ? " active" : "";
            const name = esc(it.user_name || it.contact_name || it.visitor_id || "访客");
            const q = esc(it.question || "（未填写问题）");
            const who = it.assigned_name ? ` · ${esc(it.assigned_name)}处理中` : "";
            const score = Number(it.rating || 0);
            const scorePill = score > 0
                ? `<span class="wb-pill score">${score}★</span>` : "";
            return `
            <div class="wb-lead-card${fresh}${active}" data-id="${it.id}">
                <div class="wb-card-top">
                    <span class="wb-card-name">${name}</span>
                    ${p ? `<span class="wb-pill ${pcls}">${p}</span>` : ""}
                    ${scorePill}
                    <span class="wb-pill ${it.status}">${statusText(it.status)}</span>
                </div>
                <div class="wb-card-q">${q}</div>
                <div class="wb-card-foot">
                    <span class="wb-wait${urgent ? " urgent" : ""}">等待 ${formatWait(wait)}</span>
                    <span>${who || `#${it.id}`}</span>
                </div>
            </div>`;
        }).join("");

        list.querySelectorAll(".wb-lead-card").forEach((card) => {
            card.addEventListener("click", () => selectLead(Number(card.dataset.id)));
        });
    }

    /* ---------- 选中会话 ---------- */
    async function selectLead(id) {
        state.currentId = id;
        renderQueue();
        // 用 conversation 接口：包含客户转人工之前的提问历史 + 人工对话
        const resp = await fetch(`/api/workbench/leads/${id}/conversation`, { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        const lead = data.lead || {};
        const timeline = data.timeline || [];
        const questions = data.questions || [];
        const rating = data.rating || null;
        state.currentVersion = Number(lead.version || 0);

        el("wbDetailEmpty").hidden = true;
        el("wbDetailInner").hidden = false;

        el("wbLeadTitle").textContent =
            `${lead.user_name || lead.contact_name || "访客"} · 会话 ${lead.session_id || ""}`;
        const wait = waitSeconds(lead.created_at);
        el("wbLeadMeta").innerHTML = [
            `提交于 ${esc(lead.created_at || "")}`,
            `等待 ${formatWait(wait)}`,
            `来源 ${esc(lead.source || "web")}`,
            lead.reason ? `触发 ${esc(lead.reason)}` : "",
        ].filter(Boolean).map((x) => `<span>${x}</span>`).join("");

        const badge = el("wbStatusBadge");
        badge.textContent = statusText(lead.status);
        badge.className = `wb-badge ${lead.status}`;

        el("wbPrioritySelect").value = String(Number(lead.priority || 0));
        el("wbClaimBtn").disabled = lead.status !== "pending";
        el("wbClaimBtn").textContent = lead.status === "pending"
            ? "接单" : (lead.assigned_name ? `${lead.assigned_name}处理中` : "已接单");

        // 排队提示：告诉客服这个客户排在第几位
        const hint = el("wbQueueHint");
        if (lead.status === "pending") {
            const pos = positionOf(id);
            hint.innerHTML = `该客户当前排在第 <b>${pos}</b> 位` +
                (pos > 1 ? `，前面还有 <b>${pos - 1}</b> 位用户等待` : "，可立即接入");
        } else if (lead.status === "handling") {
            hint.innerHTML = `已由 <b>${esc(lead.assigned_name || "客服")}</b> 接入处理中`;
        } else {
            hint.innerHTML = "该工单已关闭";
        }

        el("wbContact").innerHTML = [
            `联系人：<b>${esc(lead.contact_name || "—")}</b>`,
            `电话：<b>${esc(lead.contact_phone || "—")}</b>`,
            lead.contact_email ? `邮箱：<b>${esc(lead.contact_email)}</b>` : "",
            `会话：<b>${esc(lead.session_id || "—")}</b>`,
        ].filter(Boolean).join("");

        renderQuestions(questions);
        renderRating(rating);

        // 指派下拉回显当前处理人
        const assign = el("wbAssignSelect");
        if (assign) assign.value = lead.assigned_to || "";

        renderTimeline(timeline);
    }

    /* ---------- 客户提交的问题记录 ---------- */
    function renderQuestions(questions) {
        const box = el("wbQuestions");
        const list = el("wbQuestionsList");
        const count = el("wbQuestionsCount");
        if (!box || !list) return;
        if (!questions || !questions.length) {
            box.hidden = true;
            return;
        }
        box.hidden = false;
        if (count) count.textContent = `共 ${questions.length} 条`;
        list.innerHTML = questions.map((q, i) => `
            <li class="wb-question-item">
                <span class="wb-question-idx">${i + 1}</span>
                <span class="wb-question-body">${esc(q.body || "")}</span>
                <span class="wb-question-time">${esc(q.created_at || "")}</span>
            </li>`).join("");
    }

    /* ---------- 人工服务评价 ---------- */
    function renderRating(rating) {
        const box = el("wbRating");
        if (!box) return;
        if (!rating) {
            box.hidden = true;
            box.innerHTML = "";
            return;
        }
        const score = Number(rating.score || 0);
        const stars = "★".repeat(score) + "☆".repeat(Math.max(0, 5 - score));
        box.hidden = false;
        box.innerHTML = `
            <span class="wb-rating-label">用户评价</span>
            <span class="wb-rating-stars">${stars}</span>
            <span class="wb-rating-score">${score} 分</span>
            ${rating.comment ? `<span class="wb-rating-comment">${esc(rating.comment)}</span>` : ""}
        `;
    }

    function positionOf(id) {
        // 与后端排序一致：优先级高的在前，同优先级按 id 先后
        const pending = state.leads
            .filter((x) => x.status === "pending")
            .slice()
            .sort((a, b) => (Number(b.priority || 0) - Number(a.priority || 0))
                || (Number(a.id) - Number(b.id)));
        const idx = pending.findIndex((x) => Number(x.id) === Number(id));
        return idx >= 0 ? idx + 1 : 1;
    }

    function renderTimeline(timeline) {
        const box = el("wbThread");
        if (!timeline.length) {
            box.innerHTML = '<div class="wb-msg system"><div class="wb-msg-sender">系统</div>' +
                '该客户尚未在会话中提问，也还没有人工对话。</div>';
            return;
        }
        box.innerHTML = timeline.map((m) => {
            const kind = m.kind || "agent";
            const who = m.who || "客户";
            return `<div class="wb-msg ${kind}">
                <div class="wb-msg-sender">${esc(who)} · ${esc(m.created_at || "")}</div>
                <div class="wb-msg-body">${esc(m.body || "")}</div>
            </div>`;
        }).join("");
        box.scrollTop = box.scrollHeight;
    }

    /* ---------- 接单 ---------- */
    async function claim() {
        if (!state.currentId) return;
        const resp = await fetch(`/api/workbench/leads/${state.currentId}/claim`, {
            method: "POST", headers: headers(),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
            alert(data.message || "接单失败");
            await loadLeads();
            return;
        }
        await selectLead(state.currentId);
        await loadLeads();
    }

    /* ---------- 回复 ---------- */
    async function sendReply() {
        if (!state.currentId) return;
        const input = el("wbReplyInput");
        const body = (input.value || "").trim();
        if (!body) return;
        const btn = el("wbSendBtn");
        btn.disabled = true;
        try {
            const resp = await fetch(`/api/workbench/leads/${state.currentId}/reply`, {
                method: "POST",
                headers: headers(),
                body: JSON.stringify({ body }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok) {
                alert(data.message || "发送失败");
                return;
            }
            input.value = "";
            await selectLead(state.currentId);
        } finally {
            btn.disabled = false;
        }
    }

    /* ---------- 关闭 ---------- */
    async function closeLead() {
        if (!state.currentId) return;
        const ok = await confirmDialog(
            "关闭工单",
            "确认关闭该工单？关闭后用户端会收到结束提示并可对本次服务评分。");
        if (!ok) return;
        const resp = await fetch(`/api/workbench/leads/${state.currentId}/close`, {
            method: "POST", headers: headers(),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
            alert(data.message || "关闭失败");
            return;
        }
        await selectLead(state.currentId);
        await loadLeads();
    }

    /* ---------- 优先级 ---------- */
    async function changePriority() {
        if (!state.currentId) return;
        const priority = Number(el("wbPrioritySelect").value || 0);
        const resp = await fetch(`/api/workbench/leads/${state.currentId}/priority`, {
            method: "POST",
            headers: headers(),
            body: JSON.stringify({ priority }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
            alert(data.message || "调整失败");
            return;
        }
        await loadLeads();
        await selectLead(state.currentId);
    }

    /* ---------- 指派坐席 ----------
       管理员把某个用户的详细咨询交给指定的客服专员，
       让不同的人跟进不同用户的需求。 */
    async function assignAgent() {
        if (!state.currentId) return;
        const select = el("wbAssignSelect");
        const agent = (select && select.value) || "";
        if (!agent) return;
        const resp = await fetch(`/api/workbench/leads/${state.currentId}/assign`, {
            method: "POST",
            headers: headers(),
            body: JSON.stringify({ agent }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
            alert(data.message || "指派失败");
            await loadLeads();
            return;
        }
        await loadLeads();
        await selectLead(state.currentId);
    }

    /* ---------- 下一单 ----------
       按队列顺序（优先级 + 提交时间）跳到下一个待处理工单，
       让管理员依次解决不同用户提出的不同需求。 */
    async function nextLead() {
        const pending = state.leads
            .filter((x) => x.status === "pending")
            .slice()
            .sort((a, b) => (Number(b.priority || 0) - Number(a.priority || 0))
                || (Number(a.id) - Number(b.id)));
        if (!pending.length) {
            alert("当前没有待处理的工单。");
            return;
        }
        // 优先跳到还没处理的下一个；有处理中的则先提示
        const idx = pending.findIndex((x) => Number(x.id) === Number(state.currentId));
        const next = idx >= 0 ? pending[idx + 1] : pending[0];
        if (!next) {
            alert("已经是队列中最后一个待处理工单了。");
            return;
        }
        state.filter = "pending";
        document.querySelectorAll(".wb-filter").forEach((b) => {
            b.classList.toggle("active", b.dataset.filter === "pending");
        });
        await selectLead(Number(next.id));
    }

    /* ---------- 实时推送 ---------- */
    function openStream() {
        if (state.es) state.es.close();
        const es = new EventSource(`/api/workbench/stream?token=${encodeURIComponent(state.token)}`);
        state.es = es;
        es.onopen = () => {
            el("connState").className = "wb-conn on";
            el("connText").textContent = "实时已连接";
        };
        es.onerror = () => {
            el("connState").className = "wb-conn off";
            el("connText").textContent = "连接中断，重连中…";
            // EventSource 会自动重连，这里只更新状态提示
        };
        es.onmessage = (evt) => {
            let payload;
            try { payload = JSON.parse(evt.data); } catch (e) { return; }
            if (payload.type === "leads") {
                onLeadsDelta(payload.items || [], payload.full);
            } else if (payload.type === "messages") {
                onMessages(payload.items || []);
            }
        };
    }

    function onLeadsDelta(items, full) {
        const fresh = new Set();
        for (const it of items) {
            const idx = state.leads.findIndex((x) => Number(x.id) === Number(it.id));
            if (idx >= 0) {
                // 增量推送的字段不含评价，覆盖前先保留原有的评分，
                // 否则用户评价后队列卡片上的星级会被冲掉。
                const prev = state.leads[idx];
                state.leads[idx] = {
                    ...prev, ...it,
                    rating: it.rating !== undefined ? it.rating : (prev.rating || 0),
                    rating_comment: it.rating_comment !== undefined
                        ? it.rating_comment : (prev.rating_comment || ""),
                };
            } else {
                state.leads.push(it);
                if (!full && !state.seenLeadIds.has(Number(it.id))) {
                    fresh.add(Number(it.id));
                }
            }
            state.seenLeadIds.add(Number(it.id));
        }
        if (full) {
            state.seenLeadIds = new Set(state.leads.map((x) => Number(x.id)));
        }
        // 重新按队列顺序排序
        const order = { pending: 0, handling: 1, closed: 2 };
        state.leads.sort((a, b) =>
            (order[a.status] ?? 3) - (order[b.status] ?? 3)
            || (Number(b.priority || 0) - Number(a.priority || 0))
            || (Number(a.id) - Number(b.id)));
        // 统计。平均评分来自后端（增量推送不含评价数据），
        // 这里只重算工单状态数，评分保留上一次接口返回的值。
        state.stats = {
            ...state.stats,
            pending: state.leads.filter((x) => x.status === "pending").length,
            handling: state.leads.filter((x) => x.status === "handling").length,
            closed: state.leads.filter((x) => x.status === "closed").length,
        };
        renderStats();
        renderQueue(fresh);
        if (fresh.size) {
            playBell();
        }
        // 当前打开的会话可能被接单/关闭/追加了客户消息，version 变了就同步一次
        if (state.currentId) {
            const cur = state.leads.find((x) => Number(x.id) === Number(state.currentId));
            if (cur && Number(cur.version || 0) !== state.currentVersion) {
                state.currentVersion = Number(cur.version || 0);
                selectLead(state.currentId);
            }
        } else if (fresh.size) {
            // 还没有打开任何会话时，自动切到最新的一个
            const latest = [...fresh].pop();
            if (latest) selectLead(latest);
        }
    }

    function onMessages(items) {
        if (!state.currentId) return;
        const mine = items.filter((m) => {
            const lead = state.leads.find((x) => Number(x.id) === Number(state.currentId));
            return lead && Number(m.lead_id) === Number(lead.id);
        });
        if (!mine.length) return;
        selectLead(state.currentId);
    }

    /* ---------- 新工单提示音 ---------- */
    let audioCtx = null;
    function playBell() {
        try {
            audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
            const now = audioCtx.currentTime;
            [0, 0.18].forEach((delay, i) => {
                const osc = audioCtx.createOscillator();
                const gain = audioCtx.createGain();
                osc.type = "sine";
                osc.frequency.value = i === 0 ? 880 : 1175;
                gain.gain.setValueAtTime(0.0001, now + delay);
                gain.gain.exponentialRampToValueAtTime(0.22, now + delay + 0.02);
                gain.gain.exponentialRampToValueAtTime(0.0001, now + delay + 0.16);
                osc.connect(gain).connect(audioCtx.destination);
                osc.start(now + delay);
                osc.stop(now + delay + 0.18);
            });
        } catch (e) {
            /* 浏览器不支持自动播放时忽略 */
        }
    }

    /* ---------- 初始化 ---------- */
    function init() {
        if (state.embedded) {
            // 嵌入主页面浮层时隐藏重复的顶栏（外层已有导航）
            document.body.classList.add("wb-embedded");
            const top = el("wbTopbar");
            if (top) top.hidden = true;
        }
        el("wbLoginBtn").addEventListener("click", login);
        el("wbUser").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
        el("wbPass").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
        el("wbClaimBtn").addEventListener("click", claim);
        el("wbSendBtn").addEventListener("click", sendReply);
        el("wbCloseBtn").addEventListener("click", closeLead);
        el("wbNextBtn").addEventListener("click", nextLead);
        el("wbAssignSelect").addEventListener("change", assignAgent);
        el("wbPrioritySelect").addEventListener("change", changePriority);
        el("wbBackBtn").addEventListener("click", () => {
            if (state.embedded && window.parent && window.parent !== window) {
                window.parent.postMessage({ type: "closeWorkbench" }, location.origin);
                return;
            }
            window.location.href = "/";
        });
        el("wbLogoutBtn").addEventListener("click", async () => {
            try { await fetch("/api/auth/logout", { method: "POST", headers: headers() }); } catch (e) { }
            localStorage.removeItem(TOKEN_KEY);
            if (state.es) state.es.close();
            if (state.embedded && window.parent && window.parent !== window) {
                window.parent.postMessage({ type: "closeWorkbench" }, location.origin);
                window.parent.location.href = "/";
                return;
            }
            window.location.href = "/";
        });
        el("wbReplyInput").addEventListener("keydown", (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                e.preventDefault();
                sendReply();
            }
        });
        document.querySelectorAll(".wb-filter").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll(".wb-filter").forEach((b) => b.classList.remove("active"));
                btn.classList.add("active");
                state.filter = btn.dataset.filter || "pending";
                renderQueue();
            });
        });

        // 已有登录态则直接进工作台
        if (state.token) {
            enterWorkbench().catch(() => {
                showGate("请先登录客服工作台", "工作台仅对客服专员与管理员开放。", true);
            });
        }
        // 每 30 秒重算等待时长，让"等待 5 分钟"这类显示保持新鲜
        setInterval(() => {
            if (!el("wbMain").hidden) renderQueue();
        }, 30000);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();
