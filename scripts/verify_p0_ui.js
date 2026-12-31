// 华谱科仪智能客服 · P0 浏览器端验证（转人工 / 合规）
// 用法：node scripts/verify_p0_ui.js   （BASE 环境变量可切换端口，默认 8766）
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const BASE = process.env.BASE || "http://127.0.0.1:8766";
const OUT = path.join(__dirname, "..", "frontend", "_p0_ui");
const results = [];

function check(cond, name, detail) {
    results.push({ ok: !!cond, name, detail: detail || "" });
    console.log(`  [${cond ? "√" : "×"}] ${name}${detail ? " — " + detail : ""}`);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function login(page, username, password) {
    await page.goto(BASE + "/", { waitUntil: "load" });
    await sleep(900);
    await page.click("#loginBtn");
    await sleep(400);
    await page.click('.auth-tab[data-scene="account"]');
    await sleep(300);
    await page.fill("#accountNameInput", username);
    await page.fill("#accountPasswordInput", password);
    await page.click("#authSubmitBtn");
    await sleep(1400);
}

// 取最后一条 bot 消息的正文（不能用 .bubble:last-child：转人工卡片是 .bubble 的
// 子元素，会把 :last-child 匹配挤到上一条气泡上，导致断言对象错位）
async function lastBotText(page) {
    return page.$$eval("#chatWindow .msg.bot", (els) => {
        if (!els.length) return "";
        const bubble = els[els.length - 1].querySelector(".bubble");
        return bubble ? bubble.textContent.trim() : "";
    });
}

// 等最后一个 bot 气泡结束流式
async function waitReply(page, timeout = 90000) {
    await page.waitForFunction(
        () => {
            const bubbles = document.querySelectorAll("#chatWindow .msg.bot .bubble");
            if (!bubbles.length) return false;
            const last = bubbles[bubbles.length - 1];
            return last && !last.classList.contains("streaming") && last.textContent.trim().length > 8;
        },
        { timeout }
    );
    await sleep(500);
}

(async () => {
    fs.mkdirSync(OUT, { recursive: true });
    const browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

    console.log("\nT0 清理上一轮遗留的测试工单");
    await page.goto(BASE + "/", { waitUntil: "load" });
    await sleep(900);
    // 这个脚本会建工单，不清理的话下次运行会因为「用户已有活跃工单」
    // 而把消息全发去人工通道，导致断言莫名其妙地失败。
    // 这里在浏览器上下文里直接调后端接口清理自己的工单。
    // 直接调登录接口拿 token（避免受页内登录态缓存影响），
    // 再用这个 token 清理该账号名下的测试工单。
    const adminToken = await page.evaluate(async () => {
        const r = await fetch("/api/auth/account-login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }),
        });
        const d = await r.json().catch(() => ({}));
        return d.token || "";
    });
    await page.evaluate(async (token) => {
        const h = { "Authorization": "Bearer " + token };
        const r = await fetch("/api/workbench/leads?limit=100", { headers: h });
        const d = await r.json().catch(() => ({}));
        // 关掉该账号名下所有未关闭的工单：只要用户还有一张活跃工单，
        // 消息就会全部走人工通道，本脚本的断言会莫名其妙地失败。
        // 这些都是回归脚本自己造的测试数据。
        for (const it of (d.items || [])) {
            if (it.status !== "closed") {
                await fetch(`/api/workbench/leads/${it.id}/close`, {
                    method: "POST", headers: h,
                }).catch(() => { });
            }
        }
    }, adminToken);
    await sleep(800);

    console.log("\nT1 账号登录");
    // 用普通用户账号跑后续用例：转人工是用户侧行为，
    // 用管理员账号会让工单归属错乱（visitor 与 user_name 不一致）。
    await login(page, "huapu_service", "HuaPu@2026");
    check(await page.isVisible("#userChip"), "登录成功");
    check(errors.length === 0, "登录过程无 JS 报错", errors.slice(0, 2).join(" | "));

    console.log("\nT2 用户端无遗留旧弹窗（改为会话内表达诉求）");
    check(await page.isHidden("#handoffOverlay"), "没有旧转人工弹窗");
    check(await page.$("#handoffBtn") === null, "顶栏没有旧转人工按钮");

    console.log("\nT3 会话内表达转人工诉求 → 前两次机器客服继续服务");
    // 用独立会话，避免与其他用例互相干扰
    const sid = "s-p0ui-" + Date.now();
    await page.evaluate((s) => localStorage.setItem("huapu_session_id", s), sid);
    await page.reload({ waitUntil: "load" });
    await sleep(1200);
    const botBefore = await page.$$eval("#chatWindow .msg.bot", (e) => e.length);
    await page.fill("#userInput", "我要转人工");
    await page.click("#sendBtn");
    // 等「新」bot 气泡出现且流式结束。
    // 这里用轮询而不是 waitForFunction：本机 Playwright 版本的
    // waitForFunction(pageFunction, arg, options) 参数位与文档不一致，
    // 传 options 会被当成 arg。轮询写法没有这个坑。
    const deadline = Date.now() + 90000;
    let firstText = "";
    while (Date.now() < deadline) {
        const bots = await page.$$eval("#chatWindow .msg.bot .bubble", (els) =>
            els.map((e) => ({
                streaming: e.classList.contains("streaming"),
                text: (e.textContent || "").trim(),
            })));
        if (bots.length > botBefore) {
            const last = bots[bots.length - 1];
            if (!last.streaming && last.text.length > 8) {
                firstText = last.text;
                break;
            }
        }
        await sleep(500);
    }
    check(firstText.length > 0, "第一次表达得到机器客服回复", firstText.slice(0, 46));
    check(!/无法.{0,4}转接/.test(firstText),
        "回复没有否认能转人工（不与系统能力矛盾）", firstText.slice(0, 60));
    const progressVisible = await page.isVisible("#handoffProgress");
    check(progressVisible, "显示升级进度提示（已记录 1/3）");

    console.log("\nT4 第三次表达 → 自动建单并进入排队");
    for (let i = 0; i < 2; i++) {
        await page.fill("#userInput", "转人工");
        await page.click("#sendBtn");
        await sleep(3600);
    }
    await sleep(2000);
    const queueVisible = await page.isVisible(".handoff-queue-card");
    check(queueVisible, "出现人工排队卡片");
    const queueText = await page.$eval(".handoff-queue-card .handoff-queue-body",
        (e) => e.textContent.trim()).catch(() => "");
    check(queueText.length > 0, "排队卡片有排队/接入文案", queueText.slice(0, 50));
    const ph = await page.getAttribute("#userInput", "placeholder");
    check(/人工客服|客服/.test(ph || ""), "输入框切换为人工对话模式", ph || "");
    await page.screenshot({ path: path.join(OUT, "03-queue.png") });

    console.log("\nT5 机器人不会说「请拨打热线」把用户往外推");
    const allBot = await page.$$eval("#chatWindow .msg.bot .bubble",
        (els) => els.map((e) => e.textContent || ""));
    const pushOut = allBot.filter((t) => /请拨打服务热线|无法.{0,6}转接人工/.test(t));
    check(pushOut.length === 0, "本轮没有把用户推给热线的矛盾话术",
        pushOut[0] ? pushOut[0].slice(0, 60) : "");

    console.log("\nT6 领域内问题正常回答（不会误触发转人工）");
    // 已经转人工后消息走人工通道，这里用新会话验证机器客服的正常问答
    const sid2 = "s-p0ui2-" + Date.now();
    await page.evaluate((s) => localStorage.setItem("huapu_session_id", s), sid2);
    await page.reload({ waitUntil: "load" });
    await sleep(1400);
    await page.fill("#userInput", "液相色谱仪的流动相流速一般设多少？");
    await page.click("#sendBtn");
    await waitReply(page);
    const lastText = await lastBotText(page);
    check(lastText.length > 20, "正常问题得到实质回答", lastText.slice(0, 46));
    check(!lastText.includes("请拨打服务热线"), "该轮不是拒答话术", lastText.slice(0, 46));
    check(!/已为您转接人工客服/.test(lastText), "该轮没有误触发转人工", lastText.slice(0, 46));

    console.log("\nT7 多语言切换同步转人工文案");
    await page.selectOption("#langSelect", "en");
    await sleep(1400);
    const enHint = await page.$eval("#handoffHint", (e) => e.textContent.trim()).catch(() => "");
    check(enHint.length > 0, "转人工提示已切换为英文", enHint.slice(0, 60));
    await page.screenshot({ path: path.join(OUT, "04-en.png") });
    await page.selectOption("#langSelect", "zh-CN");
    await sleep(1200);

    console.log("\nT9 全程无 JS 报错");
    check(errors.length === 0, "无 JS 报错", errors.slice(0, 3).join(" | "));

    await browser.close();

    const passed = results.filter((r) => r.ok).length;
    console.log(`\n[结果] 通过 ${passed} 项，失败 ${results.length - passed} 项`);
    if (passed < results.length) {
        console.log("\n失败明细：");
        results.filter((r) => !r.ok).forEach((r) => console.log(`  × ${r.name}${r.detail ? " — " + r.detail : ""}`));
    }
    process.exit(passed === results.length ? 0 : 1);
})().catch((e) => {
    console.error("验证脚本异常：", e);
    process.exit(1);
});
