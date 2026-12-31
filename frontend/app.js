// 华谱科仪智能客服前端逻辑（含多语言、主题切换、3D 展示联动）
const chatWindow = document.getElementById("chatWindow");
const userInput = document.getElementById("userInput");
const sendBtn = document.getElementById("sendBtn");
const quickAsks = document.getElementById("quickAsks");
const themeBtn = document.getElementById("themeBtn");
const mediaBtn = document.getElementById("mediaBtn");
const mediaOverlay = document.getElementById("mediaOverlay");
const mediaClose = document.getElementById("mediaClose");
const mediaList = document.getElementById("mediaList");
const mediaTitle = document.getElementById("mediaTitle");
const featureMain = document.getElementById("featureMain");
const featureStrip = document.getElementById("featureStrip");
const langSelect = document.getElementById("langSelect");
const welcomeBubble = document.getElementById("welcomeBubble");
const cubeScene = document.getElementById("cubeScene");
const cube = document.getElementById("cube");

/* ---------- 多语言 ---------- */
let lang = localStorage.getItem("huapu_lang") || "zh-CN";
if (!window.I18N[lang]) lang = "zh-CN";

const fallbackI18n = window.I18N["zh-CN"];
function t(key) {
    return window.I18N[lang]?.[key] ?? fallbackI18n[key] ?? key;
}

function applyLanguage(l) {
    lang = window.I18N[l] ? l : "zh-CN";
    localStorage.setItem("huapu_lang", lang);
    document.documentElement.lang = lang;
    document.title = t("title");
    window.__lang = lang;   // 供 auth.js 读取当前语言

    // 转人工文案由后端统一提供（kb/handoff.py），切换语言时同步刷新
    if (window.Handoff) window.Handoff.loadTexts(lang);

    // 静态文本
    document.querySelectorAll("[data-i18n]").forEach(el => {
        el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach(el => {
        el.placeholder = t(el.dataset.i18nPlaceholder);
    });

    // 立方体六面：字典键是 t1/n1/s1/e1/m5/m6，DOM 上带 f_ 前缀做区分
    const f = window.I18N[lang]?.faces ?? fallbackI18n.faces;
    ["t", "n", "s", "e"].forEach(kind => {
        for (let i = 1; i <= 6; i++) {
            const el = document.querySelector(`[data-i18n="f_${kind}${i}"]`);
            const value = f[`${kind}${i}`] ?? fallbackI18n.faces[`${kind}${i}`];
            if (el && value) el.textContent = value;
        }
    });
    ["m5", "m6"].forEach(key => {
        const el = document.querySelector(`[data-i18n="f_${key}"]`);
        const value = f[key] ?? fallbackI18n.faces[key];
        if (el && value) el.textContent = value;
    });

    // 八大应用领域：按 fields 数组顺序渲染（可点击按钮）
    document.querySelectorAll("#fieldChips button").forEach((el, i) => {
        const value = (window.I18N[lang]?.fields ?? fallbackI18n.fields)[i];
        if (value) el.textContent = value;
    });

    // 快捷按钮：文案 + 发送的引导问题
    document.querySelectorAll(".chip").forEach(chip => {
        const idx = parseInt(chip.dataset.idx, 10);
        chip.textContent = window.I18N[lang].chips[idx];
        chip.dataset.q = window.I18N[lang].chipQs[idx];
    });

    // 欢迎语（仅当用户尚未开始对话时更新）
    if (chatWindow.querySelectorAll(".msg").length === 1 && welcomeBubble) {
        welcomeBubble.textContent = window.I18N[lang].welcome;
    }

    // 主题与媒体入口按钮标签跟随语言
    syncThemeButton();
    mediaBtn.textContent = t("mediaCenter");
    document.querySelectorAll(".media-tab").forEach(b => {
        b.textContent = t(b.dataset.tab === "video" ? "mediaVideo" : "mediaArticle");
    });
    syncMediaTitle();

    // 登录相关文案同步（登录面板、锁定提示、顶部按钮）
    if (window.Auth) {
        try {
            window.Auth.setScene?.(window.Auth.scene);
            window.Auth.refreshLabels?.();
        } catch (e) { /* 认证模块尚未初始化时忽略 */ }
    }

    langSelect.value = lang;
}

langSelect.addEventListener("change", () => applyLanguage(langSelect.value));

/* ---------- 主题切换 ----------
   三态：跟随系统 / 浅色 / 深色。
   "跟随系统"读 prefers-color-scheme，并在操作系统切换主题时实时跟随。
*/
const THEME_MODES = ["auto", "light", "dark"];
let themeMode = "dark";

function systemPrefersLight() {
    try {
        return !!(window.matchMedia &&
            window.matchMedia("(prefers-color-scheme: light)").matches);
    } catch (e) {
        return false;
    }
}

function applyTheme(theme) {
    const mode = THEME_MODES.includes(theme) ? theme : "dark";
    themeMode = mode;
    const isLight = mode === "light" || (mode === "auto" && systemPrefersLight());
    document.body.classList.toggle("light", isLight);
    document.body.classList.toggle("dark", !isLight);
    syncThemeButton();
    try { localStorage.setItem("huapu_theme", mode); } catch (e) { }
}

// 主题按钮文案：显示"点一下会变成什么"
function syncThemeButton() {
    const isLight = document.body.classList.contains("light");
    themeBtn.textContent = isLight ? t("darkMode") : t("lightMode");
    themeBtn.title = themeMode === "auto" ? t("themeAuto") : "";
}

themeBtn.addEventListener("click", () => {
    // 跟随系统 → 浅色 → 深色 → 跟随系统
    const next = THEME_MODES[(THEME_MODES.indexOf(themeMode) + 1) % THEME_MODES.length];
    applyTheme(next);
});

// 系统主题变化时，若处于"跟随系统"则立刻跟着变
(function watchSystemTheme() {
    let mq = null;
    try { mq = window.matchMedia("(prefers-color-scheme: light)"); } catch (e) { return; }
    if (!mq) return;
    const onChange = () => { if (themeMode === "auto") applyTheme("auto"); };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
    else if (mq.addListener) mq.addListener(onChange);
})();

/* ---------- 视频中心 / 应用文献面板 ---------- */
let mediaData = [];
let mediaTab = "video";
let mediaIndex = 0;

function syncMediaTitle() {
    mediaTitle.textContent = t(mediaTab === "video" ? "mediaVideo" : "mediaArticle");
}

function currentMediaItems() {
    return mediaData.filter(x => x.type === mediaTab);
}

/* 焦点图区：大图 + 缩略图条（真实封面优先，缺失用品牌占位图） */
function renderMediaFeature() {
    const items = currentMediaItems();
    if (!items.length) {
        featureMain.innerHTML = "";
        featureStrip.innerHTML = "";
        return;
    }
    if (mediaIndex >= items.length) mediaIndex = 0;
    const cur = items[mediaIndex];

    const cover = cur.cover
        ? `<img src="${cur.cover}" alt="" loading="lazy" onerror="this.style.display='none'">`
        : "";
    const summary = cur.summary ? escapeHtml(cur.summary) : "";
    featureMain.innerHTML = `
        ${cover}
        <div class="media-feature-info">
            <span class="media-feature-badge">${mediaTab === "video" ? t("mediaVideo") : t("mediaArticle")}</span>
            <h3>${escapeHtml(cur.title)}</h3>
            ${summary ? `<p>${summary}</p>` : ""}
        </div>`;

    featureStrip.innerHTML = items.map((item, i) => `
        <div class="media-thumb${i === mediaIndex ? " active" : ""}" data-idx="${i}" title="${escapeHtml(item.title)}">
            ${item.cover ? `<img src="${item.cover}" alt="" loading="lazy" onerror="this.style.display='none'">` : ""}
        </div>`).join("");
}

function renderMediaList() {
    const items = currentMediaItems();
    renderMediaFeature();
    if (!items.length) {
        mediaList.innerHTML = `<p class="media-empty">${t("noReply")}</p>`;
        return;
    }
    mediaList.innerHTML = items.map(item => {
        const summary = item.summary
            ? `<p class="media-summary">${escapeHtml(item.summary)}</p>` : "";
        return `<a class="media-card" href="${item.url}" target="_blank" rel="noopener">
            <div class="media-body">
                <h3>${escapeHtml(item.title)}</h3>
                ${summary}
            </div>
        </a>`;
    }).join("");
}

async function openMedia() {
    mediaOverlay.hidden = false;
    document.querySelectorAll(".media-tab").forEach(b => b.classList.toggle("active", b.dataset.tab === mediaTab));
    if (!mediaData.length) {
        try {
            const resp = await fetch("/api/media");
            const data = await resp.json();
            mediaData = data.items || [];
        } catch (e) { /* 加载失败时显示空态 */ }
    }
    renderMediaList();
}

mediaBtn.addEventListener("click", openMedia);
mediaClose.addEventListener("click", () => { mediaOverlay.hidden = true; });
mediaOverlay.addEventListener("click", (e) => {
    if (e.target === mediaOverlay) mediaOverlay.hidden = true;
});

// 缩略图点击切换焦点大图
featureStrip.addEventListener("click", (e) => {
    const thumb = e.target.closest(".media-thumb");
    if (!thumb) return;
    mediaIndex = parseInt(thumb.dataset.idx, 10) || 0;
    renderMediaFeature();
});
document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!mediaOverlay.hidden) mediaOverlay.hidden = true;
    if (!industryOverlay.hidden) industryOverlay.hidden = true;
});
document.querySelectorAll(".media-tab").forEach(btn => {
    btn.addEventListener("click", () => {
        mediaTab = btn.dataset.tab;
        mediaIndex = 0;
        document.querySelectorAll(".media-tab").forEach(b => b.classList.toggle("active", b === btn));
        syncMediaTitle();
        renderMediaList();
    });
});

/* ---------- 应用领域：点击标签拉取该领域的方案与介绍 ---------- */
const industryOverlay = document.getElementById("industryOverlay");
const industryEn = document.getElementById("industryEn");
const industryTitle = document.getElementById("industryTitle");
const industryIntro = document.getElementById("industryIntro");
const industryList = document.getElementById("industryList");
const industryClose = document.getElementById("industryClose");
const industryAsk = document.getElementById("industryAsk");
let currentIndustry = null;

async function openIndustry(key, btn) {
    if (!key) return;
    currentIndustry = key;
    document.querySelectorAll("#fieldChips button").forEach(b => b.classList.toggle("active", b === btn));
    industryOverlay.hidden = false;
    industryEn.textContent = "";
    industryTitle.textContent = t("industryLoading") || "加载中…";
    industryIntro.textContent = "";
    industryList.innerHTML = `<p class="media-empty">${t("industryLoading") || "加载中…"}</p>`;

    try {
        const resp = await fetch(`/api/industry/${encodeURIComponent(key)}`);
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        const data = await resp.json();
        const ind = data.industry || {};
        industryEn.textContent = ind.en || "";
        industryTitle.textContent = ind.label || "";
        industryIntro.textContent = ind.intro || "";
        const items = ind.highlights || [];
        industryList.innerHTML = items.length ? items.map(it => {
            const cover = it.cover
                ? `<div class="industry-cover"><img src="${it.cover}" alt="" loading="lazy" onerror="this.parentNode.className='industry-cover industry-cover-ph';this.parentNode.innerHTML='方案'"></div>`
                : `<div class="industry-cover industry-cover-ph">方案</div>`;
            const summary = it.summary ? `<p>${escapeHtml(it.summary)}</p>` : "";
            return `<a class="industry-card" href="${it.url}" target="_blank" rel="noopener">
                ${cover}
                <div class="industry-body"><h3>${escapeHtml(it.title)}</h3>${summary}</div>
            </a>`;
        }).join("") : `<p class="media-empty">${t("noReply")}</p>`;
    } catch (e) {
        industryTitle.textContent = t("industryFailed") || "加载失败";
        industryList.innerHTML = `<p class="media-empty">${t("industryFailed") || "加载失败"}</p>`;
    }
}

document.querySelectorAll("#fieldChips button").forEach(btn => {
    btn.addEventListener("click", () => openIndustry(btn.dataset.industry, btn));
});

industryClose.addEventListener("click", () => { industryOverlay.hidden = true; });
industryOverlay.addEventListener("click", (e) => {
    if (e.target === industryOverlay) industryOverlay.hidden = true;
});
industryAsk.addEventListener("click", () => {
    const label = industryTitle.textContent || "";
    industryOverlay.hidden = true;
    sendMessage(`请介绍一下华谱科仪在${label}领域的整体解决方案、优势产品与典型应用案例。`);
});

/* ---------- 会话管理 ---------- */
// 会话 ID 本地持久化；不同会话上下文在后端互相隔离
// crypto.randomUUID() 仅在安全上下文可用（https 或 localhost）。
// 局域网 IP 明文访问（http://192.168.x.x）时它是 undefined，一旦抛错会中断
// 后面所有事件绑定，导致页面能显示但按钮全部失效。这里做兼容降级。
function genSessionId() {
    try {
        if (window.crypto && typeof window.crypto.randomUUID === "function") {
            return window.crypto.randomUUID();
        }
    } catch (e) { /* 非安全上下文下忽略，走下面的降级 */ }
    return "s-" + Date.now().toString(36) + "-" +
           Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
}

let sessionId = localStorage.getItem("huapu_session_id");
if (!sessionId) {
    sessionId = genSessionId();
    localStorage.setItem("huapu_session_id", sessionId);
}

let sending = false; // 防止并发重复发送

/* ---------- 3D 立方体：JS 驱动持续旋转 + 拖拽惯性 + 滚轮缩放 + 点击面咨询 ---------- */
const BASE_SPEED = 0.14;
const DRAG_SENSITIVITY = 0.45;
const DAMPING = 0.92;

let rotX = -18, rotY = 0, cubeScale = 1;
let velX = 0, velY = BASE_SPEED;
let dragging = false, lastX = 0, lastY = 0, downX = 0, downY = 0;

function cubeFrame() {
    if (!dragging) {
        velY = velY * DAMPING + BASE_SPEED * (1 - DAMPING);
        velX = velX * DAMPING;
        rotY += velY;
        rotX += velX;
    }
    cube.style.transform = `scale(${cubeScale}) rotateX(${rotX}deg) rotateY(${rotY}deg)`;
    requestAnimationFrame(cubeFrame);
}
requestAnimationFrame(cubeFrame);

cubeScene.addEventListener("mousedown", (e) => {
    dragging = true;
    lastX = downX = e.clientX;
    lastY = downY = e.clientY;
    e.preventDefault();
});

// 点击（位移 < 6px 视为点击而非拖拽）立方体面 -> 发起对应产品咨询
cubeScene.addEventListener("click", (e) => {
    const moved = Math.hypot(e.clientX - downX, e.clientY - downY);
    if (moved > 6) return;
    const face = e.target.closest(".face");
    if (!face) return;
    const idx = parseInt(face.dataset.face, 10);
    if (idx >= 1 && idx <= 6) {
        sendMessage(window.I18N[lang].faceQs[idx - 1]);
    }
});

// 滚轮缩放立方体
cubeScene.addEventListener("wheel", (e) => {
    e.preventDefault();
    cubeScale = Math.max(0.65, Math.min(1.9, cubeScale + (e.deltaY < 0 ? 0.1 : -0.1)));
}, { passive: false });

// 双击复位：角度、缩放、惯性全部回到初始状态
cubeScene.addEventListener("dblclick", () => {
    rotX = -18; rotY = 0; cubeScale = 1;
    velX = 0; velY = BASE_SPEED;
});

window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const dx = e.clientX - lastX;
    const dy = e.clientY - lastY;
    rotY += dx * DRAG_SENSITIVITY;
    rotX -= dy * DRAG_SENSITIVITY;
    rotX = Math.max(-80, Math.min(80, rotX));
    velY = dx * DRAG_SENSITIVITY;
    velX = -dy * DRAG_SENSITIVITY;
    lastX = e.clientX;
    lastY = e.clientY;
});

window.addEventListener("mouseup", () => { dragging = false; });

/* ---------- 轻量文本渲染 ---------- */
function escapeHtml(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function renderMarkdown(raw) {
    const text = raw.replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "").trim();
    const lines = escapeHtml(text).split(/\r?\n/);

    let html = "";
    let para = [];
    let table = [];
    let list = [];

    const flushPara = () => {
        if (para.length) {
            html += `<p>${para.join("<br>")}</p>`;
            para = [];
        }
    };
    const flushTable = () => {
        if (table.length) {
            const rows = table
                .filter(r => !/^\|[\s:|-]+\|$/.test(r.replace(/\s/g, "")))
                .map(r => r.split("|").slice(1, -1).map(c => c.trim()));
            if (rows.length) {
                const [head, ...body] = rows;
                html += "<table><thead><tr>" + head.map(c => `<th>${c}</th>`).join("") + "</tr></thead><tbody>";
                for (const row of body) html += "<tr>" + row.map(c => `<td>${c}</td>`).join("") + "</tr>";
                html += "</tbody></table>";
            }
            table = [];
        }
    };
    const flushList = () => {
        if (list.length) {
            html += "<ul>" + list.map(c => `<li>${c}</li>`).join("") + "</ul>";
            list = [];
        }
    };
    const bold = (s) => s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");

    for (const line of lines) {
        const tt = line.trim();
        if (tt.startsWith("|") && tt.endsWith("|")) {
            flushPara(); flushList();
            table.push(tt);
        } else if (/^[-*•]\s+/.test(tt)) {
            flushPara(); flushTable();
            list.push(bold(tt.replace(/^[-*•]\s+/, "")));
        } else if (tt === "") {
            flushPara(); flushTable(); flushList();
        } else {
            flushTable(); flushList();
            para.push(bold(tt));
        }
    }
    flushPara(); flushTable(); flushList();

    // 图片标识 [图片:文件名] -> 前端渲染知识库配图
    html = html.replace(/\[图片[:：]([^\]【\]]+)\]/g,
        (m, file) => `<span class="kb-img"><img src="images/${file.trim()}" alt="${file.trim()}"></span>`);
    return html || escapeHtml(text);
}

/* ---------- 消息渲染 ---------- */
function addMessage(role, rawText) {
    const div = document.createElement("div");
    div.className = `msg ${role}`;
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    if (role === "user") {
        // 展示层脱敏：客户自己的不当用语也不能原样显示在聊天框里。
        // 自己骂自己也要隐去——官网客服的界面上不该出现任何脏话。
        bubble.textContent = maskForDisplay(rawText);
        appendMaskedNote(bubble, rawText);
    } else {
        bubble.innerHTML = renderMarkdown(rawText);
        appendMaskedNote(bubble, rawText);
    }
    div.appendChild(bubble);
    chatWindow.appendChild(div);
    chatWindow.scrollTop = chatWindow.scrollHeight;
    return div;
}

/* 脱敏后的正文（无 moderation.js 时原样返回，绝不因为缺资源而丢内容） */
function maskForDisplay(text) {
    const raw = text == null ? "" : String(text);
    if (!window.Moderation || !window.Moderation.maskAbuse) return raw;
    return window.Moderation.maskAbuse(raw).text;
}

/* 脱敏提醒：只在确实发生过替换时才挂提示 */
function appendMaskedNote(bubble, originalText) {
    if (!window.Moderation || !window.Moderation.maskAbuse) return;
    const result = window.Moderation.maskAbuse(originalText == null ? "" : String(originalText));
    if (!result.masked) return;
    if (bubble.querySelector(".masked-note")) return;
    const note = document.createElement("span");
    note.className = "masked-note";
    note.textContent = window.Moderation.maskedHint(lang);
    bubble.appendChild(note);
}

/* ---------- 流式发送：先建空气泡，逐字填充，完成后再渲染富文本 ---------- */
function createStreamBubble() {
    const div = document.createElement("div");
    div.className = "msg bot";
    const bubble = document.createElement("div");
    bubble.className = "bubble bubble-status";
    const status = document.createElement("div");
    status.className = "stream-status";
    status.innerHTML = '<span class="stream-dot"></span><span class="stream-dot"></span><span class="stream-dot"></span><em class="stream-label"></em>';
    bubble.appendChild(status);
    div.appendChild(bubble);
    chatWindow.appendChild(div);
    chatWindow.scrollTop = chatWindow.scrollHeight;
    return { bubble, status };
}

// 把一段完整文本落到气泡里（流式结束后统一渲染，避免逐字重排表格/列表）
function finishBubble(bubble, text, extras) {
    bubble.classList.remove("streaming");
    bubble.innerHTML = renderMarkdown(text || t("noReply"));
    if (extras) appendBubbleExtras(bubble, extras);
    // 流式正文同样过一遍脱敏：后端已经拦过一道，这里是展示层的兜底。
    appendMaskedNote(bubble, text || "");
    chatWindow.scrollTop = chatWindow.scrollHeight;
}

/* ---------- 转人工卡片 / 合规提示 ---------- */
// 低置信拒答时给出引导：告诉用户可以在会话里直接说明需求转人工，
// 而不是点一个按钮填一张表——这才是企业客服的真实交互。
function appendBubbleExtras(bubble, extras) {
    if (extras.handoff) {
        // 这里**不再渲染**任何"如需人工工程师解答…再次表达即可转接人工客服"
        // 之类的引导文案：
        // 1. 那种"教用户怎么操作"的措辞不像客服公司会写的；
        // 2. 低置信拒答时**已经建单**，页面上的排队卡片已经把"已转人工、
        //    排在第几位"讲清楚了，再写一遍纯属噪音。
        // 转人工路径由顶部常驻提示 + 排队卡片承担，路径不会断。
    }
    if (extras.compliance) {
        const notice = document.createElement("div");
        notice.className = "compliance-notice";
        notice.textContent = window.Handoff ? window.Handoff.t("compliance") : "";
        bubble.appendChild(notice);
    }
}

async function sendMessage(text) {
    const msg = (text ?? "").trim();
    if (!msg || sending) return;

    // 未登录时先引导登录，避免请求被后端拒绝
    if (window.Auth && !window.Auth.isLoggedIn()) {
        window.Auth.open("login");
        return;
    }

    // 已经转人工：消息直接发给人工客服，不再走机器人问答。
    // 客户与客服在同一个窗口里对话，客服端通过 SSE 实时收到。
    if (window.HandoffLive && window.HandoffLive.isActive()) {
        sending = true;
        sendBtn.disabled = true;
        const original = msg;
        try {
            const sent = await window.HandoffLive.sendToAgent(msg);
            if (sent === "sent") {
                userInput.value = "";
                return;
            }
            if (sent === "stale") {
                // 工单已失效（客服已关单或工单被清理）：
                // 切回机器人通道，让这条消息走正常问答，
                // 否则用户的消息会永远发不出去。
                userInput.value = original;
                return await askBot(original);
            }
            // 临时故障：就地提示，不要再退回机器人问答。
            // 否则同一条话会被机器人答一遍，用户看到"人工回复和机器人
            // 说了同样的话"这种不合逻辑的界面。
            addMessage("bot", window.HandoffLive.sendFailedText
                || "消息发送失败，请稍后重试，或直接在工作台留言。");
        } finally {
            sending = false;
            sendBtn.disabled = false;
            userInput.focus();
        }
        return;
    }

    return askBot(msg);
}

/* ---------- 机器人问答（流式） ----------
   抽成独立函数有两个调用方：
   1. 常规提问
   2. 工单失效后从人工通道回落到机器人
*/
async function askBot(msg) {
    sending = true;
    sendBtn.disabled = true;
    addMessage("user", msg);
    userInput.value = "";
    const { bubble, status } = createStreamBubble();
    bubble.classList.add("streaming");

    const payload = JSON.stringify({ session_id: sessionId, message: msg, language: lang });
    const authHeaders = (window.Auth && window.Auth.headers) ? window.Auth.headers() : { "Content-Type": "application/json" };
    let full = "";
    let settled = false;
    // 本轮的附加信息：是否需要转人工入口 / 是否有合规提示
    const extras = { handoff: false, compliance: false };

    /* 会话内转人工升级的处理：
       - escalation=true：已建单，切换到排队 + 人工对话模式
       - intent_count>0：还在机器客服阶段，提示再表达一次即可转接 */
    function applyEscalation(data) {
        if (!data) return;
        if (data.escalation) {
            window.dispatchEvent(new CustomEvent("handoff:escalated", { detail: data }));
            return;
        }
        const count = Number(data.intent_count || 0);
        if (count > 0) {
            window.dispatchEvent(new CustomEvent("handoff:retry", {
                detail: {
                    intent_count: count,
                    threshold: Number(data.escalation_threshold || 0),
                },
            }));
        }
    }

    // 非流式兜底：SSE 不可用、连接中断、后端降级时走这里
    async function fallback() {
        const resp = await fetch("/api/chat", {
            method: "POST",
            headers: authHeaders,
            body: payload,
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok && !data.reply) throw new Error(`HTTP ${resp.status}`);
        if (resp.status === 401) { window.Auth?.open("login"); return; }
        extras.handoff = !!data.handoff;
        extras.compliance = !!data.compliance;
        applyEscalation(data);
        finishBubble(bubble, data.reply, extras);
    }

    try {
        const resp = await fetch("/api/chat/stream", {
            method: "POST",
            headers: authHeaders,
            body: payload,
        });
        // 限流/繁忙：后端返回 JSON 话术，直接展示，不重复请求
        if (!resp.ok || !resp.body || !resp.headers.get("content-type")?.includes("text/event-stream")) {
            const data = await resp.json().catch(() => ({}));
            finishBubble(bubble, data.reply || t("netError"));
            settled = true;
            return;
        }

        const reader = resp.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buffer = "";

        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });

            // SSE 按空行分隔，一次 read 可能含多个事件或半个事件
            const frames = buffer.split("\n\n");
            buffer = frames.pop();
            for (const frame of frames) {
                const line = frame.split("\n").find(l => l.startsWith("data:"));
                if (!line) continue;
                let ev;
                try { ev = JSON.parse(line.slice(5)); } catch (e) { continue; }

                if (ev.type === "status") {
                    const label = status.querySelector(".stream-label");
                    if (label) label.textContent = ev.text;
                } else if (ev.type === "token") {
                    if (status.parentNode) status.remove();
                    full += ev.content || "";
                    bubble.textContent = full;
                    chatWindow.scrollTop = chatWindow.scrollHeight;
                } else if (ev.type === "handoff") {
                    // 低置信拒答：前端据此在气泡下方显示转人工入口
                    extras.handoff = true;
                } else if (ev.type === "compliance") {
                    extras.compliance = true;
                } else if (ev.type === "done") {
                    full = ev.reply || full;
                    if (ev.handoff) extras.handoff = true;
                    if (ev.compliance) extras.compliance = true;
                    // 会话内转人工升级：已建单则切换人工模式，未达阈值则提示次数
                    applyEscalation(ev);
                    finishBubble(bubble, full, extras);
                    settled = true;
                } else if (ev.type === "error") {
                    // error 事件也可能带着转人工结果：模型不可用时后端会在
                    // 兜底路径里完成建单（纯正则识别，不依赖网络），
                    // 此时必须把升级信号透传给前端，否则用户看不到排队卡片，
                    // 以为转人工没生效。
                    if (ev.escalation || Number(ev.intent_count || 0) > 0) {
                        applyEscalation(ev);
                    }
                    finishBubble(bubble, ev.content);
                    settled = true;
                }
            }
        }
        if (!settled && full) {
            // 流提前断开但已有内容：保留已收到的文本
            finishBubble(bubble, full, extras);
            settled = true;
        }
    } catch (e) {
        if (!settled && !full) {
            try { await fallback(); settled = true; } catch (e2) { /* 落到下面 */ }
        }
    } finally {
        if (!settled) finishBubble(bubble, full || t("netError"));
        bubble.classList.remove("streaming");
        sending = false;
        sendBtn.disabled = false;
        userInput.focus();
    }
}

sendBtn.addEventListener("click", () => sendMessage(userInput.value));
userInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendMessage(userInput.value);
});
quickAsks.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (chip) sendMessage(chip.dataset.q);
});

/* ---------- 初始化 ---------- */
applyTheme(localStorage.getItem("huapu_theme") || "dark");

/* ---------- 登录态与聊天区联动 ---------- */
const chatLocked = document.getElementById("chatLocked");
const lockedLoginBtn = document.getElementById("lockedLoginBtn");

function syncLockState(loggedIn) {
    if (!chatLocked) return;
    chatLocked.hidden = !!loggedIn;
    userInput.disabled = !loggedIn;
    sendBtn.disabled = !loggedIn;
    quickAsks.querySelectorAll(".chip").forEach(c => { c.disabled = !loggedIn; });
    // 已经在与人工客服对话时，保留"发送给客服"的提示，不要被普通占位符覆盖
    const inAgentChat = !!(window.HandoffLive && window.HandoffLive.isActive());
    userInput.placeholder = !loggedIn
        ? t("lockedPlaceholder")
        : (inAgentChat ? "正在与人工客服对话，请直接描述您的问题…" : t("placeholder"));
}

// 供 auth.js 在登录状态变化时回调
window.onAuthChange = (loggedIn) => syncLockState(loggedIn);

if (lockedLoginBtn) {
    lockedLoginBtn.addEventListener("click", () => window.Auth && window.Auth.open("login"));
}

// 认证模块初始化：读取本地 token 并向后端确认登录态
if (window.Auth) {
    window.Auth.init();
    syncLockState(window.Auth.isLoggedIn());
}

// 语言初始化放在认证模块之后，保证登录相关文案能取到字典
applyLanguage(lang);

/* ---------- 历史会话：退出后重新登录仍能找回之前的对话 ---------- */
const historyOverlay = document.getElementById("historyOverlay");
const historyListEl = document.getElementById("historyList");
const historyEmptyEl = document.getElementById("historyEmpty");
const historyNewBtn = document.getElementById("historyNewBtn");
const historyRefreshBtn = document.getElementById("historyRefreshBtn");
const historyCloseBtn = document.getElementById("historyClose");
const historyBtn = document.getElementById("historyBtn");

let historyItems = [];
let historyBusy = false;

function authFetchHeaders() {
    return (window.Auth && window.Auth.headers)
        ? window.Auth.headers()
        : { "Content-Type": "application/json" };
}

// 把库里的时间字段格式化成「今天 14:32 / 昨天 09:10 / 2026-11-02」这样可读的样式
function formatHistoryTime(raw) {
    if (!raw) return "";
    let d = new Date(raw);
    if (isNaN(d.getTime())) {
        // MySQL 的 DATETIME 字符串在部分浏览器里带的是空格分隔且非 ISO 格式
        d = new Date(String(raw).replace(" ", "T"));
        if (isNaN(d.getTime())) return String(raw).slice(0, 16);
    }
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    const yest = new Date(now.getTime() - 86400000);
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    if (sameDay) return `${t("historyToday")} ${hh}:${mm}`;
    if (d.toDateString() === yest.toDateString()) return `${t("historyYesterday")} ${hh}:${mm}`;
    const y = d.getFullYear() !== now.getFullYear() ? `${d.getFullYear()}-` : "";
    return `${y}${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${hh}:${mm}`;
}

function renderHistoryList() {
    if (!historyListEl) return;
    historyListEl.innerHTML = "";
    const list = historyItems || [];
    if (historyEmptyEl) historyEmptyEl.hidden = list.length > 0;
    if (!historyListEl) return;

    list.forEach((s) => {
        const item = document.createElement("div");
        item.className = "history-item" + (s.session_id === sessionId ? " active" : "");

        const title = document.createElement("div");
        title.className = "history-item-title";
        title.textContent = s.first_question || s.last_question || t("historyUntitled");
        item.appendChild(title);

        const meta = document.createElement("div");
        meta.className = "history-item-meta";
        const time = document.createElement("span");
        time.textContent = formatHistoryTime(s.last_active_at || s.created_at);
        const turns = document.createElement("span");
        turns.className = "dot";
        turns.textContent = `${t("historyTurns")} ${s.turn_count || 0}`;
        meta.appendChild(time);
        meta.appendChild(turns);
        item.appendChild(meta);
        item.addEventListener("click", () => restoreSession(s.session_id));
        historyListEl.appendChild(item);
    });
}

async function fetchMySessions() {
    if (!window.Auth || !window.Auth.isLoggedIn()) {
        historyItems = [];
        renderHistoryList();
        return [];
    }
    try {
        const resp = await fetch("/api/my/sessions?limit=50", { headers: authFetchHeaders() });
        if (resp.status === 401) {
            historyItems = [];
            renderHistoryList();
            return [];
        }
        const data = await resp.json().catch(() => ({}));
        historyItems = Array.isArray(data.items) ? data.items : [];
        renderHistoryList();
        return historyItems;
    } catch (e) {
        historyItems = [];
        renderHistoryList();
        return [];
    }
}

function openHistory() {
    if (!historyOverlay) return;
    if (!window.Auth || !window.Auth.isLoggedIn()) {
        window.Auth && window.Auth.open("login");
        return;
    }
    historyOverlay.hidden = false;
    document.body.style.overflow = "hidden";
    fetchMySessions();
}

function closeHistory() {
    if (!historyOverlay) return;
    historyOverlay.hidden = true;
    document.body.style.overflow = "";
}

// 把某个历史会话的问答记录恢复到聊天区
async function restoreSession(targetId) {
    if (!targetId) return;
    try {
        const resp = await fetch(`/api/my/sessions/${encodeURIComponent(targetId)}/messages`,
            { headers: authFetchHeaders() });
        if (resp.status === 401) {
            window.Auth && window.Auth.open("login");
            return;
        }
        if (resp.status === 403) {
            // 该会话不属于当前账号（例如换了登录用户），不能查看
            showHistoryNotice(t("historyForbidden"));
            return;
        }
        if (!resp.ok) {
            showHistoryNotice(t("historyLoadFailed"));
            return;
        }
        const data = await resp.json().catch(() => ({}));
        const items = Array.isArray(data.items) ? data.items : [];

        clearChatMessages();
        items.forEach((m) => {
            const role = m.role === "user" ? "user" : "bot";
            addMessage(role, m.content || "");
        });
        if (!items.length) {
            addMessage("bot", t("historyNoMessages"));
        }

        sessionId = targetId;
        localStorage.setItem("huapu_session_id", sessionId);
        renderHistoryList();
        closeHistory();
    } catch (e) {
        showHistoryNotice(t("historyLoadFailed"));
    }
}

function showHistoryNotice(text) {
    if (!historyListEl) return;
    const box = document.createElement("div");
    box.className = "history-item";
    box.style.cursor = "default";
    box.style.color = "var(--gold-bright)";
    box.textContent = text;
    historyListEl.insertBefore(box, historyListEl.firstChild);
}

// 新建会话：服务端清理旧会话的 LangGraph 工作状态（历史记录仍保留在库中可查）
async function startNewSession() {
    if (historyBusy) return;
    historyBusy = true;
    try {
        let newId = "";
        try {
            const resp = await fetch("/api/new", {
                method: "POST",
                headers: authFetchHeaders(),
                body: JSON.stringify({ session_id: sessionId }),
            });
            const data = await resp.json().catch(() => ({}));
            newId = data.session_id || "";
        } catch (e) { newId = ""; }

        if (!newId) newId = genSessionId();
        sessionId = newId;
        localStorage.setItem("huapu_session_id", sessionId);
        // 新会话 = 新的排队上下文，清掉上一轮的人工联动状态
        if (window.HandoffLive) window.HandoffLive.stop();
        clearChatMessages();
        addMessage("bot", t("historyNewWelcome"));
        renderHistoryList();
        fetchMySessions();
        closeHistory();
    } finally {
        historyBusy = false;
    }
}

// 清空聊天区里的消息气泡，但必须保留未登录遮罩（#chatLocked 是 .chat-window 的子元素，
// 用 innerHTML="" 会连它一起从 DOM 里删掉，导致退出登录后遮罩再也无法显示）
function clearChatMessages() {
    if (!chatWindow) return;
    chatWindow.querySelectorAll(".msg").forEach((el) => el.remove());
}

// 退出登录后清空聊天区：屏幕上的内容属于上一个账号，不应留给下一个登录者
function clearChatOnLogout() {
    historyItems = [];
    renderHistoryList();
    clearChatMessages();
    if (historyOverlay) historyOverlay.hidden = true;
}

if (historyBtn) historyBtn.addEventListener("click", openHistory);
if (historyCloseBtn) historyCloseBtn.addEventListener("click", closeHistory);
if (historyNewBtn) historyNewBtn.addEventListener("click", startNewSession);
if (historyRefreshBtn) historyRefreshBtn.addEventListener("click", () => fetchMySessions());
if (historyOverlay) {
    historyOverlay.addEventListener("click", (e) => {
        if (e.target === historyOverlay) closeHistory();
    });
}
document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && historyOverlay && !historyOverlay.hidden) closeHistory();
});

// 登录状态变化时的联动：登录后自动找回当前会话的历史内容，登出时清屏
let historyRestoreRequested = false;
function requestHistoryRestore() {
    if (historyRestoreRequested) return;
    historyRestoreRequested = true;
    restoreCurrentSession();
    fetchMySessions();
}

const prevOnAuthChange = window.onAuthChange;
window.onAuthChange = (loggedIn) => {
    if (prevOnAuthChange) prevOnAuthChange(loggedIn);
    if (loggedIn) {
        historyRestoreRequested = false;
        requestHistoryRestore();
    } else {
        clearChatOnLogout();
    }
};

// 当前会话可能已经存在于库中（用户此前聊过），登录后把内容拉回来
async function restoreCurrentSession() {
    if (!window.Auth || !window.Auth.isLoggedIn()) return;
    if (!sessionId) return;
    try {
        const resp = await fetch(`/api/my/sessions/${encodeURIComponent(sessionId)}/messages`,
            { headers: authFetchHeaders() });
        if (resp.status === 403) {
            // 换了登录用户，当前会话不属于他，切到一个干净的新会话
            sessionId = genSessionId();
            localStorage.setItem("huapu_session_id", sessionId);
            return;
        }
        if (!resp.ok) return;
        const data = await resp.json().catch(() => ({}));
        const items = Array.isArray(data.items) ? data.items : [];
        if (!items.length) return;
        clearChatMessages();
        items.forEach((m) => {
            addMessage(m.role === "user" ? "user" : "bot", m.content || "");
        });
    } catch (e) { /* 拉取失败不影响正常对话 */ }
}

// 页面加载时若已处于登录态（刷新页面后 token 仍在），同样把历史内容接回来
if (window.Auth && window.Auth.isLoggedIn()) {
    requestHistoryRestore();
}

