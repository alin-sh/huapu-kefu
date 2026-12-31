// 复现：管理员登录后点击「客服工作台」，观察是否要求再次登录
// 用法：node scripts/probe_workbench_login.js
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const BASE = process.env.BASE || "http://127.0.0.1:8765";
const OUT = path.join(__dirname, "..", "frontend", "_probe");
fs.mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
    const browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("console", (m) => console.log("  [console]", m.type(), m.text().slice(0, 160)));

    await page.goto(BASE + "/", { waitUntil: "load" });
    await sleep(1000);
    await page.click("#loginBtn");
    await sleep(400);
    await page.click('.auth-tab[data-scene="account"]');
    await sleep(300);
    await page.fill("#accountNameInput", "huapu_admin");
    await page.fill("#accountPasswordInput", "HuaPu@2026");
    await page.click("#authSubmitBtn");
    await sleep(1600);

    const state = await page.evaluate(() => ({
        token: (localStorage.getItem("huapu_auth_token") || "").slice(0, 12),
        user: localStorage.getItem("huapu_auth_user"),
        workbenchHidden: document.getElementById("workbenchBtn")?.hidden,
        handoffHidden: document.getElementById("handoffBtn")?.hidden,
    }));
    console.log("登录后状态:", JSON.stringify(state, null, 2));
    await page.screenshot({ path: path.join(OUT, "01-after-login.png") });

    // 点击客服工作台
    const wbBtn = page.locator("#workbenchBtn");
    if (await wbBtn.count() && await wbBtn.isVisible()) {
        await wbBtn.click();
        await sleep(2200);
        await page.screenshot({ path: path.join(OUT, "02-workbench.png"), fullPage: false });
        const wb = await page.evaluate(() => ({
            url: location.href,
            gateVisible: !document.getElementById("wbGate")?.hidden,
            gateTitle: document.getElementById("wbGateTitle")?.textContent,
            gateText: document.getElementById("wbGateText")?.textContent,
            mainVisible: !document.getElementById("wbMain")?.hidden,
            queueCount: document.querySelectorAll(".wb-lead-card").length,
            token: (localStorage.getItem("huapu_auth_token") || "").slice(0, 12),
        }));
        console.log("工作台状态:", JSON.stringify(wb, null, 2));
    } else {
        console.log("工作台入口不可见");
    }
    await browser.close();
})();
