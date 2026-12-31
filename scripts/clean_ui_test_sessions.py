# -*- coding: utf-8 -*-
"""清理回归脚本产生的测试会话及其关联数据。

clean_test_data.py 判定测试数据时依赖 visitor_id 是否形如 u<数字>，
而 UI 回归脚本（verify_*_ui.js）会用真实登录账号发起会话，因此这些会话
被判定为「真实登录用户」而残留。本脚本按回归脚本约定的 session_id 前缀
做定向清理。

用法：
    python scripts/clean_ui_test_sessions.py            # dry-run，只报告
    python scripts/clean_ui_test_sessions.py --execute   # 真正删除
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

# 各 UI 回归脚本使用的会话 id 前缀
UI_TEST_PREFIXES = (
    "s-p0ui-", "s-escui-", "s-single-", "s-probe-", "s-handoff-",
    "s-p0-", "s-auth-", "s-hist-", "s-agent-", "s-hltest-", "e2e-",
    "s-e2e", "s-reopen-", "s-contradict-", "s-console-", "seed-",
    "s-idle-", "s-cset-", "s-v4-", "s-tab-",
    "s-count-", "s-abuse-",
    "acct-test-", "final-", "dual-", "verify-", "timing-",
)

# Playwright / 无头浏览器指纹，真实用户不会出现
UI_TEST_UA_MARKERS = ("headlesschrome",)


async def main() -> int:
    parser = argparse.ArgumentParser(description="清理 UI 回归产生的测试会话")
    parser.add_argument("--execute", action="store_true", help="真正执行删除（默认 dry-run）")
    parser.add_argument("--ids", nargs="*", default=[],
                        help="额外指定要清理的精确 session_id（逗号分隔也可），"
                             "用于清理手动测试留下的会话")
    args = parser.parse_args()

    cfg = MySQLConfig.from_env()
    if not cfg.enabled:
        print("MYSQL_ENABLED=0，未执行任何操作。")
        return 0

    async with aiomysql.create_pool(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, db=cfg.database, minsize=1, maxsize=3,
    ) as pool:
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                # 1. 找出测试会话
                like_clauses = " OR ".join(
                    ["session_id LIKE %s"] * len(UI_TEST_PREFIXES))
                params = [p + "%" for p in UI_TEST_PREFIXES]

                await cur.execute(
                    f"SELECT session_id, visitor_id FROM chat_sessions "
                    f"WHERE {like_clauses}", params)
                sessions = list(await cur.fetchall())

                # 追加：无头浏览器指纹的会话（Playwright 回归产物）
                ua_clauses = " OR ".join(
                    ["user_agent LIKE %s"] * len(UI_TEST_UA_MARKERS))
                await cur.execute(
                    f"SELECT session_id, visitor_id FROM chat_sessions "
                    f"WHERE {ua_clauses}", [f"%{m}%" for m in UI_TEST_UA_MARKERS])
                ua_sessions = await cur.fetchall()

                known = {s[0] for s in sessions}
                for row in ua_sessions:
                    if row[0] not in known:
                        sessions.append(row)
                        known.add(row[0])

                # 追加显式指定的 session_id（手动测试留下的会话）
                explicit = []
                for item in args.ids:
                    explicit.extend(x.strip() for x in item.split(",") if x.strip())
                if explicit:
                    await cur.execute(
                        f"SELECT session_id, visitor_id FROM chat_sessions "
                        f"WHERE session_id IN ({','.join(['%s'] * len(explicit))})",
                        explicit)
                    for row in await cur.fetchall():
                        if row[0] not in known:
                            sessions.append(row)
                            known.add(row[0])

                sids = [r[0] for r in sessions]
                if not sids:
                    print("[完成] 没有需要清理的测试会话。")
                    return 0

                placeholders = ",".join(["%s"] * len(sids))
                print(f"[待清理] 测试会话 {len(sids)} 条：")
                for sid, vid in sessions[:20]:
                    print(f"  - {sid}  (visitor={vid})")
                if len(sessions) > 20:
                    print(f"  ... 其余 {len(sessions) - 20} 条省略")

                if not args.execute:
                    print("\n[dry-run] 未执行删除，加 --execute 真正执行。")
                    return 0

                # 2. 关联表清理（MySQL 5.5 不支持在同一语句里子查询同表）
                #    handoff_messages / handoff_rating 通过 lead_id 关联
                await cur.execute(
                    f"SELECT id FROM handoff_leads "
                    f"WHERE session_id IN ({placeholders})", sids)
                lead_ids = [int(r[0]) for r in await cur.fetchall()]

                for sql in (
                    f"DELETE FROM chat_messages WHERE session_id IN ({placeholders})",
                    f"DELETE FROM handoff_escalation WHERE session_id IN ({placeholders})",
                    f"DELETE FROM handoff_leads WHERE session_id IN ({placeholders})",
                    f"DELETE FROM chat_sessions WHERE session_id IN ({placeholders})",
                ):
                    await cur.execute(sql, sids)
                    print(f"  {sql.split(' FROM ')[1].split(' WHERE')[0]}: "
                          f"删除 {cur.rowcount} 条")

                if lead_ids:
                    lp = ",".join(["%s"] * len(lead_ids))
                    for table in ("handoff_messages", "handoff_rating"):
                        await cur.execute(
                            f"DELETE FROM {table} WHERE lead_id IN ({lp})", lead_ids)
                        print(f"  {table}: 删除 {cur.rowcount} 条")

                # 3. 孤儿 checkpoint / writes 回收
                await cur.execute(
                    "DELETE cw FROM checkpoint_writes cw "
                    "LEFT JOIN checkpoints cp ON cp.checkpoint_id = cw.checkpoint_id "
                    "WHERE cp.checkpoint_id IS NULL")
                print(f"  孤儿 checkpoint_writes: 删除 {cur.rowcount} 条")
                await cur.execute(
                    "DELETE FROM checkpoints WHERE checkpoint_id NOT IN "
                    "(SELECT checkpoint_id FROM checkpoint_writes)")
                print(f"  孤儿 checkpoints: 删除 {cur.rowcount} 条")

                await conn.commit()

    print("\n[完成] 测试会话已清理。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
