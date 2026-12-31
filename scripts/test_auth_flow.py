# -*- coding: utf-8 -*-
"""手机号登录 / 注册 全链路验证。

覆盖：未登录拦截、验证码发送、错误验证码、注册、登录、登录后问答、
登出失效、验证码重发限流、非法手机号。

用法：
    uv run python scripts/test_auth_flow.py --base http://127.0.0.1:8766
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

PASS, FAIL = "√", "×"
_results: list[tuple[bool, str]] = []


def check(cond: bool, name: str, detail: str = "") -> None:
    _results.append((bool(cond), name))
    print(f"  [{PASS if cond else FAIL}] {name}" + (f" — {detail}" if detail else ""))


def post(url: str, payload: dict, token: str = "") -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore")
        try:
            return exc.code, json.loads(body or "{}")
        except ValueError:
            return exc.code, {"raw": body}


def get(url: str, token: str = "") -> tuple[int, dict]:
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore")
        try:
            return exc.code, json.loads(body or "{}")
        except ValueError:
            return exc.code, {"raw": body}


def read_code_from_log(phone: str) -> str:
    """从 logs/sms.log 里读出刚下发的验证码（console 模式）。"""
    log = PROJECT_ROOT / "logs" / "sms.log"
    if not log.exists():
        return ""
    code = ""
    for line in log.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 4 and parts[1] == phone:
            code = parts[3].strip()
    return code


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8766")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    phone = "138" + str(int(time.time()))[-8:]

    print("\nT1 未登录时禁止咨询")
    st, body = post(f"{base}/api/chat", {"session_id": "s-test", "message": "你好"})
    check(st == 401, "同步问答接口拒绝未登录", f"HTTP {st}")
    st, body = post(f"{base}/api/chat/stream", {"session_id": "s-test", "message": "你好"})
    check(st == 401, "流式问答接口拒绝未登录", f"HTTP {st}")
    st, body = get(f"{base}/api/auth/me")
    check(st == 200 and body.get("authenticated") is False, "登录状态查询可用")
    check(body.get("auth_required") is True, "服务端声明必须登录")

    print("\nT2 发送验证码")
    st, body = post(f"{base}/api/auth/send-code", {"phone": "123", "scene": "login"})
    check(st == 400, "非法手机号被拒绝", f"HTTP {st}")
    st, body = post(f"{base}/api/auth/send-code", {"phone": phone, "scene": "login"})
    check(st == 200 and body.get("ok") is True, "验证码发送成功", body.get("msg", "")[:40])
    check(body.get("phone_masked") == phone[:3] + "****" + phone[-4:], "返回脱敏手机号",
          body.get("phone_masked", ""))
    code = read_code_from_log(phone)
    check(len(code) == 6 and code.isdigit(), "服务端日志中取到验证码", code)
    st, body = post(f"{base}/api/auth/send-code", {"phone": phone, "scene": "login"})
    check(st == 429, "60 秒内重复发送被限流", f"HTTP {st}")

    print("\nT3 验证码校验")
    st, body = post(f"{base}/api/auth/login", {"phone": phone, "code": "000000"})
    check(st == 400, "错误验证码被拒绝", f"HTTP {st}")
    st, body = post(f"{base}/api/auth/login", {"phone": phone, "code": "12"})
    check(st == 400, "非 6 位验证码被拒绝", f"HTTP {st}")

    print("\nT4 注册（首次验证自动建号）")
    st, body = post(f"{base}/api/auth/register", {"phone": phone, "code": code,
                                                  "nickname": "测试用户", "scene": "register"})
    check(st == 200 and body.get("ok") is True, "注册成功", body.get("msg", "")[:40])
    token = body.get("token", "")
    check(bool(token), "返回登录 token")
    check(body.get("user", {}).get("is_new") is True, "标记为新注册用户")
    check(body.get("user", {}).get("phone_masked", "").find("*") > 0, "用户信息已脱敏")
    st, body = post(f"{base}/api/auth/register", {"phone": phone, "code": code,
                                                  "nickname": "", "scene": "register"})
    check(st == 400, "同一验证码不能重复使用", f"HTTP {st}")

    print("\nT5 登录态生效")
    st, body = get(f"{base}/api/auth/me", token)
    check(st == 200 and body.get("authenticated") is True, "token 可换取登录态")
    check(body.get("user", {}).get("phone_masked", "").find("*") > 0, "当前用户手机号脱敏")
    st, body = post(f"{base}/api/chat", {"session_id": "s-auth", "message": "华谱科仪服务热线是多少？"},
                    token)
    check(st == 200 and bool(body.get("reply")), "登录后问答可用", (body.get("reply") or "")[:36])
    st, body = post(f"{base}/api/chat", {"session_id": "s-auth", "message": "你好"}, "bad-token")
    check(st == 401, "无效 token 被拒绝", f"HTTP {st}")

    print("\nT6 登出后失效")
    st, body = post(f"{base}/api/auth/logout", {}, token)
    check(st == 200 and body.get("ok") is True, "登出成功")
    st, body = post(f"{base}/api/chat", {"session_id": "s-auth", "message": "你好"}, token)
    check(st == 401, "登出后 token 失效", f"HTTP {st}")

    print("\n" + "=" * 52)
    passed = sum(1 for ok, _ in _results if ok)
    total = len(_results)
    print(f"通过 {passed}/{total} 项")
    if passed < total:
        print("未通过：")
        for ok, name in _results:
            if not ok:
                print(f"  - {name}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
