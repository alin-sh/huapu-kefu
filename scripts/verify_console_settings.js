// 控制台设置与实时会话闭环回归。
//
// 覆盖本轮新增/修复的三项：
//   1. 界面语言切换必须真正改变页面（此前只写 localStorage，界面纹丝不动）
//   2. 工作模式「自动派单」必须真的接单，并把筛选切到「处理中」
//   3. 实时会话接入后必须自动跳到工单队列并选中工单，不能卡在灰色按钮上
//
// 用法：node scripts/verify_console_settings.js
const { chromium } = require("playwright");
const { BASE, closeAllActiveLeads } = require("./console_helpers.js");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let passed = 0;
let failed = 0;
function check(name, ok, detail = "") {
    if (ok) { passed++; console.log(`  [√] ${name}${detail ? " — " + detail : ""}`); }
    else { failed++; console.log(`  [×] ${name}${detail ? " — " + detail : ""}`); }
}

(async () => {
    const browser = await chromium.launch();
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on("pageerror", (e) => pageErrors.push(e.message));

    await closeAllActiveLeads(page, BASE);

    const sid = "s-cset-" + Date.now();
    await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });

    // 客户账号建一张 pending 工单（三次表达转人工），然后切回管理员
    const leadId = await page.evaluate(async ([sid]) => {
        const customer = await (await fetch("/api/auth/account-login", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username: "huapu_user2", password: "HuaPu@2026" }),
        })).json();
        const h = { "Content-Type": "application/json", Authorization: "Bearer " + customer.token };
        let lid = 0;
        for (let i = 0; i < 3; i++) {
            const r = await (await fetch("/api/chat", {
                method: "POST", headers: h,
                body: JSON.stringify({ session_id: sid, message: "转人工", language: "zh-CN" }),
            })).json();
            lid = r.lead_id || lid;
        }
        const admin = await (await fetch("/api/auth/account-login", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }),
        })).json();
        localStorage.setItem("huapu_auth_token", admin.token);
        localStorage.setItem("huapu_console_mode", "auto");
        localStorage.setItem("huapu_console_lang", "zh-CN");
        return lid;
    }, [sid]);

    console.log("\n[1] 界面语言切换");
    await page.goto(BASE + "/console.html", { waitUntil: "networkidle" });
    await sleep(2500);
    // 首次加载时自动派单就会发生；此刻记录状态，
    // 后面的语言切换/reload 会重建页面，不能拿那时的筛选来做断言。
    const firstLoad = await page.evaluate(async ([lid]) => {
        const tk = localStorage.getItem("huapu_auth_token");
        const d = await (await fetch("/api/workbench/leads?limit=100", {
            headers: { Authorization: "Bearer " + tk },
        })).json();
        const it = (d.items || []).find((x) => Number(x.id) === Number(lid));
        return {
            status: it ? it.status : "",
            assigned_to: it ? it.assigned_to : "",
            filter: document.querySelector(".wb-filter.active")?.dataset.filter || "",
        };
    }, [leadId]);
    const navZh = await page.$$eval(".cs-nav-btn", (els) => els.map((e) => e.textContent.trim()));
    check("默认显示简体中文", navZh.includes("工单队列") && navZh.includes("实时会话"),
        JSON.stringify(navZh));

    for (const btn of await page.$$(".cs-nav-btn")) {
        if ((await btn.innerText().catch(() => "")).includes("设置")) { await btn.click(); break; }
    }
    await sleep(500);
    await page.selectOption("#csLangSelect", "en");
    await sleep(600);
    const navEn = await page.$$eval(".cs-nav-btn", (els) => els.map((e) => e.textContent.trim()));
    const settingsEn = await page.$$eval(".cs-settings-card h3", (els) => els.map((e) => e.textContent.trim()));
    check("切换英文后导航文案改变", navEn.includes("Ticket Queue") && navEn.includes("Live Sessions"),
        JSON.stringify(navEn));
    check("切换英文后设置项文案改变", settingsEn.includes("Interface language"),
        JSON.stringify(settingsEn));
    const htmlLang = await page.evaluate(() => document.documentElement.lang);
    check("html lang 同步更新", htmlLang === "en", htmlLang);

    await page.reload({ waitUntil: "networkidle" });
    await sleep(1800);
    const navAfterReload = await page.$$eval(".cs-nav-btn", (els) => els.map((e) => e.textContent.trim()));
    check("刷新后语言偏好保持", navAfterReload.includes("Ticket Queue"));

    // 切回中文，后续断言按中文文案写
    for (const btn of await page.$$(".cs-nav-btn")) {
        if ((await btn.innerText().catch(() => "")).includes("Settings")) { await btn.click(); break; }
    }
    await sleep(400);
    await page.selectOption("#csLangSelect", "zh-CN");
    await sleep(500);

    console.log("\n[2] 自动派单工作模式");
    check("建单成功", leadId > 0, `lead=${leadId}`);
    check("新工单被自动接单", firstLoad.status === "handling", JSON.stringify(firstLoad));
    check("指派给当前坐席", firstLoad.assigned_to === "huapu_admin", JSON.stringify(firstLoad));
    check("筛选自动切到「处理中」", firstLoad.filter === "handling", firstLoad.filter);

    console.log("\n[3] 实时会话接入闭环");
    // 再造一条客户咨询（未达转人工阈值），验证从会话接入。
    // 必须用**一个名下没有活跃工单**的账号：工单按访客归属，
    // huapu_user2 在 [2] 阶段已经有活跃工单了，用它新建会话时卡片会
    // 直接显示「打开工单沟通」（那才是正确语义——客户确实在队列里），
    // 就测不到「未接入 → 接入」这条路径了。
    const sid2 = "s-cset-live-" + Date.now();
    await page.evaluate(async ([sid2]) => {
        const c = await (await fetch("/api/auth/account-login", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username: "test_13800001111", password: "Test@2026" }),
        })).json();
        await fetch("/api/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json", Authorization: "Bearer " + c.token },
            body: JSON.stringify({ session_id: sid2, message: "S6000 有哪些检测器？", language: "zh-CN" }),
        });
        const a = await (await fetch("/api/auth/account-login", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }),
        })).json();
        localStorage.setItem("huapu_auth_token", a.token);
    }, [sid2]);

    for (const btn of await page.$$(".cs-nav-btn")) {
        if ((await btn.innerText().catch(() => "")).includes("实时会话")) { await btn.click(); break; }
    }
    await sleep(2000);
    const card = await page.$(`.cs-session-card[data-sid="${sid2}"]`);
    check("实时会话列表出现新咨询", !!card);
    if (card) {
        await card.click();
        await sleep(1000);
        const btnText = await page.$eval("#liveTakeoverBtn", (e) => e.textContent.trim());
        check("未接入时按钮为「接入该会话」", btnText === "接入该会话", btnText);
        await page.click("#liveTakeoverBtn");
        await sleep(3000);
        const jumped = await page.evaluate(() => ({
            ticketsActive: !!document.querySelector("#viewTickets.active"),
            detailVisible: !document.querySelector("#wbDetailInner")?.hidden,
        }));
        check("接入后自动跳到工单队列", jumped.ticketsActive, JSON.stringify(jumped));
        check("接入后自动打开工单详情", jumped.detailVisible, JSON.stringify(jumped));

        for (const btn of await page.$$(".cs-nav-btn")) {
            if ((await btn.innerText().catch(() => "")).includes("实时会话")) { await btn.click(); break; }
        }
        await sleep(1800);
        const card2 = await page.$(`.cs-session-card[data-sid="${sid2}"]`);
        if (card2) {
            await card2.click();
            await sleep(1000);
            const text2 = await page.$eval("#liveTakeoverBtn", (e) => e.textContent.trim());
            check("已接入会话可一步打开工单", text2 === "打开工单沟通", text2);
        }
    }

    check("页面无 JS 运行错误", pageErrors.length === 0, pageErrors.slice(0, 2).join(" | "));

    await closeAllActiveLeads(page, BASE);
    console.log(`\n结果：${passed} 通过 / ${failed} 失败`);
    await browser.close();
    process.exit(failed === 0 ? 0 : 1);
})().catch((e) => { console.error("验证脚本异常：", e); process.exit(1); });
