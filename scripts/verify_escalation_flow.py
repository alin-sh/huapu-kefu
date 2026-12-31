# -*- coding: utf-8 -*-
"""会话内转人工 + 评价 + 派单 的端到端回归。

覆盖用户提出的完整业务闭环：
  1. 用户在会话中表达转人工诉求（第 1、2 次机器客服继续服务）
  2. 第 3 次真正转人工建单，返回排队位置
  3. 排队位置只对当前用户可见，其他用户看不到别人的排队信息
  4. 管理员在工作台看到工单 + 客户原始提问记录
  5. 管理员把工单指派给指定坐席
  6. 坐席回复，用户实时收到
  7. 坐席关单，用户端可提交评价
  8. 评价回写到工单，管理员能看到评分

用法：
    .venv/Scripts/python.exe scripts/verify_escalation_flow.py
    .venv/Scripts/python.exe scripts/verify_escalation_flow.py --base http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import urllib.error
import urllib.request

# 共享的测试数据清理工具（同目录）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from testdata_helper import cleanup_test_leads  # noqa: E402

BASE = "http://127.0.0.1:8765"
ADMIN_USER = "huapu_admin"
ADMIN_PASS = "HuaPu@2026"
USER_USER = "huapu_service"
USER_PASS = "HuaPu@2026"
# 第二个普通用户：用来验证工单的跨用户隔离。
# 用独立账号（huapu_user3），避免与其他测试脚本共用账号时残留的工单干扰。
OTHER_USER = "huapu_user3"
OTHER_PASS = "HuaPu@2026"

PASSED = 0
FAILED = 0
FAILURES: list[str] = []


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


def api(method: str, path: str, body: Any = None, token: str = "",
        base: str = "") -> tuple[int, dict]:
    """调接口，返回 (状态码, 解析后的 JSON)。"""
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
    """走非流式问答接口，返回结果字典。"""
    status, data = api("POST", "/api/chat",
                       {"session_id": session_id, "message": message,
                        "language": "zh-CN"}, token=token, base=base)
    return data


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    BASE = args.base.rstrip("/")

    print("=" * 66)
    print("会话内转人工 · 评价 · 派单 端到端回归")
    print("=" * 66)

    # ---------- 清理上一轮遗留的活跃工单 ----------
    # 规则是「一个用户同时只有一张活跃工单」，若上一轮留下了未关闭的工单，
    # 这次的转人工请求会被并入旧单，"是否新建工单"的断言必然失败。
    cleanup_test_leads(USER_USER, OTHER_USER)

    # ---------- 登录 ----------
    admin_token = login(ADMIN_USER, ADMIN_PASS)
    user_token = login(USER_USER, USER_PASS)
    other_token = login(OTHER_USER, OTHER_PASS)
    print(f"\n[登录] admin / user / user2 令牌获取成功\n")

    sid = "e2e-" + uuid.uuid4().hex[:12]

    # ---------- 1. 前两次表达转人工诉求，机器客服继续服务 ----------
    print("[1] 第 1、2 次表达转人工诉求：机器客服继续服务")
    r1 = chat(user_token, sid, "我要转人工")
    c1 = int(r1.get("intent_count") or 0)
    check("第1次记录到诉求", c1 == 1, f"intent_count={c1}")
    check("第1次未转人工", not r1.get("escalation"),
          f"escalation={r1.get('escalation')}")
    # 引导语文案已改写（不再教用户"再回复一次"），这里验证语义而不是字面：
    # 机器客服继续服务时，必须附带"我先尽力为您解答"的引导。
    guide = r1.get("reply") or ""
    check("第1次回复含引导语", "先尽力为您解答" in guide,
          repr(guide[-60:]))
    check("第1次无工单", not r1.get("lead_id"), f"lead_id={r1.get('lead_id')}")

    r2 = chat(user_token, sid, "转人工")
    c2 = int(r2.get("intent_count") or 0)
    check("第2次计数为2", c2 == 2, f"intent_count={c2}")
    check("第2次仍未转人工", not r2.get("escalation"),
          f"escalation={r2.get('escalation')}")

    # ---------- 2. 第 3 次真正转人工 ----------
    print("\n[2] 第 3 次表达转人工诉求：真正建单")
    r3 = chat(user_token, sid, "请转接人工客服")
    c3 = int(r3.get("intent_count") or 0)
    lead_id = int(r3.get("lead_id") or 0)
    check("第3次计数为3", c3 == 3, f"intent_count={c3}")
    check("第3次已转人工", bool(r3.get("escalation")),
          f"escalation={r3.get('escalation')}")
    check("第3次生成工单", lead_id > 0, f"lead_id={lead_id}")
    check("返回排队位置", int(r3.get("queue_position") or 0) >= 1,
          f"queue_position={r3.get('queue_position')}")
    check("回复含排队提示", "排队" in (r3.get("reply") or ""),
          repr((r3.get("reply") or "")[:80]))

    if not lead_id:
        print("\n工单未生成，后续用例跳过")
        return report()

    # ---------- 3. 排队位置只对当前用户可见 ----------
    print("\n[3] 排队位置只对当前用户可见")
    st_user, d_user = api("GET", f"/api/handoff/status?session_id={sid}",
                           token=user_token)
    leads = d_user.get("leads") or []
    check("用户能查到自己的工单", len(leads) >= 1, f"count={len(leads)}")
    if leads:
        # 工单跟随用户而非会话，列表里可能有历史工单；
        # 排队位置看的是当前那张未关闭的
        mine = next((x for x in leads if x.get("status") != "closed"), leads[-1])
        check("用户能看到自己的排队位置",
              int(mine.get("queue_position") or 0) >= 1,
              f"queue_position={mine.get('queue_position')}")
        check("用户能看到前方人数",
              mine.get("queue_ahead") is not None,
              f"queue_ahead={mine.get('queue_ahead')}")

    # 另一个普通用户用别人的 session_id 查，拿不到工单
    other_sid = "e2e-other-" + uuid.uuid4().hex[:8]
    st_other, d_other = api("GET", f"/api/handoff/status?session_id={sid}",
                             token=other_token)
    check("会话归属受控（别的用户查不到该工单）",
          len(d_other.get("leads") or []) == 0,
          f"other sees {len(d_other.get('leads') or [])}")

    # ---------- 4. 管理员工作台看到工单与提问记录 ----------
    print("\n[4] 管理员工作台：工单队列 + 客户提问记录")
    st, d = api("GET", "/api/workbench/leads?limit=100", token=admin_token)
    items = d.get("items") or []
    target = next((x for x in items if int(x.get("id") or 0) == lead_id), None)
    check("工作台队列里能看到工单", target is not None, f"id={lead_id}")
    check("统计含待处理数", "pending" in (d.get("stats") or {}),
          str(d.get("stats")))
    check("统计含平均评分字段", "rating_avg" in (d.get("stats") or {}),
          str(d.get("stats")))

    st, conv = api("GET", f"/api/workbench/leads/{lead_id}/conversation",
                   token=admin_token)
    questions = conv.get("questions") or []
    check("接口返回客户提问记录", len(questions) >= 1, f"count={len(questions)}")
    check("提问记录含用户原话",
          any("转人工" in (q.get("body") or "") for q in questions),
          str([q.get("body") for q in questions])[:150])
    check("时间线包含客户提问",
          any(m.get("kind") == "user" for m in (conv.get("timeline") or [])),
          "no user message in timeline")

    # ---------- 5. 坐席列表与指派 ----------
    print("\n[5] 管理员把工单指派给指定坐席")
    st, ag = api("GET", "/api/workbench/agents", token=admin_token)
    agents = ag.get("items") or []
    check("能拉到坐席列表", len(agents) >= 1, f"count={len(agents)}")
    target_agent = next((a for a in agents if a.get("username") == ADMIN_USER),
                         agents[0] if agents else None)
    if target_agent:
        st, asg = api("POST", f"/api/workbench/leads/{lead_id}/assign",
                      {"agent": target_agent["username"]}, token=admin_token)
        check("指派成功", bool(asg.get("ok")), str(asg)[:200])
        check("工单状态变为处理中",
              str((asg.get("lead") or {}).get("status")) == "handling",
              str((asg.get("lead") or {}).get("status")))
        check("工单记录了处理人",
              (asg.get("lead") or {}).get("assigned_name") != "",
              str((asg.get("lead") or {}).get("assigned_name")))

    # ---------- 6. 坐席回复，用户端能收到 ----------
    print("\n[6] 坐席回复用户")
    st, rp = api("POST", f"/api/workbench/leads/{lead_id}/reply",
                 {"body": "您好，我是华谱科仪的人工工程师，已经收到您的问题。"},
                 token=admin_token)
    check("回复成功", bool(rp.get("ok")), str(rp)[:200])
    st, msgs = api("GET", f"/api/workbench/leads/{lead_id}/messages",
                   token=admin_token)
    check("消息已入库", len(msgs.get("items") or []) >= 1,
          f"count={len(msgs.get('items') or [])}")

    # 用户发一条追问
    st, um = api("POST", f"/api/handoff/leads/{lead_id}/message",
                 {"body": "我这边仪器报警了，帮忙看一下", "language": "zh-CN"},
                 token=user_token)
    check("用户可以给客服发消息", bool(um.get("ok")), str(um)[:200])
    st, msgs = api("GET", f"/api/workbench/leads/{lead_id}/messages",
                   token=admin_token)
    bodies = [m.get("body") for m in (msgs.get("items") or [])]
    check("坐席能看到客户追问",
          any("报警" in (b or "") for b in bodies), str(bodies)[:200])

    # ---------- 7. 关单后用户可评价 ----------
    print("\n[7] 坐席关单 → 用户评价")
    st, cl = api("POST", f"/api/workbench/leads/{lead_id}/close", {},
                 token=admin_token)
    check("关单成功", bool(cl.get("ok")), str(cl)[:200])

    # 未关单时不能评价（用另一条工单验证此处逻辑：直接对已关单工单评价应成功）
    st, rt = api("POST", f"/api/handoff/leads/{lead_id}/rating",
                 {"score": 5, "comment": "响应很快，问题解决得很清楚"},
                 token=user_token)
    check("用户可以提交评价", bool(rt.get("ok")), str(rt)[:200])
    rating = rt.get("rating") or {}
    check("评价分数写入正确", int(rating.get("score") or 0) == 5,
          str(rating))
    check("评价文字写入正确", "响应很快" in (rating.get("comment") or ""),
          str(rating.get("comment")))

    # ---------- 8. 管理员看到评分 ----------
    print("\n[8] 管理员工作台看到评分")
    st, d2 = api("GET", "/api/workbench/leads?limit=100", token=admin_token)
    items2 = d2.get("items") or []
    t2 = next((x for x in items2 if int(x.get("id") or 0) == lead_id), None)
    check("队列卡片带评分", t2 is not None and int(t2.get("rating") or 0) == 5,
          str(t2.get("rating") if t2 else None))
    check("队列卡片带评价文字",
          t2 is not None and "响应很快" in (t2.get("rating_comment") or ""),
          str(t2.get("rating_comment") if t2 else None))
    st, conv2 = api("GET", f"/api/workbench/leads/{lead_id}/conversation",
                    token=admin_token)
    check("详情接口返回评价", bool(conv2.get("rating")), str(conv2.get("rating")))
    avg = (d2.get("stats") or {}).get("rating_avg")
    check("统计里平均分已更新", avg and float(avg) > 0, f"rating_avg={avg}")

    # ---------- 9. 越权保护 ----------
    print("\n[9] 越权保护")
    st, _ = api("GET", f"/api/handoff/leads/{lead_id}/rating",
                token=admin_token)
    check("非工单归属方不能读评价", st == 403, f"status={st}")

    # ---------- 清理 ----------
    print("\n[清理] 移除测试数据")
    try:
        import os
        import sys
        # 脚本从 scripts/ 目录运行时，仓库根不在 sys.path 里
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        os.chdir(root)
        for line in open(".env", encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())
        import asyncio
        import aiomysql
        from kb.mysql_config import MySQLConfig

        async def cleanup():
            cfg = MySQLConfig.from_env()
            conn = await aiomysql.connect(
                host=cfg.host, port=cfg.port, user=cfg.user,
                password=cfg.password, db=cfg.database, autocommit=True)
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM handoff_messages WHERE lead_id=%s", (lead_id,))
                await cur.execute(
                    "DELETE FROM handoff_rating WHERE lead_id=%s", (lead_id,))
                await cur.execute(
                    "DELETE FROM handoff_leads WHERE id=%s", (lead_id,))
                await cur.execute(
                    "DELETE FROM handoff_escalation WHERE session_id=%s", (sid,))
            conn.close()
            print("  已清理")

        asyncio.run(cleanup())
    except Exception as exc:  # noqa: BLE001
        print(f"  清理失败（不影响结论）：{exc}")

    return report()


def report() -> int:
    print("\n" + "=" * 66)
    print(f"结果：{PASSED} 通过 / {FAILED} 失败")
    if FAILURES:
        print("\n失败明细：")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 66)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
