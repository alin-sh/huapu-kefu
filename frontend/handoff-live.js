// 华谱科仪智能客服 · 用户端人工联动
//
// 用户在会话中表达转人工诉求，累计到阈值后由后端建单。此时：
//   1. 立刻显示"排在第几位、前方还有几人"（只有当前用户能看到自己的位置）
//   2. 通过 SSE 实时接收排队位置变化、客服接入、客服回复、关单
//   3. 客服回复直接进入聊天窗口，用户可以接着追问
//   4. 人工服务结束后弹出评价面板，收集本次服务评分
(function () {
    "use strict";

    const state = {
        lang: "zh-CN",
        texts: {},
        es: null,
        sessionId: "",
        leadId: 0,
        leadStatus: "",
        active: false,
        lastMsgId: 0,
        shownMsgIds: new Set(),
        queueCard: null,
        ratingShown: false,
        ratingSubmitted: false,
        // 本次会话是否真的发生过人工服务：只有发生过才提示评价，
        // 否则用户新开会话时会被历史工单的评价弹窗反复打扰。
        sessionHadService: false,
        // 空闲提醒的逐秒倒计时定时器（切换状态/关单时必须清掉）
        idleCountdown: 0,
        // 当前显示中的空闲提醒气泡（含倒计时文案）。
        // 用户发言后旧的倒计时立即失效，必须整块移除：
        // 只停掉定时器会让气泡里的秒数**冻结**在某个数字上（比如停在 17 秒），
        // 用户看到的是一个永不变化的假倒计时，还以为系统卡住了。
        // 新一轮沉默由后端重新推送带新 deadline 的提醒，届时替换这块气泡。
        idleBubble: null,
    };

    function el(id) { return document.getElementById(id); }

    function t(key) {
        return state.texts[key] || "";
    }

    function esc(s) {
        return String(s == null ? "" : s)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }

    function token() {
        return localStorage.getItem("huapu_auth_token") || "";
    }

    function headers() {
        const h = { "Content-Type": "application/json" };
        const tk = token();
        if (tk) h["Authorization"] = `Bearer ${tk}`;
        return h;
    }

    /* ---------- 排队卡片 ---------- */
    function ensureCard() {
        if (state.queueCard && document.body.contains(state.queueCard)) return state.queueCard;
        const chat = document.querySelector(".chat-window") || el("chatWindow");
        if (!chat) return null;
        const card = document.createElement("div");
        card.className = "handoff-queue-card";
        card.innerHTML = `
            <div class="handoff-queue-head">
                <span class="handoff-queue-spinner"></span>
                <span class="handoff-queue-title">人工客服接入中</span>
            </div>
            <div class="handoff-queue-body"></div>`;
        chat.appendChild(card);
        chat.scrollTop = chat.scrollHeight;
        state.queueCard = card;
        return card;
    }

    function updateCard(lead) {
        const card = ensureCard();
        if (!card) return;
        const body = card.querySelector(".handoff-queue-body");
        const title = card.querySelector(".handoff-queue-title");
        const spinner = card.querySelector(".handoff-queue-spinner");
        if (!body) return;

        const status = lead.status || "pending";
        const prevStatus = state.leadStatus;
        state.leadStatus = status;
        // 状态切换（排队→接入→结束）时清掉上一段对话的空闲警示
        if (prevStatus && prevStatus !== status) clearIdleWarning();
        if (status === "pending") {
            const pos = Number(lead.queue_position || 0);
            const ahead = Number(lead.queue_ahead || 0);
            card.className = "handoff-queue-card waiting";
            if (title) title.textContent = "正在排队，请等待";
            if (spinner) spinner.style.display = "";
            body.innerHTML = ahead > 0
                ? `您排在第 <b>${pos}</b> 位，前方还有 <b>${ahead}</b> 位用户等待。客服会按优先级依次处理。`
                : `您排在第 <b>1</b> 位，客服将优先为您服务。`;
        } else if (status === "handling") {
            card.className = "handoff-queue-card connected";
            if (title) title.textContent = "人工客服已接入";
            if (spinner) spinner.style.display = "none";
            const who = lead.assigned_name ? `（${esc(lead.assigned_name)}）` : "";
            body.innerHTML = `${who}正在为您处理，请直接在下方向客服说明问题。`;
        } else if (status === "closed") {
            card.className = "handoff-queue-card closed";
            if (title) title.textContent = "人工服务已结束";
            if (spinner) spinner.style.display = "none";
            body.innerHTML = t("closed") || "本次人工服务已结束，感谢您的咨询。";
            // 关单后引导用户评价
            maybeAskRating();
        }
        // 状态变化时同步输入框：转人工后输入框直接发给人工客服
        applyAgentInputMode();
    }

    function removeCard() {
        if (state.queueCard && document.body.contains(state.queueCard)) {
            state.queueCard.remove();
        }
        state.queueCard = null;
    }

    /* ---------- 人工回复进入聊天窗口 ----------
       SSE 会把本工单的所有新消息推回来，其中 direction=user 是
       用户自己刚发的（用户端已经渲染过一次），direction=agent 才是
       客服的回复。这里必须按方向分流，否则用户自己的话会被打上
       「人工客服回复」标签再显示一遍，看起来像客服在鹦鹉学舌。
    */
    function pushAgentMessage(msg) {
        const id = Number(msg.id || 0);
        if (id && state.shownMsgIds.has(id)) return;
        if (id) state.shownMsgIds.add(id);
        const direction = msg.direction || "agent";
        // 用户自己的消息：本地已即时渲染，这里跳过，只记账防重复
        if (direction === "user") return;
        // 内部标记必须在所有渲染分支里统一剔除。以前只在 system 分支清洗，
        // 一旦 direction 缺失/异常被当作 agent，[idle-warning] 就会原样显示
        // 在"人工客服回复"气泡里，看起来像客服发的乱码。
        const raw = String(msg.body || "");
        const isIdleWarn = raw.includes("[idle-warning]");
        // 后端在提醒末尾附带 |deadline=<epoch秒>，用于前端逐秒倒计时。
        // 解析出来后从展示文案里剔除，绝不显示给用户。
        const dlMatch = raw.match(/\|deadline=(\d+)/);
        const deadline = dlMatch ? Number(dlMatch[1]) : 0;
        // 过期提醒不渲染：deadline 已经过去的提醒属于"上一段沉默"，
        // 那段沉默早已结束（用户后来又说过话），工单现在多半还在正常服务中。
        // 把这条过期的"工单将在 N 秒后自动结束"再显示出来，
        // 用户会以为马上要被关单，实际却不会——比不显示更糟。
        if (isIdleWarn && deadline > 0 && deadline * 1000 <= Date.now()) {
            if (id) state.shownMsgIds.add(id);
            return;
        }
        if (isIdleWarn) markIdleWarning();
        const shown = raw
            .replace(/\[idle-warning\]/g, "")
            .replace(/\|deadline=\d+/g, "")
            .trim();
        if (direction === "system") {
            const sysChat = document.querySelector(".chat-window") || el("chatWindow");
            if (!sysChat) return;
            // 空闲提醒是"可替换"的动态气泡：新一轮提醒必须顶掉上一轮的，
            // 否则用户会同时看到两个倒计时（一个已经过期的、一个还在走的）。
            if (isIdleWarn) removeIdleBubble();
            const sysDiv = document.createElement("div");
            sysDiv.className = "msg bot handoff-agent-msg";
            const sysBubble = document.createElement("div");
            sysBubble.className = "bubble";
            const sysTag = document.createElement("div");
            sysTag.className = "handoff-agent-tag";
            sysTag.textContent = "系统通知";
            const sysBody = document.createElement("div");
            sysBody.className = "handoff-agent-body";
            sysBody.textContent = shown;
            sysBubble.appendChild(sysTag);
            sysBubble.appendChild(sysBody);
            sysDiv.appendChild(sysBubble);
            sysChat.appendChild(sysDiv);
            sysChat.scrollTop = sysChat.scrollHeight;
            // 空闲提醒：逐秒递减显示剩余时间，让用户直观看到还剩多少秒。
            if (isIdleWarn) {
                state.idleBubble = sysDiv;
                if (deadline > 0) startIdleCountdown(deadline, sysBody);
            }
            return;
        }
        const chat = document.querySelector(".chat-window") || el("chatWindow");
        if (!chat) return;
        const div = document.createElement("div");
        div.className = "msg bot handoff-agent-msg";
        const bubble = document.createElement("div");
        bubble.className = "bubble";
        const tag = document.createElement("div");
        tag.className = "handoff-agent-tag";
        tag.textContent = t("replyReceived") || "人工客服回复";
        const body = document.createElement("div");
        body.className = "handoff-agent-body";
        body.textContent = shown;
        bubble.appendChild(tag);
        bubble.appendChild(body);
        // 后端已把原文脱敏，这里补一条"有内容被隐去"的提醒。
        if (msg.masked && window.Moderation && window.Moderation.maskedHint) {
            const note = document.createElement("span");
            note.className = "masked-note";
            note.textContent = window.Moderation.maskedHint(state.lang);
            bubble.appendChild(note);
        }
        div.appendChild(bubble);
        chat.appendChild(div);
        chat.scrollTop = chat.scrollHeight;
    }

    /* ---------- 空闲提醒：逐秒倒计时 ----------
       后端只推一次提醒消息并带上绝对截止时间戳，前端据此每秒重算剩余秒数，
       直接在气泡里改写"X 秒后自动结束"。这样用户看到的是 15→14→13…
       的动态倒计时，而不是一句写死的静态文案。刷新恢复时也能对齐真实时间。
    */
    function stopIdleCountdown() {
        if (state.idleCountdown) {
            clearInterval(state.idleCountdown);
            state.idleCountdown = 0;
        }
    }

    /* 移除当前显示中的空闲提醒气泡（含倒计时）。
       用户一旦发言，这块倒计时就失效了——它的 deadline 是按"上一段沉默"算的，
       新消息已经重置了空闲计时。留着它只会显示一个冻结的数字，必须整块删掉，
       下一轮沉默时后端会推送新的提醒和新的倒计时。 */
    function removeIdleBubble() {
        stopIdleCountdown();
        const b = state.idleBubble;
        if (b && b.parentNode) b.parentNode.removeChild(b);
        state.idleBubble = null;
    }

    function startIdleCountdown(deadline, bodyEl) {
        stopIdleCountdown();
        const template = String(bodyEl.textContent || "");
        const tick = () => {
            const left = Math.max(0, Math.ceil((deadline * 1000 - Date.now()) / 1000));
            // 归零时仍然显示 "0 秒"，而不是换成一句含糊的"即将结束"。
            // 用户要亲眼看着 20→19→…→1→0 一路走完，才相信会话真的结束了。
            bodyEl.textContent = template.replace(/工单将在\s*\d+\s*秒后自动结束/,
                `工单将在 ${left} 秒后自动结束`);
            if (left <= 0) {
                stopIdleCountdown();
                return;
            }
        };
        tick();
        state.idleCountdown = setInterval(tick, 1000);
    }

    /* ---------- 空闲提醒：把警示顶到排队卡片上 ---------- */
    function markIdleWarning() {
        const card = state.queueCard;
        if (!card || !document.body.contains(card)) return;
        if (card.querySelector(".handoff-idle-warn")) return;
        card.classList.add("idle-warning");
        const body = card.querySelector(".handoff-queue-body");
        if (!body) return;
        const warn = document.createElement("div");
        warn.className = "handoff-idle-warn";
        warn.textContent = "长时间没有新消息，工单即将自动结束。请直接回复以保持人工服务。";
        body.appendChild(warn);
    }

    function clearIdleWarning() {
        // 用户有新动静或工单状态切换：倒计时使命结束。
        // 不只是停定时器，还要把气泡整块移除——否则用户会看到一个
        // 永远停在某个数字上的"倒计时"，以为系统坏了。
        removeIdleBubble();
        if (!state.queueCard) return;
        state.queueCard.classList.remove("idle-warning");
        const warn = state.queueCard.querySelector(".handoff-idle-warn");
        if (warn) warn.remove();
    }

    /* ---------- 评价面板 ---------- */
    function maybeAskRating() {
        // 同一个工单只弹一次；已提交过评价的不再打扰用户；
        // 只对本次会话真正发生过的服务提示，历史工单不反复打扰
        if (state.ratingShown || state.ratingSubmitted) return;
        if (!state.leadId) return;
        if (!state.sessionHadService) return;
        state.ratingShown = true;
        if (window.Rating && window.Rating.open) {
            window.Rating.open(state.leadId, state.lang, state.texts);
        }
    }

    /* ---------- 拉取当前状态（刷新后恢复） ---------- */
    async function restore() {
        if (!state.sessionId || !token()) return;
        try {
            const resp = await fetch(
                `/api/handoff/status?session_id=${encodeURIComponent(state.sessionId)}`,
                { headers: headers() });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok) return;
            const leads = data.leads || [];
            if (!leads.length) return;
            // 只认还没结束的工单：历史工单已经服务完毕，
            // 恢复它的卡片会让用户以为人工还在排队。
            const open = leads.filter((x) => x.status !== "closed");
            if (!open.length) {
                // 全部结束：清掉可能残留的排队卡片，回到普通问答模式
                removeCard();
                state.leadId = 0;
                state.active = false;
                applyAgentInputMode();
                // 但**仍然要把已经发生过的对话补回聊天窗口**。
                // 工单关闭只是"本次人工服务结束"，不代表对话没发生过：
                // 客服已经答过的问题、用户已经问过的话，刷新后必须还在。
                // 之前这里直接 return，导致用户刷新页面后看不到客服回复，
                // 看上去像"客服根本没理我"——实际消息就在库里。
                (data.messages || []).forEach(pushAgentMessage);
                return;
            }
            const lead = open[open.length - 1] || null;
            if (!lead) return;
            state.leadId = Number(lead.id || 0);
            state.active = true;
            updateCard(lead);
            (data.messages || []).forEach(pushAgentMessage);
            openStream();
        } catch (e) {
            /* 静默失败 */
        }
    }

    async function checkRating() {
        if (!state.leadId) return;
        try {
            const resp = await fetch(
                `/api/handoff/leads/${state.leadId}/rating`, { headers: headers() });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok) return;
            if (data.rating) {
                state.ratingSubmitted = true;
                return;
            }
            state.ratingShown = false;
            maybeAskRating();
        } catch (e) {
            /* 静默失败 */
        }
    }

    /* ---------- SSE 实时通道 ---------- */
    function openStream() {
        if (state.es) state.es.close();
        if (!state.sessionId) return;
        const es = new EventSource(
            `/api/handoff/stream?session_id=${encodeURIComponent(state.sessionId)}`
            + `&token=${encodeURIComponent(token())}`);
        state.es = es;
        es.onmessage = (evt) => {
            let payload;
            try { payload = JSON.parse(evt.data); } catch (e) { return; }
            if (payload.type === "leads") {
                const items = payload.items || [];
                if (!items.length) return;
                // 只认当前会话的工单，或还没关闭的工单：
                // 别的会话里早就结束的历史工单不该把当前会话拖进
                // "已结束"状态，更不该触发评价弹窗。
                const own = items.filter((x) => x.session_id === state.sessionId);
                const live = items.filter((x) => x.status !== "closed");
                const pool = own.length ? own : live;
                if (!pool.length) return;
                const lead = pool[pool.length - 1];
                state.leadId = Number(lead.id || state.leadId);
                // 收到未关闭的工单即说明真的接上了人工服务
                if (lead.status !== "closed") state.sessionHadService = true;
                state.active = lead.status !== "closed";
                updateCard(lead);
                // 客服关单后引导评价（updateCard 内部也会触发，这里兜底一次）
                if (lead.status === "closed" && state.sessionHadService) {
                    maybeAskRating();
                }
            } else if (payload.type === "messages") {
                (payload.items || []).forEach(pushAgentMessage);
            }
        };
        es.onerror = () => {
            // EventSource 自动重连，这里不额外处理
        };
    }

    function stopStream() {
        if (state.es) {
            state.es.close();
            state.es = null;
        }
        state.active = false;
    }

    /* ---------- 转人工建单成功后进入联动 ---------- */
    function onEscalated(data) {
        state.leadId = Number(data.lead_id || 0);
        state.active = true;
        state.sessionHadService = true;
        state.shownMsgIds = new Set();
        state.ratingShown = false;
        state.ratingSubmitted = false;
        if (window.Handoff && window.Handoff.hideEscalationHint) {
            window.Handoff.hideEscalationHint();
        }
        const lead = {
            status: "pending",
            queue_position: data.queue_position || 1,
            queue_ahead: data.queue_ahead || 0,
        };
        updateCard(lead);
        openStream();
    }

    /* ---------- 用户给客服发消息 ---------- */
    function isActive() {
        return !!(state.active && state.leadId > 0 && state.leadStatus !== "closed");
    }

    function pushUserMessage(text) {
        // 用户重新发言 = 工单重新活跃，旧的"即将结束"倒计时作废。
        // 必须整块移除气泡：只停定时器会让秒数冻结在某个值上，
        // 用户看到的是一个不动的假倒计时（实测会停在"17 秒后自动结束"）。
        removeIdleBubble();
        if (state.queueCard) {
            state.queueCard.classList.remove("idle-warning");
            const warn = state.queueCard.querySelector(".handoff-idle-warn");
            if (warn) warn.remove();
        }
        const chat = document.querySelector(".chat-window") || el("chatWindow");
        if (!chat) return;
        const div = document.createElement("div");
        div.className = "msg user handoff-user-msg";
        const bubble = document.createElement("div");
        bubble.className = "bubble";
        // 展示层脱敏：客户在人工通道里说的不当用语也不原样显示。
        const masked = window.Moderation && window.Moderation.maskAbuse
            ? window.Moderation.maskAbuse(text) : { text: text, masked: false };
        bubble.textContent = masked.text;
        if (masked.masked && window.Moderation.maskedHint) {
            const note = document.createElement("span");
            note.className = "masked-note";
            note.textContent = window.Moderation.maskedHint(state.lang);
            bubble.appendChild(note);
        }
        div.appendChild(bubble);
        chat.appendChild(div);
        chat.scrollTop = chat.scrollHeight;
    }

    /* ---------- 用户给客服发消息 ----------
       返回值有三种含义，调用方要区分：
         "sent"   —— 已成功发给人工客服
         "stale"  —— 工单已失效（被关闭/删除/不再属于本用户），
                     应当切回机器人通道，让这条消息走正常问答
         "failed" —— 临时故障（网络/服务忙），消息还没送出去，
                     提示用户重试，不要静默丢弃
    */
    async function sendToAgent(text) {
        const body = (text || "").trim();
        if (!body || !isActive()) return "failed";
        try {
            const resp = await fetch(`/api/handoff/leads/${state.leadId}/message`, {
                method: "POST",
                headers: headers(),
                body: JSON.stringify({ body, language: state.lang }),
            });
            const data = await resp.json().catch(() => ({}));
            if (resp.status === 404 || resp.status === 403) {
                // 工单已经不存在或不再属于当前用户：说明人工服务已经结束，
                // 继续往这个工单发消息只会永远失败。此时切回机器人通道，
                // 让用户这条消息还能被正常处理，而不是卡在发送失败上。
                deactivate();
                return "stale";
            }
            if (!resp.ok || !data.ok) return "failed";
            pushUserMessage(body);
            return "sent";
        } catch (e) {
            return "failed";
        }
    }

    /* ---------- 退出人工对话模式 ---------- */
    function deactivate() {
        stopStream();
        stopIdleCountdown();
        removeCard();
        state.leadId = 0;
        state.active = false;
        state.leadStatus = "";
        state.sessionHadService = false;
        applyAgentInputMode();
    }

    /* ---------- 与人工客服对话的输入态 ---------- */
    function applyAgentInputMode() {
        const input = el("userInput");
        const btn = el("sendBtn");
        if (!input) return;
        if (isActive()) {
            input.placeholder = "正在与人工客服对话，请直接描述您的问题…";
            if (btn) btn.textContent = "发送给客服";
            document.body.classList.add("in-agent-chat");
        } else {
            input.placeholder = t("placeholder") || "请输入您的咨询内容";
            if (btn) btn.textContent = "发送咨询";
            document.body.classList.remove("in-agent-chat");
        }
    }

    /* ---------- 初始化 ---------- */
    function init() {
        state.sessionId = localStorage.getItem("huapu_session_id") || "";
        // 文案随主站语言同步
        const syncTexts = () => {
            const lang = localStorage.getItem("huapu_lang") || "zh-CN";
            state.lang = lang;
            fetch(`/api/handoff/texts?lang=${encodeURIComponent(lang)}`)
                .then((r) => r.json())
                .then((d) => {
                    if (d && d.texts) {
                        state.texts = d.texts;
                        applyAgentInputMode();
                    }
                })
                .catch(() => { });
        };
        syncTexts();
        window.addEventListener("huapu:langchange", syncTexts);

        // 后端判定已转人工时（会话内第 3 次表达诉求）
        window.addEventListener("handoff:escalated", (e) => {
            onEscalated(e.detail || {});
        });

        // 后端判定仍在机器客服阶段时，更新升级进度提示
        window.addEventListener("handoff:retry", (e) => {
            const d = e.detail || {};
            if (window.Handoff && window.Handoff.showEscalationHint) {
                window.Handoff.showEscalationHint(
                    Number(d.intent_count || 0), Number(d.threshold || 0));
            }
        });

        // 新会话开始时清掉上一轮的联动状态
        window.addEventListener("huapu:newsession", () => {
            stopStream();
            removeCard();
            state.leadId = 0;
            state.shownMsgIds = new Set();
            state.ratingShown = false;
            state.ratingSubmitted = false;
            if (window.Handoff && window.Handoff.hideEscalationHint) {
                window.Handoff.hideEscalationHint();
            }
            applyAgentInputMode();
        });

        // 页面重新可见时恢复状态（刷新、切换标签页）
        document.addEventListener("visibilitychange", () => {
            if (!document.hidden && state.sessionId) restore();
        });

        if (state.sessionId) {
            setTimeout(restore, 600);
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    window.HandoffLive = {
        onEscalated,
        restore,
        stop: stopStream,
        isActive,
        sendToAgent,
        sendFailedText: "消息发送失败，请稍后重试或直接在工作台留言。",
        state,
    };
})();
