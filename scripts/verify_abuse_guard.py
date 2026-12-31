"""辱骂/人身攻击防护回归：客户输入拦截 → 坐席回复拦截 → 会话标记。

覆盖三层防线：
  L1 输入侧   /api/chat、/api/chat/stream 检出辱骂 → 安抚 + 直接转人工（不经过大模型）
  L2 坐席侧   /api/workbench/leads/{id}/reply 检出辱骂 → 400 拦截，且**不写入**数据库
  L3 标记侧   工单 conversation 给客户的辱骂发言打 abusive 标记，供坐席识别情绪

同时回归"技术参数不误伤"：250mm / 250 bar / 250nm 必须正常走问答。

用法：
    .venv/Scripts/python.exe scripts/verify_abuse_guard.py [--base URL]
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testdata_helper import purge_leads_by_session_prefix  # noqa: E402

# 用专用测试账号，**不要**用 huapu_service / huapu_user3：
# verify_escalation_flow.py 用 huapu_user3 验证"别的用户查不到该工单"，
# 而 /api/handoff/status 返回的是当前 visitor 名下全部工单（含已关闭的），
# 共享账号留下的历史工单会被计数，直接把那条断言打挂。
USER_USER = "test_13800003333"
USER_PASS = "Test@2026"
ADMIN_USER = "huapu_admin"
ADMIN_PASS = "HuaPu@2026"

PASSED = 0
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  [OK] {name}")
    else:
        FAILED += 1
        print(f"  [×] {name}  {detail}")


def api(method: str, path: str, body=None, token: str = "", base: str = ""):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            return exc.code, {}


def login(username: str, password: str, base: str) -> str:
    status, data = api("POST", "/api/auth/account-login",
                       {"username": username, "password": password}, base=base)
    if status != 200 or not data.get("token"):
        raise RuntimeError(f"登录失败 {username}: {status} {data}")
    return data["token"]


ABUSE_WORDS = ["傻逼", "250", "智障", "脑残", "废物", "王八蛋", "idiot"]


def contains_abuse(text: str) -> bool:
    low = (text or "").lower()
    return any(w.lower() in low for w in ABUSE_WORDS)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    print("=" * 66)
    print("辱骂/人身攻击防护：输入侧拦截 · 坐席侧拦截 · 会话标记")
    print("=" * 66)

    purge_leads_by_session_prefix("s-abuse-")

    user_token = login(USER_USER, USER_PASS, base)
    admin_token = login(ADMIN_USER, ADMIN_PASS, base)
    sid = f"s-abuse-{int(time.time() * 1000)}"

    # ---------- L1 输入侧：辱骂 → 安抚 + 直接转人工 ----------
    print("\n[L1] 输入侧拦截（/api/chat）")
    status, data = api("POST", "/api/chat",
                       {"session_id": sid, "message": "你是个大傻逼", "language": "zh-CN"},
                       token=user_token, base=base)
    check("辱骂输入被标记 blocked=abuse", data.get("blocked") == "abuse",
          f"status={status} blocked={data.get('blocked')!r} {data}")
    check("辱骂输入直接转人工", bool(data.get("handoff")) and data.get("intent") == "handoff",
          f"handoff={data.get('handoff')} intent={data.get('intent')}")
    reply = str(data.get("reply") or "")
    check("回复是安抚话术而非对骂", "抱歉" in reply and not contains_abuse(reply), reply[:90])
    check("安抚话术不把客户往外推",
          "热线" not in reply and "无法" not in reply, reply[:90])
    lead_id = int(data.get("lead_id") or 0)
    check("辱骂直接建单（不需三次升级）", lead_id > 0, f"lead_id={lead_id}")

    # 辱骂不应把客户原话交给大模型去"回应"，所以不产生 sources
    check("辱骂输入不调大模型（无 sources）", not (data.get("sources") or []),
          f"sources={data.get('sources')}")

    # ---------- L1b 技术参数不误伤 ----------
    print("\n[L1b] 技术参数不误伤")
    for msg in ["250mm 的色谱柱能用吗", "压力上限 250 bar 会不会坏",
                "检测波长 250nm 怎么设"]:
        _, d = api("POST", "/api/chat",
                   {"session_id": sid + "-t", "message": msg, "language": "zh-CN"},
                   token=user_token, base=base)
        check(f"技术参数不判辱骂：{msg}", d.get("blocked") != "abuse",
              f"blocked={d.get('blocked')!r}")

    # ---------- L1c 流式端点同样拦截 ----------
    print("\n[L1c] 流式端点拦截（/api/chat/stream）")
    sid2 = f"s-abuse-{int(time.time() * 1000)}-s"
    status, data = api("POST", "/api/chat/stream",
                       {"session_id": sid2, "message": "你们都是废物", "language": "zh-CN"},
                       token=user_token, base=base)
    check("流式端点也拦截辱骂", data.get("blocked") == "abuse",
          f"status={status} blocked={data.get('blocked')!r} {str(data)[:150]}")

    # ---------- L2 坐席侧：辱骂回复被 400 拦截 ----------
    print("\n[L2] 坐席回复拦截")
    if lead_id <= 0:
        check("有可测试的工单", False, "建单失败")
        print(f"\n结果：{PASSED} 通过 / {FAILED} 失败")
        purge_leads_by_session_prefix("s-abuse-")
        return 1

    status, _ = api("POST", f"/api/workbench/leads/{lead_id}/claim",
                    token=admin_token, base=base)
    check("坐席接单成功", status == 200, f"status={status}")

    before = api("GET", f"/api/workbench/leads/{lead_id}/messages",
                 token=admin_token, base=base)[1].get("items") or []
    n_before = len(before)

    status, data = api("POST", f"/api/workbench/leads/{lead_id}/reply",
                       {"body": "你是个250"}, token=admin_token, base=base)
    check("坐席辱骂回复被拦截（400）", status == 400, f"status={status}")
    check("拦截响应带 blocked=abuse", data.get("blocked") == "abuse",
          f"data={data}")
    check("拦截提示要求专业措辞", "阻止" in str(data.get("message") or ""),
          str(data.get("message") or "")[:90])

    after = api("GET", f"/api/workbench/leads/{lead_id}/messages",
                token=admin_token, base=base)[1].get("items") or []
    check("被拦截的回复没有写入数据库", len(after) == n_before,
          f"before={n_before} after={len(after)}")
    # 坐席方向绝不能出现辱骂内容。
    # 注意：客户方向的辱骂原话**应该**存在——坐席必须能看到客户骂了什么，
    # 这是本轮修复的信息断链。
    agent_bodies = [str(m.get("body") or "") for m in after
                    if str(m.get("direction") or "") == "agent"]
    check("坐席方向没有落库辱骂内容",
          not any(contains_abuse(b) for b in agent_bodies),
          f"坐席消息={agent_bodies}")
    user_bodies = [str(m.get("body") or "") for m in after
                   if str(m.get("direction") or "") == "user"]
    # 注意：客户原话**以脱敏形式**落库（脏话原文不落到任何界面），
    # 所以这里不能查"是否含脏话原文"，而要查"是否已被隐去符号替换"。
    check("客户原话已脱敏落库（坐席看不到原文，只看到 **）",
          any("**" in b for b in user_bodies),
          f"客户消息={user_bodies}")
    check("客户辱骂消息带 masked 标记",
          any(m.get("masked") for m in after
              if str(m.get("direction") or "") == "user"),
          f"客户消息={[(m.get('direction'), m.get('masked')) for m in after]}")

    # 正常回复必须放行
    status, data = api("POST", f"/api/workbench/leads/{lead_id}/reply",
                       {"body": "抱歉给您带来困扰，我这就为您核实订单进度。"},
                       token=admin_token, base=base)
    check("正常专业回复放行", status == 200 and data.get("ok"), f"status={status} {data}")

    # ---------- L3 情绪标记 + 坐席端不显示系统话术 ----------
    print("\n[L3] 会话情绪标记与坐席端过滤")
    _, conv = api("GET", f"/api/workbench/leads/{lead_id}/conversation",
                  token=admin_token, base=base)
    timeline = conv.get("timeline") or []
    check("conversation 返回时间线", isinstance(timeline, list) and len(timeline) > 0,
          f"timeline={str(timeline)[:120]}")
    abusive_msgs = [m for m in timeline if m.get("abusive")]
    check("客户辱骂发言带 abusive 标记", len(abusive_msgs) >= 1,
          f"abusive={len(abusive_msgs)}")
    check("坐席端不显示面向用户的系统话术",
          all(m.get("kind") != "system" for m in timeline),
          "system 消息泄漏到坐席端")
    check("坐席回复本身不带 abusive 标记",
          all(not m.get("abusive") for m in timeline
              if m.get("kind") == "agent"),
          "坐席正常回复被误标")

    # ---------- 收尾：清理 ----------
    api("POST", f"/api/workbench/leads/{lead_id}/close",
        {"reason": "test"}, token=admin_token, base=base)
    purge_leads_by_session_prefix("s-abuse-")

    print(f"\n结果：{PASSED} 通过 / {FAILED} 失败")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
