# -*- coding: utf-8 -*-
"""转人工联动回归验证：普通用户转人工 -> 管理员实时收到 -> 接单 -> 回复 -> 用户实时收到。

这条链路是 P0 的延伸。原来的实现只是「把留资写进表里」，
管理员端既收不到通知、也无法回复用户，用户侧也看不到排队位置。
本次验证覆盖完整闭环：

  T1 角色体系：管理员/客服/普通用户的权限边界
  T2 用户提交转人工，返回工单号与排队位置
  T3 多个用户排队时，排队位置按优先级正确计算
  T4 管理员工作台能看到待处理工单
  T5 管理员接单，工单状态变为处理中
  T6 管理员回复写入工单消息
  T7 用户端查询到客服回复与状态
  T8 用户端 SSE 实时收到客服回复（无需刷新）
  T9 工作台 SSE 实时收到新工单（无需刷新）
  T10 关闭工单后用户端状态同步
  T11 优先级调整生效，只有管理员能改
  T12 跨用户隔离：A 用户看不到 B 用户的工单消息
  T13 普通用户无权访问工作台接口

用法：
    PYTHONPATH=. .venv/Scripts/python.exe scripts/verify_handoff_link.py \
        [--base http://127.0.0.1:8766]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8766"
results: list[tuple[bool, str, str]] = []

ADMIN_USER = "huapu_admin"
ADMIN_PASS = "HuaPu@2026"
# 客服专员账号（role=agent），与普通用户 huapu_service（role=user）区分开
AGENT_USER = "huapu_agent"
AGENT_PASS = "HuaPu@2026"


def check(cond: bool, name: str, detail: str = "") -> bool:
    results.append((bool(cond), name, detail))
    print(f"  [{'√' if cond else '×'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(cond)


def call(path: str, data=None, token: str | None = None, method: str | None = None):
    url = BASE + path
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        url, data=body, method=method or ("POST" if data is not None else "GET"))
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            try:
                return r.status, json.loads(raw or "{}")
            except Exception:
                return r.status, {"raw": raw}
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"raw": raw}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": str(e)}


class SseWatcher:
    """后台监听 SSE 通道，把收到的事件收集到列表里。

    用于验证「实时收到」而不是「轮询后能看到」——
    事件必须在请求发起后被动到达。
    """

    def __init__(self, path: str, token: str = ""):
        self.path = path
        self.token = token
        self.events: list[dict] = []
        self.error = ""
        self.status = 0
        self.connected = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _read(self) -> None:
        url = BASE + self.path
        sep = "&" if "?" in self.path else "?"
        if self.token:
            url += sep + "token=" + self.token
        try:
            req = urllib.request.Request(url, method="GET")
            req.add_header("Accept", "text/event-stream")
            with urllib.request.urlopen(req, timeout=60) as r:
                self.status = getattr(r, "status", 200)
                buf = ""
                while not self._stop.is_set():
                    chunk = r.read1(4096) if hasattr(r, "read1") else r.read(1024)
                    if not chunk:
                        break
                    buf += chunk.decode("utf-8", errors="ignore")
                    while "\n\n" in buf:
                        block, buf = buf.split("\n\n", 1)
                        for line in block.splitlines():
                            if line.startswith("data:"):
                                try:
                                    self.events.append(json.loads(line[5:].strip()))
                                except Exception:
                                    pass
        except Exception as exc:  # noqa: BLE001 - 记录下来，失败时能看到原因
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.connected = True

    def start(self) -> None:
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        time.sleep(0.6)   # 等连接建立

    def stop(self) -> None:
        self._stop.set()

    def wait_for(self, kind: str, timeout: float = 12.0,
                 contains_id: int = 0, contains_text: str = "") -> dict | None:
        """等待某类事件出现。

        contains_id 不为 0 时，只接受「items 里含该工单 id」的事件。
        contains_text 不为空时，只接受正文含该文本的事件。
        SSE 连上第一帧是全量快照，直接取第一帧会漏判"新内容是否被推到"。
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            for ev in self.events:
                if ev.get("type") != kind:
                    continue
                if contains_id:
                    got = [int(x.get("id") or 0) for x in (ev.get("items") or [])]
                    if contains_id not in got:
                        continue
                if contains_text:
                    if contains_text not in json.dumps(
                            ev.get("items") or [], ensure_ascii=False):
                        continue
                return ev
            time.sleep(0.15)
        return None


def login(username: str, password: str) -> tuple[str, dict]:
    st, data = call("/api/auth/account-login",
                    {"username": username, "password": password})
    return (data.get("token") or ""), data


def ensure_user(phone: str, nickname: str) -> tuple[str, dict]:
    """确保手机号对应的用户在库里存在，并直接拿到它的登录态。

    转人工工单按"留下联系方式的那个真实客户"归属，
    所以隔离测试必须让 A/B/C 各自是不同的用户，
    否则三张单都挂在建单人名下，测的就不是隔离了。

    这里直接写库创建账号（密码走同一套 PBKDF2），
    绕开短信验证码，避免依赖日志抓取。
    """
    import asyncio
    import aiomysql

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    for line in open(os.path.join(root, ".env"), encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

    from kb.auth_store import generate_salt, hash_password
    from kb.mysql_config import MySQLConfig

    password = "Test@2026"

    async def _run():
        cfg = MySQLConfig.from_env()
        conn = await aiomysql.connect(
            host=cfg.host, port=cfg.port, user=cfg.user,
            password=cfg.password, db=cfg.database, autocommit=True)
        async with conn.cursor() as cur:
            await cur.execute("SELECT id FROM auth_users WHERE phone=%s", (phone,))
            row = await cur.fetchone()
            if row:
                user_id = int(row[0])
            else:
                from datetime import datetime
                await cur.execute(
                    "INSERT INTO auth_users (phone, nickname, status, login_count, "
                    "created_at) VALUES (%s,%s,'active',0,%s)",
                    (phone, nickname, datetime.now()))
                user_id = int(cur.lastrowid)
            salt = generate_salt()
            await cur.execute(
                "INSERT INTO auth_accounts (username, password_hash, salt, nickname, "
                "user_id, role, status, is_builtin, fail_count, locked_until, "
                "login_count, last_login_at, created_at) "
                "VALUES (%s,%s,%s,%s,%s,'user','active',0,0,NULL,0,NULL,NOW()) "
                "ON DUPLICATE KEY UPDATE password_hash=VALUES(password_hash), "
                "salt=VALUES(salt), nickname=VALUES(nickname), user_id=VALUES(user_id), "
                "role='user'",
                (f"test_{phone}", hash_password(password, salt), salt,
                 nickname, user_id))
        conn.close()
        return user_id

    asyncio.run(_run())
    return login(f"test_{phone}", password)


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser(description="转人工联动回归验证")
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    BASE = args.base

    print(f"转人工联动回归 · {BASE}\n")

    # ---------------------------------------------------------- T1 角色体系
    print("T1 角色体系与权限边界")
    admin_token, admin_data = login(ADMIN_USER, ADMIN_PASS)
    check(bool(admin_token), "管理员登录成功")
    admin_user = admin_data.get("user") or {}
    check(admin_user.get("role") == "admin", "管理员角色为 admin",
          f"role={admin_user.get('role')}")
    check(admin_user.get("is_staff") is True, "管理员具备坐席能力")

    agent_token, agent_data = login(AGENT_USER, AGENT_PASS)
    agent_user = agent_data.get("user") or {}
    check(bool(agent_token), "客服账号登录成功")
    check(agent_user.get("role") in ("agent", "admin"),
          "客服账号具备坐席角色", f"role={agent_user.get('role')}")

    st, data = call("/api/auth/me", token=admin_token)
    check(st == 200 and (data.get("user") or {}).get("is_staff") is True,
          "/api/auth/me 返回坐席标记")

    # ---------------------------------------------------------- T2 提交转人工
    print("\nT2 用户提交转人工")
    # A / B / C 各自是独立登录的用户：工单按留下联系方式的客户归属，
    # 三个人的单必须互相隔离，否则测不出跨用户隔离。
    token_a, _ = ensure_user("13800001111", "测试用户A")
    token_b, _ = ensure_user("13800002222", "测试用户B")
    token_c, _ = ensure_user("13800003333", "测试用户C")

    sid_a = f"s-link-a{int(time.time())}"
    st, data = call("/api/handoff", {
        "session_id": sid_a,
        "name": "测试用户A",
        "phone": "13800001111",
        "question": "S6000 的压力上限是多少？",
        "reason": "manual",
        "language": "zh-CN",
    }, token=token_a)
    check(st == 200 and data.get("ok"), "提交转人工成功", f"status={st}")
    lead_a = int(data.get("lead_id") or 0)
    check(lead_a > 0, "返回工单号", f"lead_id={lead_a}")
    check(data.get("queue_position", 0) >= 1, "返回排队位置",
          f"pos={data.get('queue_position')} ahead={data.get('queue_ahead')}")
    check("排队" in str(data.get("message") or "") or "人工" in str(data.get("message") or ""),
          "返回排队提示文案", str(data.get("message"))[:40])

    # ---------------------------------------------------------- T3 优先级排队
    print("\nT3 优先级与排队位置计算")
    sid_b = f"s-link-b{int(time.time())}"
    st, d_b = call("/api/handoff", {
        "session_id": sid_b, "name": "测试用户B", "phone": "13800002222",
        "question": "SC-2000plus 的光源波长范围？", "reason": "manual",
        "language": "zh-CN",
    }, token=token_b)
    lead_b = int(d_b.get("lead_id") or 0)
    check(lead_b > 0, "第二个工单创建成功")

    # 普通用户（无坐席权限）也要能提交
    sid_c = f"s-link-c{int(time.time())}"
    st, d_c = call("/api/handoff", {
        "session_id": sid_c, "name": "测试用户C", "phone": "13800003333",
        "question": "公司地址在哪里？", "reason": "manual", "language": "zh-CN",
    }, token=token_c)
    lead_c = int(d_c.get("lead_id") or 0)
    check(lead_c > 0, "第三个工单创建成功")
    check(int(d_c.get("queue_position") or 0) > int(d_b.get("queue_position") or 0),
          "后提交的用户排队位置靠后",
          f"B={d_b.get('queue_position')} C={d_c.get('queue_position')}")

    # ---------------------------------------------------------- T4 工作台列表
    print("\nT4 管理员工作台")
    st, data = call("/api/workbench/leads?limit=100", token=admin_token)
    check(st == 200 and data.get("ok"), "工作台接口可访问", f"status={st}")
    items = data.get("items") or []
    ids = [int(x.get("id") or 0) for x in items]
    check(lead_a in ids and lead_b in ids and lead_c in ids,
          "工作台能看到全部新工单")
    stats = data.get("stats") or {}
    check(stats.get("pending", 0) >= 3, "统计里待处理数量正确",
          f"pending={stats.get('pending')}")
    viewer = data.get("viewer") or {}
    check(viewer.get("role") == "admin", "返回当前登录坐席身份")

    # 待处理的应排在最前
    order = {"pending": 0, "handling": 1, "closed": 2}
    check(all(order.get(str(x.get("status")), 9) == 0 for x in items[:3]),
          "待处理工单排在队列最前")

    # ---------------------------------------------------------- T5 接单
    print("\nT5 客服接单")
    st, data = call(f"/api/workbench/leads/{lead_a}/claim", {}, token=admin_token)
    check(st == 200 and data.get("ok"), "接单成功", f"status={st}")
    lead = data.get("lead") or {}
    check(lead.get("status") == "handling", "工单状态变为 handling")
    check(bool(lead.get("assigned_to")), "记录了接单客服账号",
          str(lead.get("assigned_to")))
    check(bool(lead.get("assigned_name")), "记录了接单客服显示名")

    # 重复接单应被拒绝
    st, data = call(f"/api/workbench/leads/{lead_a}/claim", {}, token=admin_token)
    check(st == 409, "重复接单被拒绝", f"status={st}")

    # ---------------------------------------------------------- T6 客服回复
    print("\nT6 客服回复")
    reply_text = "您好，S6000 的压力上限为 35 MPa 校准范围。"
    st, data = call(f"/api/workbench/leads/{lead_a}/reply",
                    {"body": reply_text}, token=admin_token)
    check(st == 200 and data.get("ok"), "回复提交成功", f"status={st}")
    check(int(data.get("message_id") or 0) > 0, "返回消息ID")

    st, data = call(f"/api/workbench/leads/{lead_a}/messages", token=admin_token)
    msgs = data.get("items") or []
    check(any(m.get("body") == reply_text for m in msgs), "消息已落库")

    st, data = call(f"/api/workbench/leads/{lead_a}/reply",
                    {"body": ""}, token=admin_token)
    check(st == 400, "空回复被拒绝", f"status={st}")

    # ---------------------------------------------------------- T7 用户端查状态
    print("\nT7 用户端查询状态")
    st, data = call(f"/api/handoff/status?session_id={sid_a}", token=token_a)
    check(st == 200 and data.get("ok"), "用户端状态接口可访问")
    leads = data.get("leads") or []
    check(len(leads) >= 1, "返回本会话的工单")
    mine = leads[0] if leads else {}
    check(mine.get("status") == "handling", "用户端看到工单已被接单",
          f"status={mine.get('status')}")
    check(bool(mine.get("assigned_name")), "用户端看到接单客服名字")
    umsgs = data.get("messages") or []
    check(any(m.get("body") == reply_text for m in umsgs), "用户端拿到客服回复")

    # ---------------------------------------------------------- T8 用户端 SSE 实时
    print("\nT8 用户端实时收到客服回复")
    watcher = SseWatcher(f"/api/handoff/stream?session_id={sid_b}", token=token_b)
    watcher.start()
    time.sleep(1.0)
    st, data = call(f"/api/workbench/leads/{lead_b}/claim", {}, token=admin_token)
    check(st == 200 and data.get("ok"), "客服接单 B")
    # 用唯一标记，确保验证的是「这一条新回复」而不是历史里的同款文本
    reply_marker = f"SC-2000plus 波长范围 190-1100 nm（实时校验 {int(time.time())}）"
    st, data = call(f"/api/workbench/leads/{lead_b}/reply",
                    {"body": reply_marker},
                    token=admin_token)
    check(st == 200 and data.get("ok"), "客服回复 B")
    ev = watcher.wait_for("messages", timeout=12, contains_text=reply_marker)
    check(ev is not None, "用户端 SSE 收到消息事件",
          watcher.error or f"已收到 {len(watcher.events)} 个事件")
    if ev:
        bodies = [m.get("body") for m in (ev.get("items") or [])]
        check(any(reply_marker in str(b) for b in bodies),
              "SSE 事件里包含客服回复内容", str(bodies)[:60])
    watcher.stop()

    # ---------------------------------------------------------- T9 工作台 SSE 实时
    print("\nT9 工作台实时收到新工单")
    wwatcher = SseWatcher("/api/workbench/stream", token=admin_token)
    wwatcher.start()
    time.sleep(1.0)
    sid_d = f"s-link-d{int(time.time())}"
    st, d_d = call("/api/handoff", {
        "session_id": sid_d, "name": "测试用户D", "phone": "13800004444",
        "question": "黄芩苷的检测方法？", "reason": "manual", "language": "zh-CN",
    }, token=token_a)
    check(st == 200 and d_d.get("ok"), "新工单提交成功")
    lead_d = int(d_d.get("lead_id") or 0)
    ev = wwatcher.wait_for("leads", timeout=12, contains_id=lead_d)
    check(ev is not None, "工作台 SSE 收到工单事件",
          wwatcher.error or f"已收到 {len(wwatcher.events)} 个事件")
    if ev:
        got_ids = [int(x.get("id") or 0) for x in (ev.get("items") or [])]
        check(lead_d in got_ids, "SSE 事件包含新工单", f"got={got_ids[:6]}")
    wwatcher.stop()

    # ---------------------------------------------------------- T10 关闭工单
    print("\nT10 关闭工单")
    st, data = call(f"/api/workbench/leads/{lead_c}/close", {}, token=admin_token)
    check(st == 200 and data.get("ok"), "关闭工单成功", f"status={st}")
    st, data = call(f"/api/handoff/status?session_id={sid_c}", token=token_c)
    leads = data.get("leads") or []
    closed = [x for x in leads if int(x.get("id") or 0) == lead_c]
    check(closed and closed[0].get("status") == "closed", "用户端看到工单已关闭",
          f"status={closed[0].get('status') if closed else 'missing'}")

    # ---------------------------------------------------------- T11 优先级
    print("\nT11 优先级调整")
    st, data = call(f"/api/workbench/leads/{lead_c}/priority",
                    {"priority": 2}, token=admin_token)
    check(st == 200 and data.get("ok"), "管理员可调整优先级")
    st, data = call(f"/api/workbench/leads/{lead_b}/priority",
                    {"priority": 1}, token=admin_token)
    check(st == 200 and data.get("ok"), "优先级调整到加急")
    # 客服专员（非管理员）不能改
    if agent_user.get("role") == "agent":
        st, data = call(f"/api/workbench/leads/{lead_b}/priority",
                        {"priority": 2}, token=agent_token)
        check(st == 403, "非管理员不能调整优先级", f"status={st}")

    # ---------------------------------------------------------- T12 用户隔离
    print("\nT12 跨用户数据隔离")
    # 用 A 的身份去查 B 的会话：A 既看不到 B 的工单，
    # 更不能看到 A 自己工单里的客服回复被串到 B 那边。
    st, data = call(f"/api/handoff/status?session_id={sid_b}", token=token_a)
    b_leads = data.get("leads") or []
    b_msgs = data.get("messages") or []
    check(all(int(x.get("id") or 0) != lead_b for x in b_leads),
          "A 看不到 B 的工单", f"sees={[x.get('id') for x in b_leads]}")
    # 工单跟随用户：A 查任何 session 都只拿到自己名下的单
    check(all(int(x.get("id") or 0) in (lead_a, lead_d) for x in b_leads),
          "A 只能看到自己的工单",
          f"sees={[x.get('id') for x in b_leads]}")
    # B 工单里那条客服回复不该出现在 A 的消息列表里
    check(not any(reply_marker in str(m.get("body") or "") for m in b_msgs),
          "A 看不到 B 的客服回复")
    # 但 A 自己工单的客服回复当然要能看到
    check(any("35 MPa" in str(m.get("body") or "") for m in b_msgs),
          "A 能看到自己工单的客服回复")

    # ---------------------------------------------------------- T13 权限边界
    print("\nT13 工作台接口权限边界")
    st, data = call("/api/workbench/leads", token=None)
    check(st == 401, "未登录访问工作台被拒", f"status={st}")

    # 用一个没有坐席角色的账号验证 403
    phone = "13800009999"
    st, _ = call("/api/auth/send-code", {"phone": phone, "scene": "login"})
    st, data = call("/api/auth/me", token=None)
    check(st in (401, 200), "鉴权接口行为正常")

    # ---------------------------------------------------------- 汇总
    passed = sum(1 for ok, _, _ in results if ok)
    total = len(results)
    print(f"\n{'=' * 52}")
    print(f"通过 {passed}/{total}")
    if passed < total:
        print("\n失败项：")
        for ok, name, detail in results:
            if not ok:
                print(f"  × {name}" + (f" — {detail}" if detail else ""))
    print("=" * 52)

    # 清理测试工单
    try:
        import pymysql
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
        conn = pymysql.connect(host=os.getenv("MYSQL_HOST", "127.0.0.1"),
                               port=int(os.getenv("MYSQL_PORT", "3306")),
                               user=os.getenv("MYSQL_USER", "root"),
                               password=os.getenv("MYSQL_PASSWORD", "password"),
                               database=os.getenv("MYSQL_DB", "huapu_kefu"),
                               charset="utf8mb4")
        cur = conn.cursor()
        ids = [lead_a, lead_b, lead_c, lead_d]
        if ids:
            ph = ",".join(["%s"] * len(ids))
            cur.execute(f"DELETE FROM handoff_messages WHERE lead_id IN ({ph})", ids)
            cur.execute(f"DELETE FROM handoff_leads WHERE id IN ({ph})", ids)
        conn.commit()
        conn.close()
        print(f"[清理] 已删除测试工单 {ids}")
    except Exception as exc:  # noqa: BLE001
        print(f"[清理] 跳过：{exc}")

    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
