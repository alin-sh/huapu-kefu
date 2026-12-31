// 华谱科仪智能客服 · 转人工联动浏览器端验证
// 覆盖用户实际描述的场景：
//   窗口一（普通用户 huapu_service）：提问 → 转人工 → 排队 → 给客服发消息
//   窗口二（管理员 huapu_admin）：没有转人工入口 → 点客服工作台 → 不用再登录
//                                  → 收到该客户的历史提问 → 直接文字回复
//   回到窗口一：实时收到客服回复
// 用法：node scripts/verify_agent_link_ui.js   （BASE 可选，默认 8765）
const { chromium } = require("playwright");
const { openConsoleViaButton, closeAllActiveLeads, waitFor } = require("./console_helpers.js");
const fs = require("fs");
const path = require("path");

const BASE = process.env.BASE || "http://127.0.0.1:8765";
const OUT = path.join(__dirname, "..", "frontend", "_agent_link");
fs.mkdirSync(OUT, { recursive: true });
const results = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function check(cond, name, detail) {
    results.push({ ok: !!cond, name, detail: detail || "" });
    console.log(`  [${cond ? "√" : "×"}] ${name}${detail ? " — " + detail : ""}`);
}

async function login(page, username, password) {
    await page.goto(BASE + "/", { waitUntil: "load" });
    await sleep(1000);
    await page.click("#loginBtn");
    await sleep(400);
    await page.click('.auth-tab[data-scene="account"]');
    await sleep(300);
    await page.fill("#accountNameInput", username);
    await page.fill("#accountPasswordInput", password);
    await page.click("#authSubmitBtn");
    await sleep(1600);
}

(async () => {
    const browser = await chromium.launch();
    // 两个账号必须用独立上下文：localStorage 按 origin 共享，
    // 同一上下文里第二个页面会直接复用第一个账号的登录态。
    const userCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
    const adminCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });

    // ---------------- 窗口一：普通用户 ----------------
    const userPage = await userCtx.newPage();

    // 先清掉上一轮遗留的活跃工单：用户只要还挂着活跃工单，
    // 消息就会全被劫持到人工通道，机器人不再应答，断言会莫名失败。
    await closeAllActiveLeads(userPage, BASE);
    await login(userPage, "huapu_service", "HuaPu@2026");

    console.log("\nT1 普通用户界面");
    const userUi = await userPage.evaluate(() => ({
        handoffVisible: !!document.getElementById("handoffBtn"),
        workbenchVisible: !document.getElementById("workbenchBtn")?.hidden,
    }));
    check(!userUi.handoffVisible, "用户端没有遗留的旧「转人工」按钮（改为会话内表达诉求）");
    check(!userUi.workbenchVisible, "普通用户不可见「客服工作台」入口");

    console.log("\nT2 用户提问（形成历史提问）");
    const sid = "s-agentui-" + Date.now();
    await userPage.evaluate((s) => {
        localStorage.setItem("huapu_session_id", s);
    }, sid);
    await userPage.reload({ waitUntil: "load" });
    await sleep(1200);
    await userPage.fill("#userInput", "S6000 液相色谱仪的检测方法有哪些？");
    await userPage.click("#sendBtn");
    await sleep(3500);
    const asked = await userPage.evaluate(() =>
        document.querySelectorAll(".chat-window .msg.user").length);
    check(asked >= 1, "客户提问已进入会话", `user 气泡数=${asked}`);

    console.log("\nT3 会话内三次表达转人工 → 建单");
    // 新架构：不再有「转人工」按钮弹窗，用户在对话里表达诉求，
    // 累计到阈值后系统自动建单并进入排队 + 人工对话通道。
    for (let i = 0; i < 3; i++) {
        await userPage.fill("#userInput", "转人工");
        await userPage.click("#sendBtn");
        await sleep(3200);
    }
    // 建单后的排队卡片靠 SSE 推送驱动，负载高时可能慢半拍。
    // 这里轮询等条件成立，而不是赌一个固定 sleep——固定 sleep 会在
    // 连续跑多个脚本时偶发失败，排查起来极费时间。
    const queueText = await waitFor(userPage, () => {
        const t = document.querySelector(".handoff-queue-card .handoff-queue-body")?.textContent || "";
        return /排在第|正在为您处理|优先为您服务/.test(t) ? t : null;
    }, 25000);
    check(!!queueText, "用户端显示排队/接入状态", (queueText || "").trim().slice(0, 60));
    const placeholder = await waitFor(userPage, () => {
        const p = document.getElementById("userInput")?.getAttribute("placeholder") || "";
        return /人工客服/.test(p) ? p : null;
    }, 10000);
    check(!!placeholder, "输入框切换为「发送给客服」", placeholder || "");

    // ---------------- 窗口二：管理员 ----------------
    const adminPage = await adminCtx.newPage();
    await login(adminPage, "huapu_admin", "HuaPu@2026");

    console.log("\nT4 管理员界面（不需要转人工）");
    const adminUi = await adminPage.evaluate(() => ({
        handoffVisible: !!document.getElementById("handoffBtn"),
        workbenchVisible: !document.getElementById("workbenchBtn")?.hidden,
    }));
    check(!adminUi.handoffVisible, "管理员界面没有转人工按钮");
    check(adminUi.workbenchVisible, "管理员显示「客服工作台」入口");

    console.log("\nT5 打开客服工作台（不要求再次登录）");
    // 管理端已改为独立路由 /console.html（同源共享登录态，免二次登录）
    const consolePage = await openConsoleViaButton(adminPage.context(), adminPage);
    await sleep(1800);
    const frame = consolePage;
    const gateVisible = await frame.locator("#wbGate").isVisible().catch(() => false);
    check(!gateVisible, "工作台未弹出再次登录框");
    const frameUser = await frame.locator("#wbUserName").textContent().catch(() => "");
    check(/管理员/.test(frameUser || ""), "工作台直接识别当前登录身份", frameUser);

    console.log("\nT6 管理员收到客户提问");
    // 控制台默认筛选「待处理」，本轮工单可能已被接单成「处理中」，
    // 切到「全部」才能稳定看到它。
    await frame.locator('.wb-filter[data-filter="all"]').click().catch(() => { });
    await sleep(1200);
    const cards = await frame.locator(".wb-lead-card").count();
    check(cards >= 1, "工作台会话列表出现该客户", `卡片数=${cards}`);
    // 找到刚才那个会话并选中
    const target = frame.locator(`.wb-lead-card:has-text("s-agentui-${sid.slice(-6)}")`).first();
    const hasTarget = await target.count().catch(() => 0);
    if (hasTarget) {
        await target.click();
    } else {
        await frame.locator(".wb-lead-card").first().click();
    }
    await sleep(2000);
    const timeline = await frame.locator("#wbThread .wb-msg").allTextContents();
    const joined = timeline.join(" | ");
    check(/S6000/.test(joined), "对话窗口显示客户此前的提问", joined.slice(0, 90));
    await consolePage.screenshot({ path: path.join(OUT, "01-workbench.png") });

    console.log("\nT7 管理员回复，用户端实时收到");
    const replyText = "S6000 支持紫外、可见光检测，波长范围 190-1100 nm（自动化验 " + Date.now() + "）";
    await frame.locator("#wbReplyInput").fill(replyText);
    await frame.locator("#wbSendBtn").click();
    await sleep(2500);
    const userGot = await userPage.evaluate(() =>
        document.querySelector(".chat-window").textContent || "");
    check(userGot.includes(replyText.slice(0, 24)), "用户端实时收到客服回复",
        userGot.slice(-70));

    console.log("\nT8 用户追问，管理员端收到");
    const askText = "那检测器的噪音值是多少？" + Date.now();
    await userPage.fill("#userInput", askText);
    await userPage.click("#sendBtn");
    await sleep(2600);
    const adminGot = await frame.locator("#wbThread").textContent();
    check(adminGot.includes(askText), "管理员端实时收到客户追问",
        String(adminGot).slice(-70));
    await adminPage.screenshot({ path: path.join(OUT, "02-two-way.png") });
    await userPage.screenshot({ path: path.join(OUT, "03-user.png") });

    const passed = results.filter((r) => r.ok).length;
    console.log(`\n====================================================`);
    console.log(`通过 ${passed}/${results.length}`);
    const failed = results.filter((r) => !r.ok);
    if (failed.length) {
        console.log("失败明细：");
        failed.forEach((f) => console.log(`  × ${f.name}${f.detail ? " — " + f.detail : ""}`));
    }
    console.log(`====================================================`);
    await browser.close();
    process.exit(failed.length ? 1 : 0);
})();
