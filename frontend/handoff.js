// 华谱科仪智能客服 · 会话内转人工
//
// 交互模型已经从「点按钮 + 填留资表单」改成「在会话里表达需求」：
//   - 用户在对话中说「转人工 / 找客服 / 要真人」
//   - 后端做升级计数：前两次机器客服继续回答，第 3 次才真正建单
//   - 转人工后进入排队 + 与客服双向文字对话
//
// 本模块负责：
//   1. 拉取多语言文案（唯一来源是后端 kb/handoff.py）
//   2. 渲染会话内的转人工升级提示（几次了、还差几次）
//   3. 提供给 app.js 调用的入口
(function () {
    "use strict";

    const state = {
        lang: "zh-CN",
        texts: {},
        // 兜底文案：后端不可用时至少能显示中文，不至于出现空白
        threshold: 3,
        count: 0,
    };

    const FALLBACK = {
        // 顶部常驻提示用这句（自然、像客服公司会写的）。
        // 原来那句"如需人工工程师解答，请在对话中说明您的需求，再次表达即可
        // 转接人工客服"已取消：既不像客服语气，也是在教用户怎么操作。
        retryHint: "这个问题我先尽力为您解答；如果仍未解决，需要人工工程师协助时请在对话中说明需求。",
        escalated: "已为您转接人工客服，请稍候，客服会尽快接入并回复您。",
        escalatedQueued: "已为您转接人工客服，当前排在第 {pos} 位，前方还有 {ahead} 位用户等待。客服会按优先级依次处理。",
        ratingTitle: "本次人工服务已结束",
        ratingPrompt: "请为本次人工服务打分，您的评价将帮助我们改进：",
        ratingStars: "评分",
        ratingComment: "补充说明（选填）",
        ratingCommentPh: "说说您的感受，例如响应速度、解答是否清楚",
        ratingSubmit: "提交评价",
        ratingSubmitting: "提交中…",
        ratingDone: "感谢您的评价！",
        ratingFailed: "评价提交失败，请稍后重试。",
        ratingRequired: "请先选择评分。",
        hotline: "服务热线 400-108-7908",
        compliance: "提示：该回复涉及未经确认的表述，请以官方书面确认或工程师答复为准。",
        hint: "遇到解决不了的问题？在对话中说明需求即可转接人工客服。",
    };

    function t(key) {
        return state.texts[key] || FALLBACK[key] || "";
    }

    function el(id) {
        return document.getElementById(id);
    }

    /* ---------- 文案加载 ---------- */
    async function loadTexts(lang) {
        if (lang) state.lang = lang;
        try {
            const resp = await fetch(`/api/handoff/texts?lang=${encodeURIComponent(state.lang)}`);
            if (resp.ok) {
                const data = await resp.json();
                if (data && data.texts) {
                    state.texts = data.texts;
                }
            }
        } catch (e) {
            /* 静默降级到兜底文案 */
        }
        applyStaticTexts();
        return state.texts;
    }

    // 把文案刷到静态元素上
    function applyStaticTexts() {
        const set = (id, key) => {
            const node = el(id);
            if (node) node.textContent = t(key);
        };
        set("ratingTitle", "ratingTitle");
        set("ratingPrompt", "ratingPrompt");
        set("ratingScoreText", "ratingRequired");
        set("ratingSubmitBtn", "ratingSubmit");
        set("ratingCancelBtn", "cancel");

        const comment = el("ratingCommentInput");
        if (comment) comment.placeholder = t("ratingCommentPh");

        const stars = el("ratingStars");
        if (stars) {
            stars.setAttribute("aria-label", t("ratingStars"));
        }

        const hint = el("handoffHint");
        if (hint) {
            hint.textContent = state.texts.hint
                || "遇到解决不了的问题？在对话中说明需求即可转接人工客服。";
        }
    }

    /* ---------- 会话内转人工升级提示 ----------
       在聊天窗口里显示一个小徽标，告诉用户已经表达了几次诉求、
       还差几次就能转接人工。这是「机器客服再努力一次」的关键反馈。
    */
    function showEscalationHint(count, threshold) {
        const chat = el("chatWindow");
        if (!chat) return;
        const node = el("handoffProgress");
        if (!node) return;
        const t2 = threshold || state.threshold;
        node.hidden = false;
        node.textContent = `已记录您的转人工诉求（${count}/${t2}），再表达一次即可转接人工客服`;
    }

    function hideEscalationHint() {
        const node = el("handoffProgress");
        if (node) node.hidden = true;
    }

    /* ---------- 初始化 ---------- */
    function init() {
        applyStaticTexts();
        const lang = localStorage.getItem("huapu_lang") || "zh-CN";
        loadTexts(lang);
        window.addEventListener("huapu:langchange", (e) => {
            const l = (e && e.detail && e.detail.lang) || localStorage.getItem("huapu_lang");
            loadTexts(l);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    window.Handoff = {
        loadTexts,
        t,
        state,
        showEscalationHint,
        hideEscalationHint,
    };
})();
