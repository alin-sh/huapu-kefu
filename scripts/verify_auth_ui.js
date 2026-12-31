// 华谱科仪智能客服 · 登录界面真实浏览器验证
// 用法：node scripts/verify_auth_ui.js
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const BASE = process.env.BASE || "http://127.0.0.1:8766";
const OUT = path.join(__dirname, "..", "frontend", "_auth_ui");
const results = [];

function check(cond, name, detail) {
  results.push({ ok: !!cond, name, detail: detail || "" });
  console.log(`  [${cond ? "√" : "×"}] ${name}${detail ? " — " + detail : ""}`);
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  console.log("\nT1 首屏加载与未登录遮罩");
  await page.goto(BASE + "/", { waitUntil: "load" });
  await page.waitForTimeout(1500);
  check(errors.length === 0, "页面无 JS 报错", errors.slice(0, 2).join(" | "));
  const lockedVisible = await page.isVisible("#chatLocked");
  check(lockedVisible, "未登录时显示遮罩提示");
  const inputDisabled = await page.isDisabled("#userInput");
  check(inputDisabled, "输入框已禁用");
  const loginBtnVisible = await page.isVisible("#loginBtn");
  check(loginBtnVisible, "右上角显示登录/注册按钮");
  await page.screenshot({ path: path.join(OUT, "01-locked.png") });

  console.log("\nT2 打开登录面板");
  await page.click("#loginBtn");
  await page.waitForTimeout(500);
  check(await page.isVisible("#authOverlay"), "登录面板已打开");
  const title = (await page.textContent("#authTitle")).trim();
  check(title === "手机号登录", "标题正确", title);
  await page.screenshot({ path: path.join(OUT, "02-login.png") });

  console.log("\nT3 切换到注册页");
  await page.click('.auth-tab[data-scene="register"]');
  await page.waitForTimeout(300);
  check(await page.isVisible("#nicknameField"), "注册页显示昵称输入框");
  const regTitle = (await page.textContent("#authTitle")).trim();
  check(regTitle === "手机号注册", "注册页标题正确", regTitle);
  await page.screenshot({ path: path.join(OUT, "03-register.png") });
  await page.click('.auth-tab[data-scene="login"]');
  await page.waitForTimeout(200);

  console.log("\nT4 手机号格式校验");
  await page.fill("#phoneInput", "12345");
  await page.click("#sendCodeBtn");
  await page.waitForTimeout(600);
  const msg = (await page.textContent("#authMsg")).trim();
  check(msg.includes("11 位手机号"), "非法手机号有提示", msg);

  console.log("\nT5 发送验证码");
  const phone = "138" + String(Date.now()).slice(-8);
  await page.fill("#phoneInput", phone);
  await page.click("#sendCodeBtn");
  await page.waitForTimeout(1500);
  const sendMsg = (await page.textContent("#authMsg")).trim();
  check(sendMsg.includes("验证码已发送"), "验证码发送成功提示", sendMsg);
  const masked = sendMsg.includes(phone.slice(0, 3) + "****" + phone.slice(-4));
  check(masked, "提示中手机号已脱敏", sendMsg);
  const btnDisabled = await page.isDisabled("#sendCodeBtn");
  check(btnDisabled, "按钮进入倒计时禁用状态");
  await page.screenshot({ path: path.join(OUT, "04-code-sent.png") });

  console.log("\nT6 读取服务端日志中的验证码并登录");
  const log = fs.readFileSync(path.join(__dirname, "..", "logs", "sms.log"), "utf8");
  let code = "";
  for (const line of log.split("\n")) {
    const p = line.split("\t");
    if (p.length >= 4 && p[1] === phone) code = p[3].trim();
  }
  check(code.length === 6, "取到验证码", code);
  await page.fill("#codeInput", code);
  await page.click("#authSubmitBtn");
  await page.waitForTimeout(2500);
  check(!(await page.isVisible("#authOverlay")), "登录成功后面板关闭");
  check(await page.isVisible("#userChip"), "右上角显示用户信息");
  const userName = (await page.textContent("#userName")).trim();
  check(userName.includes("****"), "用户名已脱敏显示", userName);
  const lockedGone = !(await page.isVisible("#chatLocked"));
  check(lockedGone, "遮罩已解除");
  const inputEnabled = !(await page.isDisabled("#userInput"));
  check(inputEnabled, "输入框已启用");
  await page.screenshot({ path: path.join(OUT, "05-logged-in.png") });

  console.log("\nT7 登录后提问");
  await page.fill("#userInput", "华谱科仪的服务热线是多少？");
  await page.click("#sendBtn");
  // 用条件等待而不是固定 sleep：RAG 检索 + 大模型回答耗时在 8~15 秒间波动，
  // 固定等待会在网络稍慢时误判为失败
  await page.waitForFunction(
    () => document.querySelector("#chatWindow") &&
          document.querySelector("#chatWindow").textContent.includes("400-108-7908"),
    null,
    { timeout: 120000 }
  );
  const bubbles = await page.$$eval(".bubble", (els) =>
    els.map((e) => e.textContent.trim()).filter((t) => t.length > 10)
  );
  const answered = bubbles.some((b) => b.includes("400-108-7908"));
  check(answered, "登录后能正常问答并得到答案",
    (bubbles[bubbles.length - 1] || "").slice(0, 50));
  await page.screenshot({ path: path.join(OUT, "06-chat.png") });

  console.log("\nT8 刷新后登录态保持");
  await page.reload({ waitUntil: "load" });
  await page.waitForTimeout(1800);
  check(await page.isVisible("#userChip"), "刷新后仍处于登录态");
  check(!(await page.isVisible("#chatLocked")), "刷新后遮罩未出现");

  console.log("\nT9 退出登录");
  await page.click("#logoutBtn");
  await page.waitForTimeout(1200);
  check(await page.isVisible("#loginBtn"), "退出后恢复登录按钮");
  check(await page.isVisible("#chatLocked"), "退出后遮罩重新出现");

  console.log("\nT10 语言切换");
  await page.selectOption("#langSelect", "en");
  await page.waitForTimeout(700);
  const enTitle = (await page.textContent("#authTitle")).trim();
  check(enTitle.includes("Sign in"), "切换英文后登录面板文案同步", enTitle);
  const enLock = await page.evaluate(() => {
    const el = document.querySelector('[data-i18n="lockedTip"]');
    return el ? el.textContent.trim() : "";
  });
  check(enLock.length > 10 && /sign in|phone/i.test(enLock),
    "锁定提示已切换为英文", enLock.slice(0, 46));
  await page.click("#loginBtn");
  await page.waitForTimeout(400);
  const enPhone = await page.getAttribute("#phoneInput", "placeholder");
  check(/11/i.test(enPhone || ""), "输入框占位符已切换为英文", enPhone);
  await page.screenshot({ path: path.join(OUT, "07-en.png") });

  console.log("\nT11 账号密码登录");
  await page.click('.auth-tab[data-scene="account"]');
  await page.waitForTimeout(400);
  check(await page.isVisible("#accountNameField"), "账号页显示账号输入框");
  check(await page.isVisible("#accountPasswordField"), "账号页显示密码输入框");
  check(!(await page.isVisible("#phoneInput")), "账号页隐藏手机号输入框");
  const accTitle = (await page.textContent("#authTitle")).trim();
  check(accTitle.includes("账号") || accTitle.includes("account"), "账号页标题正确", accTitle);
  await page.screenshot({ path: path.join(OUT, "08-account.png") });

  console.log("\nT12 账号密码错误提示");
  await page.fill("#accountNameInput", "huapu_admin");
  await page.fill("#accountPasswordInput", "wrong-password");
  await page.click("#authSubmitBtn");
  await page.waitForTimeout(1500);
  const accMsg = (await page.textContent("#authMsg")).trim();
  check(accMsg.includes("账号或密码错误"), "错误密码有明确提示", accMsg);
  check(await page.isVisible("#authOverlay"), "登录失败时面板保持打开");

  console.log("\nT13 账号密码登录成功");
  await page.fill("#accountPasswordInput", "HuaPu@2026");
  await page.click("#authSubmitBtn");
  await page.waitForTimeout(2500);
  check(!(await page.isVisible("#authOverlay")), "登录成功后面板关闭");
  check(await page.isVisible("#userChip"), "右上角显示用户信息");
  const accName = (await page.textContent("#userName")).trim();
  check(accName.length > 0 && !/138|139/.test(accName), "显示名为账号昵称而非手机号", accName);
  check(!(await page.isVisible("#chatLocked")), "遮罩已解除");
  check(!(await page.isDisabled("#userInput")), "输入框已启用");

  console.log("\nT14 账号登录后提问");
  await page.fill("#userInput", "华谱科仪的服务热线是多少？");
  await page.click("#sendBtn");
  await page.waitForFunction(
    () => document.querySelector("#chatWindow") &&
          document.querySelector("#chatWindow").textContent.includes("400-108-7908"),
    null,
    { timeout: 120000 }
  );
  const accReply = (await page.textContent("#chatWindow")).trim();
  check(/400-108-7908/.test(accReply), "账号登录后能正常问答", accReply.slice(-60));

  console.log("\nT15 账号登录态刷新保持");
  await page.reload({ waitUntil: "load" });
  await page.waitForTimeout(1800);
  check(await page.isVisible("#userChip"), "刷新后仍处于登录态");
  check(!(await page.isVisible("#chatLocked")), "刷新后遮罩未出现");

  console.log("\nT16 退出账号登录");
  await page.click("#logoutBtn");
  await page.waitForTimeout(1200);
  check(await page.isVisible("#loginBtn"), "退出后恢复登录按钮");
  check(await page.isVisible("#chatLocked"), "退出后遮罩重新出现");

  await browser.close();

  console.log("\n" + "=".repeat(52));
  const passed = results.filter((r) => r.ok).length;
  console.log(`通过 ${passed}/${results.length} 项`);
  const failed = results.filter((r) => !r.ok);
  if (failed.length) {
    console.log("未通过：");
    failed.forEach((r) => console.log("  - " + r.name + (r.detail ? " — " + r.detail : "")));
  }
  console.log("截图目录：" + OUT);
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error("验证脚本异常：", e);
  process.exit(2);
});
