// 华谱科仪智能客服 · 人工服务评价
//
// 人工会话结束后弹出评价面板：1-5 星 + 可选文字说明。
// 提交后写入后端 handoff_rating 表，管理员在工作台可以看到评分，
// 用于服务质量复盘。
(function () {
    "use strict";

    const state = {
        leadId: 0,
        score: 0,
        lang: "zh-CN",
        texts: {},
        submitting: false,
    };

    function el(id) { return document.getElementById(id); }

    function t(key) {
        return state.texts[key] || FALLBACK[key] || "";
    }

    const FALLBACK = {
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
        cancel: "暂不评价",
    };

    function headers() {
        const h = { "Content-Type": "application/json" };
        const tk = localStorage.getItem("huapu_auth_token") || "";
        if (tk) h["Authorization"] = `Bearer ${tk}`;
        return h;
    }

    /* ---------- 打开 / 关闭 ---------- */
    function open(leadId, lang, texts) {
        state.leadId = Number(leadId || 0);
        if (!state.leadId) return;
        if (lang) state.lang = lang;
        if (texts) state.texts = texts;
        state.score = 0;
        state.submitting = false;

        const overlay = el("ratingOverlay");
        if (!overlay) return;
        overlay.hidden = false;

        // 刷文案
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
        if (comment) {
            comment.value = "";
            comment.placeholder = t("ratingCommentPh");
        }
        const msg = el("ratingMsg");
        if (msg) {
            msg.textContent = "";
            msg.className = "rating-msg";
        }
        renderStars();
    }

    function close() {
        const overlay = el("ratingOverlay");
        if (overlay) overlay.hidden = true;
    }

    /* ---------- 星级 ---------- */
    function renderStars() {
        const wrap = el("ratingStars");
        if (!wrap) return;
        wrap.querySelectorAll(".rating-star").forEach((btn) => {
            const score = Number(btn.dataset.score || 0);
            btn.classList.toggle("on", score <= state.score);
        });
        const label = el("ratingScoreText");
        if (label) {
            label.textContent = state.score > 0
                ? `${state.score} / 5` : t("ratingRequired");
        }
    }

    function setScore(score) {
        state.score = Number(score || 0);
        renderStars();
    }

    /* ---------- 提交 ---------- */
    async function submit() {
        if (state.submitting) return;
        if (!state.leadId) return;
        if (!state.score) {
            const msg = el("ratingMsg");
            if (msg) {
                msg.textContent = t("ratingRequired");
                msg.className = "rating-msg err";
            }
            return;
        }

        const msg = el("ratingMsg");
        const btn = el("ratingSubmitBtn");
        const comment = (el("ratingCommentInput")?.value || "").trim();

        state.submitting = true;
        if (btn) {
            btn.disabled = true;
            btn.textContent = t("ratingSubmitting");
        }
        try {
            const resp = await fetch(`/api/handoff/leads/${state.leadId}/rating`, {
                method: "POST",
                headers: headers(),
                body: JSON.stringify({ score: state.score, comment }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok) {
                if (msg) {
                    msg.textContent = data.message || t("ratingFailed");
                    msg.className = "rating-msg err";
                }
                return;
            }
            if (msg) {
                msg.textContent = t("ratingDone");
                msg.className = "rating-msg ok";
            }
            // 提交成功后自动关闭，并把状态同步给 handoff-live
            if (window.HandoffLive && window.HandoffLive.state) {
                window.HandoffLive.state.ratingSubmitted = true;
            }
            setTimeout(close, 1200);
        } catch (e) {
            if (msg) {
                msg.textContent = t("ratingFailed");
                msg.className = "rating-msg err";
            }
        } finally {
            state.submitting = false;
            if (btn) {
                btn.disabled = false;
                btn.textContent = t("ratingSubmit");
            }
        }
    }

    /* ---------- 初始化 ---------- */
    function init() {
        el("ratingStars")?.addEventListener("click", (e) => {
            const btn = e.target.closest(".rating-star");
            if (btn) setScore(btn.dataset.score);
        });
        el("ratingSubmitBtn")?.addEventListener("click", submit);
        el("ratingCancelBtn")?.addEventListener("click", close);
        el("ratingOverlay")?.addEventListener("click", (e) => {
            if (e.target === e.currentTarget) close();
        });
        document.addEventListener("keydown", (e) => {
            const overlay = el("ratingOverlay");
            if (e.key === "Escape" && overlay && !overlay.hidden) close();
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    window.Rating = {
        open,
        close,
        submit,
        state,
    };
})();
