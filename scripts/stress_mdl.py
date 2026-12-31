# -*- coding: utf-8 -*-
"""并发读写 + 重启压力测试，验证 MySQL 元数据锁死锁已被根治。

背景：此前连接池 autocommit=False 且读路径不结束事务，连接带着未提交事务
回到池中并长期持有表元数据锁（MDL）；服务启动时的 CREATE TABLE IF NOT EXISTS
需要排他 MDL，于是永久挂起，并把该表的全部读写一起堵死。

本脚本会：
1. 起一批并发请求（登录 + 问答 + 管理端查询），确认读写都正常
2. 在有并发读的情况下，再次执行建表 DDL，确认它不会挂起
3. 检查数据库里是否残留未结束事务的连接

用法：python scripts/stress_mdl.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import aiomysql  # noqa: E402

from kb.mysql_config import MySQLConfig  # noqa: E402

# 目标实例可用环境变量覆盖，便于对 8765 / 8766 等不同实例分别压测
BASE = os.environ.get("KEFU_BASE_URL", "http://127.0.0.1:8766")
ADMIN_TOKEN = "huapu-admin-2026"


async def _get_token(phone: str) -> str:
    """走一遍真实登录流程拿到 Token（验证码从服务端日志取）。"""
    import re
    import urllib.request

    req = urllib.request.Request(
        f"{BASE}/api/auth/send-code",
        data=('{"phone":"%s","scene":"login"}' % phone).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()
    # 从日志文件里取刚生成的验证码
    log = ROOT / "logs" / "sms.log"
    code = ""
    for _ in range(20):
        if log.exists():
            lines = [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln.split("\t")[1:2] == [phone]]
            if lines:
                code = lines[-1].split("\t")[3]
                break
        await asyncio.sleep(0.2)
    if not code:
        raise RuntimeError("未取到验证码")

    body = ('{"phone":"%s","code":"%s","scene":"login"}' % (phone, code)).encode()
    req = urllib.request.Request(
        f"{BASE}/api/auth/login",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        import json as _json
        return _json.loads(resp.read())["token"]


async def _admin_list() -> str:
    import urllib.request

    req = urllib.request.Request(f"{BASE}/api/sessions?limit=5", headers={"X-Admin-Token": ADMIN_TOKEN})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode()


async def _chat(token: str, sid: str, msg: str) -> str:
    import urllib.request

    body = ('{"session_id":"%s","message":"%s","language":"zh-CN"}' % (sid, msg)).encode()
    req = urllib.request.Request(
        f"{BASE}/api/chat",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read().decode()[:80]


async def main() -> int:
    import json as _json
    import urllib.request

    failures = 0

    # ---------- 0. 服务存活 ----------
    with urllib.request.urlopen(f"{BASE}/api/health", timeout=10) as resp:
        health = _json.loads(resp.read())
    print(f"[0] 服务健康：rag={health['rag_ready']} 分片={health['rag_chunks']} "
          f"存储={health['session_backend']}")

    # ---------- 1. 登录 ----------
    phone = "13900001234"
    token = await _get_token(phone)
    print(f"[1] 登录成功，Token 长度 {len(token)}")

    # ---------- 2. 并发问答 ----------
    t0 = time.time()
    tasks = []
    for i in range(6):
        sid = f"stress-{int(time.time())}-{i}"
        tasks.append(_chat(token, sid, "华谱科仪有哪些主要产品？"))
    results = await asyncio.gather(*tasks, return_exceptions=True)
    ok = sum(1 for r in results if not isinstance(r, Exception))
    print(f"[2] 并发问答：{ok}/{len(tasks)} 成功，耗时 {time.time() - t0:.1f}s")
    failures += len(tasks) - ok

    # ---------- 3. 并发管理端查询（这些正是曾经被 MDL 堵死的读路径）----------
    t0 = time.time()
    results = await asyncio.gather(*[_admin_list() for _ in range(20)], return_exceptions=True)
    ok = sum(1 for r in results if not isinstance(r, Exception))
    print(f"[3] 并发管理端查询：{ok}/20 成功，耗时 {time.time() - t0:.1f}s")
    failures += 20 - ok

    # ---------- 4. 读写并发进行中触发建表 DDL（旧版必挂）----------
    cfg = MySQLConfig.from_env()

    async def ddl_probe():
        conn = await aiomysql.connect(
            host=cfg.host, port=cfg.port, user=cfg.user,
            password=cfg.password, db=cfg.database, charset=cfg.charset,
            autocommit=True,
        )
        try:
            cur = await conn.cursor()
            t = time.time()
            # 故意用旧版的写法：CREATE TABLE IF NOT EXISTS
            await cur.execute("CREATE TABLE IF NOT EXISTS chat_sessions (id INT)")
            return time.time() - t
        finally:
            conn.close()

    readers = [asyncio.create_task(_admin_list()) for _ in range(10)]
    await asyncio.sleep(0.2)
    try:
        elapsed = await asyncio.wait_for(ddl_probe(), timeout=20)
        print(f"[4] 并发读期间执行建表 DDL：成功，耗时 {elapsed:.2f}s（旧版会永久挂起）")
    except asyncio.TimeoutError:
        print("[4] 并发读期间执行建表 DDL：超时挂起 —— 死锁未修复！")
        failures += 1
    await asyncio.gather(*readers, return_exceptions=True)

    # ---------- 5. 检查残留的未结束事务 ----------
    conn = await aiomysql.connect(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, db=cfg.database, charset=cfg.charset,
        autocommit=True,
    )
    try:
        cur = await conn.cursor()
        await cur.execute(
            "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_started < NOW() - INTERVAL 30 SECOND"
        )
        stale = (await cur.fetchone())[0]
        await cur.execute("SELECT COUNT(*) FROM information_schema.innodb_trx")
        live = (await cur.fetchone())[0]
        print(f"[5] 未结束事务：当前 {live} 个，超过 30 秒的僵死事务 {stale} 个")
        failures += int(stale)
    finally:
        conn.close()

    print()
    if failures:
        print(f"[失败] 共 {failures} 项未通过")
        return 1
    print("[通过] 并发读写与 DDL 均正常，未出现元数据锁死锁")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
