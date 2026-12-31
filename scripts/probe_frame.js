// 定位：iframe 内的客服工作台为什么没识别登录态
const { chromium } = require("playwright");
const BASE = process.env.BASE || "http://127.0.0.1:8765";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
    const browser = await chromium.launch();
    const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 } });
    const page = await ctx.newPage();
    page.on("console", (m) => console.log("[parent console]", m.type(), m.text().slice(0, 200)));
    page.on("pageerror", (e) => console.log("[parent error]", String(e).slice(0, 300)));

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

    console.log("parent token:", await page.evaluate(() => (localStorage.getItem("huapu_auth_token") || "").slice(0, 12)));

    await page.click("#workbenchBtn");
    await sleep(2500);

    const frames = page.frames();
    console.log("frames:", frames.map((f) => f.url()));
    for (const f of frames) {
        if (!f.url().includes("workbench")) continue;
        f.on("console", (m) => console.log("[frame console]", m.type(), m.text().slice(0, 200)));
        const info = await f.evaluate(() => ({
            token: (localStorage.getItem("huapu_auth_token") || "").slice(0, 12),
            gateHidden: document.getElementById("wbGate")?.hidden,
            mainHidden: document.getElementById("wbMain")?.hidden,
            userName: document.getElementById("wbUserName")?.textContent,
            bodyClass: document.body.className,
        })).catch((e) => ({ err: String(e) }));
        console.log("frame state:", JSON.stringify(info));

        // 直接在 frame 里调 /api/auth/me 看返回
        const me = await f.evaluate(async () => {
            const tk = localStorage.getItem("huapu_auth_token") || "";
            const r = await fetch("/api/auth/me", { headers: { Authorization: "Bearer " + tk } });
            return { status: r.status, body: (await r.text()).slice(0, 300) };
        }).catch((e) => ({ err: String(e) }));
        console.log("frame /api/auth/me:", JSON.stringify(me));
    }
    await browser.close();
})();
