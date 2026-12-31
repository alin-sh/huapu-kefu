// 验证用户端空闲倒计时的完整生命周期：
//  1) 提醒气泡里的秒数逐秒递减，**一直到 0**（用户明确要求看到 0）
//  2) 用户发言后旧气泡被移除（不能留下一个冻住的假倒计时）
//  3) 用户发言后进入新的空闲周期，**能再次收到提醒**（按周期去重，不是工单终身去重）
//  4) 刷新页面后，过期提醒不渲染（否则用户会以为马上被关单，实际不会）
//  5) 坐席端工单时间线不显示面向用户的 [idle-warning] 消息
//
// 短阈值实例（生产是 40/60 秒，太长不适合回归）：
//   HANDOFF_IDLE_WARN_SECONDS=6 HANDOFF_IDLE_CLOSE_SECONDS=12 \
//   HANDOFF_IDLE_TICK_SECONDS=1 .venv/Scripts/python.exe scripts/run_server.py 8767
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const path = require("path");
const BASE = process.env.BASE || "http://127.0.0.1:8767";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 专用测试账号：不要用 huapu_user3 / huapu_service。
// verify_escalation_flow.py 用 huapu_user3 验证"别的用户查不到该工单"，
// 而 /api/handoff/status 会把该 visitor 名下**全部**工单（含已关闭的）返回，
// 共享账号留下的历史工单会被计数，把那条断言直接打挂。
const TEST_USER = "test_13800003333";
const TEST_PASS = "Test@2026";
const ROOT = path.resolve(__dirname, "..");

// 彻底删除本脚本造的工单：光关单不够，closed 工单照样会污染归属断言。
function purge(prefixes) {
  try {
    execFileSync(path.join(ROOT, ".venv/Scripts/python.exe"),
      [path.join(ROOT, "scripts/purge_prefix.py"), ...prefixes],
      { cwd: ROOT, stdio: "inherit" });
  } catch (e) {
    console.log("[清理] 失败（不影响结论）:", e.message);
  }
}

async function waitFor(page, fn, ms, step = 400) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const v = await page.evaluate(fn).catch(() => null);
    if (v) return v;
    await sleep(step);
  }
  return null;
}
async function login(page, u, p) {
  await page.goto(BASE + "/", { waitUntil: "load" });
  await sleep(900);
  await page.click("#loginBtn");
  await sleep(400);
  await page.click('.auth-tab[data-scene="account"]');
  await sleep(300);
  await page.fill("#accountNameInput", u);
  await page.fill("#accountPasswordInput", p);
  await page.click("#authSubmitBtn");
  await sleep(1500);
}
let pass = 0, fail = 0;
function check(name, ok, detail) {
  if (ok) { pass++; console.log("  [OK] " + name); }
  else { fail++; console.log("  [×] " + name + "  " + (detail || "")); }
}

// 读取页面上所有倒计时气泡的秒数
const readCountdowns = () => {
  const els = [...document.querySelectorAll(".handoff-agent-body")]
    .filter((e) => /秒后自动结束/.test(e.textContent || ""));
  return els.map((e) => {
    const m = (e.textContent || "").match(/(\d+)\s*秒后自动结束/);
    return m ? Number(m[1]) : null;
  });
};

(async () => {
  const browser = await chromium.launch();
  const userCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
  const adminCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
  const userPage = await userCtx.newPage();
  const adminPage = await adminCtx.newPage();

  const adminToken = await login(adminPage, "huapu_admin", "HuaPu@2026");
  console.log("admin token:", (adminToken || "").slice(0, 10));

  // ---------- 阶段 A：倒计时递减到 0，随后工单自动关闭 ----------
  console.log("\n[A] 倒计时递减到 0");
  const sidA = "s-count-" + Date.now() + "-a";
  await login(userPage, TEST_USER, TEST_PASS);
  await userPage.evaluate((s) => localStorage.setItem("huapu_session_id", s), sidA);
  await userPage.reload({ waitUntil: "load" });
  await sleep(1000);

  for (let i = 0; i < 3; i++) {
    await userPage.fill("#userInput", "转人工");
    await userPage.click("#sendBtn");
    await sleep(900);
  }
  await waitFor(userPage, () => {
    const p = document.getElementById("userInput")?.getAttribute("placeholder") || "";
    return /客服/.test(p) ? p : null;
  }, 15000);

  const leadA = await adminPage.evaluate(async (s) => {
    const r = await fetch("/api/auth/account-login", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
    const tok = (await r.json()).token || "";
    const sr = await fetch("/api/workbench/leads?limit=80", { headers: { Authorization: "Bearer " + tok } });
    const data = await sr.json().catch(() => ({}));
    const lead = (data.items || []).find((x) => x.session_id === s);
    if (!lead) return 0;
    await fetch(`/api/workbench/leads/${lead.id}/claim`, { method: "POST",
      headers: { Authorization: "Bearer " + tok } });
    return lead.id;
  }, sidA);
  console.log("leadA:", leadA);

  const bubbleText = await waitFor(userPage, () => {
    const el = [...document.querySelectorAll(".handoff-agent-body")]
      .find((e) => /自动结束/.test(e.textContent || ""));
    return el ? el.textContent : null;
  }, 25000);
  check("用户端出现空闲提醒气泡", !!bubbleText, (bubbleText || "").slice(0, 80));
  check("提醒文案不含内部标记", !/[idle-warning]|deadline=/.test(bubbleText || ""), bubbleText || "");

  // 注入观察器：在页面内部全量记录倒计时气泡的每一次文本变化。
  // 归零那一瞬只存在不到 1 秒，靠外部轮询采样必然抓不住——
  // 必须让浏览器自己记住它。
  await userPage.evaluate(() => {
    window.__cdLog = [];
    const grab = () => {
      const els = [...document.querySelectorAll(".handoff-agent-body")]
        .filter((e) => /秒后自动结束/.test(e.textContent || ""));
      if (!els.length) return;
      const m = (els[els.length - 1].textContent || "").match(/(\d+)\s*秒后自动结束/);
      if (m) {
        const n = Number(m[1]);
        if (window.__cdLog[window.__cdLog.length - 1] !== n) window.__cdLog.push(n);
      }
    };
    const obs = new MutationObserver(grab);
    obs.observe(document.body, { subtree: true, childList: true, characterData: true });
    window.__cdObs = obs;
    grab();
  });

  // 等工单被自动关闭（倒计时走完）
  for (let i = 0; i < 30; i++) {
    const st = await adminPage.evaluate(async (lid) => {
      const r = await fetch("/api/auth/account-login", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
      const tok = (await r.json()).token || "";
      const sr = await fetch("/api/workbench/leads?limit=80", { headers: { Authorization: "Bearer " + tok } });
      const data = await sr.json().catch(() => ({}));
      const lead = (data.items || []).find((x) => Number(x.id) === Number(lid));
      return lead ? lead.status : "";
    }, leadA);
    if (st === "closed") break;
    await sleep(500);
  }
  const log = await userPage.evaluate(() => window.__cdLog || []);
  console.log("页面内倒计时记录:", JSON.stringify(log));
  const distinct = [...new Set(log)];
  check("倒计时逐秒递减（动态）", distinct.length >= 3 &&
    log.length > 0 && log[0] > log[log.length - 1], JSON.stringify(log));
  check("倒计时递减到 0", log.includes(0), JSON.stringify(log));

  // 工单在倒计时归零后被自动关闭
  let closed = null;
  for (let i = 0; i < 25 && !closed; i++) {
    closed = await adminPage.evaluate(async (lid) => {
      const r = await fetch("/api/auth/account-login", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
      const tok = (await r.json()).token || "";
      const sr = await fetch("/api/workbench/leads?limit=80", { headers: { Authorization: "Bearer " + tok } });
      const data = await sr.json().catch(() => ({}));
      const lead = (data.items || []).find((x) => Number(x.id) === Number(lid));
      return lead && lead.status === "closed" ? lead : null;
    }, leadA);
    if (!closed) await sleep(600);
  }
  check("倒计时归零后工单自动关闭", !!closed, `leadA=${leadA}`);

  // ---------- 阶段 B：用户发言 → 旧气泡移除 → 新周期再次提醒 ----------
  console.log("\n[B] 新周期再次提醒 + 过期提醒不渲染");
  const sidB = "s-count-" + Date.now() + "-b";
  await userPage.evaluate((s) => localStorage.setItem("huapu_session_id", s), sidB);
  await userPage.reload({ waitUntil: "load" });
  await sleep(1000);

  for (let i = 0; i < 3; i++) {
    await userPage.fill("#userInput", "转人工");
    await userPage.click("#sendBtn");
    await sleep(900);
  }
  await waitFor(userPage, () => {
    const p = document.getElementById("userInput")?.getAttribute("placeholder") || "";
    return /客服/.test(p) ? p : null;
  }, 15000);

  const leadB = await adminPage.evaluate(async (s) => {
    const r = await fetch("/api/auth/account-login", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
    const tok = (await r.json()).token || "";
    const sr = await fetch("/api/workbench/leads?limit=80", { headers: { Authorization: "Bearer " + tok } });
    const data = await sr.json().catch(() => ({}));
    const lead = (data.items || []).find((x) => x.session_id === s);
    if (!lead) return 0;
    await fetch(`/api/workbench/leads/${lead.id}/claim`, { method: "POST",
      headers: { Authorization: "Bearer " + tok } });
    return lead.id;
  }, sidB);
  console.log("leadB:", leadB);

  // 等第一条提醒
  await waitFor(userPage, () => {
    const el = [...document.querySelectorAll(".handoff-agent-body")]
      .find((e) => /自动结束/.test(e.textContent || ""));
    return el ? el.textContent : null;
  }, 25000);

  // 用户发言（转人工态 → sendToAgent）
  await userPage.fill("#userInput", "我还在等，你们能不能快点");
  await userPage.click("#sendBtn");
  await sleep(1500);

  const afterSpeak = await userPage.evaluate(readCountdowns);
  check("用户发言后旧倒计时气泡被移除", afterSpeak.length === 0,
    `残留气泡=${JSON.stringify(afterSpeak)}`);

  // 等第二条提醒（新的空闲周期）
  const second = await waitFor(userPage, () => {
    const el = [...document.querySelectorAll(".handoff-agent-body")]
      .find((e) => /自动结束/.test(e.textContent || ""));
    return el ? el.textContent : null;
  }, 25000);
  check("用户发言后能再次收到空闲提醒", !!second, "未收到第二条提醒");

  // 后端按"空闲周期"去重：消息表里应有 2 条 idle-warning
  const warnCount = await adminPage.evaluate(async (lid) => {
    const r = await fetch("/api/auth/account-login", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
    const tok = (await r.json()).token || "";
    const mr = await fetch(`/api/workbench/leads/${lid}/messages`, { headers: { Authorization: "Bearer " + tok } });
    const data = await mr.json().catch(() => ({}));
    return (data.items || []).filter((m) =>
      m.direction === "system" && /\[idle-warning\]/.test(m.body || "")).length;
  }, leadB);
  check("后端按空闲周期发出 2 次提醒（不是工单终身去重）", warnCount === 2,
    `idle-warning 条数=${warnCount}`);

  // 刷新页面：过期提醒不应渲染，只有最新一条倒计时气泡
  await userPage.reload({ waitUntil: "load" });
  await sleep(2500);
  const afterReload = await userPage.evaluate(readCountdowns);
  check("刷新后过期提醒不渲染（只剩 1 个倒计时气泡）", afterReload.length === 1,
    `气泡数=${JSON.stringify(afterReload)}`);

  // ---------- 坐席端：时间线无面向用户的系统话术 ----------
  console.log("\n[C] 坐席端过滤");
  if (leadB) {
    await adminPage.goto(BASE + "/console.html", { waitUntil: "load" });
    await sleep(1600);
    const conv = await adminPage.evaluate(async (lid) => {
      const r = await fetch("/api/auth/account-login", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
      const tok = (await r.json()).token || "";
      const cr = await fetch(`/api/workbench/leads/${lid}/conversation`, { headers: { Authorization: "Bearer " + tok } });
      return await cr.json().catch(() => ({}));
    }, leadB);
    const sysCount = (conv.timeline || []).filter((m) =>
      m.kind === "system" || /\[idle-warning\]|自动结束/.test(m.body || "")).length;
    check("坐席端时间线无空闲提醒消息", sysCount === 0, `system/提醒条数=${sysCount}`);
    const kinds = (conv.timeline || []).map((m) => m.kind);
    console.log("坐席时间线 kind 分布:", JSON.stringify(kinds));
  }

  // ---------- 收尾：彻底删除本脚本造的工单 ----------
  purge(["s-count-"]);

  await browser.close();
  console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
