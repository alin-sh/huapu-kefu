# -*- coding: utf-8 -*-
"""MySQL 连接配置：统一从环境变量读取，供会话存储与 LangGraph checkpointer 复用。

环境变量：
- MYSQL_ENABLED           1=启用 MySQL（默认 1），0=完全关闭（退回本地 SQLite）
- MYSQL_HOST              数据库地址，默认 127.0.0.1
- MYSQL_PORT              端口，默认 3306
- MYSQL_USER              账号，默认 root
- MYSQL_PASSWORD          密码
- MYSQL_DB                库名，默认 huapu_kefu
- MYSQL_MIN_POOL/MAX_POOL 连接池大小，默认 1/8
- MYSQL_CONNECT_TIMEOUT   连接超时（秒），默认 8
- MYSQL_BATCH_SIZE        单批写入消息条数，默认 30
- MYSQL_FLUSH_INTERVAL    批量落盘间隔（秒），默认 0.5
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except (TypeError, ValueError):
        return default


@dataclass
class MySQLConfig:
    """一份可复用的 MySQL 连接参数。"""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "root"
    password: str = ""
    database: str = "huapu_kefu"
    minsize: int = 1
    maxsize: int = 8
    connect_timeout: int = 8
    charset: str = "utf8mb4"
    batch_size: int = 30
    flush_interval: float = 0.5

    @classmethod
    def from_env(cls) -> "MySQLConfig":
        return cls(
            enabled=_env_bool("MYSQL_ENABLED", True),
            host=os.getenv("MYSQL_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("MYSQL_PORT", 3306),
            user=os.getenv("MYSQL_USER", "root").strip() or "root",
            password=os.getenv("MYSQL_PASSWORD", ""),
            database=os.getenv("MYSQL_DB", "huapu_kefu").strip() or "huapu_kefu",
            minsize=max(1, _env_int("MYSQL_MIN_POOL", 1)),
            maxsize=max(1, _env_int("MYSQL_MAX_POOL", 8)),
            connect_timeout=max(1, _env_int("MYSQL_CONNECT_TIMEOUT", 8)),
            charset=os.getenv("MYSQL_CHARSET", "utf8mb4").strip() or "utf8mb4",
            batch_size=max(1, _env_int("MYSQL_BATCH_SIZE", 30)),
            flush_interval=max(0.05, _env_float("MYSQL_FLUSH_INTERVAL", 0.5)),
        )

    @property
    def safe_dsn(self) -> str:
        """用于日志的脱敏连接串，不含密码。"""
        return f"mysql://{self.user}@{self.host}:{self.port}/{self.database}"
