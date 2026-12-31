// 华谱科仪智能客服 · 客服控制台
//
// 为什么控制台要独立于用户端：
//   用户端是「品牌展示 + 对话」，面向客户；管理员干的是「处理工单」，
//   两者信息结构完全不同。原来管理端以 iframe 浮层叠在用户页面上，
//   管理员一进来先看到 3D 产品矩阵和客户视角界面，既割裂又越权感。
//   现在控制台是独立路由 /console，同源共享登录态，不需要二次登录。
//
// 四个主视图：
//   工单队列 —— 谁在等、优先级多高、派给谁、怎么回复
//   实时会话 —— 此刻有哪些客户在跟机器人聊，聊到哪一步
//   历史会话 —— 往期会话检索与导出
//   设置     —— 控制台自身的语言 / 主题 / 工作模式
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
        currentStatus: "",
        currentVersion: -1,
        filter: "pending",
        es: null,
        seenLeadIds: new Set(),
        view: "tickets",
        // 实时会话 / 历史会话
        liveSessions: [],
        liveSelected: "",
        historySessions: [],
        historySelected: "",
        historyKeyword: "",
        lang: "zh-CN",
        mode: "auto",
    };

    function el(id) { return document.getElementById(id); }

    /* ---------- 界面语言 ----------
       只翻译控制台自身的界面文案；客户提问、机器人回复等业务数据保留原文，
       坐席需要看到客户原本用了什么词。 */
    function t(key) {
        const all = window.ConsoleI18n || {};
        const dict = all[state.lang] || all["zh-CN"] || {};
        return dict[key] || (all["zh-CN"] || {})[key] || key;
    }

    function applyLang(lang) {
        const all = window.ConsoleI18n || {};
        const dict = all[lang] || all["zh-CN"] || {};
        state.lang = all[lang] ? lang : "zh-CN";
        document.documentElement.lang = state.lang;
        document.querySelectorAll("[data-i18n]").forEach((node) => {
            const v = dict[node.dataset.i18n];
            if (v) node.textContent = v;
        });
        document.querySelectorAll("[data-i18n-placeholder]").forEach((node) => {
            const v = dict[node.dataset.i18nPlaceholder];
            if (v) node.placeholder = v;
        });
        const sel = el("csLangSelect");
        if (sel) sel.value = state.lang;
        try { localStorage.setItem("huapu_console_lang", state.lang); } catch (e) { }
        // 动态生成的文案（队列卡片、会话卡片、按钮）也要跟着换
        refreshDynamicLabels();
    }

    function refreshDynamicLabels() {
        if (el("wbMain") && !el("wbMain").hidden) {
            renderQueue();
            renderSessionList(el("liveSessionList"), state.liveSessions,
                state.liveSelected, (sid) => selectLiveSession(sid));
            renderSessionList(el("historySessionList"), state.historySessions,
                state.historySelected, (sid) => selectHistorySession(sid));
        }
    }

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

    // 会话 ID 是一长串内部标识（如 s-mxej747s-faat4rqkwabbalml89jtse），
    // 直接摆在坐席界面上没人看得懂。这里缩写为末尾 6 位的短号，
    // 完整 ID 保留在 title 里，点击即可复制——需要精确核对时仍能拿到。
    function shortSession(sid) {
        const s = String(sid || "");
        if (!s) return "—";
        return `#${s.slice(-6)}`;
    }
    function copySession(sid) {
        const s = String(sid || "");
        if (!s) return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(s)
                .then(() => showToast("已复制完整会话号", false))
                .catch(() => showToast("会话号：" + s, false));
        } else {
            showToast("会话号：" + s, false);
        }
    }
    function sessionChip(sid) {
        const s = String(sid || "");
        if (!s) return '<span>—</span>';
        return `<span class="wb-session-chip" title="点击复制完整会话号：${esc(s)}" `
            + `data-sid="${esc(s)}">${esc(shortSession(s))}</span>`;
    }

    /* ---------- 页内确认框 ----------
       替代浏览器原生 confirm：原生弹窗样式不可控、会被自动化流程挡住。 */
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
            await enterConsole();
        } catch (e) {
            err.textContent = "登录失败，请稍后重试。";
        }
    }

    /* ---------- 进入控制台 ---------- */
    async function enterConsole() {
        const resp = await fetch("/api/auth/me", { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.authenticated) {
            showGate("请先登录客服控制台", "控制台仅对客服专员与管理员开放。", true);
            return;
        }
        state.user = data.user || {};
        if (!state.user.is_staff) {
            showGate("无坐席权限", "当前账号不是客服专员或管理员，无法进入控制台。", false);
            return;
        }
        el("wbGate").hidden = true;
        el("wbMain").hidden = false;
        el("wbUserName").textContent = state.user.nickname || state.user.username || "—";
        el("wbUserRole").textContent = state.user.role === "admin" ? "管理员" : "客服专员";
        if (state.user.role !== "admin") {
            el("wbPrioritySelect").disabled = true;
            el("wbPrioritySelect").title = "只有管理员可以调整优先级";
        }
        renderAccount();
        await loadAgents();
        await loadLeads();
        openStream();
    }

    function renderAccount() {
        const box = el("csAccountInfo");
        if (!box) return;
        const u = state.user || {};
        box.innerHTML = [
            `姓名：<b>${esc(u.nickname || "—")}</b>`,
            `账号：<b>${esc(u.username || "—")}</b>`,
            `角色：<b>${u.role === "admin" ? "管理员" : "客服专员"}</b>`,
            `登录方式：<b>${u.login_type === "account" ? "账号密码" : "手机号"}</b>`,
        ].join("<br>");
    }

    function showGate(title, text, showForm) {
        el("wbGate").hidden = false;
        el("wbMain").hidden = true;
        el("wbGateTitle").textContent = title;
        el("wbGateText").textContent = text;
        el("wbGateForm").style.display = showForm ? "flex" : "none";
    }

    /* ---------- 工单队列 ---------- */
    /* 自动派单：新工单按优先级自动接单给当前坐席。
       后端的 claim 带 WHERE status='pending' 条件，多个坐席同时开启
       也不会重复接走同一张单；这里用 autoClaimRunning 防止自己递归。 */
    let autoClaimRunning = false;
    async function autoClaimPending() {
        if (state.mode !== "auto" || !state.token || autoClaimRunning) return;
        const pending = state.leads
            .filter((x) => x.status === "pending" && !x.assigned_to)
            .sort((a, b) => (Number(b.priority || 0) - Number(a.priority || 0))
                || (Number(a.id) - Number(b.id)));
        if (!pending.length) return;
        autoClaimRunning = true;
        try {
            let claimed = 0;
            for (const lead of pending) {
                const resp = await fetch(`/api/workbench/leads/${lead.id}/claim`, {
                    method: "POST", headers: headers(),
                });
                const data = await resp.json().catch(() => ({}));
                if (resp.ok && data.ok) claimed++;
            }
            if (claimed) {
                // 接单后工单已从「待处理」移到「处理中」。
                // 若不跟着切筛选，坐席会看到空列表，以为工单丢了。
                document.querySelectorAll(".wb-filter").forEach((b) => {
                    b.classList.toggle("active", b.dataset.filter === "handling");
                });
                state.filter = "handling";
                showToast(`${t("modeAuto")}：已接单 ${claimed} 张`);
                await loadLeads();
            }
        } finally {
            autoClaimRunning = false;
        }
    }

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
        if (!state.currentId) {
            const first = filteredLeads()[0] || state.leads[0];
            if (first) selectLead(Number(first.id));
        }
        // 工作模式在每次队列刷新时生效，包括 SSE 推来的新工单
        await autoClaimPending();
    }

    function renderStats() {
        el("statPending").textContent = state.stats.pending ?? 0;
        el("statHandling").textContent = state.stats.handling ?? 0;
        el("statClosed").textContent = state.stats.closed ?? 0;
        const avg = Number(state.stats.rating_avg || 0);
        el("statRating").textContent = avg > 0 ? avg.toFixed(1) : "—";
    }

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

    function statusText(s) {
        const key = { pending: "statusPending", handling: "statusHandling",
                      closed: "statusClosed" }[s];
        return key ? t(key) : (s || "");
    }

    function priorityText(p) {
        const key = { 1: "priorityUrgent", 2: "priorityVip" }[Number(p)];
        return key ? t(key) : "";
    }

    /* 工单来源 / 触发原因的中文说明 */
    function sourceText(s) {
        return { web: "官网对话", console: "坐席接入", app: "移动端" }[s] || s || "官网对话";
    }

    function reasonText(r) {
        const raw = String(r || "");
        if (raw === "staff_takeover") return "坐席主动接入";
        if (raw.indexOf("intent_") === 0) {
            const kind = raw.slice(6);
            return { zh_human_service: "客户要求人工", zh_transfer: "客户要求转接",
                     zh_refund: "客户要求退款", zh_complaint: "客户投诉" }[kind]
                || "客户表达转人工诉求";
        }
        return raw;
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

    /* ---------- 页内提示条 ----------
       轻量反馈用，不打断操作；不采用浏览器原生弹窗（样式不可控、
       还会被自动化流程挡住）。 */
    let toastTimer = 0;
    function showToast(text, isError) {
        const box = el("csToast");
        if (!box) return;
        box.textContent = text || "";
        box.className = "cs-toast" + (isError ? " error" : "");
        box.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { box.hidden = true; }, 3200);
    }

    function filteredLeads() {
        if (state.filter === "all") return state.leads;
        return state.leads.filter((x) => x.status === state.filter);
    }

    /* 当前选中的工单是否落在所选筛选内。
       不一致时"左边空、右边有内容"，坐席会以为列表坏了——要明确提示。 */
    function updateFilterMismatch() {
        const tip = el("wbFilterMismatch");
        const text = el("wbFilterMismatchText");
        if (!tip) return;
        if (!state.currentId) {
            tip.hidden = true;
            return;
        }
        const inFilter = filteredLeads()
            .some((x) => Number(x.id) === Number(state.currentId));
        tip.hidden = inFilter;
        if (!inFilter && text) {
            const cur = state.leads.find((x) => Number(x.id) === Number(state.currentId));
            const label = state.filter === "pending" ? "待处理"
                : (state.filter === "handling" ? "处理中" : "");
            text.textContent = cur
                ? `当前工单 #${cur.id} 状态为「${cur.status === "closed" ? "已关闭" : "处理中"}」，不在「${label}」筛选内`
                : "当前工单不在此筛选中";
        }
    }

    function renderQueue(freshIds) {
        const list = el("wbQueueList");
        const items = filteredLeads();
        if (!items.length) {
            list.innerHTML = `<div class="wb-empty">${esc(t("noTickets"))}</div>`;
            updateFilterMismatch();
            return;
        }
        list.innerHTML = items.map((it) => {
            const wait = waitSeconds(it.created_at);
            const urgent = wait > 900;
            const p = priorityText(it.priority);
            const pcls = Number(it.priority) === 2 ? "p2" : (Number(it.priority) === 1 ? "p1" : "");
            const fresh = freshIds && freshIds.has(it.id) ? " fresh" : "";
            const active = Number(it.id) === Number(state.currentId) ? " active" : "";
            const name = esc(it.user_name || it.contact_name || it.visitor_id || "访客");
            const q = esc(it.question || "（未填写问题）");
            const who = it.assigned_name ? ` · ${esc(it.assigned_name)}处理中` : "";
            const score = Number(it.rating || 0);
            const scorePill = score > 0 ? `<span class="wb-pill score">${score}★</span>` : "";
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
                    <span>${who}</span>
                </div>
            </div>`;
        }).join("");

        list.querySelectorAll(".wb-lead-card").forEach((card) => {
            card.addEventListener("click", () => selectLead(Number(card.dataset.id)));
        });
        updateFilterMismatch();
    }

    async function selectLead(id) {
        state.currentId = id;
        renderQueue();
        const resp = await fetch(`/api/workbench/leads/${id}/conversation`, { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        const lead = data.lead || {};
        const timeline = data.timeline || [];
        const questions = data.questions || [];
        const rating = data.rating || null;
        state.currentVersion = Number(lead.version || 0);
        state.currentStatus = String(lead.status || "");

        el("wbDetailEmpty").hidden = true;
        el("wbDetailInner").hidden = false;

        // 标题用客户名 + 首个问题摘要，会话 id 放到副信息里——
        // 坐席关心的是"谁、问了什么"，不是一串内部 id。
        const leadTitle = lead.user_name || lead.contact_name || "访客";
        el("wbLeadTitle").textContent = leadTitle;
        const wait = waitSeconds(lead.created_at);
        // 工单号（#189）是坐席真正关心的标识；会话 ID 缩写为短号，
        // 完整值放 title、点击可复制，不再把一长串字母直接怼到界面上。
        el("wbLeadMeta").innerHTML = [
            `<span class="wb-ticket-no">工单 #${esc(lead.id || id)}</span>`,
            `提交于 ${esc(lead.created_at || "")}`,
            `等待 ${formatWait(wait)}`,
            `来源 ${esc(sourceText(lead.source))}`,
            lead.reason ? `触发 ${esc(reasonText(lead.reason))}` : "",
            `<span>会话 ${sessionChip(lead.session_id)}</span>`,
        ].filter(Boolean).join("");

        const badge = el("wbStatusBadge");
        badge.textContent = statusText(lead.status);
        badge.className = `wb-badge ${lead.status}`;

        el("wbPrioritySelect").value = String(Number(lead.priority || 0));
        el("wbClaimBtn").disabled = lead.status !== "pending";
        el("wbClaimBtn").textContent = lead.status === "pending"
            ? t("claim") : (lead.assigned_name
                ? `${lead.assigned_name} ${t("statusHandling")}` : t("claim"));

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

        // 账号登录的用户没有真实手机号，库里存的是 account_<账号名> 占位值，
        // 直接显示出来会让坐席以为那是个电话号码。
        const rawPhone = String(lead.contact_phone || "");
        const phone = (rawPhone && !rawPhone.startsWith("account_")) ? rawPhone : "";
        el("wbContact").innerHTML = [
            `工单号：<b>#${esc(lead.id || id)}</b>`,
            `联系人：<b>${esc(lead.contact_name || "—")}</b>`,
            `电话：<b>${esc(phone || "未提供")}</b>`,
            lead.contact_email ? `邮箱：<b>${esc(lead.contact_email)}</b>` : "",
            `会话号：<b>${sessionChip(lead.session_id)}</b>`,
        ].filter(Boolean).join("");
        // 短号点击复制完整会话 ID（事件委托，每次渲染后重新绑定即可）
        el("wbContact").querySelectorAll(".wb-session-chip").forEach((chip) => {
            chip.addEventListener("click", () => copySession(chip.dataset.sid));
        });

        renderQuestions(questions);
        renderRating(rating);
        const assign = el("wbAssignSelect");
        if (assign) assign.value = lead.assigned_to || "";
        renderTimeline(timeline);

        // 已关闭的工单不能再回复：服务周期已终止，禁用输入框避免坐席
        // 在结束提示之后又发出一条"人工客服回复"，让用户看到自相矛盾的对话。
        const closed = lead.status === "closed";
        const replyInput = el("wbReplyInput");
        const sendBtn = el("wbSendBtn");
        if (replyInput) {
            replyInput.disabled = closed;
            replyInput.placeholder = closed
                ? "该工单已关闭，如需继续服务请让用户重新转人工"
                : "";
            if (closed) replyInput.removeAttribute("data-i18n-placeholder");
            else replyInput.setAttribute("data-i18n-placeholder", "replyPlaceholder");
        }
        if (sendBtn) sendBtn.disabled = closed;

        // 顶部 meta 里的会话短号同样支持点击复制
        const meta = el("wbLeadMeta");
        if (meta) meta.querySelectorAll(".wb-session-chip").forEach((chip) => {
            chip.addEventListener("click", () => copySession(chip.dataset.sid));
        });
    }

    function renderQuestions(questions) {
        const box = el("wbQuestions");
        const list = el("wbQuestionsList");
        const count = el("wbQuestionsCount");
        if (!box || !list) return;
        if (!questions || !questions.length) { box.hidden = true; return; }
        box.hidden = false;
        if (count) count.textContent = `共 ${questions.length} 条`;
        list.innerHTML = questions.map((q, i) => `
            <li class="wb-question-item">
                <span class="wb-question-idx">${i + 1}</span>
                <span class="wb-question-body">${esc(q.body || "")}</span>
                <span class="wb-question-time">${esc(q.created_at || "")}</span>
            </li>`).join("");
    }

    function renderRating(rating) {
        const box = el("wbRating");
        if (!box) return;
        if (!rating) { box.hidden = true; box.innerHTML = ""; return; }
        const score = Number(rating.score || 0);
        const stars = "★".repeat(score) + "☆".repeat(Math.max(0, 5 - score));
        box.hidden = false;
        box.innerHTML = `
            <span class="wb-rating-label">用户评价</span>
            <span class="wb-rating-stars">${stars}</span>
            <span class="wb-rating-score">${score} 分</span>
            ${rating.comment ? `<span class="wb-rating-comment">${esc(rating.comment)}</span>` : ""}`;
    }

    function positionOf(id) {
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
        // 面向客户的系统话术（空闲提醒/自动关单）对坐席无意义，后端已过滤；
        // 这里再做一道前端防御，避免旧后端或历史数据把 [idle-warning] 泄漏到坐席端。
        const visible = (timeline || []).filter((m) => {
            const kind = m.kind || "agent";
            const body = String(m.body || "");
            if (kind === "system") return false;
            if (body.includes("[idle-warning]") || body.includes("|deadline=")) return false;
            return true;
        });
        if (!visible.length) {
            box.innerHTML = '<div class="wb-msg system"><div class="wb-msg-sender">系统</div>' +
                '该客户尚未在会话中提问，也还没有人工对话。</div>';
            return;
        }
        box.innerHTML = visible.map((m) => {
            const kind = m.kind || "agent";
            const who = m.who || "客户";
            // 不当用语原文已被后端脱敏，这里补一条提醒：
            // 坐席知道"这里确实有过不当用语"，但看不到原文。
            const note = m.masked
                ? `<div class="wb-masked-note">${esc(maskedNoteText())}</div>`
                : "";
            const mood = m.abusive
                ? `<div class="wb-mood-note">${esc(moodNoteText())}</div>`
                : "";
            return `<div class="wb-msg ${kind}">
                <div class="wb-msg-sender">${esc(who)} · ${esc(m.created_at || "")}</div>
                <div class="wb-msg-body">${esc(m.body || "")}</div>
                ${note}${mood}
            </div>`;
        }).join("");
        box.scrollTop = box.scrollHeight;
    }

    // 脱敏提醒文案（跟随控制台界面语言）
    function maskedNoteText() {
        if (window.Moderation && window.Moderation.maskedHint) {
            return window.Moderation.maskedHint(state.lang || "zh-CN");
        }
        return "该内容含不文明用语，已隐去";
    }

    // 客户情绪提示：提醒坐席保持专业克制，不要跟着对骂
    function moodNoteText() {
        if (state.lang && state.lang.indexOf("en") === 0) {
            return "客户情绪激动，请保持专业克制回应";
        }
        return "客户情绪激动，请保持专业克制回应";
    }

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

    async function sendReply() {
        if (!state.currentId) return;
        // 双保险：选中工单后可能已被空闲 watchdog 自动关单，
        // 此时输入框也许还残留着上次的内容，发送前再校验一次状态。
        if (state.currentStatus === "closed") {
            showToast("该工单已关闭，无法继续回复", true);
            return;
        }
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

    async function closeLead() {
        if (!state.currentId) return;
        const ok = await confirmDialog(
            "关闭工单",
            "确认关闭该工单？关闭后用户端会收到结束提示并可对本次服务评分；" +
            "该用户若还有新问题，可以重新发起转人工并提交新工单。");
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
            showToast(data.message || "指派失败", true);
            await loadLeads();
            return;
        }
        // 指派后工单会变成 handling 并从「待处理」筛选里消失。
        // 若还停在原筛选，坐席会以为"派单没生效"——切到全部并选中它。
        document.querySelectorAll(".wb-filter").forEach((b) => {
            b.classList.toggle("active", b.dataset.filter === "all");
        });
        state.filter = "all";
        await loadLeads();
        await selectLead(state.currentId);
        showToast(`已指派给 ${data.assigned_name || agent}`);
    }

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

    /* 会话元信息标签行：客户 / 电话(或账号) / 语言 / 轮次 / 时间 */
    function sessionMetaTags(meta, opts) {
        const tags = [];
        tags.push(`${t("customer")} ${esc(meta.visitor_name || meta.visitor_id || "—")}`);
        if (meta.visitor_phone_masked) {
            tags.push(`电话 ${esc(meta.visitor_phone_masked)}`);
        } else if (meta.visitor_account) {
            tags.push(`账号 ${esc(meta.visitor_account)}`);
        }
        tags.push(`${t("language")} ${esc(meta.language || "—")}`);
        if (opts && opts.messages) {
            const labels = { "zh-CN": "消息", "zh-TW": "訊息", en: "messages",
                ja: "メッセージ", ko: "메시지", fr: "messages",
                de: "Nachrichten", es: "mensajes", ru: "сообщений" };
            tags.push(`${esc(meta.message_count ?? 0)} ${labels[state.lang] || "messages"}`);
        } else {
            tags.push(`${esc(meta.turn_count ?? 0)} ${t("turns")}`);
        }
        tags.push(`${t("lastActive")} ${esc(meta.last_active_at || "—")}`);
        return tags.map((x) => `<span>${x}</span>`).join("");
    }

    /* ---------- 实时会话 ----------
       与历史会话区分开：实时只列"此刻仍在活跃"的会话，
       否则坐席打开控制台看到的是一堆积压记录，分不清谁在线。 */
    async function loadLiveSessions() {
        const resp = await fetch(
            "/api/workbench/sessions?limit=60&scope=live&active_within_minutes=30",
            { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        state.liveSessions = data.items || [];
        if (data.active_within_minutes) {
            const w = el("liveWindowMin");
            if (w) w.textContent = data.active_within_minutes;
        }
        renderSessionList(el("liveSessionList"), state.liveSessions, state.liveSelected,
            (sid) => selectLiveSession(sid));
        // 选中的会话若已不在活跃列表里（客户已静默），把详情收起，避免陈旧画面
        if (state.liveSelected
            && !state.liveSessions.some((x) => x.session_id === state.liveSelected)) {
            state.liveSelected = "";
            el("liveDetail").hidden = true;
            el("liveEmpty").hidden = false;
        }
    }

    async function selectLiveSession(sid) {
        state.liveSelected = sid;
        renderSessionList(el("liveSessionList"), state.liveSessions, sid,
            (s) => selectLiveSession(s));
        const resp = await fetch(`/api/workbench/sessions/${encodeURIComponent(sid)}/messages`,
            { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        const meta = state.liveSessions.find((x) => x.session_id === sid) || {};
        el("liveEmpty").hidden = true;
        el("liveDetail").hidden = false;
        el("liveSessionTitle").textContent = sessionTitle(meta);
        el("liveSessionMeta").innerHTML = sessionMetaTags(meta, {});

        // 工单状态：已有工单就不该再显示"接入"按钮，避免重复建卡
        const lead = meta.lead || null;
        const badge = el("liveLeadBadge");
        const takeover = el("liveTakeoverBtn");
        if (lead) {
            badge.hidden = false;
            badge.textContent = `${t("statusHandling")} · #${lead.id}`
                + (lead.assigned_name ? `（${lead.assigned_name}）` : "");
            // 已接入的会话不该只显示一个灰按钮——坐席要能一步跳到工单继续沟通
            takeover.disabled = false;
            takeover.textContent = t("openLead");
        } else {
            badge.hidden = true;
            takeover.disabled = false;
            takeover.textContent = t("takeover");
        }
        renderChatThread(el("liveThread"), data.items || []);
    }

    /* 从会话跳到工单队列：实时会话负责「发现客户」，沟通在工单队列完成 */
    async function openLeadFromSession(leadId) {
        if (!leadId) return;
        switchView("tickets");
        // 工单可能落在别的筛选下，先切到「全部」再定位，避免左侧空右侧有
        document.querySelectorAll(".wb-filter").forEach((b) => {
            b.classList.toggle("active", b.dataset.filter === "all");
        });
        state.filter = "all";
        await loadLeads();
        state.currentId = Number(leadId);
        await selectLead(Number(leadId));
    }

    /* 坐席主动接管：不等客户自己表达三次，直接把会话转为人工工单 */
    async function takeoverLiveSession() {
        const sid = state.liveSelected;
        if (!sid) return;
        const btn = el("liveTakeoverBtn");
        btn.disabled = true;
        const original = btn.textContent;
        btn.textContent = "接入中…";
        try {
            const resp = await fetch(
                `/api/workbench/sessions/${encodeURIComponent(sid)}/takeover`,
                { method: "POST", headers: headers() });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok) {
                showToast(data.message || data.msg || "接入失败，请重试。", true);
                btn.disabled = false;
                btn.textContent = original;
                return;
            }
            const leadId = Number(data.lead_id || 0);
            if (leadId) {
                // 接入即闭环：直接跳到工单队列并选中该单，
                // 坐席不用再自己去「工单队列」里找刚才建的卡。
                showToast(data.message || "已接入该客户，正在打开工单…");
                await openLeadFromSession(leadId);
                return;
            }
            showToast(data.message || "已接入该会话。");
            await loadLiveSessions();
            await selectLiveSession(sid);
        } catch (e) {
            showToast("接入失败，请稍后重试。", true);
            btn.disabled = false;
            btn.textContent = original;
        }
    }

    /* ---------- 历史会话 ---------- */
    async function loadHistorySessions() {
        const kw = encodeURIComponent(state.historyKeyword || "");
        const resp = await fetch(
            `/api/workbench/sessions?limit=80&scope=history&keyword=${kw}`,
            { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        state.historySessions = data.items || [];
        renderSessionList(el("historySessionList"), state.historySessions, state.historySelected,
            (sid) => selectHistorySession(sid));
    }

    async function selectHistorySession(sid) {
        state.historySelected = sid;
        renderSessionList(el("historySessionList"), state.historySessions, sid,
            (s) => selectHistorySession(s));
        const resp = await fetch(`/api/workbench/sessions/${encodeURIComponent(sid)}/messages`,
            { headers: headers() });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) return;
        const meta = state.historySessions.find((x) => x.session_id === sid) || {};
        el("historyEmpty").hidden = true;
        el("historyDetail").hidden = false;
        el("historySessionTitle").textContent = sessionTitle(meta);
        el("historySessionMeta").innerHTML = sessionMetaTags(meta, { messages: true });
        renderChatThread(el("historyThread"), data.items || []);
    }

    /* 会话标题：优先用客户名，看不出客户名时退回会话短 id */
    function sessionTitle(meta) {
        const name = (meta && meta.visitor_name) || "";
        if (name) return `会话 · ${name}`;
        const sid = (meta && meta.session_id) || "";
        return sid ? `会话 · ${sid.slice(0, 12)}` : "会话";
    }

    /* 会话卡片列表（实时 / 历史共用） */
    function renderSessionList(box, items, selected, onPick) {
        if (!box) return;
        if (!items || !items.length) {
            box.innerHTML = `<div class="wb-empty">${esc(t("sessionEmpty"))}</div>`;
            return;
        }
        box.innerHTML = items.map((it) => {
            const active = it.session_id === selected ? " active" : "";
            const wait = waitSeconds(it.last_active_at);
            const hot = wait < 300;
            const who = it.visitor_name || it.visitor_id || "匿名访客";
            const q = esc(it.first_question || it.last_question || "（暂无提问）");
            const lead = it.lead;
            const leadTag = lead
                ? `<span class="cs-tag lead">#${esc(lead.id)} `
                  + `${esc(lead.status === "handling" ? t("statusHandling") : t("queueing"))}</span>`
                : "";
            return `
            <div class="cs-session-card${active}" data-sid="${esc(it.session_id)}">
                <div class="cs-session-top">
                    <span class="cs-session-id" title="${esc(it.session_id)}">${esc(who)}</span>
                    <span class="cs-session-time">${esc(it.last_active_at || "")}</span>
                </div>
                <div class="cs-session-q">${q}</div>
                <div class="cs-session-tags">
                    <span class="cs-tag lang">${esc(it.language || "zh-CN")}</span>
                    <span class="cs-tag turns">${esc(it.turn_count ?? 0)} ${esc(t("turns"))}</span>
                    ${hot ? `<span class="cs-tag hot">${esc(t("active"))}</span>` : ""}
                    ${leadTag}
                </div>
            </div>`;
        }).join("");
        box.querySelectorAll(".cs-session-card").forEach((card) => {
            card.addEventListener("click", () => onPick(card.dataset.sid));
        });
    }

    /* 纯问答记录渲染（chat_messages 的 role=human/assistant） */
    function renderChatThread(box, messages) {
        if (!box) return;
        if (!messages || !messages.length) {
            box.innerHTML = '<div class="wb-msg system"><div class="wb-msg-sender">系统</div>' +
                '该会话还没有问答记录。</div>';
            return;
        }
        box.innerHTML = messages.map((m) => {
            const isUser = m.role === "user" || m.role === "human";
            const kind = isUser ? "customer" : "agent";
            const who = isUser ? "客户" : "智能客服";
            return `<div class="wb-msg ${kind}">
                <div class="wb-msg-sender">${esc(who)} · ${esc(m.created_at || "")}</div>
                <div class="wb-msg-body">${esc(m.content || "")}</div>
            </div>`;
        }).join("");
        box.scrollTop = box.scrollHeight;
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
                const prev = state.leads[idx];
                state.leads[idx] = {
                    ...prev, ...it,
                    rating: it.rating !== undefined ? it.rating : (prev.rating || 0),
                    rating_comment: it.rating_comment !== undefined
                        ? it.rating_comment : (prev.rating_comment || ""),
                };
            } else {
                state.leads.push(it);
                if (!full && !state.seenLeadIds.has(Number(it.id))) fresh.add(Number(it.id));
            }
            state.seenLeadIds.add(Number(it.id));
        }
        if (full) state.seenLeadIds = new Set(state.leads.map((x) => Number(x.id)));
        const order = { pending: 0, handling: 1, closed: 2 };
        state.leads.sort((a, b) =>
            (order[a.status] ?? 3) - (order[b.status] ?? 3)
            || (Number(b.priority || 0) - Number(a.priority || 0))
            || (Number(a.id) - Number(b.id)));
        state.stats = {
            ...state.stats,
            pending: state.leads.filter((x) => x.status === "pending").length,
            handling: state.leads.filter((x) => x.status === "handling").length,
            closed: state.leads.filter((x) => x.status === "closed").length,
        };
        renderStats();
        renderQueue(fresh);
        if (fresh.size) playBell();
        if (state.currentId) {
            const cur = state.leads.find((x) => Number(x.id) === Number(state.currentId));
            if (cur && Number(cur.version || 0) !== state.currentVersion) {
                state.currentVersion = Number(cur.version || 0);
                selectLead(state.currentId);
            }
        } else if (fresh.size) {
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
        } catch (e) { /* 浏览器不支持自动播放时忽略 */ }
    }

    /* ---------- 主视图切换 ---------- */
    function switchView(view) {
        state.view = view;
        document.querySelectorAll(".cs-nav-btn").forEach((b) => {
            b.classList.toggle("active", b.dataset.view === view);
        });
        const map = {
            tickets: "viewTickets", live: "viewLive",
            history: "viewHistory", settings: "viewSettings",
        };
        Object.keys(map).forEach((k) => {
            const node = el(map[k]);
            if (node) node.classList.toggle("active", k === view);
        });
        if (view === "live") loadLiveSessions();
        if (view === "history") loadHistorySessions();
    }

    /* ---------- 设置 ---------- */
    // 主题三态：深色 / 浅色 / 跟随系统。
    // "跟随系统"用 matchMedia 读 prefers-color-scheme，并在系统主题变化时实时切换。
    function systemPrefersLight() {
        try {
            return !!(window.matchMedia &&
                window.matchMedia("(prefers-color-scheme: light)").matches);
        } catch (e) {
            return false;
        }
    }

    function applyTheme(theme) {
        const mode = (theme === "light" || theme === "dark") ? theme : "auto";
        const isLight = mode === "light" || (mode === "auto" && systemPrefersLight());
        document.body.classList.toggle("light", isLight);
        document.body.classList.toggle("dark", !isLight);
        try { localStorage.setItem("huapu_console_theme", mode); } catch (e) { }
        document.querySelectorAll(".cs-theme-btn").forEach((b) => {
            b.classList.toggle("active", b.dataset.theme === mode);
        });
    }

    // 系统主题变了，如果当前是"跟随系统"就立刻跟着变
    function watchSystemTheme() {
        let mq = null;
        try {
            mq = window.matchMedia("(prefers-color-scheme: light)");
        } catch (e) { return; }
        if (!mq) return;
        const onChange = () => {
            let mode = "auto";
            try { mode = localStorage.getItem("huapu_console_theme") || "auto"; } catch (e) { }
            if (mode === "auto") applyTheme("auto");
        };
        if (mq.addEventListener) mq.addEventListener("change", onChange);
        else if (mq.addListener) mq.addListener(onChange);
    }

    function applyMode(mode) {
        state.mode = mode === "manual" ? "manual" : "auto";
        try { localStorage.setItem("huapu_console_mode", state.mode); } catch (e) { }
        const row = el("csModeRow");
        if (!row) return;
        row.querySelectorAll('input[name="csMode"]').forEach((r) => {
            r.checked = r.value === state.mode;
        });
        // 切到自动派单后立即处理当前待办，不必等下一次定时刷新
        if (state.mode === "auto" && el("wbMain") && !el("wbMain").hidden) {
            autoClaimPending();
        }
    }

    function loadSettings() {
        let theme = "dark";
        let mode = "auto";
        let lang = "zh-CN";
        try {
            theme = localStorage.getItem("huapu_console_theme") || "dark";
            mode = localStorage.getItem("huapu_console_mode") || "auto";
            lang = localStorage.getItem("huapu_console_lang") || "zh-CN";
        } catch (e) { }
        applyTheme(theme);
        applyMode(mode);
        applyLang(lang);
        watchSystemTheme();
    }

    /* ---------- 初始化 ---------- */
    function init() {
        el("wbLoginBtn").addEventListener("click", login);
        el("wbUser").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
        el("wbPass").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
        el("wbClaimBtn").addEventListener("click", claim);
        el("wbSendBtn").addEventListener("click", sendReply);
        el("wbCloseBtn").addEventListener("click", closeLead);
        el("wbNextBtn").addEventListener("click", nextLead);
        el("wbAssignSelect").addEventListener("change", assignAgent);
        el("wbPrioritySelect").addEventListener("change", changePriority);
        el("wbBackBtn").addEventListener("click", () => { window.location.href = "/"; });
        el("wbLogoutBtn").addEventListener("click", async () => {
            try { await fetch("/api/auth/logout", { method: "POST", headers: headers() }); } catch (e) { }
            localStorage.removeItem(TOKEN_KEY);
            if (state.es) state.es.close();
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
        // 「查看全部」：当前工单不在筛选内时，一键切到全部，避免左边空右边有
        el("wbShowAllBtn").addEventListener("click", () => {
            document.querySelectorAll(".wb-filter").forEach((b) => {
                b.classList.toggle("active", b.dataset.filter === "all");
            });
            state.filter = "all";
            renderQueue();
        });

        // 主视图切换
        document.querySelectorAll(".cs-nav-btn").forEach((btn) => {
            btn.addEventListener("click", () => switchView(btn.dataset.view || "tickets"));
        });
        el("liveRefreshBtn").addEventListener("click", loadLiveSessions);
        el("liveTakeoverBtn").addEventListener("click", () => {
            const meta = state.liveSessions.find(
                (x) => x.session_id === state.liveSelected) || {};
            const leadId = Number((meta.lead || {}).id || 0);
            if (leadId) {
                openLeadFromSession(leadId);
            } else {
                takeoverLiveSession();
            }
        });
        el("historySearchBtn").addEventListener("click", () => {
            state.historyKeyword = (el("historySearch").value || "").trim();
            loadHistorySessions();
        });
        el("historySearch").addEventListener("keydown", (e) => {
            if (e.key === "Enter") {
                state.historyKeyword = (el("historySearch").value || "").trim();
                loadHistorySessions();
            }
        });

        // 设置项
        document.querySelectorAll(".cs-theme-btn").forEach((btn) => {
            btn.addEventListener("click", () => applyTheme(btn.dataset.theme || "dark"));
        });
        document.querySelectorAll('input[name="csMode"]').forEach((r) => {
            r.addEventListener("change", () => {
                if (r.checked) applyMode(r.value);
            });
        });
        const langSel = el("csLangSelect");
        if (langSel) {
            langSel.addEventListener("change", () => applyLang(langSel.value));
        }

        loadSettings();

        if (state.token) {
            enterConsole().catch(() => {
                showGate("请先登录客服控制台", "控制台仅对客服专员与管理员开放。", true);
            });
        }
        setInterval(() => {
            if (!el("wbMain").hidden && state.view === "tickets") renderQueue();
            if (!el("wbMain").hidden && state.view === "live") loadLiveSessions();
        }, 30000);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();
