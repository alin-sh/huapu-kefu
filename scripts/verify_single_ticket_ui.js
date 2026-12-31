// 华谱科仪智能客服 · 用户反馈的两个问题的专项回归
//
// 问题 1：同一用户在多个会话里表达转人工诉求时，
//         工作台不应出现多张重复工单卡片，应该只有一张并把问题并进去。
// 问题 2：用户在人工对话里发消息后，
//         用户端不应把自己的话再打上「人工客服回复」标签显示一遍；
//         人工回复也不应被机器人抢答出同样的话术。
//
// 用法：node scripts/verify_single_ticket_ui.js   （BASE 可选，默认 8765）
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");
const { openConsoleViaButton, closeAllActiveLeads } = require("./console_helpers.js");

const BASE = process.env.BASE || "http://127.0.0.1:8765";
const OUT = path.join(__dirname, "..", "frontend", "_single_ticket");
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

async function sendChat(page, text) {
    await page.fill("#userInput", text);
    await page.click("#sendBtn");
    await sleep(5200);
}

/** 用一个新的 sessionId 模拟"同一用户开了新会话" */
async function switchSession(page, sid) {
    await page.evaluate((s) => localStorage.setItem("huapu_session_id", s), sid);
    await page.reload({ waitUntil: "load" });
    await sleep(2200);
}

(async () => {
    const browser = await chromium.launch();
    const userCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
    const adminCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
    const userPage = await userCtx.newPage();
    const adminPage = await adminCtx.newPage();

    await login(userPage, "huapu_service", "HuaPu@2026");
    await login(adminPage, "huapu_admin", "HuaPu@2026");

    // 清理上一轮遗留的活跃工单：用户还挂着活跃工单时，
    // 消息会全部走人工通道，机器人不再应答，断言会莫名失败。
    await closeAllActiveLeads(userPage, BASE);

    // ============ 问题 1：同一用户多会话只产生一张工单 ============
    console.log("\nP1 同一用户多次表达转人工 → 只应有一张活跃工单");

    const sidA = "s-single-" + Date.now();
    await switchSession(userPage, sidA);
    await sendChat(userPage, "我要转人工");
    await sendChat(userPage, "还是转人工");
    await sendChat(userPage, "转人工");
    await sleep(1200);

    const leadIdA = await userPage.evaluate(() =>
        window.HandoffLive?.state?.leadId || 0);
    check(leadIdA > 0, "第一个会话已建单", `lead=#${leadIdA}`);

    // 同一用户换一个新会话，再表达三次转人工诉求
    const sidB = "s-single-" + (Date.now() + 1000);
    await switchSession(userPage, sidB);
    await sendChat(userPage, "我要转人工");
    await sendChat(userPage, "还是转人工");
    await sendChat(userPage, "转人工");
    await sleep(1500);

    const leadIdB = await userPage.evaluate(() =>
        window.HandoffLive?.state?.leadId || 0);
    check(leadIdB === leadIdA, "新会话复用同一张工单（未重复建单）",
        `A=#${leadIdA} B=#${leadIdB}`);

    // 管理端队列：该用户只应有一张活跃卡片
    // 管理端已改为独立路由 /console.html，不再是用户端里的 iframe 浮层。
    const consolePage = await openConsoleViaButton(adminPage.context(), adminPage);
    await sleep(1500);
    const cards = consolePage.locator(".wb-lead-card");
    const cardCount = await cards.count();
    const cardTexts = [];
    for (let i = 0; i < cardCount; i++) {
        cardTexts.push((await cards.nth(i).textContent()) || "");
    }
    const activeCards = cardTexts.filter((t) => !t.includes("已关闭"));
    check(activeCards.length <= 1,
        "工作台该用户只有一张活跃工单卡片",
        `活跃=${activeCards.length} 总数=${cardCount}`);
    check(cardTexts.some((t) => t.includes("转人工")),
        "卡片带用户提问");

    // 详情里应能看到合并进来的问题
    await cards.first().click();
    await sleep(1800);
    const questions = await consolePage.evaluate(() => {
        return document.querySelector("#wbQuestionsList")?.textContent || "";
    });
    check(questions.includes("转人工"),
        "详情区展示客户提问记录", questions.slice(0, 80).replace(/\s+/g, " "));

    // ============ 问题 2：用户消息不被标成客服回复 ============
    console.log("\nP2 用户在人工对话里发消息 → 不应出现「人工客服回复」误标");

    await sendChat(userPage, "请问S6000plus的检测器参数是多少");
    await sleep(2500);

    const userSide = await userPage.evaluate(() => {
        const agentTags = Array.from(
            document.querySelectorAll(".handoff-agent-msg .handoff-agent-body")
        ).map((b) => b.textContent || "");
        const userBubbles = Array.from(
            document.querySelectorAll(".handoff-user-msg .bubble")
        ).map((b) => b.textContent || "");
        return { agentTags, userBubbles };
    });
    const probe = "请问S6000plus的检测器参数是多少";
    check(userSide.userBubbles.some((t) => t.includes(probe)),
        "用户消息以用户气泡显示");
    check(!userSide.agentTags.some((t) => t.includes(probe)),
        "同一条话没有被再标成「人工客服回复」",
        `agent 标签消息=${userSide.agentTags.length}`);

    // 客服回复后，用户端应收到一条真正的客服消息，且内容与客服发的不重复
    const replyText = "检测器波长范围190-1100nm，具体参数需按机型确认";
    await consolePage.locator("#wbReplyInput").fill(replyText);
    await consolePage.locator("#wbSendBtn").click();
    await sleep(3000);
    const afterReply = await userPage.evaluate(() => Array.from(
        document.querySelectorAll(".handoff-agent-msg .handoff-agent-body")
    ).map((b) => b.textContent || ""));
    check(afterReply.some((t) => t.includes("检测器波长范围")),
        "用户端收到真正的客服回复");
    check(afterReply.filter((t) => t.includes("检测器波长范围")).length === 1,
        "客服回复只显示一次（无重复）",
        `次数=${afterReply.filter((t) => t.includes("检测器波长范围")).length}`);

    // ============ 问题 3：用户回复后机器人不抢答 ============
    console.log("\nP3 用户追问后机器人不应抢答");
    await sendChat(userPage, "那检测限是多少");
    await sleep(2000);
    const botBubbles = await userPage.evaluate(() => Array.from(
        document.querySelectorAll(".chat-window .msg.bot:not(.handoff-agent-msg) .bubble")
    ).map((b) => (b.textContent || "").trim()));
    const echo = botBubbles.filter((t) => t.includes("那检测限是多少"));
    check(echo.length === 0, "用户追问没有被机器人重复回答",
        `bot 气泡数=${botBubbles.length}`);

    await userPage.screenshot({ path: path.join(OUT, "user.png") });
    await adminPage.screenshot({ path: path.join(OUT, "admin.png") });

    await browser.close();

    const passed = results.filter((r) => r.ok).length;
    const total = results.length;
    console.log("\n" + "=".repeat(52));
    console.log(`通过 ${passed}/${total}`);
    if (passed < total) {
        console.log("\n失败项：");
        results.filter((r) => !r.ok).forEach((r) =>
            console.log(`  × ${r.name}${r.detail ? " — " + r.detail : ""}`));
    }
    console.log("=".repeat(52));
    fs.writeFileSync(path.join(OUT, "result.json"),
        JSON.stringify({ passed, total, results }, null, 2));
    process.exit(passed === total ? 0 : 1);
})().catch((e) => {
    console.error("验证脚本异常：", e);
    process.exit(2);
});
