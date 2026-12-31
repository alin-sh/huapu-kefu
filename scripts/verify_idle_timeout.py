"""人工工单空闲超时回归：提醒 → 自动关单 → 升级状态重置。

默认打 8765（生产阈值 40/60 秒）。快速验证可起一个短阈值实例：
    HANDOFF_IDLE_WARN_SECONDS=4 HANDOFF_IDLE_CLOSE_SECONDS=8 \
    HANDOFF_IDLE_TICK_SECONDS=1 .venv/Scripts/python.exe scripts/run_server.py 8767
    .venv/Scripts/python.exe scripts/verify_idle_timeout.py --base http://127.0.0.1:8767

用法：
    .venv/Scripts/python.exe scripts/verify_idle_timeout.py [--base URL]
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

USER_USER = "huapu_user3"
USER_PASS = "HuaPu@2026"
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


def wait_for(fn, seconds: float, step: float = 0.7):
    """条件轮询，避免固定 sleep 在负载高时误判。"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(step)
    return None


def main() -> int:
    global PASSED, FAILED
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    print("=" * 66)
    print("人工工单空闲超时：提醒 → 自动关单 → 可再次提交")
    print("=" * 66)

    # 自产自销：开头清历史残留，结尾删掉本轮建的工单。
    # 只关单不够——closed 工单照样会被别的脚本的归属断言看到。
    purge_leads_by_session_prefix("s-idle-")

    user_token = login(USER_USER, USER_PASS, base)
    admin_token = login(ADMIN_USER, ADMIN_PASS, base)
    sid = f"s-idle-{int(time.time() * 1000)}"

    # 三次表达转人工建单
    lead_id = 0
    for _ in range(3):
        _, data = api("POST", "/api/chat",
                      {"session_id": sid, "message": "转人工", "language": "zh-CN"},
                      token=user_token, base=base)
        lead_id = int(data.get("lead_id") or lead_id)
    check("建单成功", lead_id > 0, f"lead_id={lead_id}")
    if not lead_id:
        return 1

    # 坐席接单：进入 handling 后 watchdog 才开始计时
    status, _ = api("POST", f"/api/workbench/leads/{lead_id}/claim",
                    token=admin_token, base=base)
    check("坐席接单成功", status == 200)

    # 等待提醒：系统消息带内部标记，正文去掉标记后对用户可读
    def find_warning():
        _, msgs = api("GET", f"/api/workbench/leads/{lead_id}/messages",
                      token=admin_token, base=base)
        for m in (msgs.get("items") or []):
            if m.get("direction") == "system" and "[idle-warning]" in str(m.get("body") or ""):
                return m
        return None

    warn = wait_for(find_warning, 25)
    check("空闲期间提醒了用户", warn is not None,
          "未收到带 [idle-warning] 标记的系统消息")
    if warn:
        shown = str(warn.get("body") or "").replace("[idle-warning]", "")
        check("提醒文案对用户可读（无内部标记）",
              "自动结束" in shown and "[idle-warning]" not in shown, shown[:80])
        check("提醒只发一次", sum(
            1 for m in (api("GET", f"/api/workbench/leads/{lead_id}/messages",
                            token=admin_token, base=base)[1].get("items") or [])
            if "[idle-warning]" in str(m.get("body") or "")) == 1)

    # 等待自动关单
    def is_closed():
        _, data = api("GET", "/api/workbench/leads?limit=100",
                      token=admin_token, base=base)
        for item in (data.get("items") or []):
            if int(item.get("id") or 0) == lead_id:
                return item if item.get("status") == "closed" else None
        return None

    closed = wait_for(is_closed, 35)
    check("超时后自动关单", closed is not None, "工单仍未关闭")

    _, msgs = api("GET", f"/api/workbench/leads/{lead_id}/messages",
                  token=admin_token, base=base)
    bodies = [str(m.get("body") or "") for m in (msgs.get("items") or [])]
    check("关单时有系统消息说明", any("自动结束" in b for b in bodies))

    # 关单必须重置升级状态，否则用户永远建不了新单
    _, after = api("POST", "/api/chat",
                   {"session_id": sid, "message": "转人工", "language": "zh-CN"},
                   token=user_token, base=base)
    check("关单后升级计数重置为 1",
          int(after.get("intent_count") or 0) == 1,
          f"intent_count={after.get('intent_count')}")

    # 用户仍只有一张活跃工单
    _, open_leads = api("GET", "/api/workbench/leads?limit=100",
                        token=admin_token, base=base)
    mine = [x for x in (open_leads.get("items") or [])
            if x.get("status") != "closed" and x.get("visitor_id")]
    check("无重复活跃工单堆积", len(mine) <= 1, f"活跃数={len(mine)}")

    purge_leads_by_session_prefix("s-idle-")
    print(f"\n结果：{PASSED} 通过 / {FAILED} 失败")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
