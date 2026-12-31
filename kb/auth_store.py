# -*- coding: utf-8 -*-
"""手机号验证码登录 + 账号密码登录：用户、账号、验证码与登录态的存储。

四张表（MySQL 5.5 兼容，不用 JSON 类型/函数）：
- auth_users      注册用户，手机号唯一
- auth_accounts   账号密码登录的账号（固定账号 / 后台开通账号）
- auth_codes      短信验证码，含有效期、尝试次数、使用状态
- auth_sessions   登录态（token），带过期时间与最后活跃时间

安全约定：
- 验证码只存哈希，不存明文；过期即失效，一次性使用
- 登录 token 只存哈希（sha256），库里泄露也无法直接冒用
- 密码用 PBKDF2-HMAC-SHA256 加盐哈希，不存明文，也不用可逆加密
- 所有写操作走异步池，不阻塞 SSE 流式输出
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import random
import time
from datetime import datetime, timedelta
from typing import Any

import aiomysql

from kb.mysql_config import MySQLConfig

# 建库连接重试次数：多实例同时启动会争元数据锁，1213 死锁需要重试
_CONNECT_RETRY = 4

# ---------------------------------------------------------------- 表结构

SCHEMA_USERS = """
CREATE TABLE IF NOT EXISTS auth_users (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  phone         VARCHAR(20) NOT NULL COMMENT '手机号',
  nickname      VARCHAR(64) NOT NULL DEFAULT '' COMMENT '昵称',
  status        VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active/disabled',
  login_count   INT NOT NULL DEFAULT 0 COMMENT '累计登录次数',
  last_login_at DATETIME NULL,
  created_at    DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_phone (phone),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_ACCOUNTS = """
CREATE TABLE IF NOT EXISTS auth_accounts (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  username      VARCHAR(64) NOT NULL COMMENT '登录账号',
  password_hash VARCHAR(128) NOT NULL COMMENT 'PBKDF2 派生密钥（十六进制）',
  salt          VARCHAR(64) NOT NULL DEFAULT '' COMMENT '随机盐（十六进制）',
  nickname      VARCHAR(64) NOT NULL DEFAULT '' COMMENT '显示名',
  user_id       BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '关联 auth_users.id',
  role          VARCHAR(16) NOT NULL DEFAULT 'user' COMMENT '角色 user普通用户/agent客服/admin管理员',
  status        VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active/disabled',
  is_builtin    TINYINT NOT NULL DEFAULT 0 COMMENT '1=内置固定账号，不可删除',
  fail_count    INT NOT NULL DEFAULT 0 COMMENT '连续失败次数',
  locked_until  DATETIME NULL COMMENT '锁定截止时间',
  login_count   INT NOT NULL DEFAULT 0,
  last_login_at DATETIME NULL,
  created_at    DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_username (username),
  KEY idx_status (status),
  KEY idx_role (role)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_CODES = """
CREATE TABLE IF NOT EXISTS auth_codes (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  phone        VARCHAR(20) NOT NULL,
  code_hash    CHAR(64) NOT NULL COMMENT '验证码 sha256',
  scene        VARCHAR(16) NOT NULL DEFAULT 'login' COMMENT 'login/register',
  expires_at   DATETIME NOT NULL,
  attempts     INT NOT NULL DEFAULT 0 COMMENT '已尝试次数',
  used         TINYINT NOT NULL DEFAULT 0 COMMENT '是否已使用',
  client_ip    VARCHAR(45) CHARACTER SET ascii NOT NULL DEFAULT '',
  created_at   DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_phone_scene (phone, scene, used),
  KEY idx_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_AUTH_SESSIONS = """
CREATE TABLE IF NOT EXISTS auth_sessions (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  token_hash     CHAR(64) NOT NULL COMMENT '登录 token 的 sha256',
  user_id        BIGINT UNSIGNED NOT NULL,
  phone          VARCHAR(20) NOT NULL,
  client_ip      VARCHAR(45) CHARACTER SET ascii NOT NULL DEFAULT '',
  user_agent     VARCHAR(255) NOT NULL DEFAULT '',
  login_type     VARCHAR(16) NOT NULL DEFAULT 'phone' COMMENT 'phone/account',
  expires_at     DATETIME NOT NULL,
  last_active_at DATETIME NOT NULL,
  created_at     DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_token (token_hash),
  KEY idx_user (user_id),
  KEY idx_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# ---------------------------------------------------------------- 工具函数


def hash_value(raw: str) -> str:
    """sha256 十六进制摘要。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# 密码哈希参数：PBKDF2-HMAC-SHA256，20 万次迭代
PASSWORD_ITERATIONS = 200_000
PASSWORD_SALT_BYTES = 16


def generate_salt() -> str:
    """生成随机盐（十六进制）。"""
    return os.urandom(PASSWORD_SALT_BYTES).hex()


def hash_password(password: str, salt: str) -> str:
    """密码加盐哈希：PBKDF2-HMAC-SHA256。

    数据库里只保存派生密钥与盐，不保存明文，也不做可逆加密——
    库被拖走也无法反推出原始密码。
    """
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PASSWORD_ITERATIONS,
    )
    return dk.hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    """校验密码。使用恒定时间比较，避免通过响应时间逐字节猜测。"""
    if not password or not salt or not expected_hash:
        return False
    actual = hash_password(password, salt)
    return hmac.compare_digest(actual, expected_hash)


def normalize_phone(phone: str) -> str:
    """手机号归一化：去空格/分隔符，保留前导 + 与数字。"""
    raw = (phone or "").strip()
    cleaned = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    if cleaned.startswith("+"):
        cleaned = "+" + cleaned[1:]
    return cleaned


# 账号角色：普通用户 / 客服专员 / 管理员
ROLE_USER = "user"
ROLE_AGENT = "agent"
ROLE_ADMIN = "admin"
VALID_ROLES = (ROLE_USER, ROLE_AGENT, ROLE_ADMIN)


def normalize_role(role: str) -> str:
    """归一化角色，取不到合法值时降级为普通用户。

    角色决定登录后能做什么：
    - user  普通用户，只能咨询与转人工
    - agent 客服专员，可以进入工作台接单回复
    - admin 管理员，可以进入工作台并调整优先级
    """
    value = (role or "").strip().lower()
    return value if value in VALID_ROLES else ROLE_USER


def is_staff_role(role: str) -> bool:
    """是否具备坐席能力（客服专员或管理员）。"""
    return normalize_role(role) in (ROLE_AGENT, ROLE_ADMIN)


def is_valid_phone(phone: str) -> bool:
    """校验中国大陆手机号：11 位，1 开头。"""
    digits = normalize_phone(phone).lstrip("+")
    if len(digits) != 11 or not digits.isdigit():
        return False
    return digits[0] == "1" and digits[1] in "3456789"


def mask_phone(phone: str) -> str:
    """脱敏手机号：138****8000。"""
    digits = normalize_phone(phone).lstrip("+")
    if len(digits) < 7:
        return digits
    return digits[:3] + "****" + digits[-4:]


def gen_code() -> str:
    """6 位数字验证码。"""
    return "".join(random.choice("0123456789") for _ in range(6))


def gen_token() -> str:
    """登录 token：32 位十六进制随机串。"""
    return "".join(random.choice("0123456789abcdef") for _ in range(32))


# ---------------------------------------------------------------- 内置账号

# 内置账号密码登录是"短信网关未接入"阶段的过渡方案：
# 短信验证的完整逻辑保留在库里，等真实服务商接入后即可继续使用。
# 账号与密码通过环境变量下发，不写死在代码里：
#   BUILTIN_ACCOUNTS=huapu_admin:密码:显示名,huapu_demo:密码:显示名
BUILTIN_ACCOUNTS_ENV = "BUILTIN_ACCOUNTS"
ACCOUNT_MAX_FAILS = 5           # 连续失败次数上限
ACCOUNT_LOCK_SECONDS = 300      # 触发上限后的锁定时长（秒）


def parse_builtin_accounts(raw: str) -> list[dict]:
    """解析 BUILTIN_ACCOUNTS。

    格式：账号:密码[:显示名[:角色]]，多项用逗号分隔。
    角色可选 user / agent / admin，省略时按账号名推断：
    含 admin 视为管理员，含 service/agent 视为客服专员，其余为普通用户。
    示例：huapu_admin:HuaPu@2026:系统管理员:admin
    """
    raw = (raw or "").strip()
    if not raw:
        return []
    out: list[dict] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        parts = item.split(":")
        if len(parts) < 2:
            continue
        username = parts[0].strip()
        password = parts[1]
        nickname = parts[2].strip() if len(parts) > 2 and parts[2].strip() else username
        if len(parts) > 3 and parts[3].strip():
            role = normalize_role(parts[3])
        else:
            role = _infer_role(username)
        if not username or not password:
            continue
        out.append({"username": username, "password": password,
                    "nickname": nickname, "role": role})
    return out


def _infer_role(username: str) -> str:
    """按账号名推断角色（仅在没有显式指定角色时兜底）。

    注意：不要把 "service" 推断成客服专员——本项目里 huapu_service 是
    普通客户账号（用来演示客户发起转人工），把它当坐席会让普通客户
    看不到「转人工」入口。角色以 BUILTIN_ACCOUNTS 里显式写的为准。
    """
    name = (username or "").lower()
    if "admin" in name:
        return ROLE_ADMIN
    if "kefu" in name or "agent" in name or "seat" in name:
        return ROLE_AGENT
    return ROLE_USER


def builtin_accounts_from_env() -> list[dict]:
    """从环境变量读取内置账号配置。"""
    return parse_builtin_accounts(os.getenv(BUILTIN_ACCOUNTS_ENV, ""))


# ---------------------------------------------------------------- 存储


class AuthStore:
    """用户 / 验证码 / 登录态的 MySQL 存储。"""

    CODE_TTL = 300          # 验证码有效期（秒）
    CODE_MAX_ATTEMPTS = 5   # 单个验证码最多尝试次数
    TOKEN_TTL = 7 * 24 * 3600  # 登录态有效期（秒）
    RESEND_INTERVAL = 60    # 同一手机号重发间隔（秒）

    def __init__(self, cfg: MySQLConfig | None = None) -> None:
        self.cfg = cfg or MySQLConfig.from_env()
        self.pool: aiomysql.Pool | None = None
        self.connected = False
        self.last_error = ""

    # ------------------------------------------------------------ 生命周期

    async def start(self) -> bool:
        """建连接池与表。成功返回 True。

        多个实例同时启动会争 MySQL 元数据锁，可能撞 1213 死锁。
        这时做退避重试，避免一个实例因为并发建表而整个认证不可用。
        """
        last_exc: Exception | None = None
        for attempt in range(1, _CONNECT_RETRY + 1):
            try:
                self.pool = await aiomysql.create_pool(
                    host=self.cfg.host,
                    port=self.cfg.port,
                    user=self.cfg.user,
                    password=self.cfg.password,
                    db=self.cfg.database,
                    minsize=1,
                    maxsize=4,
                    connect_timeout=self.cfg.connect_timeout,
                    autocommit=True,
                    charset=self.cfg.charset,
                )
                async with self.pool.acquire() as conn:
                    async with conn.cursor() as cur:
                        for ddl in (SCHEMA_USERS, SCHEMA_ACCOUNTS, SCHEMA_CODES, SCHEMA_AUTH_SESSIONS):
                            await cur.execute(ddl)
                        # CREATE TABLE IF NOT EXISTS 不会给已存在的表补字段，
                        # 这里为后加的列做一次幂等迁移
                        await self._ensure_columns(cur)
                self.connected = True
                self.last_error = ""
                if attempt > 1:
                    print(f"[auth-store] 第 {attempt} 次重试后连接成功", flush=True)
                print(f"[auth-store] 认证存储已连接：{self.cfg.safe_dsn}", flush=True)
                return True
            except Exception as exc:  # noqa: BLE001 - 认证不可用不应阻断服务启动
                last_exc = exc
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                await self.close()
                if attempt < _CONNECT_RETRY:
                    delay = 0.5 * attempt
                    print(f"[auth-store] 第 {attempt} 次连接失败（{exc}），"
                          f"{delay:.1f} 秒后重试", flush=True)
                    await asyncio.sleep(delay)
        print(f"[auth-store] 认证存储不可用：{self.last_error}", flush=True)
        return False

    async def close(self) -> None:
        if self.pool is not None:
            try:
                self.pool.close()
                await self.pool.wait_closed()
            except Exception:  # noqa: BLE001
                try:
                    self.pool.terminate()
                    await self.pool.wait_closed()
                except Exception:  # noqa: BLE001
                    pass
            self.pool = None
        self.connected = False

    async def _ensure_columns(self, cur) -> None:
        """为后加的列做幂等迁移。

        CREATE TABLE IF NOT EXISTS 在表已存在时不会补字段，
        所以新增列必须单独检查后再 ALTER，否则老库上会直接报
        "Unknown column"。
        """
        wanted = [
            ("auth_sessions", "login_type",
             "VARCHAR(16) NOT NULL DEFAULT 'phone' COMMENT 'phone/account'"),
            ("auth_accounts", "user_id", "BIGINT UNSIGNED NOT NULL DEFAULT 0"),
            ("auth_accounts", "fail_count", "INT NOT NULL DEFAULT 0"),
            ("auth_accounts", "locked_until", "DATETIME NULL"),
            ("auth_accounts", "role",
             "VARCHAR(16) NOT NULL DEFAULT 'user' COMMENT 'user/agent/admin'"),
        ]
        for table, column, ddl in wanted:
            try:
                await cur.execute(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE table_schema=DATABASE() AND table_name=%s AND column_name=%s",
                    (table, column),
                )
                row = await cur.fetchone()
                if row and int(row[0]) == 0:
                    await cur.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {ddl}")
                    print(f"[auth-store] 已为 {table} 补充字段 {column}", flush=True)
            except Exception as exc:  # noqa: BLE001 - 迁移失败不阻断启动
                # 多实例同时启动会撞上同一列：一方 ALTER 成功后另一方收到
                # 1060 Duplicate column。此时回查确认列已存在即视为成功。
                if "1060" in str(exc) or "Duplicate column" in str(exc):
                    try:
                        await cur.execute(
                            "SELECT COUNT(*) FROM information_schema.columns "
                            "WHERE table_schema=DATABASE() AND table_name=%s "
                            "AND column_name=%s",
                            (table, column),
                        )
                        row = await cur.fetchone()
                        if row and int(row[0]) > 0:
                            print(
                                f"[auth-store] {table}.{column} 已由其他实例补齐",
                                flush=True,
                            )
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                print(f"[auth-store] 字段迁移 {table}.{column} 失败：{exc}", flush=True)

    # ------------------------------------------------------------ 验证码

    async def code_can_send(self, phone: str) -> tuple[bool, int]:
        """检查是否允许再次发送验证码。

        返回 (是否允许, 剩余等待秒数)。
        """
        if not self.pool:
            return True, 0
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT UNIX_TIMESTAMP(created_at) FROM auth_codes "
                        "WHERE phone=%s AND used=0 ORDER BY id DESC LIMIT 1",
                        (phone,),
                    )
                    row = await cur.fetchone()
        except Exception:  # noqa: BLE001 - 查询失败时放行，由后续写入兜底
            return True, 0
        if not row or not row[0]:
            return True, 0
        elapsed = int(time.time()) - int(row[0])
        wait = self.RESEND_INTERVAL - elapsed
        return (wait <= 0, max(0, wait))

    async def save_code(self, phone: str, code: str, scene: str, client_ip: str) -> None:
        """保存新验证码，并把该手机号同场景的旧验证码作废。

        登录与注册共用一份验证码：用户可能先在“登录”页获取验证码，
        随后切到“注册”页提交，两个入口都要能通过。
        """
        if not self.pool:
            return
        now = datetime.now()
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE auth_codes SET used=1 WHERE phone=%s AND used=0",
                    (phone,),
                )
                await cur.execute(
                    "INSERT INTO auth_codes (phone, code_hash, scene, expires_at, "
                    "attempts, used, client_ip, created_at) VALUES (%s,%s,%s,%s,0,0,%s,%s)",
                    (phone, hash_value(code), scene, now + timedelta(seconds=self.CODE_TTL),
                     (client_ip or "")[:45], now),
                )

    async def verify_code(self, phone: str, code: str, scene: str) -> tuple[bool, str]:
        """校验验证码。

        登录与注册共用一份验证码，因此场景不参与匹配——
        只要该手机号最新一条未使用、未过期的验证码正确即可。

        返回 (是否通过, 失败原因)。原因取值：
        not_found / expired / used / too_many_attempts / mismatch
        """
        if not self.pool:
            return False, "not_found"
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, code_hash, expires_at, attempts, used FROM auth_codes "
                        "WHERE phone=%s ORDER BY id DESC LIMIT 1",
                        (phone,),
                    )
                    row = await cur.fetchone()
                    if not row:
                        return False, "not_found"
                    cid, code_hash, expires_at, attempts, used = row
                    if used:
                        return False, "used"
                    if expires_at and expires_at < datetime.now():
                        return False, "expired"
                    if attempts >= self.CODE_MAX_ATTEMPTS:
                        return False, "too_many_attempts"
                    await cur.execute(
                        "UPDATE auth_codes SET attempts=attempts+1 WHERE id=%s", (cid,)
                    )
                    if not hash_value(code) == code_hash:
                        return False, "mismatch"
                    await cur.execute("UPDATE auth_codes SET used=1 WHERE id=%s", (cid,))
                    return True, ""
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False, "not_found"

    # ------------------------------------------------------------ 用户

    # ------------------------------------------------------------ 账号密码

    async def ensure_account(
        self,
        username: str,
        password: str,
        nickname: str = "",
        *,
        is_builtin: int = 0,
        role: str = "user",
    ) -> dict:
        """确保账号存在；已存在则更新密码与显示名。

        每个账号都关联一条 auth_users 记录（用 account_<账号名> 作为占位手机号），
        这样账号登录后的会话归属（visitor_id=u<id>）与提问统计
        与手机号登录走同一套逻辑，无需额外适配。

        用于服务启动时初始化内置账号，也用于管理员重置账号密码。
        """
        if not self.pool:
            raise RuntimeError("认证存储不可用")
        username = (username or "").strip()
        if not username:
            raise ValueError("账号不能为空")
        role = normalize_role(role)
        salt = generate_salt()
        pw_hash = hash_password(password or "", salt)
        now = datetime.now()
        # 账号对应的占位手机号：不是真实号码，仅用于满足 auth_users 的唯一约束
        placeholder_phone = f"account_{username}"[:20]
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                # 先确保用户行存在，拿到 user_id
                await cur.execute(
                    "INSERT INTO auth_users (phone, nickname, status, login_count, "
                    "last_login_at, created_at) VALUES (%s,%s,'active',0,NULL,%s) "
                    "ON DUPLICATE KEY UPDATE nickname=VALUES(nickname)",
                    (placeholder_phone, (nickname or username)[:64], now),
                )
                await cur.execute(
                    "SELECT id FROM auth_users WHERE phone=%s", (placeholder_phone,)
                )
                row = await cur.fetchone()
                user_id = int(row[0]) if row else 0

                await cur.execute(
                    "INSERT INTO auth_accounts (username, password_hash, salt, nickname, "
                    "user_id, role, status, is_builtin, fail_count, locked_until, "
                    "login_count, last_login_at, created_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,'active',%s,0,NULL,0,NULL,%s) "
                    "ON DUPLICATE KEY UPDATE password_hash=VALUES(password_hash), "
                    "salt=VALUES(salt), nickname=VALUES(nickname), user_id=VALUES(user_id), "
                    "role=VALUES(role), is_builtin=VALUES(is_builtin)",
                    (username[:64], pw_hash, salt, (nickname or username)[:64], user_id,
                     role, int(is_builtin), now),
                )
        account = await self.get_account(username)
        if account:
            return account
        return {"username": username, "nickname": nickname, "status": "active",
                "role": role, "user_id": user_id}

    async def get_account(self, username: str) -> dict | None:
        """按账号名取账号记录。"""
        if not self.pool or not username:
            return None
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT id, username, password_hash, salt, nickname, user_id, "
                        "role, status, is_builtin, fail_count, locked_until, login_count, "
                        "last_login_at, created_at FROM auth_accounts WHERE username=%s",
                        (username.strip(),),
                    )
                    row = await cur.fetchone()
            return _to_dict(row) if row else None
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    async def set_role(self, username: str, role: str) -> bool:
        """调整账号角色。"""
        if not self.pool or not username:
            return False
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE auth_accounts SET role=%s WHERE username=%s",
                        (normalize_role(role), username.strip()),
                    )
                    changed = cur.rowcount
            return changed > 0
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False

    async def list_accounts(self) -> list[dict]:
        """列出全部账号（不含密码字段）。"""
        if not self.pool:
            return []
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT id, username, nickname, user_id, role, status, "
                        "is_builtin, login_count, last_login_at, created_at "
                        "FROM auth_accounts ORDER BY id ASC"
                    )
                    rows = await cur.fetchall()
            return [_to_dict(r) for r in rows]
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    async def authenticate_account(self, username: str, password: str) -> tuple[bool, str]:
        """校验账号密码。

        返回 (是否通过, 原因)。原因取值：
        not_found / disabled / locked / mismatch

        连续失败达到 ACCOUNT_MAX_FAILS 次后锁定 ACCOUNT_LOCK_SECONDS 秒，
        防止对固定账号暴力猜解。
        """
        account = await self.get_account(username)
        if not account:
            return False, "not_found"
        if account.get("status") != "active":
            return False, "disabled"
        locked_until = account.get("locked_until")
        if isinstance(locked_until, datetime) and locked_until > datetime.now():
            return False, "locked"
        ok = verify_password(
            password or "",
            account.get("salt") or "",
            account.get("password_hash") or "",
        )
        if not ok:
            await self._record_account_failure(username)
            return False, "mismatch"
        await self._reset_account_failures(username)
        return True, ""

    async def _record_account_failure(self, username: str) -> None:
        """记录一次密码错误；达到上限则锁定。"""
        if not self.pool or not username:
            return
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE auth_accounts SET fail_count=fail_count+1, "
                        "locked_until=CASE WHEN fail_count+1 >= %s THEN %s ELSE locked_until END "
                        "WHERE username=%s",
                        (ACCOUNT_MAX_FAILS, datetime.now() + timedelta(seconds=ACCOUNT_LOCK_SECONDS),
                         username.strip()),
                    )
        except Exception:  # noqa: BLE001
            pass

    async def _reset_account_failures(self, username: str) -> None:
        """密码正确后清零失败计数与锁定。"""
        if not self.pool or not username:
            return
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE auth_accounts SET fail_count=0, locked_until=NULL WHERE username=%s",
                        (username.strip(),),
                    )
        except Exception:  # noqa: BLE001
            pass

    async def touch_account_login(self, username: str) -> None:
        """记录一次账号登录。"""
        if not self.pool or not username:
            return
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE auth_accounts SET login_count=login_count+1, last_login_at=%s "
                        "WHERE username=%s",
                        (datetime.now(), username.strip()),
                    )
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ 用户

    async def get_user_by_phone(self, phone: str) -> dict | None:
        if not self.pool:
            return None
        async with self.pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(
                    "SELECT id, phone, nickname, status, login_count, last_login_at, created_at "
                    "FROM auth_users WHERE phone=%s",
                    (phone,),
                )
                row = await cur.fetchone()
        if not row:
            return None
        return _to_dict(row)

    async def latest_user_by_id(self, user_id: int) -> dict | None:
        """按 user_id 取该用户最近一次登录的手机号与昵称。

        坐席在控制台主动接入某个会话时，需要知道客户是谁、怎么联系。
        会话表（chat_sessions）里没有昵称与手机号，只能回到登录态表反查。
        """
        if not self.pool or not user_id:
            return None
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT s.user_id, s.phone, u.nickname AS user_nickname, "
                        "u.status, a.username AS account_username, "
                        "a.nickname AS account_nickname, s.last_active_at "
                        "FROM auth_sessions s "
                        "LEFT JOIN auth_users u ON u.id = s.user_id "
                        "LEFT JOIN auth_accounts a ON a.user_id = s.user_id "
                        "WHERE s.user_id = %s "
                        "ORDER BY s.last_active_at DESC LIMIT 1",
                        (int(user_id),),
                    )
                    row = await cur.fetchone()
        except Exception as exc:  # noqa: BLE001 - 查不到不影响主流程
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None
        return _to_dict(row) if row else None

    async def users_by_ids(self, user_ids: list[int]) -> dict[int, dict]:
        """批量取多个用户的展示信息：{user_id: {nickname, username, phone_masked}}。

        控制台一次要显示几十条会话，每条都带上"客户是谁"。
        逐个查会打出几十次 DB 往返，这里合并成一次 IN 查询。
        """
        ids = []
        for uid in user_ids or []:
            try:
                v = int(uid)
            except (TypeError, ValueError):
                continue
            if v > 0 and v not in ids:
                ids.append(v)
        if not self.pool or not ids:
            return {}
        placeholders = ",".join(["%s"] * len(ids))
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT u.id, u.phone, u.nickname AS user_nickname, "
                        "a.username AS account_username, a.nickname AS account_nickname "
                        "FROM auth_users u "
                        "LEFT JOIN auth_accounts a ON a.user_id = u.id "
                        f"WHERE u.id IN ({placeholders})", ids)
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001 - 展示信息缺失不影响主流程
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {}
        out: dict[int, dict] = {}
        for row in rows:
            data = _to_dict(row)
            uid = int(data.get("id") or 0)
            name = (str(data.get("user_nickname") or "")
                    or str(data.get("account_nickname") or "")
                    or str(data.get("account_username") or ""))
            phone = str(data.get("phone") or "")
            # 账号登录的用户没有真实手机号，库里存的是 account_<账号名> 占位值，
            # 展示成"电话"会误导坐席——这里置空，改由账号名标识。
            placeholder = phone.startswith("account_")
            out[uid] = {
                "nickname": name[:64],
                "username": str(data.get("account_username") or "")[:64],
                "phone_masked": "" if placeholder else mask_phone(phone),
                "account_login": bool(str(data.get("account_username") or "")),
            }
        return out

    async def create_user(self, phone: str, nickname: str = "") -> dict:
        """注册新用户；已存在则直接返回原用户。"""
        if not self.pool:
            raise RuntimeError("认证存储不可用")
        now = datetime.now()
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO auth_users (phone, nickname, status, login_count, "
                    "last_login_at, created_at) VALUES (%s,%s,'active',0,NULL,%s) "
                    "ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)",
                    (phone, (nickname or "")[:64], now),
                )
                uid = cur.lastrowid
        # 回查一次，确保拿到的确实是该手机号对应的用户 id
        user = await self.get_user_by_phone(phone)
        if user:
            return user
        return {"id": uid, "phone": phone, "nickname": nickname, "status": "active"}

    async def touch_login(self, user_id: int) -> None:
        """记录一次登录。"""
        if not self.pool:
            return
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE auth_users SET login_count=login_count+1, last_login_at=%s WHERE id=%s",
                    (datetime.now(), user_id),
                )

    async def user_stats(self, user_id: int) -> dict:
        """用户维度统计：累计提问数。"""
        if not self.pool:
            return {"questions": 0}
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT COUNT(*) FROM chat_messages WHERE visitor_id=%s AND role='user'",
                        (f"u{user_id}",),
                    )
                    row = await cur.fetchone()
            return {"questions": int(row[0]) if row else 0}
        except Exception:  # noqa: BLE001
            return {"questions": 0}

    # ------------------------------------------------------------ 登录态

    async def create_session(self, user_id: int, phone: str, client_ip: str,
                             user_agent: str, login_type: str = "phone") -> tuple[str, datetime]:
        """签发登录 token，返回 (明文 token, 过期时间)。"""
        if not self.pool:
            raise RuntimeError("认证存储不可用")
        token = gen_token()
        now = datetime.now()
        expires = now + timedelta(seconds=self.TOKEN_TTL)
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO auth_sessions (token_hash, user_id, phone, client_ip, "
                    "user_agent, login_type, expires_at, last_active_at, created_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (hash_value(token), user_id, phone, (client_ip or "")[:45],
                     (user_agent or "")[:255], (login_type or "phone")[:16],
                     expires, now, now),
                )
        return token, expires

    async def resolve_session(self, token: str) -> dict | None:
        """用明文 token 换取登录用户信息；无效或过期返回 None。"""
        if not token or not self.pool:
            return None
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT s.id AS sid, s.user_id, s.phone, s.expires_at, "
                        "s.last_active_at, s.login_type, u.nickname, u.status, "
                        "a.username AS account_username, a.role AS account_role, "
                        "a.nickname AS account_nickname "
                        "FROM auth_sessions s "
                        "LEFT JOIN auth_users u ON u.id = s.user_id "
                        "LEFT JOIN auth_accounts a ON a.user_id = s.user_id "
                        "WHERE s.token_hash=%s",
                        (hash_value(token),),
                    )
                    row = await cur.fetchone()
            if not row:
                return None
            # 过期判断必须在转成字符串之前做，否则时间比较会抛 TypeError
            expires = row.get("expires_at")
            if isinstance(expires, datetime) and expires < datetime.now():
                await self.delete_session(token)
                return None
            data = _to_dict(row)
            if data.get("status") and data["status"] != "active":
                return None
            # 角色归一化：手机号登录的用户默认普通用户，账号登录的按账号角色
            data["role"] = normalize_role(data.get("account_role") or "")
            data["is_staff"] = is_staff_role(data["role"])
            if data.get("account_nickname"):
                data["nickname"] = data["account_nickname"]
            return data
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    async def touch_session(self, token: str) -> None:
        """更新最后活跃时间。"""
        if not self.pool or not token:
            return
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE auth_sessions SET last_active_at=%s WHERE token_hash=%s",
                        (datetime.now(), hash_value(token)),
                    )
        except Exception:  # noqa: BLE001
            pass

    async def delete_session(self, token: str) -> None:
        """登出：删除该登录态。"""
        if not self.pool or not token:
            return
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM auth_sessions WHERE token_hash=%s",
                        (hash_value(token),),
                    )
        except Exception:  # noqa: BLE001
            pass

    async def cleanup_expired(self) -> int:
        """清理过期验证码与登录态，返回清理条数。"""
        if not self.pool:
            return 0
        now = datetime.now()
        count = 0
        try:
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("DELETE FROM auth_codes WHERE expires_at < %s", (now,))
                    count += cur.rowcount or 0
                    await cur.execute("DELETE FROM auth_sessions WHERE expires_at < %s", (now,))
                    count += cur.rowcount or 0
        except Exception:  # noqa: BLE001
            pass
        return count

    # ------------------------------------------------------------ 状态

    def status(self) -> dict:
        return {
            "enabled": self.cfg.enabled,
            "connected": self.connected,
            "target": self.cfg.safe_dsn,
            "last_error": self.last_error,
        }


def _to_dict(row: Any) -> dict:
    if isinstance(row, dict):
        data = dict(row)
    else:  # pragma: no cover
        data = {"value": row}
    for key in ("created_at", "last_login_at", "expires_at", "last_active_at"):
        val = data.get(key)
        if isinstance(val, datetime):
            data[key] = val.strftime("%Y-%m-%d %H:%M:%S")
    return data


__all__ = [
    "AuthStore", "SCHEMA_USERS", "SCHEMA_ACCOUNTS", "SCHEMA_CODES", "SCHEMA_AUTH_SESSIONS",
    "hash_value", "normalize_phone", "is_valid_phone", "mask_phone",
    "gen_code", "gen_token",
    "hash_password", "verify_password", "generate_salt",
    "parse_builtin_accounts", "builtin_accounts_from_env",
    "normalize_role", "is_staff_role",
    "ROLE_USER", "ROLE_AGENT", "ROLE_ADMIN", "VALID_ROLES",
]
