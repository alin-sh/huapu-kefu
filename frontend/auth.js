// 华谱科仪智能客服 · 手机号登录 / 注册
// 依赖 window.I18N（i18n.js）与 app.js 中的 t() 翻译函数
(function () {
  "use strict";

  const TOKEN_KEY = "huapu_auth_token";
  const USER_KEY = "huapu_auth_user";

  let authToken = localStorage.getItem(TOKEN_KEY) || "";
  let authUser = null;
  try {
    authUser = JSON.parse(localStorage.getItem(USER_KEY) || "null");
  } catch (e) {
    authUser = null;
  }
  let authRequired = true;
  let accountLoginEnabled = false;
  let scene = "login";
  let countdownTimer = null;

  // DOM 引用
  const $ = (id) => document.getElementById(id);
  const els = {};

  function cacheEls() {
    [
      "authOverlay", "authClose", "authTabs", "authForm", "authTitle", "authSub",
      "phoneInput", "codeInput", "nicknameInput", "nicknameField", "sendCodeBtn",
      "authSubmitBtn", "authMsg", "loginBtn", "userChip", "userName", "userAvatar",
      "logoutBtn", "userZone",
      "accountNameInput", "accountPasswordInput", "accountNameField", "accountPasswordField",
    ].forEach((id) => { els[id] = $(id); });
  }

  // ---------------------------------------------------------------- 工具

  function t(key) {
    const dict = (window.I18N && window.I18N[window.__lang]) || (window.I18N && window.I18N["zh-CN"]) || {};
    return dict[key] || key;
  }

  function setMsg(text, kind) {
    if (!els.authMsg) return;
    els.authMsg.textContent = text || "";
    els.authMsg.className = "auth-msg" + (kind ? " " + kind : "");
  }

  function authHeaders(extra) {
    const headers = Object.assign({ "Content-Type": "application/json" }, extra || {});
    if (authToken) headers["Authorization"] = "Bearer " + authToken;
    return headers;
  }

  function saveAuth(token, user) {
    authToken = token || "";
    authUser = user || null;
    if (authToken) localStorage.setItem(TOKEN_KEY, authToken);
    else localStorage.removeItem(TOKEN_KEY);
    if (authUser) localStorage.setItem(USER_KEY, JSON.stringify(authUser));
    else localStorage.removeItem(USER_KEY);
    renderUser();
  }

  function renderUser() {
    if (!els.userChip) return;
    if (authToken && authUser) {
      els.loginBtn.hidden = true;
      els.userChip.hidden = false;
      const name = authUser.nickname || authUser.username || authUser.phone_masked || "用户";
      els.userName.textContent = name;
      els.userAvatar.textContent = (name || "客").trim().charAt(0).toUpperCase();
    } else {
      els.loginBtn.hidden = false;
      els.userChip.hidden = true;
    }
    // 角色分流：
    // - 坐席（管理员 / 客服专员）进入的是客服工作台，不需要转人工入口
    // - 普通用户才看到会话内的转人工引导
    // 转人工已改为"在会话中表达诉求"，不再有独立按钮，
    // 这里控制的是输入区下方的引导说明。
    const isStaff = !!(authToken && authUser && authUser.is_staff);
    const wbBtn = document.getElementById("workbenchBtn");
    if (wbBtn) wbBtn.hidden = !isStaff;
    const hint = document.getElementById("handoffHint");
    if (hint) hint.hidden = isStaff;
    if (typeof window.onAuthChange === "function") window.onAuthChange(!!authToken);
  }

  // ---------------------------------------------------------------- 面板

  function openAuth(targetScene) {
    if (targetScene) setScene(targetScene);
    els.authOverlay.hidden = false;
    setMsg("");
    // setScene 内部已经把焦点放到对应输入框，这里不再抢焦点
    document.body.style.overflow = "hidden";
  }

  function closeAuth() {
    els.authOverlay.hidden = true;
    document.body.style.overflow = "";
    stopCountdown();
  }

  function setScene(next) {
    scene = next === "register" ? "register" : next === "account" ? "account" : "login";
    // 初始化完成前可能被 i18n 触发（app.js 先于 auth.js 初始化），此时静默跳过
    if (!els.authTabs) return;
    els.authTabs.querySelectorAll(".auth-tab").forEach((btn) => {
      // 未配置内置账号时隐藏"账号登录"入口
      if (btn.dataset.scene === "account" && !accountLoginEnabled) {
        btn.hidden = true;
        return;
      }
      btn.hidden = false;
      btn.classList.toggle("active", btn.dataset.scene === scene);
    });
    const isAccount = scene === "account";
    // 手机号验证码相关字段仅在手机号场景显示
    els.nicknameField.hidden = scene !== "register";
    els.accountNameField.hidden = !isAccount;
    els.accountPasswordField.hidden = !isAccount;
    els.phoneInput.closest(".auth-field").hidden = isAccount;
    els.codeInput.closest(".auth-field").hidden = isAccount;
    els.authTitle.textContent = t(_sceneKey("Title"));
    els.authSub.textContent = t(_sceneKey("Sub"));
    els.authSubmitBtn.textContent = t(_sceneKey("Submit"));
    els.authSubmitBtn.dataset.scene = scene;
    if (isAccount) {
      els.accountNameInput.focus();
    } else {
      els.phoneInput.focus();
    }
  }

  // 各场景对应的主文案键名
  function _sceneKey(suffix) {
    if (scene === "account") return "accountLogin" + suffix;
    if (scene === "register") return "register" + suffix;
    return "login" + suffix;
  }

  // 语言切换后刷新面板文案
  function refreshLabels() {
    if (!els.authTitle) return;
    els.authTitle.textContent = t(_sceneKey("Title"));
    els.authSub.textContent = t(_sceneKey("Sub"));
    els.authSubmitBtn.textContent = t(_sceneKey("Submit"));
    if (!countdownTimer) els.sendCodeBtn.textContent = t("sendCode");
    const btn = els.loginBtn;
    if (btn) btn.textContent = t("loginTitle");
    const out = els.logoutBtn;
    if (out) out.textContent = t("logout");
  }

  // ---------------------------------------------------------------- 验证码

  function startCountdown(seconds) {
    stopCountdown();
    let left = seconds;
    els.sendCodeBtn.disabled = true;
    els.sendCodeBtn.textContent = t("resendIn").replace("{s}", left);
    countdownTimer = setInterval(() => {
      left -= 1;
      if (left <= 0) {
        stopCountdown();
        els.sendCodeBtn.disabled = false;
        els.sendCodeBtn.textContent = t("sendCode");
      } else {
        els.sendCodeBtn.textContent = t("resendIn").replace("{s}", left);
      }
    }, 1000);
  }

  function stopCountdown() {
    if (countdownTimer) clearInterval(countdownTimer);
    countdownTimer = null;
  }

  async function sendCode() {
    const phone = (els.phoneInput.value || "").replace(/\D/g, "");
    if (phone.length !== 11) {
      setMsg(t("phoneInvalid"), "error");
      return;
    }
    els.sendCodeBtn.disabled = true;
    try {
      const resp = await fetch("/api/auth/send-code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone: phone, scene: scene }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        setMsg(data.msg || t("sendCodeFailed"), "error");
        els.sendCodeBtn.disabled = false;
        return;
      }
      setMsg(data.msg || t("sendCodeOk"), "success");
      startCountdown(data.resend_after || 60);
    } catch (e) {
      setMsg(t("netError"), "error");
      els.sendCodeBtn.disabled = false;
    }
  }

  // ---------------------------------------------------------------- 登录 / 注册

  async function submitAuth(event) {
    if (event) event.preventDefault();
    els.authSubmitBtn.disabled = true;
    setMsg(t("submitting"), "");
    try {
      if (scene === "account") {
        await submitAccountLogin();
      } else {
        await submitPhoneAuth();
      }
    } catch (e) {
      setMsg(t("netError"), "error");
    } finally {
      els.authSubmitBtn.disabled = false;
    }
  }

  // 账号密码登录（短信网关接入前的过渡入口）
  async function submitAccountLogin() {
    const username = (els.accountNameInput.value || "").trim();
    const password = els.accountPasswordInput.value || "";
    if (!username || !password) {
      setMsg(t("accountCredentialsRequired"), "error");
      return;
    }
    const resp = await fetch("/api/auth/account-login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: username, password: password }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      setMsg(data.msg || t("accountLoginFailed"), "error");
      return;
    }
    saveAuth(data.token, data.user);
    setMsg(t("loginSuccess"), "success");
    setTimeout(closeAuth, 550);
  }

  // 手机号 + 验证码登录 / 注册
  async function submitPhoneAuth() {
    const phone = (els.phoneInput.value || "").replace(/\D/g, "");
    const code = (els.codeInput.value || "").replace(/\D/g, "");
    if (phone.length !== 11) {
      setMsg(t("phoneInvalid"), "error");
      return;
    }
    if (code.length !== 6) {
      setMsg(t("codeInvalid"), "error");
      return;
    }
    const endpoint = scene === "register" ? "/api/auth/register" : "/api/auth/login";
    const resp = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        phone: phone,
        code: code,
        nickname: (els.nicknameInput.value || "").trim(),
        scene: scene,
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      setMsg(data.msg || t("verifyFailed"), "error");
      return;
    }
    saveAuth(data.token, data.user);
    setMsg(t("loginSuccess"), "success");
    setTimeout(closeAuth, 550);
  }

  async function logout() {
    try {
      await fetch("/api/auth/logout", { method: "POST", headers: authHeaders() });
    } catch (e) { /* 登出失败也要清本地状态 */ }
    saveAuth("", null);
    setMsg(t("loggedOut"), "success");
  }

  // ---------------------------------------------------------------- 状态

  async function refreshMe() {
    try {
      const resp = await fetch("/api/auth/me", { headers: authHeaders() });
      const data = await resp.json().catch(() => ({}));
      if (!data.ok) return;
      authRequired = !!data.auth_required;
      const accountEnabled = !!data.account_login_enabled;
      if (accountEnabled !== accountLoginEnabled) {
        accountLoginEnabled = accountEnabled;
        // 账号登录不可用时，若正处于账号场景则切回手机号登录
        if (!accountLoginEnabled && scene === "account") setScene("login");
        else setScene(scene);
      }
      if (data.authenticated) {
        if (!authToken) return;  // 本地无 token 但服务端认为已登录，忽略
        authUser = data.user || authUser;
        localStorage.setItem(USER_KEY, JSON.stringify(authUser));
        renderUser();
      } else {
        // token 失效
        if (authToken) {
          saveAuth("", null);
          setMsg(t("loginExpired"), "error");
        }
        renderUser();
      }
    } catch (e) { /* 网络异常时保持本地状态 */ }
  }

  // ---------------------------------------------------------------- 初始化

  function init() {
    cacheEls();
    if (!els.authOverlay) return;

    els.loginBtn.addEventListener("click", () => openAuth("login"));
    els.authClose.addEventListener("click", closeAuth);
    els.logoutBtn.addEventListener("click", logout);
    els.sendCodeBtn.addEventListener("click", sendCode);
    els.authForm.addEventListener("submit", submitAuth);

    els.authTabs.querySelectorAll(".auth-tab").forEach((btn) => {
      btn.addEventListener("click", () => setScene(btn.dataset.scene));
    });

    // 只允许输入数字
    [els.phoneInput, els.codeInput].forEach((input) => {
      if (!input) return;
      input.addEventListener("input", () => {
        input.value = input.value.replace(/\D/g, "");
      });
    });

    // 点击遮罩空白处关闭
    els.authOverlay.addEventListener("click", (e) => {
      if (e.target === els.authOverlay) closeAuth();
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !els.authOverlay.hidden) closeAuth();
    });

    setScene("login");
    renderUser();
    refreshMe();
  }

  // 对外暴露
  window.Auth = {
    init: init,
    open: openAuth,
    close: closeAuth,
    logout: logout,
    isLoggedIn: () => !!authToken,
    getUser: () => authUser,
    headers: authHeaders,
    refresh: refreshMe,
    get scene() { return scene; },
    setScene: setScene,
    refreshLabels: refreshLabels,
    requireLogin: () => {
      if (!authToken) {
        openAuth("login");
        return false;
      }
      return true;
    },
  };
})();
