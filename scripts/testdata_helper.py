# -*- coding: utf-8 -*-
"""回归脚本的共享测试数据清理。

背景：本系统规定「一个用户同时只有一张活跃工单」。这条规则是对的，
但会让回归脚本互相干扰——上一个脚本给 huapu_service 留了一张
handling 状态的工单，下一个脚本再让同一账号表达转人工时，系统会
按规则把新问题并入那张旧单，于是断言"是否新建了工单"必然失败。

所以每个会建工单的回归脚本，开头都要先把这些账号的活跃工单清干净。
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def close_active_leads(visitor_ids: list[str]) -> int:
    """关掉这些访客名下所有未关闭的工单，并清掉它们的升级状态。

    返回被关掉的工单数。数据库不可用时返回 0 且不抛异常——
    清理失败不该让回归结论失真。
    """
    ids = [v for v in (visitor_ids or []) if v]
    if not ids:
        return 0
    _load_env()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import aiomysql
        from kb.mysql_config import MySQLConfig
    except Exception:  # noqa: BLE001
        return 0

    async def _run() -> int:
        cfg = MySQLConfig.from_env()
        if not cfg.enabled:
            return 0
        conn = await aiomysql.connect(
            host=cfg.host, port=cfg.port, user=cfg.user,
            password=cfg.password, db=cfg.database, autocommit=True)
        try:
            async with conn.cursor() as cur:
                placeholders = ",".join(["%s"] * len(ids))
                await cur.execute(
                    "UPDATE handoff_leads SET status='closed', "
                    f"closed_at=NOW(), updated_at=NOW() "
                    f"WHERE visitor_id IN ({placeholders}) AND status <> 'closed'",
                    ids)
                closed = cur.rowcount
                await cur.execute(
                    "DELETE FROM handoff_escalation "
                    f"WHERE visitor_id IN ({placeholders})", ids)
            return closed
        finally:
            conn.close()

    try:
        return asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        print(f"  [清理] 关闭测试工单失败（不影响结论）：{exc}", flush=True)
        return 0


def _visitor_ids_for(usernames: list[str]) -> list[str]:
    """账号名 → visitor_id（u<user_id>）。

    不硬编码映射：账号可能被重建、user_id 也会变，
    这里直接查 auth_accounts 拿当前值。
    """
    names = [u for u in usernames if u]
    if not names:
        return []
    _load_env()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import aiomysql
        from kb.mysql_config import MySQLConfig
    except Exception:  # noqa: BLE001
        return []

    async def _run() -> list[str]:
        cfg = MySQLConfig.from_env()
        if not cfg.enabled:
            return []
        conn = await aiomysql.connect(
            host=cfg.host, port=cfg.port, user=cfg.user,
            password=cfg.password, db=cfg.database, autocommit=True)
        try:
            async with conn.cursor() as cur:
                placeholders = ",".join(["%s"] * len(names))
                await cur.execute(
                    "SELECT username, user_id FROM auth_accounts "
                    f"WHERE username IN ({placeholders})", names)
                rows = await cur.fetchall()
            return [f"u{int(r[1])}" for r in rows]
        finally:
            conn.close()

    try:
        return asyncio.run(_run())
    except Exception:  # noqa: BLE001
        return []


def cleanup_test_leads(*usernames: str) -> int:
    """按账号名清理活跃工单（一个用户同时只能有一张活跃工单）。"""
    ids = _visitor_ids_for(list(usernames))
    if not ids:
        return 0
    n = close_active_leads(ids)
    if n:
        print(f"  [清理] 已关闭 {n} 张遗留的活跃测试工单", flush=True)
    return n


def purge_leads_by_session_prefix(prefix: str) -> int:
    """彻底删除某个会话前缀的测试工单及其消息/评价/升级状态。

    与 close_active_leads 的区别：那个只关单（保留历史记录），
    这个会把记录一起删掉。适合专门验证某条流程的脚本自产自销——
    它建的 closed 工单如果留在库里，会被别的脚本的
    「别的用户查不到该工单」这类归属断言误判为数据污染。
    """
    if not prefix:
        return 0
    _load_env()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import aiomysql
        from kb.mysql_config import MySQLConfig
    except Exception:  # noqa: BLE001
        return 0

    async def _run() -> int:
        cfg = MySQLConfig.from_env()
        if not cfg.enabled:
            return 0
        conn = await aiomysql.connect(
            host=cfg.host, port=cfg.port, user=cfg.user,
            password=cfg.password, db=cfg.database, autocommit=True)
        try:
            async with conn.cursor() as cur:
                like = prefix + "%"
                await cur.execute(
                    "SELECT id FROM handoff_leads WHERE session_id LIKE %s", (like,))
                lead_ids = [int(r[0]) for r in await cur.fetchall()]
                if not lead_ids:
                    return 0
                ph = ",".join(["%s"] * len(lead_ids))
                # MySQL 5.5 不支持在 DELETE 里子查询同一张表，
                # 所以先按外键把关联表清掉，再删主表。
                await cur.execute(
                    f"DELETE FROM handoff_messages WHERE lead_id IN ({ph})", lead_ids)
                await cur.execute(
                    f"DELETE FROM handoff_rating WHERE lead_id IN ({ph})", lead_ids)
                await cur.execute(
                    "DELETE FROM handoff_leads WHERE session_id LIKE %s", (like,))
                await cur.execute(
                    "DELETE FROM handoff_escalation WHERE session_id LIKE %s", (like,))
                return len(lead_ids)
        finally:
            conn.close()

    try:
        return asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        print(f"  [清理] 删除测试工单失败（不影响结论）：{exc}", flush=True)
        return 0
