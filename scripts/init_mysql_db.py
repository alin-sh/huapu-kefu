# -*- coding: utf-8 -*-
"""初始化 MySQL 会话库：建库 + 建表 + 打印授权 SQL。

用法：
    uv run python scripts/init_mysql_db.py            # 用 .env 里的账号建库建表
    uv run python scripts/init_mysql_db.py --grant    # 只打印建号授权 SQL
    uv run python scripts/init_mysql_db.py --check    # 只检查连通性与表是否存在

说明：
- 账号密码从项目根目录 .env 读取（MYSQL_HOST / MYSQL_PORT / MYSQL_USER / MYSQL_PASSWORD / MYSQL_DB）
- 服务端启动时会自动建表，这个脚本主要用于提前建库、排查连接问题
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pymysql
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from kb.mysql_checkpointer import SCHEMA_CHECKPOINTS, SCHEMA_WRITES  # noqa: E402
from kb.mysql_config import MySQLConfig  # noqa: E402
from kb.mysql_store import SCHEMA_MESSAGES, SCHEMA_SESSIONS  # noqa: E402


def grant_sql(cfg: MySQLConfig, user: str = "kefu", password: str = "Kefu@2026") -> str:
    """给客服系统单独建一个账号，避免直接使用 root。"""
    return f"""-- 在 MySQL 服务器上用 root 执行下面几条（先建库）
CREATE DATABASE IF NOT EXISTS `{cfg.database}` DEFAULT CHARACTER SET utf8mb4;

-- 专用账号：只对客服库有权限
CREATE USER IF NOT EXISTS '{user}'@'%' IDENTIFIED BY '{password}';
GRANT ALL PRIVILEGES ON `{cfg.database}`.* TO '{user}'@'%';
FLUSH PRIVILEGES;

-- 如果目标服务器是 MySQL 5.5（没有 CREATE USER IF NOT EXISTS），改用下面这条：
-- CREATE USER '{user}'@'%' IDENTIFIED BY '{password}';
-- GRANT ALL PRIVILEGES ON `{cfg.database}`.* TO '{user}'@'%';
-- FLUSH PRIVILEGES;

-- 然后把 .env 改成：
-- MYSQL_USER={user}
-- MYSQL_PASSWORD={password}
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="初始化 MySQL 会话库")
    parser.add_argument("--grant", action="store_true", help="只打印授权 SQL")
    parser.add_argument("--check", action="store_true", help="只检查连通性")
    args = parser.parse_args()

    cfg = MySQLConfig.from_env()

    if args.grant:
        print(grant_sql(cfg))
        return 0

    print(f"[*] 目标数据库：{cfg.safe_dsn}")
    try:
        conn = pymysql.connect(
            host=cfg.host,
            port=cfg.port,
            user=cfg.user,
            password=cfg.password,
            connect_timeout=cfg.connect_timeout,
            charset=cfg.charset,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[×] 连接失败：{exc}")
        print("\n请检查 .env 里的 MYSQL_HOST / MYSQL_USER / MYSQL_PASSWORD，")
        print("或用下面的命令生成专用账号授权 SQL：")
        print("    uv run python scripts/init_mysql_db.py --grant")
        return 1

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION(), CURRENT_USER()")
            version, current = cur.fetchone()
            print(f"[√] 已连接：MySQL {version}，当前用户 {current}")

            cur.execute(
                "CREATE DATABASE IF NOT EXISTS `%s` DEFAULT CHARACTER SET utf8mb4"
                % cfg.database.replace("`", "")
            )
            cur.execute("USE `%s`" % cfg.database.replace("`", ""))
            print(f"[√] 数据库就绪：{cfg.database}")

            for name, ddl in (
                ("chat_sessions", SCHEMA_SESSIONS),
                ("chat_messages", SCHEMA_MESSAGES),
                ("checkpoints", SCHEMA_CHECKPOINTS),
                ("checkpoint_writes", SCHEMA_WRITES),
            ):
                cur.execute(ddl)
                print(f"[√] 表就绪：{name}")

            if not args.check:
                cur.execute(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME",
                    (cfg.database,),
                )
                tables = [r[0] for r in cur.fetchall()]
                print(f"[√] 当前表清单：{', '.join(tables)}")
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        print(f"[×] 初始化失败：{exc}")
        return 1
    finally:
        conn.close()

    print("\n完成。启动客服服务后，每个会话的提问与回复都会写入该库。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
