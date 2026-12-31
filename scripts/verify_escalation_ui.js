// 华谱科仪智能客服 · 会话内转人工 + 管理员工作台 浏览器端到端验证
//
// 覆盖用户描述的真实场景：
//   窗口一（普通用户 huapu_service）：
//     在会话里直接表达转人工诉求 → 前两次机器客服继续服务并提示 →
//     第 3 次才真正建单 → 显示排队位置与前方人数 → 转人工后输入框变成
//     「发送给客服」→ 可直接给客服发消息
//   窗口二（管理员 huapu_admin）：
//     没有转人工入口 → 点「客服工作台」页内浮层打开，不用再登录 →
//     收到该客户的历史提问 → 看到队列卡片 → 文字回复
//   回到窗口一：实时收到客服回复；关单后弹出评价面板
//
// 用法：node scripts/verify_escalation_ui.js    （BASE 可选，默认 8765）
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");
const { openConsoleViaButton } = require("./console_helpers.js");

const BASE = process.env.BASE || "http://127.0.0.1:8765";
const OUT = path.join(__dirname, "..", "frontend", "_escalation_ui");
fs.mkdirSync(OUT, { recursive: true });

const results = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function check(cond, name, detail) {
    results.push({ ok: !!cond, name, detail: detail || "" });
    console.log(`  [${cond ? "√" : "×"}] ${name}${detail ? " — " + detail : ""}`);
}

async function login(page, username, password) {
    await page.goto(BASE + "/", { waitUntil: "load" });
    await sleep(1200);
    await page.click("#loginBtn");
    await sleep(500);
    await page.click('.auth-tab[data-scene="account"]');
    await sleep(300);
    await page.fill("#accountNameInput", username);
    await page.fill("#accountPasswordInput", password);
    await page.click("#authSubmitBtn");
    await sleep(1800);
}

/** 在聊天输入框里发送一条消息 */
async function sendChat(page, text) {
    await page.fill("#userInput", text);
    await page.click("#sendBtn");
    // 等流式回复落定：机器客服回答 + 后端追加的 escalate/retry 事件
    await sleep(6500);
}

/**
 * 轮询等待某个条件成立。
 * 后端的 escalate/retry 事件在流式回答结束后才发出，
 * 固定 sleep 容易在机器客服回复较慢时读早了。
 */
async function waitFor(fn, timeout = 15000, step = 400) {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
        try {
            if (await fn()) return true;
        } catch (e) { /* 继续等 */ }
        await sleep(step);
    }
    return false;
}

/** 取当前聊天窗口里所有气泡文本 */
async function chatTexts(page) {
    return page.evaluate(() => Array.from(
        document.querySelectorAll(".chat-window .bubble")
    ).map((b) => b.textContent || ""));
}

/**
 * 清掉该用户遗留的活跃工单。
 * 工单是跟随用户的：上一轮测试留下的 pending/handling 工单会让
 * 新会话一进来就恢复成人工对话模式，测不出"第3次才转人工"。
 * 关单需要坐席权限，所以这里用管理员令牌来关。
 */
async function resetUserLeads(userPage, adminPage) {
    const userToken = await userPage.evaluate(() =>
        localStorage.getItem("huapu_auth_token") || "");
    const adminToken = await adminPage.evaluate(() =>
        localStorage.getItem("huapu_auth_token") || "");
    const res = await userPage.evaluate(async ([tk, atk]) => {
        const r = await fetch("/api/handoff/status?session_id=reset-probe",
            { headers: { Authorization: "Bearer " + tk } });
        const d = await r.json().catch(() => ({}));
        const leads = d.leads || [];
        let closed = 0;
        for (const l of leads) {
            if (l.status === "closed") continue;
            const resp = await fetch(`/api/workbench/leads/${l.id}/close`,
                { method: "POST", headers: {
                    Authorization: "Bearer " + atk,
                    "Content-Type": "application/json",
                }, body: "{}" });
            if (resp.ok) closed += 1;
        }
        return { total: leads.length, closed };
    }, [userToken, adminToken]);
    await sleep(1000);
    return res;
}

(async () => {
    const browser = await chromium.launch();
    // 两个账号必须用独立上下文：localStorage 按 origin 共享，
    // 同一上下文里第二个页面会直接复用第一个账号的登录态。
    const userCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
    const adminCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });

    const userPage = await userCtx.newPage();
    const adminPage = await adminCtx.newPage();
    const userErrors = [];
    const adminErrors = [];
    userPage.on("pageerror", (e) => userErrors.push(String(e)));
    adminPage.on("pageerror", (e) => adminErrors.push(String(e)));

    // ================= 窗口一：普通用户 =================
    // 用独立账号（huapu_user2），避免其他测试遗留的活跃工单干扰
    await login(userPage, "huapu_user2", "HuaPu@2026");
    // 管理员先登录好：清理遗留工单需要坐席权限（关单接口）
    await login(adminPage, "huapu_admin", "HuaPu@2026");
    const cleared = await resetUserLeads(userPage, adminPage);
    console.log(`\n(清理该用户历史工单：共 ${cleared.total} 张，已关 ${cleared.closed} 张)`);
    // 清理后重新加载用户页，确保恢复到干净的对话状态
    await userPage.reload({ waitUntil: "load" });
    await sleep(2200);

    console.log("\nT1 普通用户界面（无转人工按钮）");
    const userUi = await userPage.evaluate(() => ({
        handoffBtnExists: !!document.getElementById("handoffBtn"),
        handoffBtnHidden: document.getElementById("handoffBtn")
            ? document.getElementById("handoffBtn").hidden : true,
        workbenchVisible: !document.getElementById("workbenchBtn")?.hidden,
        hintVisible: !document.getElementById("handoffHint")?.hidden,
        hintText: (document.getElementById("handoffHint")?.textContent || "").trim(),
    }));
    check(!userUi.handoffBtnExists || userUi.handoffBtnHidden,
        "普通用户界面没有「转人工」按钮");
    check(!userUi.workbenchVisible, "普通用户看不到「客服工作台」");
    check(userUi.hintVisible, "普通用户看到会话内转人工引导", userUi.hintText.slice(0, 40));

    console.log("\nT2 会话内第 1、2 次表达转人工：机器客服继续服务");
    const sid = "s-escui-" + Date.now();
    await userPage.evaluate((s) => localStorage.setItem("huapu_session_id", s), sid);
    await userPage.reload({ waitUntil: "load" });
    await sleep(2000);

    await sendChat(userPage, "我要转人工");
    let texts = await chatTexts(userPage);
    check(texts.some((t) => t.includes("转人工") || t.includes("人工")),
        "第1次回复提到人工客服",
        texts[texts.length - 1]?.slice(0, 60));
    // 升级进度提示由后端 retry 事件驱动，等它真的出现
    await waitFor(() => userPage.evaluate(() =>
        document.getElementById("handoffProgress")?.hidden === false));
    const progress1 = await userPage.evaluate(() => ({
        hidden: document.getElementById("handoffProgress")?.hidden,
        text: (document.getElementById("handoffProgress")?.textContent || "").trim(),
    }));
    check(progress1.hidden === false, "第1次显示升级进度提示", progress1.text.slice(0, 60));
    const card1 = await userPage.evaluate(() =>
        !!document.querySelector(".handoff-queue-card"));
    check(!card1, "第1次不建单，不显示排队卡片");

    await sendChat(userPage, "还是转人工");
    texts = await chatTexts(userPage);
    await waitFor(() => userPage.evaluate(() => {
        const n = document.getElementById("handoffProgress");
        return n && !n.hidden && /2\/3/.test(n.textContent || "");
    }));
    const progress2 = await userPage.evaluate(() => ({
        hidden: document.getElementById("handoffProgress")?.hidden,
        text: (document.getElementById("handoffProgress")?.textContent || "").trim(),
    }));
    check(progress2.hidden === false, "第2次仍显示升级进度提示", progress2.text.slice(0, 60));
    const card2 = await userPage.evaluate(() =>
        !!document.querySelector(".handoff-queue-card"));
    check(!card2, "第2次仍未建单");

    console.log("\nT3 会话内第 3 次表达转人工：真正建单并排队");
    await sendChat(userPage, "转人工");
    await waitFor(() => userPage.evaluate(() =>
        !!document.querySelector(".handoff-queue-card")));
    await sleep(600);
    const card3 = await userPage.evaluate(() => {
        const c = document.querySelector(".handoff-queue-card");
        if (!c) return null;
        return {
            cls: c.className,
            title: (c.querySelector(".handoff-queue-title")?.textContent || "").trim(),
            body: (c.querySelector(".handoff-queue-body")?.textContent || "").trim(),
        };
    });
    check(!!card3, "第3次显示排队卡片");
    check(!!card3 && /第\s*\d+\s*位/.test(card3.body),
        "排队卡片显示自己的排队位置", card3?.body?.slice(0, 70));
    check(!!card3 && /前方还有|第\s*1\s*位|正在为您处理/.test(card3.body),
        "排队卡片显示前方人数", card3?.body?.slice(0, 70));

    const inputMode = await userPage.evaluate(() => ({
        placeholder: document.getElementById("userInput")?.placeholder || "",
        btn: document.getElementById("sendBtn")?.textContent || "",
        inAgent: document.body.classList.contains("in-agent-chat"),
    }));
    check(inputMode.inAgent, "转人工后进入人工对话模式");
    check(inputMode.btn.includes("客服"), "发送按钮变为「发送给客服」", inputMode.btn);

    console.log("\nT4 用户在人工对话中发送消息");
    await sendChat(userPage, "我想问S6000plus的检测器参数");
    const userSent = await userPage.evaluate(() =>
        Array.from(document.querySelectorAll(".handoff-user-msg .bubble"))
            .map((b) => b.textContent || ""));
    check(userSent.some((t) => t.includes("检测器参数")),
        "用户消息进入人工对话通道", userSent[userSent.length - 1]?.slice(0, 50));

    // ================= 窗口二：管理员 =================
    console.log("\nT5 管理员界面与页内工作台");
    const adminUi = await adminPage.evaluate(() => ({
        workbenchVisible: !document.getElementById("workbenchBtn")?.hidden,
        // 转人工按钮已从 DOM 移除（改为会话内表达诉求）
        handoffBtnExists: !!document.getElementById("handoffBtn"),
    }));
    check(adminUi.workbenchVisible, "管理员可见「客服工作台」");
    check(!adminUi.handoffBtnExists, "管理员界面没有转人工入口");

    // 管理端已改为独立路由 /console.html：管理员点顶栏按钮直接跳过去，
    // 同源共享登录态，不需要二次登录。
    const consolePage = await openConsoleViaButton(adminPage.context(), adminPage);
    consolePage.on("pageerror", (e) => adminErrors.push(String(e)));
    await sleep(1800);
    const consoleUrl = consolePage.url();
    check(consoleUrl.includes("/console.html"),
        "工作台跳转到独立控制台路由", consoleUrl);

    // 关键：不需要再次登录
    const gateVisible = await consolePage.locator("#wbGate").isVisible().catch(() => false);
    check(!gateVisible, "工作台不需要再次登录（无登录遮罩）");

    console.log("\nT6 工作台收到用户提问记录");
    await sleep(1800);
    const leadCards = consolePage.locator(".wb-lead-card");
    const cardCount = await leadCards.count();
    check(cardCount >= 1, "工作台队列里出现工单", `count=${cardCount}`);

    // 队列里可能有别的客户的单，按用户名定位到本轮用户那张
    let targetIdx = -1;
    for (let i = 0; i < cardCount; i++) {
        const t = (await leadCards.nth(i).textContent()) || "";
        if (t.includes("客户用户二")) { targetIdx = i; break; }
    }
    check(targetIdx >= 0, "队列里能找到本轮用户的工单卡片");

    const cardText = targetIdx >= 0
        ? ((await leadCards.nth(targetIdx).textContent()) || "")
        : "";
    check(cardText.includes("转人工"),
        "队列卡片带用户原始提问", cardText.slice(0, 90).replace(/\s+/g, " "));

    // 选中该工单，查看详情里的客户提问记录
    await leadCards.nth(Math.max(0, targetIdx)).click();
    await sleep(1800);
    const detail = await consolePage.evaluate(() => ({
        questions: (document.querySelector("#wbQuestionsList")?.textContent || "").trim(),
        timeline: (document.querySelector("#wbThread")?.textContent || "").trim(),
    }));
    check(detail.questions.includes("检测器参数") || detail.questions.includes("转人工"),
        "详情区展示客户历史提问记录", detail.questions.slice(0, 90).replace(/\s+/g, " "));

    console.log("\nT7 管理员回复用户（页内双向文字沟通）");
    const replyText = "检测器波长范围 190-1100nm，请提供具体应用场景以便进一步确认";
    await consolePage.locator("#wbReplyInput").fill(replyText);
    await consolePage.locator("#wbSendBtn").click();
    await sleep(2200);
    const sentOk = await consolePage.evaluate(() => {
        const tl = (document.querySelector("#wbThread")?.textContent || "");
        return tl.includes("检测器波长范围");
    });
    check(sentOk, "管理员回复出现在工作台对话里");

    console.log("\nT8 用户端实时收到客服回复");
    await sleep(2500);
    const agentMsgs = await userPage.evaluate(() =>
        Array.from(document.querySelectorAll(".handoff-agent-msg .handoff-agent-body"))
            .map((b) => b.textContent || ""));
    check(agentMsgs.some((t) => t.includes("检测器波长范围")),
        "用户端收到人工客服回复", agentMsgs[agentMsgs.length - 1]?.slice(0, 60));

    console.log("\nT9 管理员关单 → 用户弹出评价面板");
    await consolePage.locator("#wbCloseBtn").click();
    // 页内确认框：点「确定」
    await sleep(600);
    const confirmVisible = await consolePage.evaluate(() => {
        const c = document.querySelector("#wbConfirm");
        return !!c && !c.hidden;
    });
    check(confirmVisible, "关闭前弹出确认框");
    await consolePage.locator("#wbConfirmOk").click();
    await sleep(3000);
    const closedOk = await consolePage.evaluate(() => {
        const b = document.querySelector("#wbStatusBadge");
        return b && b.textContent.includes("已关闭");
    });
    check(closedOk, "工单状态变为已关闭");

    await sleep(3000);
    const ratingOpen = await userPage.evaluate(() => {
        const ov = document.getElementById("ratingOverlay");
        return { open: ov ? !ov.hidden : false };
    });
    check(ratingOpen.open, "用户端弹出评价面板");

    const stars = userPage.locator("#ratingStars .rating-star");
    check(await stars.count() === 5, "评价面板有 5 颗星");
    await stars.nth(4).click();
    await sleep(300);
    await userPage.fill("#ratingCommentInput", "响应很快，解答清楚");
    await userPage.click("#ratingSubmitBtn");
    await sleep(2200);
    const ratingDone = await userPage.evaluate(() => {
        const m = document.getElementById("ratingMsg");
        return { text: (m?.textContent || "").trim(), ok: m?.classList.contains("ok") };
    });
    check(ratingDone.ok, "评价提交成功", ratingDone.text.slice(0, 50));

    console.log("\nT10 管理员侧看到评分");
    await sleep(1500);
    const adminRating = await consolePage.evaluate(() => ({
        stars: (document.querySelector("#wbRating")?.textContent || "").trim(),
        visible: !!document.querySelector("#wbRating")
            && !document.querySelector("#wbRating").hidden,
    }));
    check(adminRating.stars.includes("5"),
        "工作台显示该工单评分", adminRating.stars.slice(0, 60));

    await userPage.screenshot({ path: path.join(OUT, "1-user-after-rating.png"), fullPage: false });
    await adminPage.screenshot({ path: path.join(OUT, "2-admin-workbench.png"), fullPage: false });

    console.log("\nT11 页面无 JS 报错");
    check(userErrors.length === 0, "用户端无 JS 报错", userErrors.slice(0, 2).join(" | "));
    check(adminErrors.length === 0, "管理端无 JS 报错", adminErrors.slice(0, 2).join(" | "));

    await browser.close();

    // ================= 汇总 =================
    const passed = results.filter((r) => r.ok).length;
    const total = results.length;
    console.log("\n" + "=".repeat(56));
    console.log(`通过 ${passed}/${total}`);
    if (passed < total) {
        console.log("\n失败项：");
        results.filter((r) => !r.ok).forEach((r) =>
            console.log(`  × ${r.name}${r.detail ? " — " + r.detail : ""}`));
    }
    console.log("=".repeat(56));
    fs.writeFileSync(path.join(OUT, "result.json"),
        JSON.stringify({ passed, total, results }, null, 2));
    process.exit(passed === total ? 0 : 1);
})().catch((e) => {
    console.error("验证脚本异常：", e);
    process.exit(2);
});
