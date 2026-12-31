// 华谱科仪智能客服 · 客服控制台入口
//
// 管理端与用户端是**两个独立应用**，不是同一个页面的两个浮层：
//   - 用户端 /          面向客户：产品展示 + 对话
//   - 控制台 /console   面向坐席：工单队列 + 实时会话 + 历史会话 + 设置
//
// 之前工作台是 iframe 浮层叠在用户页面上，管理员一进来先看到 3D 产品矩阵
// 和客户视角界面，既割裂又让坐席像在用客户界面；浏览器后退也退不出。
// 现在改成独立路由：点按钮直接跳 /console，登录态靠同源 localStorage 共享，
// 不需要二次登录，地址栏也可直接收藏/分享给同事。
(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);

    function currentToken() {
        return localStorage.getItem("huapu_auth_token") || "";
    }

    function isStaff() {
        try {
            const u = JSON.parse(localStorage.getItem("huapu_auth_user") || "null");
            return !!(u && u.is_staff);
        } catch (e) {
            return false;
        }
    }

    function open() {
        // 同源跳转：token 已经存在 localStorage，控制台直接复用，无需再登录
        window.location.href = "/console.html";
    }

    function init() {
        const btn = $("workbenchBtn");
        if (!btn) return;
        btn.addEventListener("click", () => {
            if (!isStaff()) return;
            open();
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    window.WorkbenchLaunch = { open };
})();
