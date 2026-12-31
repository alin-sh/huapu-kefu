# -*- coding: utf-8 -*-
"""认证存储的内存降级实现：MySQL 不可达时仍能用内置账号登录。

与 AuthStore 接口一致，数据只存在进程内存里（重启即失效），
专门用于数据库服务器暂时不可达时让控制台可用，不落盘、不保密承诺。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kb.auth_store import (
    ACCOUNT_LOCK_SECONDS, ACCOUNT_MAX_FAILS,
    gen_code, gen_token, generate_salt, hash_password, hash_value,
    is_staff_role, mask_phone, normalize_role, verify_password,
)


def _fmt(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return v


class MemoryAuthStore:
    TOKEN_TTL = 7 * 24 * 3600
    CODE_TTL = 300

    def __init__(self) -> None:
        self._users: dict[int, dict] = {}
        self._phone_ids: dict[str, int] = {}
        self._accounts: dict[str, dict] = {}
        self._codes: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._seq = 1
        self.connected = True
        self.last_error = ""

    async def start(self) -> bool:
        return True

    async def close(self) -> None:
        pass

    def status(self) -> dict:
        return {
            "enabled": False,
            "connected": True,
            "target": "memory://fallback（数据库不可达）",
            "last_error": self.last_error,
            "memory": True,
        }

    # ---------------------------------------------------------- 账号
    async def ensure_account(self, username, password, nickname="", *, is_builtin=0, role="user"):
        username = (username or "").strip()
        if not username:
            raise ValueError("账号不能为空")
        role = normalize_role(role)
        salt = generate_salt()
        uid = self._ensure_user(f"account_{username}"[:20], nickname or username)
        rec = self._accounts.get(username) or {"id": self._seq}
        if username not in self._accounts:
            self._seq += 1
        rec.update({
            "username": username,
            "password_hash": hash_password(password or "", salt),
            "salt": salt,
            "nickname": (nickname or username)[:64],
            "user_id": uid,
            "role": role,
            "status": "active",
            "is_builtin": int(is_builtin),
            "fail_count": 0,
            "locked_until": None,
            "login_count": 0,
            "last_login_at": None,
            "created_at": datetime.now(),
        })
        self._accounts[username] = rec
        return self._public_account(rec)

    async def get_account(self, username: str) -> dict | None:
        rec = self._accounts.get((username or "").strip())
        return self._public_account(rec) if rec else None

    async def list_accounts(self) -> list[dict]:
        return [self._public_account(r) for r in self._accounts.values()]

    async def set_role(self, username: str, role: str) -> bool:
        rec = self._accounts.get((username or "").strip())
        if not rec:
            return False
        rec["role"] = normalize_role(role)
        return True

    async def authenticate_account(self, username: str, password: str) -> tuple[bool, str]:
        rec = self._accounts.get((username or "").strip())
        if not rec:
            return False, "not_found"
        if rec.get("status") != "active":
            return False, "disabled"
        locked = rec.get("locked_until")
        if isinstance(locked, datetime) and locked > datetime.now():
            return False, "locked"
        if not verify_password(password or "", rec.get("salt") or "", rec.get("password_hash") or ""):
            rec["fail_count"] = int(rec.get("fail_count") or 0) + 1
            if rec["fail_count"] >= ACCOUNT_MAX_FAILS:
                rec["locked_until"] = datetime.now() + timedelta(seconds=ACCOUNT_LOCK_SECONDS)
            return False, "mismatch"
        rec["fail_count"] = 0
        rec["locked_until"] = None
        return True, ""

    async def touch_account_login(self, username: str) -> None:
        rec = self._accounts.get((username or "").strip())
        if rec:
            rec["login_count"] = int(rec.get("login_count") or 0) + 1
            rec["last_login_at"] = datetime.now()

    @staticmethod
    def _public_account(rec: dict) -> dict:
        out = dict(rec)
        for k in ("password_hash", "salt"):
            out.pop(k, None)
        for k in ("created_at", "last_login_at", "locked_until"):
            out[k] = _fmt(out.get(k))
        return out

    # ---------------------------------------------------------- 用户
    def _ensure_user(self, phone: str, nickname: str = "") -> int:
        uid = self._phone_ids.get(phone)
        if uid:
            return uid
        uid = self._seq
        self._seq += 1
        self._phone_ids[phone] = uid
        self._users[uid] = {
            "id": uid, "phone": phone, "nickname": (nickname or "")[:64],
            "status": "active", "login_count": 0, "last_login_at": None,
            "created_at": datetime.now(),
        }
        return uid

    async def get_user_by_phone(self, phone: str) -> dict | None:
        uid = self._phone_ids.get(phone)
        if not uid:
            return None
        out = dict(self._users[uid])
        for k in ("created_at", "last_login_at"):
            out[k] = _fmt(out.get(k))
        return out

    async def create_user(self, phone: str, nickname: str = "") -> dict:
        uid = self._ensure_user(phone, nickname)
        out = dict(self._users[uid])
        for k in ("created_at", "last_login_at"):
            out[k] = _fmt(out.get(k))
        return out

    async def touch_login(self, user_id: int) -> None:
        u = self._users.get(int(user_id))
        if u:
            u["login_count"] = int(u.get("login_count") or 0) + 1
            u["last_login_at"] = datetime.now()

    async def latest_user_by_id(self, user_id: int) -> dict | None:
        uid = int(user_id or 0)
        u = self._users.get(uid)
        if not u:
            return None
        account = next((a for a in self._accounts.values() if a.get("user_id") == uid), None)
        return {
            "user_id": uid,
            "phone": u.get("phone", ""),
            "user_nickname": u.get("nickname", ""),
            "status": u.get("status", "active"),
            "account_username": account.get("username") if account else None,
            "account_nickname": account.get("nickname") if account else None,
            "last_active_at": _fmt(u.get("last_login_at")),
        }

    async def users_by_ids(self, user_ids: list[int]) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for raw in user_ids or []:
            try:
                uid = int(raw)
            except (TypeError, ValueError):
                continue
            u = self._users.get(uid)
            if not u:
                continue
            account = next((a for a in self._accounts.values() if a.get("user_id") == uid), None)
            phone = str(u.get("phone") or "")
            out[uid] = {
                "nickname": (str(u.get("nickname") or "")
                             or (account.get("nickname") if account else "")
                             or (account.get("username") if account else ""))[:64],
                "username": (account.get("username") if account else "")[:64],
                "phone_masked": "" if phone.startswith("account_") else mask_phone(phone),
                "account_login": bool(account),
            }
        return out

    async def user_stats(self, user_id: int) -> dict:
        u = self._users.get(int(user_id or 0)) or {}
        return {"login_count": int(u.get("login_count") or 0)}

    # ---------------------------------------------------------- 验证码
    async def code_can_send(self, phone: str) -> tuple[bool, int]:
        rec = self._codes.get(phone)
        if rec and rec.get("sent_at") and datetime.now() - rec["sent_at"] < timedelta(seconds=60):
            return False, 60
        return True, 0

    async def save_code(self, phone: str, code: str, scene: str, client_ip: str) -> None:
        self._codes[phone] = {
            "code_hash": hash_value(code), "scene": scene, "ip": client_ip,
            "tries": 0, "used": False, "expires_at": datetime.now() + timedelta(seconds=self.CODE_TTL),
            "sent_at": datetime.now(),
        }

    async def verify_code(self, phone: str, code: str, scene: str) -> tuple[bool, str]:
        rec = self._codes.get(phone)
        if not rec:
            return False, "not_found"
        if rec.get("used") or rec.get("scene") != scene:
            return False, "used"
        if rec.get("expires_at", datetime.now()) < datetime.now():
            return False, "expired"
        if hash_value(code or "") != rec.get("code_hash"):
            rec["tries"] = int(rec.get("tries") or 0) + 1
            if rec["tries"] >= 5:
                rec["used"] = True
                return False, "locked"
            return False, "mismatch"
        rec["used"] = True
        return True, ""

    # ---------------------------------------------------------- 登录态
    async def create_session(self, user_id: int, phone: str, client_ip: str,
                             user_agent: str, login_type: str = "phone") -> tuple[str, datetime]:
        token = gen_token()
        now = datetime.now()
        expires = now + timedelta(seconds=self.TOKEN_TTL)
        self._sessions[hash_value(token)] = {
            "id": len(self._sessions) + 1, "user_id": int(user_id), "phone": phone,
            "client_ip": (client_ip or "")[:45], "user_agent": (user_agent or "")[:255],
            "login_type": (login_type or "phone")[:16], "expires_at": expires,
            "last_active_at": now, "created_at": now,
        }
        return token, expires

    async def resolve_session(self, token: str) -> dict | None:
        if not token:
            return None
        rec = self._sessions.get(hash_value(token))
        if not rec:
            return None
        expires = rec.get("expires_at")
        if isinstance(expires, datetime) and expires < datetime.now():
            await self.delete_session(token)
            return None
        uid = int(rec.get("user_id") or 0)
        u = self._users.get(uid) or {}
        account = next((a for a in self._accounts.values() if a.get("user_id") == uid), None)
        role = normalize_role((account or {}).get("role") or "")
        out = {
            "sid": rec.get("id"),
            "user_id": uid,
            "phone": rec.get("phone", ""),
            "expires_at": _fmt(expires),
            "last_active_at": _fmt(rec.get("last_active_at")),
            "login_type": rec.get("login_type", "phone"),
            "nickname": (account or {}).get("nickname") or u.get("nickname") or "",
            "status": u.get("status", "active"),
            "account_username": (account or {}).get("username"),
            "account_role": (account or {}).get("role"),
            "account_nickname": (account or {}).get("nickname"),
            "role": role,
            "is_staff": is_staff_role(role),
        }
        return out

    async def touch_session(self, token: str) -> None:
        rec = self._sessions.get(hash_value(token or ""))
        if rec:
            rec["last_active_at"] = datetime.now()

    async def delete_session(self, token: str) -> None:
        self._sessions.pop(hash_value(token or ""), None)

    async def cleanup_expired(self) -> int:
        now = datetime.now()
        n = 0
        for k, rec in list(self._sessions.items()):
            if rec.get("expires_at", now) < now:
                self._sessions.pop(k, None)
                n += 1
        return n


__all__ = ["MemoryAuthStore"]
