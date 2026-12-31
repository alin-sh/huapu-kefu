// 华谱科仪智能客服 · 浏览器回归脚本的共享辅助
//
// 管理端架构变更：工作台从「用户端页面里的 iframe 浮层」改成
// **独立路由 /console.html**。原因：管理员是干活的，不该被迫先看到
// 3D 产品矩阵和客户视角界面；而且浮层下浏览器后退退不出、地址栏不可分享。
//
// 回归脚本要跟着改：以前是 `page.frameLocator("#wbFrame")`，
// 现在是直接开一个新标签页访问 /console.html。
// 登录态靠同源 localStorage 共享，所以登录用户页之后，
// 管理员标签页打开控制台就是已登录状态，不需要二次登录。

const { chromium } = require("playwright");

const BASE = process.env.BASE || "http://127.0.0.1:8765";
const CONSOLE_URL = BASE + "/console.html";

/** 打开控制台标签页（复用同一个 browser context，共享 localStorage 登录态）。 */
async function openConsole(context) {
    const page = await context.newPage();
    // 回归脚本测的是「待处理 → 手动接单」流程。控制台默认自动派单会把
    // 工单提前接走并切到「处理中」筛选，改变测试预期——这里显式锁成手动。
    await context.addInitScript(() => {
        try { localStorage.setItem("huapu_console_mode", "manual"); } catch (e) { }
    });
    await page.goto(CONSOLE_URL, { waitUntil: "load" });
    // 控制台会先校验 /api/auth/me，再拉工单队列
    await page.waitForSelector("#wbMain:not([hidden])", { timeout: 20000 })
        .catch(() => { });
    return page;
}

/** 从用户端顶栏的「客服控制台」按钮跳转到控制台标签页。 */
async function openConsoleViaButton(context, fromPage) {
    // 同上：显式使用手动接单模式，隔离自动派单对回归预期的影响。
    await fromPage.evaluate(() => {
        try { localStorage.setItem("huapu_console_mode", "manual"); } catch (e) { }
    }).catch(() => { });
    const before = context.pages().length;
    await fromPage.click("#workbenchBtn");
    // 等待新标签页出现
    await new Promise((resolve) => {
        const timer = setInterval(() => {
            if (context.pages().length > before) { clearInterval(timer); resolve(); }
        }, 200);
        setTimeout(() => { clearInterval(timer); resolve(); }, 10000);
    });
    const page = context.pages()[context.pages().length - 1];
    await page.waitForLoadState("load").catch(() => { });
    await page.waitForSelector("#wbMain:not([hidden])", { timeout: 20000 })
        .catch(() => { });
    return page;
}

/**
 * 关掉所有未关闭的测试工单。
 *
 * 为什么每个 UI 回归脚本开头都要做这件事：同一个用户只要还挂着一张
 * 活跃工单，用户端的消息就会被全部劫持到人工通道——机器人不再应答，
 * 脚本的断言会莫名其妙地失败，而且连着跑两个脚本时后者必挂。
 * 这些都是回归脚本自己造的测试数据，直接关掉即可。
 */
async function closeAllActiveLeads(page, base) {
    const root = base || BASE;
    await page.goto(root + "/", { waitUntil: "load" });
    await page.waitForTimeout(700);
    const adminToken = await page.evaluate(async () => {
        const r = await fetch("/api/auth/account-login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }),
        });
        const d = await r.json().catch(() => ({}));
        return d.token || "";
    });
    if (!adminToken) return 0;
    const n = await page.evaluate(async (token) => {
        const h = { "Authorization": "Bearer " + token };
        const r = await fetch("/api/workbench/leads?limit=100", { headers: h });
        const d = await r.json().catch(() => ({}));
        let closed = 0;
        for (const it of (d.items || [])) {
            if (it.status !== "closed") {
                const ok = await fetch(`/api/workbench/leads/${it.id}/close`, {
                    method: "POST", headers: h,
                }).then((x) => x.ok).catch(() => false);
                if (ok) closed += 1;
            }
        }
        return closed;
    }, adminToken);
    await page.waitForTimeout(600);
    return n;
}

/**
 * 轮询等待页面上的某个条件成立，返回条件成立时的值；超时返回 null。
 *
 * 回归脚本里凡是"等某个异步结果出现"的地方都该用它，而不是固定
 * sleep：负载高的时候 SSE 推送、MySQL 落库都会慢半拍，固定 sleep
 * 会让脚本偶发失败——那种失败最难排查，因为它看起来像代码 bug。
 */
async function waitFor(page, fn, timeoutMs = 15000, stepMs = 300) {
    const deadline = Date.now() + timeoutMs;
    let last = null;
    while (Date.now() < deadline) {
        try {
            last = await page.evaluate(fn);
            if (last) return last;
        } catch (e) {
            // 页面正在导航时 evaluate 可能抛，忽略继续等
        }
        await new Promise((r) => setTimeout(r, stepMs));
    }
    return last || null;
}

module.exports = {
    BASE, CONSOLE_URL, openConsole, openConsoleViaButton, closeAllActiveLeads,
    waitFor, chromium,
};
