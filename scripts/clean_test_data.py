# -*- coding: utf-8 -*-
"""清理会话库中的测试数据。

需求背景：开发/回归阶段产生的会话（pytest、testclient、HeadlessChrome 等）
不应留在面向真实用户的生产库中。此脚本按可识别的特征删除：

- session_id 以 test-/http-/stream-/prod-/repro-/old-/new-/fix-/s-auth 等测试前缀开头
- visitor_id 不是 u<数字> 形式（真实登录用户记为 u<id>）
- user_agent 为 pytest / testclient / repro / ab 等测试标识

同时清理对应的 chat_messages，以及 chat_sessions 中没有真实用户归属的 auth 记录。

用法：
    python scripts/clean_test_data.py --dry-run     # 只看会删什么
    python scripts/clean_test_data.py --execute     # 真正删除
    python scripts/clean_test_data.py --execute --keep-users  # 保留测试用户
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import aiomysql  # noqa: E402

from kb.mysql_config import MySQLConfig  # noqa: E402

# 测试用的 user_agent 特征（小写匹配）
TEST_UA_MARKERS = ("pytest", "testclient", "repro", "python-urllib")
# 测试脚本约定的会话 id 前缀（即使归属到真实用户，也属于脚本产生的数据）
TEST_SESSION_PREFIXES = ("test-", "stress-", "http-", "stream-", "prod-",
                         "repro-", "old-", "new-", "fix-", "s-auth", "s-repro",
                         "s-p0-", "s-handoff-")
# 转人工留资里由回归脚本产生的会话 id 前缀（s-p0-* 来自 verify_p0.py）
TEST_LEAD_SESSION_PREFIXES = ("s-p0-", "s-handoff-")


def _is_test_session(row: dict) -> tuple[bool, str]:
    """判断一行会话是否为测试数据，返回 (是否测试数据, 原因)。

    判定原则：生产环境 AUTH_REQUIRED=1，所有真实会话都必须归属某个
    登录用户（visitor_id 形如 u<id>）。因此凡是没有真实用户归属的
    会话，都是开发/回归阶段留下的数据。
    另按前缀识别脚本约定的测试会话 id——这类数据即使挂在真实用户名下，
    也来自自动化脚本，应一并清理。
    """
    session_id = (row.get("session_id") or "").lower()
    visitor_id = (row.get("visitor_id") or "").lower()
    ua = (row.get("user_agent") or "").lower()

    for prefix in TEST_SESSION_PREFIXES:
        if session_id.startswith(prefix):
            return True, f"测试会话 id 前缀：{prefix}"
    if visitor_id.startswith("u") and visitor_id[1:].isdigit():
        return False, "真实登录用户"
    if any(marker in ua for marker in TEST_UA_MARKERS):
        return True, f"测试 user_agent：{row.get('user_agent')}"
    if visitor_id and visitor_id == session_id:
        return True, "匿名访客会话（未登录）"
    return True, f"无真实用户归属的会话（{session_id}）"


async def main() -> int:
    parser = argparse.ArgumentParser(description="清理会话库中的测试数据")
    parser.add_argument("--execute", action="store_true", help="真正执行删除（默认 dry-run）")
    parser.add_argument("--keep-users", action="store_true", help="保留 auth_users 里的测试手机号")
    args = parser.parse_args()

    cfg = MySQLConfig.from_env()
    if not cfg.enabled:
        print("MYSQL_ENABLED=0，未执行任何操作。")
        return 0

    conn = await aiomysql.connect(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, db=cfg.database, charset=cfg.charset,
        autocommit=False,
    )
    try:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT session_id, visitor_id, user_agent, client_ip, first_question "
                "FROM chat_sessions ORDER BY created_at"
            )
            rows = await cur.fetchall()

            test_rows = []
            keep_rows = []
            for row in rows:
                is_test, reason = _is_test_session(row)
                (test_rows if is_test else keep_rows).append((row, reason))

            print(f"数据库：{cfg.safe_dsn}")
            print(f"会话总数 {len(rows)}，其中测试数据 {len(test_rows)} 条，保留 {len(keep_rows)} 条\n")
            for row, reason in test_rows:
                q = (row.get("first_question") or "")[:34]
                print(f"  [删] {row['session_id']:38s} {row.get('visitor_id', ''):20s} {reason} | {q}")
            for row, reason in keep_rows:
                q = (row.get("first_question") or "")[:34]
                print(f"  [留] {row['session_id']:38s} {row.get('visitor_id', ''):20s} {reason} | {q}")

            if not args.execute:
                print("\n[dry-run] 未做任何修改，加 --execute 执行删除。")
                return 0

            ids = [r["session_id"] for r, _ in test_rows]
            if ids:
                placeholders = ",".join(["%s"] * len(ids))
                await cur.execute(
                    f"DELETE FROM chat_messages WHERE session_id IN ({placeholders})", ids
                )
                deleted_msg = cur.rowcount
                await cur.execute(
                    f"DELETE FROM chat_sessions WHERE session_id IN ({placeholders})", ids
                )
                deleted_sess = cur.rowcount
            else:
                deleted_msg = deleted_sess = 0

            deleted_codes = 0
            if not args.keep_users:
                await cur.execute(
                    "DELETE a FROM auth_codes a LEFT JOIN auth_users u ON a.phone = u.phone "
                    "WHERE u.id IS NULL"
                )
                deleted_codes = cur.rowcount

            # 清理回归脚本产生的转人工留资（真实用户留资保留）
            deleted_leads = 0
            try:
                await cur.execute("SELECT id, session_id FROM handoff_leads")
                lead_rows = await cur.fetchall()
                lead_ids = [
                    r["id"] for r in lead_rows
                    if any((r.get("session_id") or "").startswith(p)
                           for p in TEST_LEAD_SESSION_PREFIXES)
                ]
                if lead_ids:
                    placeholders = ",".join(["%s"] * len(lead_ids))
                    await cur.execute(
                        f"DELETE FROM handoff_leads WHERE id IN ({placeholders})", lead_ids
                    )
                    deleted_leads = cur.rowcount
            except Exception as exc:  # noqa: BLE001
                print(f"[提示] handoff_leads 清理跳过：{type(exc).__name__}: {exc}")

            # 清理孤儿 checkpointer 数据：会话已删除但 checkpoint/checkpoint_writes 仍在
            # 这部分随每次回归不断累积，不清理会让 MySQL 无限膨胀。
            deleted_cp = deleted_wr = 0
            try:
                await cur.execute(
                    "DELETE cp FROM checkpoints cp LEFT JOIN chat_sessions s "
                    "ON s.session_id = cp.thread_id WHERE s.session_id IS NULL"
                )
                deleted_cp = cur.rowcount
                await cur.execute(
                    "DELETE w FROM checkpoint_writes w LEFT JOIN chat_sessions s "
                    "ON s.session_id = w.thread_id WHERE s.session_id IS NULL"
                )
                deleted_wr = cur.rowcount
            except Exception as exc:  # noqa: BLE001
                print(f"[提示] checkpoint 清理跳过：{type(exc).__name__}: {exc}")

            await conn.commit()
            print(
                f"\n[完成] 删除会话 {deleted_sess} 条、消息 {deleted_msg} 条、"
                f"孤立验证码 {deleted_codes} 条、测试留资 {deleted_leads} 条、"
                f"孤儿 checkpoint {deleted_cp} 条 / writes {deleted_wr} 条"
            )
            return 0
    except Exception as exc:  # noqa: BLE001
        await conn.rollback()
        print(f"[失败] {type(exc).__name__}: {exc}")
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
