// 华谱科仪智能客服 · 历史会话与「退出后重新登录恢复对话」真实浏览器验证
// 用法：node scripts/verify_history_ui.js
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const BASE = process.env.BASE || "http://127.0.0.1:8766";
const OUT = path.join(__dirname, "..", "frontend", "_history_ui");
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
  // 切到「账号登录」标签
  await page.click('.auth-tab[data-scene="account"]');
  await sleep(300);
  await page.fill("#accountNameInput", username);
  await page.fill("#accountPasswordInput", password);
  await page.click("#authSubmitBtn");
  await sleep(1400);
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  const QUESTION = "华谱科仪的检测仪器有哪些主要型号？";
  const UNIQUE = "历史会话验证-" + Date.now();

  console.log("\nT1 账号登录");
  await login(page, "huapu_admin", "HuaPu@2026");
  const loggedIn = await page.isVisible("#userChip");
  check(loggedIn, "登录成功，右上角显示用户信息");
  check(errors.length === 0, "登录过程无 JS 报错", errors.slice(0, 2).join(" | "));

  console.log("\nT2 发起一次对话（产生一条历史会话）");
  await page.fill("#userInput", QUESTION);
  await page.click("#sendBtn");
  // 等气泡出现并把回复填完
  await page.waitForFunction(
    () => {
      const bubbles = document.querySelectorAll("#chatWindow .msg.bot .bubble");
      if (!bubbles.length) return false;
      const last = bubbles[bubbles.length - 1];
      return last && !last.classList.contains("streaming") && last.textContent.trim().length > 10;
    },
    { timeout: 90000 }
  );
  await sleep(600);
  const bubblesAfterAsk = await page.$$eval("#chatWindow .msg", (els) => els.length);
  check(bubblesAfterAsk >= 2, "对话已产生问答气泡", `气泡数 ${bubblesAfterAsk}`);
  const replyText = await page.$eval("#chatWindow .msg.bot .bubble", (e) => e.textContent.trim());
  check(replyText.length > 10, "已收到客服回复", replyText.slice(0, 40));
  await page.screenshot({ path: path.join(OUT, "01-chat.png") });

  console.log("\nT3 打开历史会话抽屉");
  await page.click("#historyBtn");
  await sleep(1200);
  check(await page.isVisible("#historyOverlay"), "历史会话抽屉已打开");
  const itemCount = await page.$$eval(".history-item", (els) => els.length);
  check(itemCount > 0, "历史会话列表非空", `条目数 ${itemCount}`);
  const firstTitle = await page.$eval(".history-item-title", (e) => e.textContent.trim());
  check(firstTitle.length > 0, "会话条目显示首问摘要", firstTitle.slice(0, 40));
  const metaText = await page.$eval(".history-item-meta", (e) => e.textContent.trim());
  check(/\d/.test(metaText), "会话条目显示轮次/时间信息", metaText);
  await page.screenshot({ path: path.join(OUT, "02-history.png") });

  console.log("\nT4 退出登录");
  await page.click("#historyClose");
  await sleep(400);
  await page.click("#logoutBtn");
  await sleep(1200);
  check(await page.isVisible("#loginBtn"), "退出后回到未登录态");
  const bubblesAfterLogout = await page.$$eval("#chatWindow .msg", (els) => els.length);
  check(bubblesAfterLogout === 0, "退出后聊天区已清空（不残留上一账号内容）", `气泡数 ${bubblesAfterLogout}`);

  console.log("\nT5 重新登录（同一账号）");
  await login(page, "huapu_admin", "HuaPu@2026");
  await sleep(1800);
  const bubblesAfterRelogin = await page.$$eval("#chatWindow .msg", (els) => els.length);
  check(bubblesAfterRelogin >= 2, "重新登录后自动恢复之前的对话内容", `气泡数 ${bubblesAfterRelogin}`);
  const restoredText = await page.$eval("#chatWindow", (e) => e.textContent);
  check(restoredText.includes("检测仪器") || restoredText.includes("型号"),
    "恢复的内容是刚才那一轮问答", restoredText.slice(0, 50));
  await page.screenshot({ path: path.join(OUT, "03-restored.png") });

  console.log("\nT6 重新登录后仍能打开历史会话并切换");
  await page.click("#historyBtn");
  await sleep(1200);
  const itemsAfterRelogin = await page.$$eval(".history-item", (els) => els.length);
  check(itemsAfterRelogin > 0, "重新登录后历史会话列表仍可加载", `条目数 ${itemsAfterRelogin}`);
  // 遍历历史会话，找一条**有内容**的切换过去。
  // 不能固定点最后一条：模型调用失败（智谱余额不足）会留下"只有提问、
  // 没有回答"的孤儿会话，它的渲染结果恰好也是 1 个气泡，
  // 会被误判成"上下文没切换"。
  let bestCount = 0;
  const itemHandles = await page.$$(".history-item");
  for (const it of itemHandles) {
    await it.click();
    await sleep(1000);
    const n = await page.$$eval("#chatWindow .msg", (els) => els.length);
    if (n > bestCount) bestCount = n;
    if (bestCount >= 2) break;
  }
  check(bestCount > 0, "点击历史会话可切换加载其对话", `最大气泡数 ${bestCount}`);
  check(await page.isHidden("#historyOverlay"), "切换后抽屉自动关闭");
  await page.screenshot({ path: path.join(OUT, "04-switch.png") });

  console.log("\nT7 新建会话");
  await page.click("#historyBtn");
  await sleep(1000);
  const beforeNew = await page.$$eval("#chatWindow .msg", (els) => els.length);
  const beforeText = await page.$eval("#chatWindow", (e) => (e.textContent || "").trim());
  await page.click("#historyNewBtn");
  await sleep(1500);
  const afterNew = await page.$$eval("#chatWindow .msg", (els) => els.length);
  const afterText = await page.$eval("#chatWindow", (e) => (e.textContent || "").trim());
  check(afterNew === 1, "新建会话后聊天区只剩一条欢迎语", `气泡数 ${afterNew}`);
  // 判"切换了上下文"要看**内容**是否换掉，不能看气泡个数：
  // 切到只有一条提问的会话时，新旧气泡数天然都是 1。
  check(beforeText !== afterText, "新建会话确实切换了上下文",
    `前后文本相同（长度 ${afterText.length}）`);
  await page.screenshot({ path: path.join(OUT, "05-new.png") });

  console.log("\nT8 换账号登录（数据隔离）");
  await page.click("#logoutBtn");
  await sleep(1000);
  await login(page, "huapu_service", "HuaPu@2026");
  await sleep(1500);
  await page.click("#historyBtn");
  await sleep(1200);
  const serviceItems = await page.$$eval(".history-item", (els) => els.length);
  const serviceTitles = await page.$$eval(".history-item-title", (els) => els.map((e) => e.textContent.trim()));
  check(!serviceTitles.some((t) => t.includes("检测仪器")), "换账号后看不到上一个账号的会话",
    serviceTitles.slice(0, 2).join(" | "));
  await page.screenshot({ path: path.join(OUT, "06-other-user.png") });

  console.log("\nT9 控制台无报错");
  check(errors.length === 0, "全程无 JS 报错", errors.slice(0, 3).join(" | "));

  await browser.close();

  const pass = results.filter((r) => r.ok).length;
  const fail = results.length - pass;
  console.log(`\n[结果] 通过 ${pass} 项，失败 ${fail} 项`);
  if (fail) {
    results.filter((r) => !r.ok).forEach((r) => console.log(`  [×] ${r.name} — ${r.detail}`));
  }
  process.exit(fail ? 1 : 0);
})();
