# -*- coding: utf-8 -*-
"""管理账号密码登录的内置账号。

用法：
    # 查看现有账号
    python scripts/manage_accounts.py list

    # 新增或重置账号（密码以 PBKDF2 加盐哈希入库，不落明文）
    python scripts/manage_accounts.py set huapu_admin '新密码' --nickname '系统管理员'

    # 停用 / 启用
    python scripts/manage_accounts.py disable huapu_admin
    python scripts/manage_accounts.py enable  huapu_admin

    # 解除因连续输错而触发的锁定
    python scripts/manage_accounts.py unlock huapu_admin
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
from kb.auth_store import AuthStore  # noqa: E402


async def cmd_list() -> int:
    cfg = MySQLConfig.from_env()
    store = AuthStore(cfg)
    if not await store.start():
        print(f"[失败] 无法连接数据库：{store.last_error}")
        return 1
    try:
        accounts = await store.list_accounts()
        if not accounts:
            print("暂无账号。")
            return 0
        print(f"{'ID':<5}{'账号':<20}{'显示名':<16}{'状态':<10}{'内置':<6}{'失败':<6}{'登录次数'}")
        for a in accounts:
            print(f"{a.get('id', ''):<5}{a.get('username', ''):<20}"
                  f"{(a.get('nickname') or ''):<16}{a.get('status', ''):<10}"
                  f"{'是' if a.get('is_builtin') else '否':<6}"
                  f"{a.get('fail_count', 0):<6}{a.get('login_count', 0)}")
        return 0
    finally:
        await store.close()


async def cmd_set(username: str, password: str, nickname: str) -> int:
    cfg = MySQLConfig.from_env()
    store = AuthStore(cfg)
    if not await store.start():
        print(f"[失败] 无法连接数据库：{store.last_error}")
        return 1
    try:
        await store.ensure_account(username, password, nickname or username)
        print(f"[完成] 账号 {username} 已就绪（密码以 PBKDF2 加盐哈希存储）")
        print("提示：若服务通过 BUILTIN_ACCOUNTS 启动，重启服务会用环境变量里的密码覆盖此处设置。")
        return 0
    finally:
        await store.close()


async def cmd_status(username: str, status: str) -> int:
    cfg = MySQLConfig.from_env()
    store = AuthStore(cfg)
    if not await store.start():
        print(f"[失败] 无法连接数据库：{store.last_error}")
        return 1
    try:
        async with store.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE auth_accounts SET status=%s WHERE username=%s", (status, username)
                )
                if cur.rowcount == 0:
                    print(f"[失败] 账号 {username} 不存在")
                    return 1
        print(f"[完成] 账号 {username} 已{('启用' if status == 'active' else '停用')}")
        return 0
    finally:
        await store.close()


async def cmd_unlock(username: str) -> int:
    cfg = MySQLConfig.from_env()
    store = AuthStore(cfg)
    if not await store.start():
        print(f"[失败] 无法连接数据库：{store.last_error}")
        return 1
    try:
        async with store.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE auth_accounts SET fail_count=0, locked_until=NULL WHERE username=%s",
                    (username,),
                )
                if cur.rowcount == 0:
                    print(f"[失败] 账号 {username} 不存在")
                    return 1
        print(f"[完成] 账号 {username} 的失败计数与锁定已清除")
        return 0
    finally:
        await store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="管理账号密码登录的内置账号")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出全部账号")

    p_set = sub.add_parser("set", help="新增或重置账号")
    p_set.add_argument("username")
    p_set.add_argument("password")
    p_set.add_argument("--nickname", default="")

    p_disable = sub.add_parser("disable", help="停用账号")
    p_disable.add_argument("username")

    p_enable = sub.add_parser("enable", help="启用账号")
    p_enable.add_argument("username")

    p_unlock = sub.add_parser("unlock", help="解除锁定")
    p_unlock.add_argument("username")

    args = parser.parse_args()
    if args.cmd == "list":
        return asyncio.run(cmd_list())
    if args.cmd == "set":
        return asyncio.run(cmd_set(args.username, args.password, args.nickname))
    if args.cmd == "disable":
        return asyncio.run(cmd_status(args.username, "disabled"))
    if args.cmd == "enable":
        return asyncio.run(cmd_status(args.username, "active"))
    if args.cmd == "unlock":
        return asyncio.run(cmd_unlock(args.username))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
