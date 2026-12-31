# -*- coding: utf-8 -*-
"""三个矛盾的端到端回归（用户提出的体验问题）。

覆盖：
  矛盾 1  机器人反复说"无法转接人工 / 请拨打服务热线"——与系统能力自相矛盾
  矛盾 2  人工工单关闭后，用户无法再次提交工单
  矛盾 3  管理端与用户端界面分离；坐席权限能查到会话（不再"看得见工单看不见会话"）

用法：
    .venv/Scripts/python.exe scripts/verify_contradictions.py
    .venv/Scripts/python.exe scripts/verify_contradictions.py --base http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
ADMIN_USER = "huapu_admin"
ADMIN_PASS = "HuaPu@2026"
USER_USER = "huapu_service"
USER_PASS = "HuaPu@2026"
# 坐席账号（role=agent）：控制台的会话/导出接口对坐席开放
AGENT_USER = "huapu_agent"
AGENT_PASS = "HuaPu@2026"

PASSED = 0
FAILED = 0
FAILURES: list[str] = []

# 与系统能力矛盾的措辞，机器人回复里不应出现
CONTRADICT_MARKERS = (
    "无法直接转接", "无法转接", "暂不支持转接", "不支持转接",
    "在线客服无法", "在线渠道暂不支持", "确实无法直接转接",
    "请拨打服务热线", "拨打服务热线", "拨打售后电话",
    "发邮件至", "发送邮件至",
)


def check(name: str, ok: bool, detail: str = "") -> bool:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  OK   {name}")
    else:
        FAILED += 1
        FAILURES.append(f"{name} :: {detail}")
        print(f"  FAIL {name}  {detail}")
    return ok


def api(method: str, path: str, body=None, token: str = "", base: str = "") -> tuple[int, dict]:
    url = (base or BASE) + path
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"_raw": raw[:400]}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"_raw": raw[:400]}
    except Exception as exc:  # noqa: BLE001
        return 0, {"_error": str(exc)}


def login(username: str, password: str, base: str = "") -> str:
    status, data = api("POST", "/api/auth/account-login",
                       {"username": username, "password": password}, base=base)
    if status != 200 or not data.get("ok"):
        raise SystemExit(f"登录失败 {username}: {status} {data}")
    return data.get("token", "")


def chat(token: str, session_id: str, message: str, base: str = "") -> dict:
    status, data = api("POST", "/api/chat",
                       {"session_id": session_id, "message": message,
                        "language": "zh-CN"}, token=token, base=base)
    return data


def hits(text: str) -> list[str]:
    return [m for m in CONTRADICT_MARKERS if m in (text or "")]


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    BASE = args.base.rstrip("/")

    print("=" * 66)
    print("三个矛盾 · 端到端回归")
    print("=" * 66)

    admin_token = login(ADMIN_USER, ADMIN_PASS, BASE)
    user_token = login(USER_USER, USER_PASS, BASE)
    agent_token = login(AGENT_USER, AGENT_PASS, BASE)
    print(f"[账号] admin={ADMIN_USER} user={USER_USER} agent={AGENT_USER}\n")

    sid = "s-contradict-" + str(int(__import__("time").time() * 1000))

    # ------------------------------------------------------------------
    print("── 矛盾 1：转人工诉求时机器人不得说矛盾话术 ──")
    # ------------------------------------------------------------------
    first = chat(user_token, sid, "我要找人工客服")
    reply1 = str(first.get("reply") or first.get("answer") or "")
    bad1 = hits(reply1)
    check("第 1 次表达转人工：无「无法转接 / 请拨打热线」",
          not bad1, f"命中={bad1} 回复={reply1[:120]}")
    check("第 1 次表达转人工：返回了重试引导（机器客服继续服务）",
          bool(first.get("retry")) or bool(first.get("intent_count")),
          f"resp={json.dumps(first, ensure_ascii=False)[:200]}")
    check("第 1 次表达转人工：intent_count = 1",
          int(first.get("intent_count") or 0) == 1,
          f"intent_count={first.get('intent_count')}")

    second = chat(user_token, sid, "转人工")
    reply2 = str(second.get("reply") or second.get("answer") or "")
    bad2 = hits(reply2)
    check("第 2 次表达转人工：无矛盾话术", not bad2, f"命中={bad2} 回复={reply2[:120]}")
    check("第 2 次表达转人工：intent_count = 2",
          int(second.get("intent_count") or 0) == 2,
          f"intent_count={second.get('intent_count')}")

    third = chat(user_token, sid, "我要人工服务，现在就要")
    check("第 3 次表达转人工：成功建单 escalation=True",
          bool(third.get("escalation")),
          f"resp={json.dumps(third, ensure_ascii=False)[:220]}")
    lead_id = int(third.get("lead_id") or 0)
    check("第 3 次表达转人工：返回了工单号", lead_id > 0,
          f"lead_id={lead_id}")

    # ------------------------------------------------------------------
    print("\n── 矛盾 2：工单关闭后用户能再次提交 ──")
    # ------------------------------------------------------------------
    status, cl = api("POST", f"/api/workbench/leads/{lead_id}/close", {},
                     token=admin_token)
    check("管理员关单成功", status == 200 and cl.get("ok"),
          f"status={status} resp={json.dumps(cl, ensure_ascii=False)[:200]}")

    # 关单后第一次再表达：计数应重置为 1（而不是卡在 escalated 永不为 0）
    again1 = chat(user_token, sid, "我还要人工")
    cnt1 = int(again1.get("intent_count") or 0)
    check("关单后再表达：intent_count 重置为 1（不是卡死）",
          cnt1 == 1, f"intent_count={cnt1} resp={json.dumps(again1, ensure_ascii=False)[:200]}")
    check("关单后再表达：未直接建单（仍走机器客服）",
          not again1.get("escalation"),
          f"resp={json.dumps(again1, ensure_ascii=False)[:200]}")
    bad3 = hits(str(again1.get("reply") or again1.get("answer") or ""))
    check("关单后再表达：无矛盾话术", not bad3, f"命中={bad3}")

    again2 = chat(user_token, sid, "找人工")
    check("关单后再表达第 2 次：intent_count = 2",
          int(again2.get("intent_count") or 0) == 2,
          f"intent_count={again2.get('intent_count')}")

    again3 = chat(user_token, sid, "人工客服")
    check("关单后再表达第 3 次：重新建出新工单",
          bool(again3.get("escalation")) and int(again3.get("lead_id") or 0) > 0,
          f"resp={json.dumps(again3, ensure_ascii=False)[:220]}")
    new_lead = int(again3.get("lead_id") or 0)
    check("新工单号与上一张不同", new_lead != lead_id and new_lead > 0,
          f"old={lead_id} new={new_lead}")

    # 同一用户仍只有一张活跃工单
    status, leads = api("GET", "/api/workbench/leads?limit=100", token=admin_token)
    mine = [x for x in (leads.get("leads") or [])
            if x.get("visitor_id") and x.get("status") != "closed"]
    mine_leads = [x for x in mine
                  if str(x.get("visitor_id")) == str(
                      third.get("visitor_id") or "")]
    check("用户仍只有一张活跃工单（不重复建单）",
          len(mine_leads) <= 1,
          f"活跃工单数={len(mine_leads)}")

    # 清理：关掉新工单
    if new_lead:
        api("POST", f"/api/workbench/leads/{new_lead}/close", {}, token=admin_token)

    # ------------------------------------------------------------------
    print("\n── 矛盾 3：管理端与用户端分离 + 坐席会话可见性 ──")
    # ------------------------------------------------------------------
    status, _ = api("GET", "/console.html", base=BASE)
    check("控制台页面 /console.html 可访问", status == 200, f"status={status}")

    status, idx = api("GET", "/", base=BASE)
    check("用户端首页可访问", status == 200, f"status={status}")

    # 坐席权限：坐席也能查会话列表与消息（不再"看得见工单看不见会话"）
    status, sess = api("GET", "/api/workbench/sessions?limit=10", token=agent_token)
    check("坐席权限可查询会话列表", status == 200,
          f"status={status} resp={json.dumps(sess, ensure_ascii=False)[:160]}")

    status, msgs = api("GET", f"/api/workbench/sessions/{sid}/messages",
                       token=agent_token)
    check("坐席权限可读取指定会话消息", status == 200,
          f"status={status} resp={json.dumps(msgs, ensure_ascii=False)[:160]}")

    status, csv = api("GET", "/api/workbench/sessions-export.csv", token=agent_token)
    check("坐席权限可导出会话 CSV", status == 200, f"status={status}")

    # 权限边界：普通客户不得访问工作台会话接口
    status, _ = api("GET", "/api/workbench/sessions?limit=10", token=user_token)
    check("普通客户访问工作台会话接口被拒（403）", status == 403,
          f"status={status}")

    # 控制台与用户端是不同页面（不再是浮层 iframe）
    import urllib.request as _u
    with _u.urlopen(BASE + "/console.html", timeout=20) as resp:
        html = resp.read().decode("utf-8", "replace")
    check("控制台为独立页面（含 cs-nav 视图切换）",
          "cs-nav" in html and "console.js" in html,
          "缺少 cs-nav 或 console.js 引用")
    check("控制台不再以 iframe 浮层嵌入用户端",
          "wbFrame" not in html and "handoffOverlay" not in html,
          "仍存在旧浮层标记")

    # ------------------------------------------------------------------
    print("\n" + "=" * 66)
    print(f"[结果] 通过 {PASSED} 项，失败 {FAILED} 项")
    if FAILURES:
        print("失败明细：")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 66)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
