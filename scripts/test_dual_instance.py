# -*- coding: utf-8 -*-
"""双实例并存 + 热重载回归测试。

复现上一轮线上事故的完整触发链：
    实例 A（8765，带 --reload）+ 实例 B（8766，不带 reload）同时运行
        ↓
    改动源文件触发 A 热重载重启
        ↓
    重启时执行建表 DDL，与 B 持有的表元数据锁（MDL）冲突
        ↓
    旧版本：DDL 永久挂起 → 该表全部读写被堵死 → 整表冻结

本脚本验证修复后这条链路不再成立：
1. 两个实例并发读写期间，触发 A 的 reload
2. 确认两个实例在 reload 前后都保持响应
3. 确认数据库中没有残留的未结束事务与挂起 DDL

用法：python scripts/test_dual_instance.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import aiomysql  # noqa: E402

from kb.mysql_config import MySQLConfig  # noqa: E402

A = os.environ.get("KEFU_A_URL", "http://127.0.0.1:8765")   # 带 --reload 的实例
B = os.environ.get("KEFU_B_URL", "http://127.0.0.1:8766")   # 不带 reload 的实例
ADMIN_TOKEN = "huapu-admin-2026"

_pass = 0
_fail = 0


def check(ok: bool, label: str, extra: str = "") -> None:
    global _pass, _fail
    if ok:
        _pass += 1
        print(f"[√] {label}" + (f"  {extra}" if extra else ""), flush=True)
    else:
        _fail += 1
        print(f"[×] {label}  {extra}", flush=True)


def http_get(url: str, timeout: float = 8.0, admin: bool = False) -> tuple[int, str]:
    req = urllib.request.Request(url)
    if admin:
        req.add_header("X-Admin-Token", ADMIN_TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"


async def hammer(stop: asyncio.Event, tag: str) -> tuple[int, int, list[str]]:
    """持续并发访问两个实例，直到 stop 被置位。返回 (成功数, 失败数, 失败样例)。"""
    ok = 0
    bad = 0
    samples: list[str] = []

    async def worker(url: str, label: str) -> None:
        nonlocal ok, bad
        while not stop.is_set():
            code, body = http_get(url, timeout=6.0)
            if code == 200:
                ok += 1
            else:
                bad += 1
                if len(samples) < 6:
                    samples.append(f"{label} -> {code} {body[:80]}")
            # 管理端查询走的是 chat_sessions，正是旧版被堵死的路径
            code2, body2 = http_get(f"{url}/api/sessions?limit=5", timeout=6.0, admin=True)
            if code2 == 200:
                ok += 1
            else:
                bad += 1
                if len(samples) < 6:
                    samples.append(f"{label}/admin -> {code2} {body2[:80]}")
            await asyncio.sleep(0.12)

    tasks = [
        asyncio.create_task(worker(A, "A(8765)")),
        asyncio.create_task(worker(B, "B(8766)")),
    ]
    try:
        await stop.wait()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return ok, bad, samples


async def db_snapshot() -> dict:
    cfg = MySQLConfig.from_env()
    conn = await aiomysql.connect(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, db=cfg.database,
        charset="utf8mb4", autocommit=True,
    )
    cur = await conn.cursor()
    await cur.execute("SELECT COUNT(*) FROM information_schema.innodb_trx")
    trx = (await cur.fetchone())[0]
    await cur.execute(
        "SELECT COUNT(*) FROM information_schema.innodb_trx "
        "WHERE trx_started < NOW() - INTERVAL 30 SECOND"
    )
    stale = (await cur.fetchone())[0]
    await cur.execute("SHOW FULL PROCESSLIST")
    pending_ddl = 0
    for row in await cur.fetchall():
        info = (row[7] or "")
        if "CREATE TABLE" in info or "Waiting for table metadata lock" in info:
            pending_ddl += 1
    conn.close()
    return {"trx": trx, "stale": stale, "pending_ddl": pending_ddl}


async def main() -> int:
    print("=" * 66, flush=True)
    print("双实例并存 + 热重载回归测试", flush=True)
    print(f"  A = {A}（带 --reload）", flush=True)
    print(f"  B = {B}（不带 reload）", flush=True)
    print("=" * 66, flush=True)

    code_a, _ = http_get(f"{A}/api/health")
    code_b, _ = http_get(f"{B}/api/health")
    if code_a != 200 or code_b != 200:
        print(f"[×] 前置检查失败：A={code_a} B={code_b}，两个实例都必须先起来", flush=True)
        return 1
    check(True, "两个实例均已就绪")

    # 1. 并发读写期间触发 A 的 reload
    stop = asyncio.Event()
    hammer_task = asyncio.create_task(hammer(stop, "dual"))
    await asyncio.sleep(1.5)

    print("[..] 触发 A 实例的 --reload 热重载（触碰源文件）", flush=True)
    target = ROOT / "server.py"
    original = target.read_text(encoding="utf-8")
    target.write_text(original + "\n# reload probe\n", encoding="utf-8")
    t0 = time.time()
    # 等待 A 完成重启并恢复响应
    recovered = False
    for _ in range(60):
        await asyncio.sleep(1.0)
        code, _ = http_get(f"{A}/api/health", timeout=4.0)
        if code == 200:
            recovered = True
            break
    reload_cost = time.time() - t0
    # 还原文件
    target.write_text(original, encoding="utf-8")
    check(recovered, f"A 在热重载后恢复响应（耗时 {reload_cost:.1f}s）")

    # 让并发读写继续覆盖 reload 之后的稳定期
    await asyncio.sleep(3.0)
    stop.set()
    ok, bad, samples = await hammer_task

    check(bad == 0, f"reload 期间并发读写无失败（成功 {ok} 次，失败 {bad} 次）",
          "" if bad == 0 else " | ".join(samples))
    check(ok > 20, f"并发量达到预期（{ok} 次请求）")

    # 2. reload 后两个实例仍可用
    code_a, _ = http_get(f"{A}/api/health")
    code_b, _ = http_get(f"{B}/api/health")
    check(code_a == 200, "A 实例 reload 后仍健康")
    check(code_b == 200, "B 实例未受影响，仍健康")

    # 3. 数据库没有残留锁与僵死事务
    snap = await db_snapshot()
    check(snap["stale"] == 0, f"无僵死事务（当前 {snap['trx']} 个，>30s 的 {snap['stale']} 个）")
    check(snap["pending_ddl"] == 0, f"无挂起的 DDL / 元数据锁等待（{snap['pending_ddl']} 个）")

    print("=" * 66, flush=True)
    print(f"[结果] 通过 {_pass} 项，失败 {_fail} 项", flush=True)
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
