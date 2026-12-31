"""彻底清理指定前缀的测试会话（含 chat_messages / chat_sessions）。

给"手工测试会话"用：clean_ui_test_sessions.py 只认"前缀白名单 + 无头浏览器 UA"，
手动在真实浏览器里测出来的会话两个条件都不满足，会被漏掉。

用法：
    .venv/Scripts/python.exe scripts/purge_sessions.py s-p0-t3 s-mxej747s-
"""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


async def run(prefixes: list[str]) -> tuple[int, int]:
    import aiomysql
    from kb.mysql_config import MySQLConfig

    cfg = MySQLConfig.from_env()
    conn = await aiomysql.connect(host=cfg.host, port=cfg.port, user=cfg.user,
                                  password=cfg.password, db=cfg.database,
                                  autocommit=True)
    try:
        async with conn.cursor() as cur:
            sess = 0
            msgs = 0
            for p in prefixes:
                like = p + "%"
                await cur.execute(
                    "SELECT COUNT(*) FROM chat_messages WHERE session_id LIKE %s", (like,))
                msgs += int((await cur.fetchone())[0])
                await cur.execute(
                    "DELETE FROM chat_messages WHERE session_id LIKE %s", (like,))
                await cur.execute(
                    "SELECT COUNT(*) FROM chat_sessions WHERE session_id LIKE %s", (like,))
                sess += int((await cur.fetchone())[0])
                await cur.execute(
                    "DELETE FROM chat_sessions WHERE session_id LIKE %s", (like,))
            return sess, msgs
    finally:
        conn.close()


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: purge_sessions.py <会话前缀> [前缀2 ...]")
        return 2
    load_env()
    prefixes = sys.argv[1:]
    sess, msgs = asyncio.run(run(prefixes))
    print(f"[清理] chat_sessions 删除 {sess} 条，chat_messages 删除 {msgs} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
