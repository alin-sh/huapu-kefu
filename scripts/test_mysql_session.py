# -*- coding: utf-8 -*-
"""MySQL 会话存储全链路验证脚本。

用法：
    uv run python scripts/test_mysql_session.py                    # 跑全部检查
    uv run python scripts/test_mysql_session.py --target 127.0.0.1 # 指定数据库
    uv run python scripts/test_mysql_session.py --with-chat         # 额外跑一次真实问答

检查项：
    T1 连接与建表（chat_sessions / chat_messages / checkpoints / checkpoint_writes）
    T2 写入一个会话及其全部问答
    T3 按会话读取完整问答明细、按条件列出会话
    T4 LangGraph checkpointer 跨实例持久化（模拟服务重启后仍记得历史）
    T5 完整 HTTP 链路：/api/chat 提问 → MySQL 里出现该轮问答
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
import pymysql
from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

from kb.mysql_checkpointer import MySQLSaver  # noqa: E402
from kb.mysql_config import MySQLConfig  # noqa: E402
from kb.mysql_store import MySQLSessionStore  # noqa: E402

from typing import Annotated, TypedDict  # noqa: E402

from langchain_core.messages import HumanMessage  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.graph.message import add_messages  # noqa: E402


class EchoState(TypedDict):
    """测试用的最小状态（必须定义在模块级，否则 get_type_hints 解析不了注解）。"""

    messages: Annotated[list, add_messages]


def _echo(state: EchoState):
    return {"messages": ["已收到：" + state["messages"][-1].content]}


PASS, FAIL = "√", "×"
_results: list[tuple[bool, str]] = []


def _latest_sms_code(phone: str) -> str:
    """从短信日志中取该手机号最近一条验证码（console 模式）。"""
    log = PROJECT_ROOT / "logs" / "sms.log"
    if not log.exists():
        return ""
    code = ""
    for line in log.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 4 and parts[1] == phone:
            code = parts[3].strip()
    return code


def check(ok: bool, title: str, detail: str = "") -> bool:
    _results.append((ok, title))
    print(f"  [{PASS if ok else FAIL}] {title}" + (f" — {detail}" if detail else ""), flush=True)
    return ok


async def t1_tables(cfg: MySQLConfig) -> bool:
    print("\nT1 连接与建表")
    store = MySQLSessionStore(cfg)
    if not await store.start():
        check(False, "连接数据库", store.last_error)
        return False
    check(True, "连接数据库", cfg.safe_dsn)
    saver = MySQLSaver(store.pool)
    await saver.setup()
    check(True, "checkpointer 建表")
    return True


async def t2_write(store: MySQLSessionStore) -> tuple[str, list]:
    print("\nT2 写入会话与问答")
    sid = "test-" + uuid.uuid4().hex[:10]
    meta = {
        "visitor_id": sid,
        "client_ip": "127.0.0.1",
        "user_agent": "pytest",
        "language": "zh-CN",
        "channel": "web",
    }
    await store.touch_session(sid, **meta)
    await store.record_message(sid, "user", "液相色谱仪 S6000 的压力上限是多少？", client_ip=meta["client_ip"])
    await store.touch_session(sid, turn_delta=1, message_delta=2, chars_delta=30, question="液相色谱仪 S6000 的压力上限是多少？", **meta)
    await store.record_message(
        sid, "assistant", "S6000 最高压力 30 MPa。",
        sources=[{"title": "S6000 技术参数", "url": "https://www.acchrom-tech.com/"}],
        intent="rag", latency_ms=1234, client_ip=meta["client_ip"],
    )
    await store.flush()
    check(store.sessions_written > 0 and store.messages_written >= 2,
          "写入落库", f"会话 {store.sessions_written} 条 / 消息 {store.messages_written} 条")
    return sid, meta


async def t3_read(store: MySQLSessionStore, sid: str) -> None:
    print("\nT3 读取会话与明细")
    msgs = await store.get_messages(sid)
    check(len(msgs) == 2, "问答明细条数", f"实际 {len(msgs)} 条")
    roles = [m.get("role") for m in msgs]
    check(roles == ["user", "assistant"], "提问与回复都在", str(roles))
    check(bool(msgs) and "S6000" in (msgs[0].get("content") or ""), "提问内容正确")
    check(len(msgs) > 1 and bool(msgs[1].get("sources")), "引用来源已保存",
          str(msgs[1].get("sources"))[:60] if len(msgs) > 1 else "")
    check(len(msgs) > 1 and msgs[1].get("intent") == "rag", "意图已保存")

    rows = await store.list_sessions(limit=50, keyword=sid)
    check(len(rows) == 1, "会话列表可检索", f"命中 {len(rows)} 条")
    if rows:
        r = rows[0]
        check(r.get("turn_count") == 1, "轮次统计正确", str(r.get("turn_count")))
        check(r.get("message_count") == 2, "消息统计正确", str(r.get("message_count")))
        check("S6000" in (r.get("first_question") or ""), "首个问题已记录")
    stats = await store.stats()
    check(stats["sessions"] >= 1 and stats["messages"] >= 2, "总体统计", str(stats))


async def t4_checkpointer(pool) -> None:
    print("\nT4 LangGraph checkpointer 跨实例持久化")
    builder = StateGraph(EchoState)
    builder.add_node("echo", _echo)
    builder.add_edge(START, "echo")
    builder.add_edge("echo", END)

    sid = "ckpt-" + uuid.uuid4().hex[:10]
    saver1 = MySQLSaver(pool)
    graph1 = builder.compile(checkpointer=saver1)
    cfg = {"configurable": {"thread_id": sid}}
    await graph1.ainvoke({"messages": [HumanMessage(content="第一句")]}, config=cfg)
    await graph1.ainvoke({"messages": [HumanMessage(content="第二句")]}, config=cfg)

    # 换一个 saver 实例（等价于服务重启后重新建连接）
    saver2 = MySQLSaver(pool)
    graph2 = builder.compile(checkpointer=saver2)
    state = await graph2.aget_state(cfg)
    contents = [m.content for m in state.values["messages"]]
    check(len(contents) >= 3, "重启后仍能读到历史消息", str(contents))
    check(any("第一句" in str(c) for c in contents), "历史首轮消息保留")

    # 记忆上下文：第二轮应能看到第一轮
    await saver2.adelete_thread(sid)
    check(True, "会话状态可删除")


async def t5_http(cfg: MySQLConfig, sid: str) -> None:
    print("\nT5 完整 HTTP 链路")
    os.environ["MYSQL_ENABLED"] = "1"
    os.environ["MYSQL_HOST"] = cfg.host
    os.environ["MYSQL_PORT"] = str(cfg.port)
    os.environ["MYSQL_USER"] = cfg.user
    os.environ["MYSQL_PASSWORD"] = cfg.password
    os.environ["MYSQL_DB"] = cfg.database
    os.environ["ADMIN_TOKEN"] = "test-token"

    import importlib

    import server as server_mod

    importlib.reload(server_mod)

    from fastapi.testclient import TestClient

    def db_rows(sql: str, args=()):
        """用独立的同步连接查库，避免和服务端的连接池跨事件循环。"""
        conn = pymysql.connect(
            host=cfg.host, port=cfg.port, user=cfg.user, password=cfg.password,
            database=cfg.database, connect_timeout=10, charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall()
        finally:
            conn.close()

    with TestClient(server_mod.app) as client:
        health = client.get("/api/health").json()
        check(health.get("database", {}).get("connected") is True,
              "服务启动时已连上 MySQL", health.get("session_backend", ""))
        check(health.get("session_backend") == "mysql", "会话后端为 MySQL",
              health.get("session_backend", ""))

        # 问答接口现在要求登录：先取验证码并登录，拿到 token
        auth_phone = "137" + str(int(time.time()))[-8:]
        code = client.post("/api/auth/send-code",
                           json={"phone": auth_phone, "scene": "login"}).json()
        check(code.get("ok") is True, "验证码已下发", code.get("msg", "")[:30])
        sms_code = _latest_sms_code(auth_phone)
        check(len(sms_code) == 6, "从短信日志取到验证码", sms_code)
        login = client.post("/api/auth/login",
                            json={"phone": auth_phone, "code": sms_code}).json()
        token = login.get("token", "")
        check(bool(token), "登录成功并取得 token")
        auth_headers = {"Authorization": "Bearer " + token}

        http_sid = "http-" + uuid.uuid4().hex[:10]
        t0 = time.time()
        resp = client.post("/api/chat", json={
            "session_id": http_sid, "message": "华谱科仪的服务热线是多少？", "language": "zh-CN",
        }, headers=auth_headers)
        elapsed = time.time() - t0
        check(resp.status_code == 200, "问答接口可用", f"{elapsed:.1f}s")
        body = resp.json()
        check(bool(body.get("reply")), "返回了回复内容", (body.get("reply") or "")[:40])

        # 等待后台批量落库（默认 0.5s 一次）
        rows = []
        for _ in range(40):
            await asyncio.sleep(0.3)
            rows = db_rows(
                "SELECT role, content, intent FROM chat_messages WHERE session_id=%s ORDER BY seq",
                (http_sid,),
            )
            if len(rows) >= 2:
                break
        check(len(rows) == 2, "问答已入库", f"{len(rows)} 条")
        if len(rows) >= 2:
            check(rows[0][0] == "user" and "服务热线" in rows[0][1], "提问已入库", rows[0][1][:30])
            check(rows[1][0] == "assistant" and len(rows[1][1]) > 0, "回复已入库", rows[1][1][:30])

        srow = db_rows(
            "SELECT turn_count, message_count, first_question FROM chat_sessions WHERE session_id=%s",
            (http_sid,),
        )
        check(bool(srow) and srow[0][0] == 1 and srow[0][1] == 2, "会话统计正确", str(srow[0][:2] if srow else None))

        # 管理端接口
        r = client.get("/api/sessions", headers={"X-Admin-Token": "test-token"})
        check(r.status_code == 200 and r.json().get("count", 0) >= 1, "管理端会话列表可用")
        r = client.get("/api/sessions", headers={"X-Admin-Token": "wrong"})
        check(r.status_code == 401, "管理端令牌校验生效")
        r = client.get(f"/api/sessions/{http_sid}/messages", headers={"X-Admin-Token": "test-token"})
        check(r.status_code == 200 and r.json().get("count", 0) == 2, "管理端明细查询可用")
        r = client.get("/api/sessions-export.csv", headers={"X-Admin-Token": "test-token"})
        check(r.status_code == 200 and "会话ID" in r.text, "CSV 导出可用", f"{len(r.text)} 字节")

        # 流式接口也要入库
        stream_sid = "stream-" + uuid.uuid4().hex[:10]
        with client.stream("POST", "/api/chat/stream", json={
            "session_id": stream_sid, "message": "液相色谱仪有哪些型号？", "language": "zh-CN",
        }, headers=auth_headers) as resp2:
            text = "".join(chunk for chunk in resp2.iter_text())
        check('"done"' in text, "SSE 流式返回完成事件")
        srows = []
        for _ in range(40):
            await asyncio.sleep(0.3)
            srows = db_rows(
                "SELECT role FROM chat_messages WHERE session_id=%s ORDER BY seq", (stream_sid,)
            )
            if len(srows) >= 2:
                break
        check(len(srows) == 2, "流式问答也已入库", str([r[0] for r in srows]))


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="", help="目标数据库地址，如 127.168.30.114")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--user", default="")
    parser.add_argument("--password", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--with-chat", action="store_true", help="额外跑一次真实问答（需要大模型可用）")
    args = parser.parse_args()

    cfg = MySQLConfig.from_env()
    if args.target:
        cfg.host = args.target
    if args.port:
        cfg.port = args.port
    if args.user:
        cfg.user = args.user
    if args.password:
        cfg.password = args.password
    if args.db:
        cfg.database = args.db

    store = MySQLSessionStore(cfg)
    if not await store.start():
        print(f"\n连接失败：{store.last_error}")
        print("请确认目标数据库账号密码，或先执行：uv run python scripts/init_mysql_db.py")
        return 2

    try:
        await t1_tables(cfg)
        sid, _meta = await t2_write(store)
        await t3_read(store, sid)
        await t4_checkpointer(store.pool)
        if args.with_chat:
            await t5_http(cfg, sid)
        else:
            print("\nT5 完整 HTTP 链路（跳过，加 --with-chat 开启）")
    finally:
        await store.stop()

    ok = sum(1 for r, _ in _results if r)
    print(f"\n{'=' * 52}\n通过 {ok}/{len(_results)} 项")
    failed = [t for r, t in _results if not r]
    if failed:
        print("失败项：")
        for t in failed:
            print("  -", t)
    return 0 if ok == len(_results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
