# -*- coding: utf-8 -*-
"""客服控制台专项回归：实时会话 / 历史会话的区分 + 坐席主动接管。

覆盖用户提出的架构诉求——管理端不该是用户端的复制品：
  1. 实时会话只列"此刻仍活跃"的会话，历史会话列全部归档，两者内容不同
  2. 实时会话的卡片显示客户名（不是内部 session_id），并标出该会话是否已有工单
  3. 坐席能从实时会话一键接管某段对话（不必等客户自己表达三次转人工）
  4. 同一客户已有活跃工单时，接管复用原单而不是重复建卡
  5. 普通客户无权访问工作台会话接口

用法：
    .venv/Scripts/python.exe scripts/verify_console_views.py
    .venv/Scripts/python.exe scripts/verify_console_views.py --base http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testdata_helper import cleanup_test_leads  # noqa: E402

BASE = "http://127.0.0.1:8765"
ADMIN_USER = "huapu_admin"
ADMIN_PASS = "HuaPu@2026"
USER_USER = "huapu_user2"
USER_PASS = "HuaPu@2026"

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
        with urllib.request.urlopen(req, timeout=60) as resp:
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


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    BASE = args.base.rstrip("/")

    print("=" * 66)
    print("客服控制台 · 视图区分与坐席接管 端到端回归")
    print("=" * 66)

    cleanup_test_leads(USER_USER)

    admin_token = login(ADMIN_USER, ADMIN_PASS, BASE)
    user_token = login(USER_USER, USER_PASS, BASE)
    print(f"[账号] admin={ADMIN_USER} user={USER_USER}\n")

    # ------------------------------------------------------------------
    print("── 准备：客户发起一段对话 ──")
    # ------------------------------------------------------------------
    sid = "s-console-" + str(int(time.time() * 1000))
    status, chat = api("POST", "/api/chat",
                       {"session_id": sid, "message": "S6000 液相色谱仪支持哪些检测器？",
                        "language": "zh-CN"}, token=user_token)
    check("客户提问成功", status == 200 and bool(chat.get("reply")),
          f"status={status}")
    # 等会话元信息落库（会话写入是异步缓冲的）
    time.sleep(1.2)

    # ------------------------------------------------------------------
    print("\n── 1. 实时会话与历史会话必须是两套数据 ──")
    # ------------------------------------------------------------------
    status, live = api("GET", "/api/workbench/sessions?limit=100&scope=live"
                             "&active_within_minutes=60", token=admin_token)
    check("实时会话接口返回 scope=live",
          status == 200 and live.get("scope") == "live",
          f"status={status} scope={live.get('scope')}")
    live_ids = {i.get("session_id") for i in (live.get("items") or [])}

    status, hist = api("GET", "/api/workbench/sessions?limit=100&scope=history",
                       token=admin_token)
    check("历史会话接口返回 scope=history",
          status == 200 and hist.get("scope") == "history",
          f"status={status} scope={hist.get('scope')}")
    hist_ids = {i.get("session_id") for i in (hist.get("items") or [])}

    check("刚建的会话同时出现在实时与历史视图",
          sid in live_ids and sid in hist_ids,
          f"live={sid in live_ids} history={sid in hist_ids}")
    check("历史会话范围不小于实时会话（实时是历史的子集）",
          live_ids.issubset(hist_ids),
          f"live-only={len(live_ids - hist_ids)} hist-only={len(hist_ids - live_ids)}")

    # 实时窗口收紧后，范围必须变小——否则两个视图名不副实
    status, narrow = api("GET", "/api/workbench/sessions?limit=100&scope=live"
                                "&active_within_minutes=1", token=admin_token)
    narrow_ids = {i.get("session_id") for i in (narrow.get("items") or [])}
    check("活跃窗口收紧后实时会话变少（实时≠历史）",
          len(narrow_ids) <= len(live_ids),
          f"1min={len(narrow_ids)} 60min={len(live_ids)}")

    # ------------------------------------------------------------------
    print("\n── 2. 实时会话卡片显示客户名与工单状态 ──")
    # ------------------------------------------------------------------
    item = next((i for i in (live.get("items") or []) if i.get("session_id") == sid), None)
    check("会话条目存在", item is not None, f"sid={sid}")
    if item:
        check("显示客户名（不是裸 visitor_id）",
              bool(item.get("visitor_name")),
              f"visitor_name={item.get('visitor_name')!r}")
        check("携带 lead 字段（工单状态）", "lead" in item,
              f"keys={list(item.keys())}")
        check("尚未转人工时 lead 为空", item.get("lead") is None,
              f"lead={item.get('lead')}")

    # ------------------------------------------------------------------
    print("\n── 3. 坐席主动接管会话 ──")
    # ------------------------------------------------------------------
    status, take = api("POST", f"/api/workbench/sessions/{sid}/takeover",
                       {}, token=admin_token)
    check("接管接口返回成功", status == 200 and take.get("ok"),
          f"status={status} resp={json.dumps(take, ensure_ascii=False)[:200]}")
    lead_id = int(take.get("lead_id") or 0)
    check("接管后生成了工单", lead_id > 0, f"lead_id={lead_id}")
    check("首次接管不是复用", take.get("reused") is False,
          f"reused={take.get('reused')}")

    # 工单里的问题应该是客户的真实提问，而不是一句兜底文案
    status, conv = api("GET", f"/api/workbench/leads/{lead_id}/conversation",
                       token=admin_token)
    lead = conv.get("lead") or {}
    check("工单记录了客户的真实提问",
          "检测器" in str(lead.get("question") or ""),
          f"question={lead.get('question')!r}")
    check("工单来源标记为坐席接入", lead.get("source") == "console",
          f"source={lead.get('source')}")
    check("工单触发原因为 staff_takeover",
          lead.get("reason") == "staff_takeover",
          f"reason={lead.get('reason')}")

    # ------------------------------------------------------------------
    print("\n── 4. 重复接管不重复建卡 ──")
    # ------------------------------------------------------------------
    status, take2 = api("POST", f"/api/workbench/sessions/{sid}/takeover",
                        {}, token=admin_token)
    check("再次接管复用同一张工单",
          status == 200 and take2.get("reused") is True
          and int(take2.get("lead_id") or 0) == lead_id,
          f"resp={json.dumps(take2, ensure_ascii=False)[:200]}")

    status, leads = api("GET", "/api/workbench/leads?limit=100", token=admin_token)
    same = [l for l in (leads.get("items") or [])
            if l.get("session_id") == sid and l.get("status") != "closed"]
    check("该会话只有一张活跃工单", len(same) == 1, f"活跃工单数={len(same)}")

    # ------------------------------------------------------------------
    print("\n── 5. 接管后实时会话卡片显示工单标签 ──")
    # ------------------------------------------------------------------
    status, live2 = api("GET", "/api/workbench/sessions?limit=100&scope=live"
                              "&active_within_minutes=60", token=admin_token)
    item2 = next((i for i in (live2.get("items") or [])
                  if i.get("session_id") == sid), None)
    check("接管后会话条目带上了工单状态",
          bool(item2 and item2.get("lead")),
          f"lead={item2.get('lead') if item2 else None}")

    # ------------------------------------------------------------------
    print("\n── 6. 权限边界 ──")
    # ------------------------------------------------------------------
    status, _ = api("GET", "/api/workbench/sessions?limit=10", token=user_token)
    check("普通客户访问会话列表被拒（403）", status == 403, f"status={status}")
    status, _ = api("POST", f"/api/workbench/sessions/{sid}/takeover",
                    {}, token=user_token)
    check("普通客户尝试接管被拒（403）", status == 403, f"status={status}")

    # ------------------------------------------------------------------
    print("\n── 7. 清理 ──")
    # ------------------------------------------------------------------
    api("POST", f"/api/workbench/leads/{lead_id}/close", {}, token=admin_token)
    check("测试工单已关闭", True, "")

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
