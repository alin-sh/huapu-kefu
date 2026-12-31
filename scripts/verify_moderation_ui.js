// 针对性验证：① 不当用语脱敏展示 ② 取消别扭文案 ③ 跟随系统主题
// 不跑全量回归，只覆盖用户本轮提的这几点。
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const path = require("path");
const BASE = process.env.BASE || "http://127.0.0.1:8765";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const ROOT = path.resolve(__dirname, "..");

// 专用测试账号，避免污染别的脚本的归属断言
const TEST_USER = "test_13800003333";
const TEST_PASS = "Test@2026";
const ADMIN_USER = "huapu_admin";
const ADMIN_PASS = "HuaPu@2026";

function purge(prefixes) {
  try {
    execFileSync(path.join(ROOT, ".venv/Scripts/python.exe"),
      [path.join(ROOT, "scripts/purge_prefix.py"), ...prefixes],
      { cwd: ROOT, stdio: "inherit" });
  } catch (e) { console.log("[清理] 失败（不影响结论）:", e.message); }
}

let pass = 0, fail = 0;
function check(name, ok, detail) {
  if (ok) { pass++; console.log("  [OK] " + name); }
  else { fail++; console.log("  [×] " + name + "  " + (detail || "")); }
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
  await sleep(1600);
}

(async () => {
  purge(["s-mod-"]);
  const browser = await chromium.launch();
  const userCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
  const adminCtx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
  const userPage = await userCtx.newPage();
  const adminPage = await adminCtx.newPage();
  const sid = "s-mod-" + Date.now();

  await login(userPage, TEST_USER, TEST_PASS);
  await userPage.evaluate((s) => localStorage.setItem("huapu_session_id", s), sid);
  await userPage.reload({ waitUntil: "load" });
  await sleep(1200);

  // ============ ① 不当用语脱敏 ============
  console.log("\n[1] 不当用语脱敏（用户端）");
  const ABUSE = "你是个大傻逼";
  await userPage.fill("#userInput", ABUSE);
  await userPage.click("#sendBtn");
  await sleep(2500);

  const lastUserBubble = await userPage.evaluate(() => {
    const els = [...document.querySelectorAll("#chatWindow .msg.user .bubble")];
    const el = els[els.length - 1];
    return el ? el.textContent : "";
  });
  console.log("  用户气泡:", JSON.stringify(lastUserBubble));
  check("用户自己的脏话被隐去符号", !lastUserBubble.includes("傻逼"), lastUserBubble);
  check("用户自己的脏话显示为 **", lastUserBubble.includes("**"), lastUserBubble);
  const noteVisible = await userPage.evaluate(() => {
    const els = [...document.querySelectorAll("#chatWindow .msg.user .bubble .masked-note")];
    return els.length ? els[els.length - 1].textContent : "";
  });
  check("用户端有脱敏提醒", /隐去|hidden/i.test(noteVisible), noteVisible);

  // 后端返回的消息也必须是脱敏的（原文绝不能落到任何接口）
  // 注意：先导航到站点，否则相对 URL 的 fetch 会解析失败
  await adminPage.goto(BASE + "/console.html", { waitUntil: "load" });
  await sleep(1500);
  const apiBodies = await adminPage.evaluate(async (s) => {
    const r = await fetch("/api/auth/account-login", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
    const tok = (await r.json()).token || "";
    const lr = await fetch("/api/workbench/leads?limit=50", { headers: { Authorization: "Bearer " + tok } });
    const data = await lr.json().catch(() => ({}));
    const lead = (data.items || []).find((x) => x.session_id === s);
    if (!lead) return { leadId: 0, msgs: [], conv: null };
    const mr = await fetch(`/api/workbench/leads/${lead.id}/messages`, { headers: { Authorization: "Bearer " + tok } });
    const msgs = await mr.json().catch(() => ({}));
    const cr = await fetch(`/api/workbench/leads/${lead.id}/conversation`, { headers: { Authorization: "Bearer " + tok } });
    const conv = await cr.json().catch(() => ({}));
    return { leadId: lead.id, msgs: msgs.items || [], conv: conv.timeline || [] };
  }, sid);
  console.log("  leadId:", apiBodies.leadId);

  const allBodies = apiBodies.msgs.map((m) => String(m.body || ""))
    .concat(apiBodies.conv.map((m) => String(m.body || "")));
  check("工单消息接口里没有脏话原文",
    !allBodies.some((b) => b.includes("傻逼")), JSON.stringify(allBodies).slice(0, 160));
  check("工单消息接口里出现脱敏符号",
    allBodies.some((b) => b.includes("**")), JSON.stringify(allBodies).slice(0, 160));
  check("客户消息带 masked 标记",
    apiBodies.msgs.some((m) => m.direction === "user" && m.masked === true),
    JSON.stringify(apiBodies.msgs.map((m) => [m.direction, m.masked])));
  check("客户辱骂消息带 abusive 标记（原文判定）",
    apiBodies.conv.some((m) => m.abusive === true),
    JSON.stringify(apiBodies.conv.map((m) => [m.kind, m.abusive])));

  // 坐席端界面
  console.log("\n[2] 不当用语脱敏（控制台坐席端）");
  await adminPage.goto(BASE + "/console.html", { waitUntil: "load" });
  await sleep(1800);
  await adminPage.evaluate(async (lid) => {
    const r = await fetch("/api/auth/account-login", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "huapu_admin", password: "HuaPu@2026" }) });
    const tok = (await r.json()).token || "";
    localStorage.setItem("huapu_auth_token", tok);
  }, apiBodies.leadId);
  await adminPage.reload({ waitUntil: "load" });
  await sleep(2200);
  // 打开工单详情
  await adminPage.evaluate(async (lid) => {
    const rows = [...document.querySelectorAll(".wb-ticket-row, .cs-ticket-row, [data-lead-id]")];
    const hit = rows.find((r) => r.dataset.leadId === String(lid));
    if (hit) hit.click();
  }, apiBodies.leadId);
  await sleep(2200);
  const threadText = await adminPage.evaluate(() =>
    (document.getElementById("wbThread")?.textContent || "").trim());
  check("坐席端看不到脏话原文", !threadText.includes("傻逼"), threadText.slice(0, 120));
  const seatNote = await adminPage.evaluate(() =>
    (document.querySelector("#wbThread .wb-masked-note")?.textContent || "").trim());
  check("坐席端有脱敏提醒", seatNote.length > 0, seatNote);
  const seatMood = await adminPage.evaluate(() =>
    (document.querySelector("#wbThread .wb-mood-note")?.textContent || "").trim());
  check("坐席端有情绪提示", seatMood.length > 0, seatMood);

  // ============ ③ 取消别扭文案 ============
  console.log("\n[3] 取消别扭文案");
  const userBody = await userPage.evaluate(() => document.body.innerText);
  check("用户端没有「再次表达即可转接人工客服」",
    !userBody.includes("再次表达即可转接人工客服"), userBody.slice(0, 120));
  check("用户端没有「如需人工工程师解答」",
    !userBody.includes("如需人工工程师解答"), userBody.slice(0, 120));
  const hintText = await userPage.evaluate(() =>
    (document.getElementById("handoffHint")?.textContent || "").trim());
  check("顶部转人工提示仍在（路径不断）", hintText.length > 0, hintText);
  check("顶部提示是自然文案", !/再次表达|再说一次/.test(hintText), hintText);
  const consoleBody = await adminPage.evaluate(() => document.body.innerText);
  check("控制台没有该文案",
    !consoleBody.includes("再次表达即可转接人工客服"), consoleBody.slice(0, 100));

  // ============ ④ 跟随系统主题 ============
  console.log("\n[4] 跟随系统主题");
  const themeBtns = await adminPage.evaluate(() =>
    [...document.querySelectorAll(".cs-theme-btn")].map((b) => ({
      theme: b.dataset.theme, text: (b.textContent || "").trim()
    })));
  console.log("  主题按钮:", JSON.stringify(themeBtns));
  check("控制台有三个主题选项", themeBtns.length === 3, JSON.stringify(themeBtns));
  check("有「跟随系统」选项", themeBtns.some((b) => b.theme === "auto"), JSON.stringify(themeBtns));

  // 模拟系统浅色 → 选跟随系统 → 应变成浅色
  await adminPage.emulateMedia({ colorScheme: "light" });
  await adminPage.evaluate(() => {
    const b = document.querySelector('.cs-theme-btn[data-theme="auto"]');
    if (b) b.click();
  });
  await sleep(900);
  let cls = await adminPage.evaluate(() => document.body.className);
  check("跟随系统（系统浅色）→ 浅色", /\blight\b/.test(cls), cls);
  const stored = await adminPage.evaluate(() => localStorage.getItem("huapu_console_theme"));
  check("跟随系统模式已持久化", stored === "auto", String(stored));

  // 模拟系统切深色 → 应自动跟着变
  await adminPage.emulateMedia({ colorScheme: "dark" });
  await sleep(1200);
  cls = await adminPage.evaluate(() => document.body.className);
  check("系统切换后自动跟随（系统深色）→ 深色", /\bdark\b/.test(cls), cls);

  // 用户端主题按钮三态循环
  await userPage.emulateMedia({ colorScheme: "light" });
  await userPage.reload({ waitUntil: "load" });
  await sleep(1400);
  const seq = [];
  for (let i = 0; i < 4; i++) {
    seq.push(await userPage.evaluate(() => ({
      cls: document.body.className,
      stored: localStorage.getItem("huapu_theme"),
    })));
    await userPage.click("#themeBtn");
    await sleep(500);
  }
  console.log("  用户端主题序列:", JSON.stringify(seq));
  const modes = seq.map((s) => s.stored);
  check("用户端主题按钮三态循环",
    modes.includes("auto") && modes.includes("light") && modes.includes("dark"),
    JSON.stringify(modes));
  const autoCls = seq.find((s) => s.stored === "auto");
  check("用户端跟随系统时按系统外观渲染",
    autoCls && /\blight\b/.test(autoCls.cls), JSON.stringify(autoCls));

  purge(["s-mod-"]);
  await browser.close();
  console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
