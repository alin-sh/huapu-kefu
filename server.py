# -*- coding: utf-8 -*-
"""华谱科仪智能客服 - 后端服务（多人并发版）

启动命令: uv run python server.py  （绑定 0.0.0.0:8766，供局域网访问）

接口：
- POST /api/chat         聊天（按 session_id 隔离，thread_id 交给 LangGraph checkpointer）
- POST /api/chat/stream  流式聊天（SSE，逐字输出 status/token/done 事件）
- POST /api/new          开启新会话，清空该会话的历史
- GET  /api/health  健康检查与运行状态
- GET  /            前端页面

并发控制：
- 异步端点 + 全局信号量，限制同时进入大模型的请求数
- 同一 session 加 asyncio.Lock，避免并发消息互相覆盖
- 会话 TTL 自动清理；按 IP 滑动窗口限流；单请求超时兜底
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent import (
    RAG_MIN_CONFIDENCE,
    achat_once,
    astream_chat,
    areset_session,
    persistence_backend,
    start_persistence,
    stop_persistence,
)
from kb import knowledge, rag
from kb.auth_store import (
    AuthStore,
    builtin_accounts_from_env,
    gen_code,
    is_staff_role,
    is_valid_phone,
    mask_phone,
    normalize_phone,
    normalize_role,
)
from kb.compliance import (
    abuse_reply_message,
    check_input,
    scan_abuse,
)
from kb.escalation import detect_handoff_intent
from kb.handoff import HANDOFF_TEXTS, Lead, LeadStore, handoff_text
from kb.mysql_checkpointer import MySQLSaver
from kb.mysql_config import MySQLConfig
from kb.mysql_store import MySQLSessionStore
from kb.sms import SmsSender

FRONTEND_DIR = Path(__file__).parent / "frontend"

MAX_CONCURRENCY = 8          # 同时调用大模型的请求上限
REQUEST_TIMEOUT = 150.0      # 单请求最长等待（秒）
SESSION_TTL = 2 * 3600        # 会话空闲 2 小时后清理
RATE_WINDOW = 60.0            # 限流窗口（秒）
RATE_LIMIT = 30               # 每个 IP 每分钟最多请求数
MAX_MESSAGE_CHARS = 2000

# 手机号登录
AUTH_REQUIRED = (os.getenv("AUTH_REQUIRED", "1") or "1").strip().lower() not in (
    "0", "false", "no", "off",
)   # 1=必须登录后才能咨询；0=开放模式（仅内网演示时可临时关闭）
AUTH_CODE_TTL = 300           # 验证码有效期（秒）
AUTH_RESEND_INTERVAL = 60    # 验证码重发间隔（秒）
AUTH_SESSION_TTL = 7 * 24 * 3600  # 登录态有效期（秒）
# 限流分两类，因为它们的性质与代价不同：
# - 发码类（send-code）会产生真实短信费用、且是验证码爆破的入口，阈值要严
# - 校验类（login/register/account-login）只是比对凭证，不产生外部调用，
#   内网多人共用出口 IP 时不该被误伤，阈值要宽
AUTH_RATE_WINDOW = 300.0      # 限流窗口（秒）
AUTH_SEND_RATE_LIMIT = 10     # 同一 IP 每窗口最多发多少次验证码
AUTH_LOGIN_RATE_LIMIT = 60    # 同一 IP 每窗口最多发起多少次登录/注册校验

SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

# 会话内转人工升级阈值：用户在对话里表达转人工诉求累计到第 N 次才真正转人工。
# 前 N-1 次由机器客服继续回答（附引导语），避免一句话就把真人叫出来，
# 也避免用户反复点按钮被当成机器人答不上来。
HANDOFF_ESCALATE_THRESHOLD = int(
    (os.getenv("HANDOFF_ESCALATE_THRESHOLD", "3") or "3").strip()
)

# 会话活跃时间（真正的消息历史在 LangGraph checkpointer 里）
sessions: dict[str, float] = {}
session_locks: dict[str, asyncio.Lock] = {}
rate_buckets: dict[str, list[float]] = {}
auth_rate_buckets: dict[str, list[float]] = {}
auth_send_buckets: dict[str, list[float]] = {}
semaphore: asyncio.Semaphore | None = None
cleanup_task: asyncio.Task | None = None
idle_task: asyncio.Task | None = None

# MySQL 会话存储：记录每一个会话及其全部提问与回复
session_store: MySQLSessionStore | None = None

# 转人工/留资存储：低置信拒答或用户主动转人工时，把线索落库
lead_store: LeadStore | None = None

# 手机号认证存储与短信网关
auth_store: AuthStore | None = None
sms_sender = SmsSender()


def _touch(session_id: str) -> None:
    sessions[session_id] = time.monotonic()


def _get_lock(session_id: str) -> asyncio.Lock:
    lock = session_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        session_locks[session_id] = lock
    return lock


def _drop_session(session_id: str) -> None:
    sessions.pop(session_id, None)
    session_locks.pop(session_id, None)


async def _cleanup_loop() -> None:
    """定期回收超时会话，防止长期运行时内存无限增长。"""
    while True:
        await asyncio.sleep(180)
        now = time.monotonic()
        expired = [sid for sid, last in sessions.items() if now - last > SESSION_TTL]
        for sid in expired:
            _drop_session(sid)
            # 清掉 LangGraph 里的会话工作状态（问答明细已入库，不受影响）
            await areset_session(sid)
        if expired:
            print(f"[cleanup] 已清理 {len(expired)} 个超时会话", flush=True)


# 人工工单空闲超时：处理中的工单超过 WARN 秒先提醒一次，
# 超过 CLOSE 秒自动关单并重置升级状态，用户可以再次发起新工单。
# 排队中的工单不适用——客户还没被服务，不能因为等待就关掉。
# 阈值可用环境变量覆盖，便于回归脚本用短阈值快速验证，
# 生产默认 40/60 秒。
HANDOFF_IDLE_WARN_SECONDS = int(os.getenv("HANDOFF_IDLE_WARN_SECONDS", "40"))
HANDOFF_IDLE_CLOSE_SECONDS = int(os.getenv("HANDOFF_IDLE_CLOSE_SECONDS", "60"))
HANDOFF_IDLE_TICK_SECONDS = int(os.getenv("HANDOFF_IDLE_TICK_SECONDS", "5"))
_IDLE_WARN_MARKER = "[idle-warning]"


async def _warn_idle_lead(row: dict, idle: int) -> None:
    """空闲达到提醒阈值：给用户发一条系统消息，每个空闲周期只提醒一次。"""
    if lead_store is None:
        return
    lead_id = int(row.get("id") or 0)
    if lead_id <= 0:
        return
    try:
        # 按"空闲周期"去重，而不是按工单终身去重：用户收到提醒后如果又说了话，
        # 空闲计时被重置，他可能再次沉默；这时必须重新提醒，
        # 否则他永远等不到第二次倒计时，只会在毫无提示的情况下被自动关单。
        if await lead_store.has_marker_after_activity(lead_id, _IDLE_WARN_MARKER):
            return
        left = max(1, HANDOFF_IDLE_CLOSE_SECONDS - idle)
        # 附带绝对截止时间戳（epoch 秒），用户端据此做逐秒递减的倒计时：
        # SSE/watcher 只在提醒那一刻推一次，若只告诉"N 秒"而无截止点，
        # 前端无法在刷新恢复后对齐真实剩余时间。deadline 段以竖线分隔，
        # 前端渲染前剔除，不会显示给用户。
        deadline = int(time.time()) + left
        text = (f"{_IDLE_WARN_MARKER}您已有一段时间没有新消息，"
                f"工单将在 {left} 秒后自动结束。"
                f"如需继续咨询，请直接回复消息。"
                f"|deadline={deadline}")
        await lead_store.add_message(lead_id, "system", text, "系统")
        print(f"[idle] 工单 #{lead_id} 空闲 {idle}s，已提醒用户", flush=True)
    except Exception as exc:  # noqa: BLE001 - 提醒失败不能影响主流程
        print(f"[idle] 提醒工单 #{lead_id} 失败：{exc}", flush=True)


async def _auto_close_idle_lead(row: dict, idle: int) -> None:
    """空闲达到关闭阈值：关单 + 系统消息 + 重置升级状态。"""
    if lead_store is None:
        return
    lead_id = int(row.get("id") or 0)
    if lead_id <= 0:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        ok = await lead_store.update_lead(lead_id, status="closed", closed_at=now)
        if not ok:
            return
        await lead_store.add_message(
            lead_id, "system",
            "由于长时间没有新对话，本次人工服务已自动结束。"
            "如需进一步帮助，请再次表达转人工诉求。", "系统")
        # 与手动关单保持一致：这次人工服务周期结束，升级计数必须重置，
        # 否则用户再表达转人工时会被上一轮的 escalated=1 永久挡住。
        try:
            await lead_store.reset_escalation(
                str(row.get("session_id") or ""),
                str(row.get("visitor_id") or ""))
        except Exception as exc:  # noqa: BLE001
            print(f"[idle] 重置工单 #{lead_id} 升级状态失败：{exc}", flush=True)
        print(f"[idle] 工单 #{lead_id} 空闲 {idle}s，已自动关闭", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[idle] 自动关闭工单 #{lead_id} 失败：{exc}", flush=True)


async def _handoff_idle_loop() -> None:
    """人工工单空闲 watchdog：先提醒，再自动关单。"""
    while True:
        await asyncio.sleep(HANDOFF_IDLE_TICK_SECONDS)
        if lead_store is None:
            continue
        try:
            rows = await lead_store.handling_leads_with_idle()
        except Exception as exc:  # noqa: BLE001
            print(f"[idle] 扫描空闲工单失败：{exc}", flush=True)
            continue
        for row in rows:
            idle = int(row.get("idle_seconds") or 0)
            if idle >= HANDOFF_IDLE_CLOSE_SECONDS:
                await _auto_close_idle_lead(row, idle)
            elif idle >= HANDOFF_IDLE_WARN_SECONDS:
                await _warn_idle_lead(row, idle)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global semaphore, cleanup_task, idle_task, session_store, auth_store, lead_store
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    cleanup_task = asyncio.create_task(_cleanup_loop())
    idle_task = asyncio.create_task(_handoff_idle_loop())

    # 手机号认证：与业务库同实例，账号/验证码/登录态都落 MySQL
    mysql_cfg = MySQLConfig.from_env()
    auth = AuthStore(mysql_cfg)
    if await auth.start():
        auth_store = auth
        # 初始化内置账号（短信网关未接入阶段的过渡登录方式）
        await _init_builtin_accounts(auth)
    else:
        # MySQL 不可达时降级到内存认证：内置账号仍可登录，服务不阻塞
        from kb.memory_auth_store import MemoryAuthStore
        auth_store = MemoryAuthStore()
        await _init_builtin_accounts(auth_store)
        print("[server] 认证存储不可用，已降级为内存模式（内置账号可登录）", flush=True)

    # 转人工留资存储：不可用时降级为内存暂存，不影响客服主流程
    leads = LeadStore(mysql_cfg)
    if await leads.start():
        lead_store = leads
    else:
        print("[server] 留资存储不可用，转人工请求将暂存内存", flush=True)
        lead_store = leads

    # 会话持久化：优先 MySQL（远程集中存储），不可用时退回 SQLite，再退回内存
    store = MySQLSessionStore(mysql_cfg)
    backend = "memory"
    if await store.start():
        try:
            saver = MySQLSaver(store.pool)
            await saver.setup()
            session_store = store
            backend = await start_persistence(checkpointer=saver)
        except Exception as exc:  # noqa: BLE001 - MySQL 异常不应阻断服务启动
            print(f"[server] MySQL checkpointer 初始化失败：{exc}", flush=True)
            await store.stop()
            session_store = None
    if backend == "memory":
        backend = await start_persistence()
    print(f"[server] 会话存储后端：{backend}", flush=True)
    print(f"[server] 登录鉴权：{'开启' if AUTH_REQUIRED else '关闭（开放模式）'}", flush=True)

    try:
        yield
    finally:
        if cleanup_task:
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass
        if idle_task:
            idle_task.cancel()
            try:
                await idle_task
            except asyncio.CancelledError:
                pass
        if lead_store is not None:
            await lead_store.close()
            lead_store = None
        if session_store is not None:
            await session_store.stop()
            session_store = None
        if auth_store is not None:
            await auth_store.close()
            auth_store = None
        await stop_persistence()


app = FastAPI(title="华谱科仪智能客服", lifespan=lifespan)


async def _init_builtin_accounts(store: AuthStore) -> None:
    """按环境变量初始化内置账号。

    账号配置来自 BUILTIN_ACCOUNTS，格式为
    `账号:密码:显示名[:角色]`，多项用逗号分隔。账号不存在则创建，
    已存在则同步密码、显示名与角色——因此改密码或改角色只需改环境变量并重启。
    """
    accounts = builtin_accounts_from_env()
    if not accounts:
        return
    for item in accounts:
        try:
            await store.ensure_account(
                item["username"], item["password"], item["nickname"],
                is_builtin=1, role=item.get("role", "user"),
            )
        except Exception as exc:  # noqa: BLE001 - 单个账号失败不应阻断启动
            print(f"[server] 内置账号 {item['username']} 初始化失败：{exc}", flush=True)
            continue
    print(
        f"[server] 内置账号已就绪：{', '.join(a['username'] for a in accounts)}"
        f"（密码哈希存储，不落明文）",
        flush=True,
    )


def _allowed_origins() -> list[str]:
    """CORS 白名单。

    默认只允许同源访问（浏览器直连自家域名）；确需嵌入其他站点时，
    通过环境变量 ALLOWED_ORIGINS 指定，逗号分隔。
    """
    raw = os.getenv("ALLOWED_ORIGINS", "").strip()
    if not raw:
        return []
    return [x.strip() for x in raw.split(",") if x.strip()]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins(),
    allow_credentials=False,
    allow_methods=["POST", "GET", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Auth-Token"],
)


class ChatRequest(BaseModel):
    session_id: str
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    language: str = ""


class NewSessionRequest(BaseModel):
    session_id: str = ""


class AuthCodeRequest(BaseModel):
    phone: str = Field(max_length=32)
    scene: str = "login"       # login=登录/注册, register=注册


class AuthVerifyRequest(BaseModel):
    phone: str = Field(max_length=32)
    code: str = Field(max_length=12)
    nickname: str = Field(default="", max_length=32)
    scene: str = "login"


class AuthAccountLoginRequest(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


# ------------------------------ 手机号登录 ------------------------------

def _prune_buckets(buckets: dict[str, list[float]], window: float, threshold: int) -> None:
    """回收长期不再出现的 IP 限流桶。

    桶里的时间戳只在该 IP 再次访问时才会被刷新，因此"列表为空"几乎从不成立；
    必须按最后一条时间戳的新鲜度来判断，否则字典会随访问过的 IP 数无界增长
    （公网服务下是实打实的内存泄漏）。
    """
    if len(buckets) <= threshold:
        return
    now = time.monotonic()
    stale = [ip for ip, stamps in buckets.items() if not stamps or now - stamps[-1] >= window]
    for ip in stale:
        buckets.pop(ip, None)


def _auth_rate_limited(ip: str) -> bool:
    """登录/注册等校验类接口的限流，防止凭证被暴力枚举。

    这一类请求不产生外部调用（不发短信、不花钱），因此阈值比发码类宽松，
    避免内网多人共用同一出口 IP 时互相挡路。
    """
    now = time.monotonic()
    bucket = auth_rate_buckets.setdefault(ip, [])
    bucket[:] = [t for t in bucket if now - t < AUTH_RATE_WINDOW]
    if len(bucket) >= AUTH_LOGIN_RATE_LIMIT:
        return True
    bucket.append(now)
    _prune_buckets(auth_rate_buckets, AUTH_RATE_WINDOW, 2000)
    return False


def _auth_send_limited(ip: str) -> bool:
    """发码类接口的限流。

    每次调用都会真实发送短信（产生费用），且是验证码爆破的入口，
    阈值必须比校验类严格。
    """
    now = time.monotonic()
    bucket = auth_send_buckets.setdefault(ip, [])
    bucket[:] = [t for t in bucket if now - t < AUTH_RATE_WINDOW]
    if len(bucket) >= AUTH_SEND_RATE_LIMIT:
        return True
    bucket.append(now)
    _prune_buckets(auth_send_buckets, AUTH_RATE_WINDOW, 2000)
    return False


def _bearer_token(request: Request) -> str:
    """从 Authorization 头或 token 查询参数里取登录令牌。"""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    token = request.headers.get("x-auth-token")
    if token:
        return token.strip()
    return (request.query_params.get("token") or "").strip()


async def _current_user(request: Request) -> dict | None:
    """解析当前登录用户；未登录返回 None。"""
    if auth_store is None:
        return None
    token = _bearer_token(request)
    if not token:
        return None
    user = await auth_store.resolve_session(token)
    if user:
        user["token"] = token
    return user


async def _require_user(request: Request) -> dict | None:
    """问答接口的鉴权钩子。

    - AUTH_REQUIRED=1 且未登录 -> 返回 401
    - AUTH_REQUIRED=0 -> 放行（开放模式）
    """
    if not AUTH_REQUIRED:
        return None
    user = await _current_user(request)
    if user is None:
        return JSONResponse(
            status_code=401,
            content={"reply": "请先登录后再进行咨询。", "product_image": None,
                     "code": "auth_required"},
        )
    return None


@app.post("/api/auth/send-code")
async def auth_send_code(req: AuthCodeRequest, request: Request):
    """发送短信验证码。"""
    if auth_store is None:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "msg": "登录服务暂不可用，请稍后再试。"},
        )
    ip = _client_ip(request)
    if _auth_send_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"ok": False, "msg": "操作过于频繁，请稍后再试。"},
        )
    phone = normalize_phone(req.phone)
    if not is_valid_phone(phone):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "请输入正确的 11 位手机号。"},
        )
    scene = "register" if req.scene == "register" else "login"

    allowed, wait = await auth_store.code_can_send(phone)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={"ok": False, "msg": f"请 {wait} 秒后再获取验证码。", "retry_after": wait},
        )

    code = gen_code()
    # 先发短信再落库：发送失败时不应留下一个"已下发但用户收不到"的验证码，
    # 否则用户会卡在"已发送"却始终无法完成验证。
    ok = await sms_sender.send_async(phone, code, scene)
    if not ok:
        return JSONResponse(
            status_code=502,
            content={"ok": False, "msg": "验证码发送失败，请稍后重试。"},
        )
    await auth_store.save_code(phone, code, scene, ip)
    return {
        "ok": True,
        "msg": f"验证码已发送至 {mask_phone(phone)}，{AUTH_CODE_TTL // 60} 分钟内有效。",
        "phone_masked": mask_phone(phone),
        "resend_after": AUTH_RESEND_INTERVAL,
        "expires_in": AUTH_CODE_TTL,
    }


@app.post("/api/auth/register")
async def auth_register(req: AuthVerifyRequest, request: Request):
    """注册并登录：手机号 + 验证码。"""
    if auth_store is None:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "msg": "登录服务暂不可用，请稍后再试。"},
        )
    ip = _client_ip(request)
    if _auth_rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"ok": False, "msg": "操作过于频繁，请稍后再试。"},
        )
    phone = normalize_phone(req.phone)
    if not is_valid_phone(phone):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "请输入正确的 11 位手机号。"},
        )
    code = (req.code or "").strip()
    if not code.isdigit() or len(code) != 6:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "请输入 6 位数字验证码。"},
        )

    passed, reason = await auth_store.verify_code(phone, code, "register")
    if not passed:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": _code_error_msg(reason)},
        )

    existing = await auth_store.get_user_by_phone(phone)
    if existing and existing.get("status") != "active":
        return JSONResponse(
            status_code=403,
            content={"ok": False, "msg": "该账号已被停用，请联系服务热线 400-108-7908。"},
        )
    if existing:
        user = existing
    else:
        user = await auth_store.create_user(phone, (req.nickname or "").strip())
    await auth_store.touch_login(int(user["id"]))
    token, expires = await auth_store.create_session(
        int(user["id"]), phone, ip, request.headers.get("user-agent") or ""
    )
    return {
        "ok": True,
        "token": token,
        "expires_at": expires.strftime("%Y-%m-%d %H:%M:%S"),
        "user": {
            "id": user["id"],
            "phone": phone,
            "phone_masked": mask_phone(phone),
            "nickname": user.get("nickname") or mask_phone(phone),
            "is_new": not existing,
        },
    }


@app.post("/api/auth/login")
async def auth_login(req: AuthVerifyRequest, request: Request):
    """登录：手机号 + 验证码。已注册直接登录，未注册自动完成注册。"""
    if auth_store is None:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "msg": "登录服务暂不可用，请稍后再试。"},
        )
    ip = _client_ip(request)
    if _auth_rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"ok": False, "msg": "操作过于频繁，请稍后再试。"},
        )
    phone = normalize_phone(req.phone)
    if not is_valid_phone(phone):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "请输入正确的 11 位手机号。"},
        )
    code = (req.code or "").strip()
    if not code.isdigit() or len(code) != 6:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "请输入 6 位数字验证码。"},
        )

    passed, reason = await auth_store.verify_code(phone, code, "login")
    if not passed:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": _code_error_msg(reason)},
        )

    existing = await auth_store.get_user_by_phone(phone)
    if existing and existing.get("status") != "active":
        return JSONResponse(
            status_code=403,
            content={"ok": False, "msg": "该账号已被停用，请联系服务热线 400-108-7908。"},
        )
    if existing:
        user = existing
    else:
        user = await auth_store.create_user(phone, (req.nickname or "").strip())
    await auth_store.touch_login(int(user["id"]))
    token, expires = await auth_store.create_session(
        int(user["id"]), phone, ip, request.headers.get("user-agent") or ""
    )
    return {
        "ok": True,
        "token": token,
        "expires_at": expires.strftime("%Y-%m-%d %H:%M:%S"),
        "user": {
            "id": user["id"],
            "phone": phone,
            "phone_masked": mask_phone(phone),
            "nickname": user.get("nickname") or mask_phone(phone),
            "is_new": not existing,
        },
    }


@app.post("/api/auth/account-login")
async def auth_account_login(req: AuthAccountLoginRequest, request: Request):
    """账号密码登录。

    短信网关尚未接入阶段的过渡入口：手机号验证码登录的完整逻辑仍然保留，
    待真实短信服务商接入后继续使用。账号密码采用 PBKDF2 加盐哈希存储，
    连续输错会触发锁定。
    """
    if auth_store is None:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "msg": "登录服务暂不可用，请稍后再试。"},
        )
    ip = _client_ip(request)
    if _auth_rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"ok": False, "msg": "操作过于频繁，请稍后再试。"},
        )
    username = (req.username or "").strip()
    password = req.password or ""
    if not username or not password:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "请输入账号和密码。"},
        )

    passed, reason = await auth_store.authenticate_account(username, password)
    if not passed:
        # 对外统一提示，不暴露账号是否存在或是否被锁
        msg = "账号或密码错误。"
        if reason == "locked":
            msg = "密码错误次数过多，账号已临时锁定，请 5 分钟后再试。"
        elif reason == "disabled":
            msg = "该账号已被停用，请联系服务热线 400-108-7908。"
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": msg},
        )

    account = await auth_store.get_account(username)
    user_id = int((account or {}).get("user_id") or 0)
    nickname = (account or {}).get("nickname") or username
    role = normalize_role((account or {}).get("role") or "")
    await auth_store.touch_account_login(username)
    await auth_store.touch_login(user_id)
    token, expires = await auth_store.create_session(
        user_id, f"account_{username}"[:20], ip, request.headers.get("user-agent") or "",
        login_type="account",
    )
    return {
        "ok": True,
        "token": token,
        "expires_at": expires.strftime("%Y-%m-%d %H:%M:%S"),
        "user": {
            "id": user_id,
            "username": username,
            "phone": "",
            "phone_masked": "",
            "nickname": nickname,
            "role": role,
            "is_staff": is_staff_role(role),
            "login_type": "account",
            "is_new": False,
        },
    }


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    """登出：销毁当前登录态。"""
    if auth_store is not None:
        token = _bearer_token(request)
        if token:
            await auth_store.delete_session(token)
    return {"ok": True}


@app.get("/api/auth/me")
async def auth_me(request: Request):
    """查询当前登录状态。"""
    user = await _current_user(request)
    if user is None:
        return {
            "ok": True,
            "authenticated": False,
            "auth_required": AUTH_REQUIRED,
            "account_login_enabled": bool(builtin_accounts_from_env()),
        }
    stats = await auth_store.user_stats(int(user["user_id"])) if auth_store else {}
    return {
        "ok": True,
        "authenticated": True,
        "auth_required": AUTH_REQUIRED,
        "account_login_enabled": bool(builtin_accounts_from_env()),
        "user": {
            "id": user["user_id"],
            "phone_masked": mask_phone(user.get("phone") or ""),
            "nickname": user.get("nickname") or mask_phone(user.get("phone") or ""),
            "username": user.get("account_username") or "",
            "role": user.get("role") or "user",
            "is_staff": bool(user.get("is_staff")),
            "login_type": user.get("login_type") or "phone",
            "last_active_at": user.get("last_active_at"),
        },
        "stats": stats,
    }


def _code_error_msg(reason: str) -> str:
    return {
        "not_found": "请先获取验证码。",
        "expired": "验证码已过期，请重新获取。",
        "used": "验证码已使用，请重新获取。",
        "too_many_attempts": "验证码尝试次数过多，请重新获取。",
        "mismatch": "验证码不正确，请重新输入。",
    }.get(reason, "验证失败，请重新获取验证码。")


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    bucket = rate_buckets.setdefault(ip, [])
    bucket[:] = [t for t in bucket if now - t < RATE_WINDOW]
    if len(bucket) >= RATE_LIMIT:
        return True
    bucket.append(now)
    _prune_buckets(rate_buckets, RATE_WINDOW, 5000)
    return False


def _time_hint(language: str) -> str:
    """每轮注入服务器时间，时间类问题必然可答；不写入会话历史。"""
    now = datetime.now()
    content = (f"[系统信息] 当前服务器时间：{now.strftime('%Y年%m月%d日 %H:%M:%S')} "
               f"{WEEKDAYS[now.weekday()]}。回答时间类问题（几点、今天星期几、日期）时直接依据此时间回答。")
    if language:
        content += f" 前端界面语言代码为 {language}，请使用对应语言回复（品牌名与产品型号保持原文）。"
    return content


FALLBACK_REPLY = "抱歉，系统暂时出现异常，未能获取到相关信息，请稍后重试。"


async def _fallback_with_escalation(session_id: str, message: str,
                                    language: str, user: dict | None,
                                    fallback: str = "") -> tuple[str, dict]:
    """模型不可用时的兜底：仍然识别转人工诉求。

    为什么必须这么做：大模型欠费/超时时 ``achat_once`` 会抛异常，
    如果这里直接返回兜底话术，用户说的"转人工"就完全被吞掉了——
    他既没得到答案，也没能建单，只看到一句"请致电服务热线"。
    而本系统明明能在线转人工，这就把用户往外推了，与系统能力自相矛盾。

    ``detect_handoff_intent`` 是纯正则、零网络开销，模型挂了照样能跑。
    所以这里照常做升级判定：该建单就建单，该排队就排队。

    返回 (回复文本, 升级附加信息)。
    """
    text = fallback or FALLBACK_REPLY
    try:
        final, esc = await _handle_escalation(
            session_id, message, language, user, text)
    except Exception as exc:  # noqa: BLE001 - 兜底路径不能再抛
        print(f"[chat] 兜底转人工处理失败：{exc}", flush=True)
        return text, {}
    # 已经转人工（达到阈值建了单）→ 用转人工话术，不要再说"请致电热线"
    if esc.get("escalation"):
        return final, esc
    # 未达阈值但用户明确要人工 → 附引导语，并剔除"请拨打热线"这类外推话术
    if esc.get("retry"):
        clean = _sanitize_transfer_reply(text)
        hint = handoff_text(language, "retryHint")
        return (f"{clean}\n\n{hint}" if clean else hint), esc
    return text, esc


# ------------------------------ 会话入库 ------------------------------

def _request_meta(request: Request, session_id: str, language: str,
                  user: dict | None = None) -> dict:
    """会话归属信息：登录用户、IP、浏览器、语言。

    登录后 visitor_id 记为用户标识（u<id>），这样每个用户的会话在库中可归属；
    未登录（开放模式）时退回到前端会话标识。
    """
    visitor = session_id[:64]
    if user:
        visitor = f"u{int(user.get('user_id') or 0)}"
    return {
        "visitor_id": visitor,
        "client_ip": _client_ip(request)[:45],
        "user_agent": (request.headers.get("user-agent") or "")[:255],
        "language": (language or "zh-CN")[:16],
        "channel": "web",
    }


async def _record_question(session_id: str, message: str, meta: dict) -> None:
    """记录一次提问，并登记会话。"""
    if session_store is None:
        return
    try:
        await session_store.touch_session(session_id, **meta)
        await session_store.record_message(
            session_id, "user", message, client_ip=meta["client_ip"]
        )
    except Exception as exc:  # noqa: BLE001 - 入库失败不影响客服主流程
        print(f"[db] 记录提问失败：{exc}", flush=True)


async def _record_answer(
    session_id: str,
    question: str,
    reply: str,
    sources: list,
    intent: str,
    latency_ms: int,
    meta: dict,
) -> None:
    """记录一次回复，并更新会话统计。"""
    if session_store is None:
        return
    try:
        await session_store.record_message(
            session_id,
            "assistant",
            reply,
            sources=sources,
            intent=intent,
            latency_ms=latency_ms,
            client_ip=meta["client_ip"],
        )
        await session_store.touch_session(
            session_id,
            turn_delta=1,
            message_delta=2,
            chars_delta=len(question or "") + len(reply or ""),
            question=question,
            **meta,
        )
    except Exception as exc:  # noqa: BLE001 - 入库失败不影响客服主流程
        print(f"[db] 记录回复失败：{exc}", flush=True)


# ------------------------------ 会话内转人工升级 ------------------------------
#
# 企业客服的真实链路：用户在对话里说「转人工」「找客服」「要真人」。
# 不是点按钮、填表单，而是**在会话里表达诉求**。
#
# 升级规则：
# - 第 1 次、第 2 次表达诉求：机器客服继续回答，回复里附带引导语
#   （再表达一次即可转接），让用户觉得机器人还在努力
# - 第 3 次表达诉求：真正建单转人工，用户端进入排队 + 双向文字对话
#
# 这样既避免了一句话就把真人叫出来（成本高、体验差），
# 也让真正需要人工的用户能在三次内被接住。

async def _escalation_is_stale(state: dict) -> bool:
    """判断一条「已转人工」的升级记录是否已经失效。

    失效场景：它指向的工单已经被关闭（本次人工服务结束），
    或者工单根本不存在。此时用户应当可以重新攒次数提交新工单。

    查不到工单信息时保守返回 False——宁可让用户消息继续走既有通道，
    也不要因为一次查询抖动就把正在进行的转人工打断。
    """
    lead_id = int(state.get("lead_id") or 0)
    if lead_id <= 0:
        return True
    try:
        lead = await lead_store.get_lead(lead_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[escalation] 查询工单 {lead_id} 失败：{exc}", flush=True)
        return False
    if lead is None:
        return True
    status = str(lead.get("status") or "").strip().lower()
    return status == "closed"


# 机器人回复里「把用户往外推」的表述。这些话与系统实际能力矛盾：
# 本系统确实支持在线转人工，用户表达诉求后系统会自动建单接入坐席。
# 机器人却说"无法转接人工""请拨打服务热线"，用户就只能反复追问——
# 这正是截图里连续 8 次"找人工"都被同样一句话打发的原因。
_TRANSFER_REFUSAL_MARKERS = (
    # 直接否认能转人工
    "无法直接转接", "无法转接", "无法为您转接", "无法为你转接",
    "暂不支持转接", "不支持转接", "在线客服无法", "在线渠道暂不支持",
    "实在抱歉，在线客服确实无法", "确实无法直接转接",
    # 自我标榜"我就是在客服"，实际是在回避用户诉求
    "我就是在客服", "这里就是官方在线客服", "我是在线智能客服",
    # 把用户推给热线/邮箱——本系统能在线转人工，不该把人往外推
    "请拨打服务热线", "拨打服务热线", "拨打售后电话",
    "发邮件至", "发送邮件至", "发送邮件到",
)


def _sanitize_transfer_reply(reply: str) -> str:
    """剔除机器人回复里与系统能力矛盾的那几句话。

    做法：按句拆分，丢掉含有「拒绝转接」措辞的句子，保留其余内容。
    全部被丢掉时返回空串，调用方会改用系统自己的转人工引导语。
    """
    text = (reply or "").strip()
    if not text:
        return ""
    # 只有命中否定词才需要处理，避免无谓地拆句
    if not any(m in text for m in _TRANSFER_REFUSAL_MARKERS):
        return text

    import re as _re
    # 按换行或中文句末标点切句，保留标点
    parts = _re.split(r"(?<=[。！？!?\n])", text)
    kept = [p for p in parts if p.strip()
            and not any(m in p for m in _TRANSFER_REFUSAL_MARKERS)]
    result = "".join(kept).strip()
    # 清理后如果只剩下零碎标点或空内容，视为整段都被否定
    if not _re.search(r"[\w一-鿿]", result):
        return ""
    return result


async def _handle_escalation(
    session_id: str,
    message: str,
    language: str,
    user: dict | None,
    reply: str,
) -> tuple[str, dict]:
    """处理会话内的转人工诉求。

    返回 (最终回复文本, 附加信息)。
    附加信息里包含：
    - escalation: True/False 是否已转人工
    - intent_count: 本会话累计表达诉求次数
    - threshold: 转人工阈值
    - lead_id / queue_position / queue_ahead: 转人工后的工单与排队信息
    """
    info: dict = {"escalation": False, "intent_count": 0,
                  "threshold": HANDOFF_ESCALATE_THRESHOLD}

    # 已经转过人工的会话不再重复计数：此时消息走人工通道，不归机器客服管
    if lead_store is None:
        return reply, info

    visitor = _my_visitor_id(user)

    try:
        state = await lead_store.get_escalation(session_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[escalation] 读取升级状态失败：{exc}", flush=True)
        state = None

    if state and state.get("escalated"):
        # 已经是「已转人工」的会话：消息应当走人工通道，不归机器客服管。
        #
        # 但不能只看标记位：标记 escalated=1 是上一次人工服务留下的，
        # 那张工单可能早就被关闭了。此时若直接早退，用户就永远发不出新工单
        #（表现为机器人反复回答"请拨打服务热线"，用户看着很矛盾）。
        # 所以这里校验工单是否仍然活跃，失效则清掉标记重新计数。
        stale = await _escalation_is_stale(state)
        if stale:
            print(f"[escalation] 会话 {session_id} 的转人工工单已结束，"
                  f"重置升级状态，允许用户再次提交工单", flush=True)
            try:
                await lead_store.reset_escalation(session_id, visitor)
            except Exception as exc:  # noqa: BLE001
                print(f"[escalation] 重置升级状态失败：{exc}", flush=True)
            state = None
        else:
            info["intent_count"] = int(state.get("count") or 0)
            return reply, info

    # 识别本轮消息里的转人工诉求
    intent = detect_handoff_intent(message, language)
    if not intent:
        return reply, info

    visitor = _my_visitor_id(user)
    user_id = int((user or {}).get("user_id") or 0)
    user_name = ((user or {}).get("nickname") or "")[:64]

    try:
        state = await lead_store.bump_escalation(
            session_id, visitor, user_id, intent, message, language)
    except Exception as exc:  # noqa: BLE001
        print(f"[escalation] 升级计数失败：{exc}", flush=True)
        return reply, info

    count = int(state.get("count") or 0)
    info["intent_count"] = count
    info["intent"] = intent

    # 未达阈值：机器客服继续服务，附引导语
    if count < HANDOFF_ESCALATE_THRESHOLD:
        hint = handoff_text(language, "retryHint")
        info["retry"] = True
        # 剔除机器人的「无法转接人工」矛盾话术：既然本次已经识别出
        # 用户在要求人工，就不能让回复里出现「请拨打热线」这种把人往外推的话。
        clean = _sanitize_transfer_reply(reply)
        final = f"{clean}\n\n{hint}" if clean else hint
        print(f"[escalation] 会话 {session_id} 第 {count} 次表达转人工诉求，"
              f"机器客服继续服务", flush=True)
        return final, info

    # 达到阈值：真正建单转人工
    # 同一个用户只保留一张活跃工单：他换了会话再次表达诉求时，
    # 复用原来那张单并把新问题并进去，而不是在工作台里堆出多张重复卡片。
    existing = None
    if visitor:
        try:
            existing = await lead_store.find_active_lead_for_visitor(visitor)
        except Exception as exc:  # noqa: BLE001
            print(f"[escalation] 查询已有工单失败：{exc}", flush=True)

    if existing:
        lead_id = int(existing.get("id") or 0)
        await lead_store.append_question_to_lead(lead_id, message)
        await _record_lead_user_message(lead_id, message, user)
        await lead_store.mark_escalated(session_id, lead_id)
        ahead, total = await lead_store.queue_position(lead_id)
        pos = ahead + 1
        info.update({
            "escalation": True,
            "lead_id": lead_id,
            "queue_position": pos,
            "queue_ahead": ahead,
            "queue_total": total,
            "reused": True,
        })
        text = handoff_text(language, "escalatedQueued").format(pos=pos, ahead=ahead)
        print(f"[escalation] 会话 {session_id} 再次表达转人工诉求，"
              f"并入已有工单 #{lead_id}", flush=True)
        return text, info

    lead = Lead(
        session_id=(session_id or "")[:64],
        visitor_id=visitor,
        user_id=user_id,
        user_name=user_name,
        contact_name=user_name,
        contact_phone=((user or {}).get("phone") or "")[:32],
        question=(message or "")[:500],
        reason=f"intent_{intent}",
        priority=0,
        source="web",
        language=language or "zh-CN",
    )
    try:
        saved, lead_id = await lead_store.save(lead)
    except Exception as exc:  # noqa: BLE001
        print(f"[escalation] 建单失败：{exc}", flush=True)
        return reply, info

    if not lead_id:
        print(f"[escalation] 建单未落库 session={session_id}", flush=True)
        return reply, info

    await _record_lead_user_message(lead_id, message, user)
    await lead_store.mark_escalated(session_id, lead_id)

    ahead, total = await lead_store.queue_position(lead_id)
    pos = ahead + 1
    info.update({
        "escalation": True,
        "lead_id": lead_id,
        "queue_position": pos,
        "queue_ahead": ahead,
        "queue_total": total,
    })

    text = handoff_text(language, "escalatedQueued").format(pos=pos, ahead=ahead)
    print(f"[escalation] 会话 {session_id} 第 {count} 次表达转人工诉求，"
          f"已建单 #{lead_id} 排队第 {pos} 位", flush=True)
    return text, info


async def _record_lead_user_message(lead_id: int, message: str,
                                    user: dict | None = None) -> None:
    """把客户原话写进工单消息表（direction=user）。

    为什么必须写：工单的 ``question`` 字段只是"一句话摘要"，
    坐席端时间线读的是 ``handoff_messages``。不写这里的话，
    客户在对话里骂了什么，坐席在工单里**一个字都看不到**——
    只能看到一张空白工单 + 一句"转人工"，无法判断客户情绪，
    辱骂标记也无从附着。
    """
    if lead_store is None or not lead_id:
        return
    body = (message or "").strip()
    if not body:
        return
    name = ((user or {}).get("nickname") or "")[:32] or "客户"
    try:
        await lead_store.add_message(lead_id, "user", body[:1000], name)
    except Exception as exc:  # noqa: BLE001 - 写消息失败不应阻断建单
        print(f"[handoff] 记录客户原话失败 lead=#{lead_id}：{exc}", flush=True)


async def _force_handoff(session_id: str, message: str,
                         language: str, user: dict | None = None) -> dict:
    """强制建单转人工（跳过"表达三次"的阈值）。

    用于客户出现辱骂/人身攻击的情况：这种冲突机器客服处理不了，
    继续让模型回答只会升级矛盾。直接建单交给真人，
    同时复用已有活跃工单，避免同一客户堆出多张重复卡片。

    返回附加信息（lead_id / queue_position 等），建单失败时只返回空字典。
    """
    info: dict = {}
    if lead_store is None:
        return info
    visitor = _my_visitor_id(user)
    user_id = int((user or {}).get("user_id") or 0)
    user_name = ((user or {}).get("nickname") or "")[:64]

    # 已有活跃工单：直接复用，把这条消息并进去
    if visitor:
        try:
            existing = await lead_store.find_active_lead_for_visitor(visitor)
        except Exception as exc:  # noqa: BLE001
            print(f"[escalation] 查询已有工单失败：{exc}", flush=True)
            existing = None
        if existing:
            lead_id = int(existing.get("id") or 0)
            await lead_store.append_question_to_lead(lead_id, message)
            await _record_lead_user_message(lead_id, message, user)
            await lead_store.mark_escalated(session_id, lead_id)
            ahead, total = await lead_store.queue_position(lead_id)
            info.update({
                "escalation": True,
                "lead_id": lead_id,
                "queue_position": ahead + 1,
                "queue_ahead": ahead,
                "queue_total": total,
                "reused": True,
            })
            print(f"[escalation] 强制转人工：并入已有工单 #{lead_id}", flush=True)
            return info

    lead = Lead(
        session_id=(session_id or "")[:64],
        visitor_id=visitor,
        user_id=user_id,
        user_name=user_name,
        contact_name=user_name,
        contact_phone=((user or {}).get("phone") or "")[:32],
        question=(message or "")[:500],
        reason="abuse_escalation",
        priority=1,
        source="web",
        language=language or "zh-CN",
    )
    try:
        saved, lead_id = await lead_store.save(lead)
    except Exception as exc:  # noqa: BLE001
        print(f"[escalation] 强制建单失败：{exc}", flush=True)
        return info
    if not lead_id:
        return info

    await _record_lead_user_message(lead_id, message, user)
    await lead_store.mark_escalated(session_id, lead_id)
    ahead, total = await lead_store.queue_position(lead_id)
    info.update({
        "escalation": True,
        "lead_id": lead_id,
        "queue_position": ahead + 1,
        "queue_ahead": ahead,
        "queue_total": total,
    })
    print(f"[escalation] 强制转人工：已建单 #{lead_id}", flush=True)
    return info


@app.post("/api/workbench/sessions/{session_id}/takeover")
async def workbench_takeover(request: Request, session_id: str):
    """坐席主动接入某个会话：立刻为该客户建单并转入人工队列。

    「实时会话」视图的价值不在于旁观，而在于坐席看到客户正在跟机器人
    绕圈时，能一键把这段对话接管过来——不必等客户自己表达三次转人工。
    已有活跃工单时直接复用，不重复建卡。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if not SESSION_RE.match(session_id or ""):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": "会话标识不合法。"})
    if lead_store is None or session_store is None:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "message": "工单服务暂不可用。"})

    session = await session_store.get_session(session_id)
    if session is None:
        return JSONResponse(
            status_code=404,
            content={"ok": False, "message": "会话不存在或已被清理。"})

    visitor = str(session.get("visitor_id") or "")[:64]
    language = str(session.get("language") or "zh-CN")
    question = str(session.get("last_question") or "")[:500]
    if not question:
        # 会话元信息是异步落库的，客户刚开口时 last_question 可能还是空的。
        # 这时回退到消息表里最近一条用户提问，别让工单变成一句空话。
        try:
            msgs = await session_store.get_messages(session_id, limit=200)
        except Exception as exc:  # noqa: BLE001
            print(f"[takeover] 读取会话消息失败：{exc}", flush=True)
            msgs = []
        for m in reversed(msgs or []):
            if str(m.get("role") or "") in ("user", "human"):
                question = str(m.get("content") or "")[:500]
                break
    if not question:
        question = "坐席主动接入（客户暂无提问记录）"[:500]

    # 已有活跃工单则复用，避免工作台里堆出重复卡片
    existing = None
    if visitor:
        existing = await lead_store.find_active_lead_for_visitor(visitor)
    if existing:
        lead_id = int(existing.get("id") or 0)
        await lead_store.mark_escalated(session_id, lead_id)
        ahead, total = await lead_store.queue_position(lead_id)
        print(f"[takeover] 会话 {session_id} 复用已有工单 #{lead_id}", flush=True)
        return {"ok": True, "lead_id": lead_id, "reused": True,
                "queue_position": ahead + 1, "queue_ahead": ahead,
                "queue_total": total, "message": "该客户已在人工队列中。"}

    account, display = _staff_display(user)

    # 反查客户身份：会话表里没有昵称/手机号，回到登录态表取最近一次登录信息
    customer_name = ""
    customer_phone = ""
    user_id = 0
    vid = str(visitor or "")
    if vid.startswith("u") and vid[1:].isdigit():
        user_id = int(vid[1:])
    if auth_store is not None and user_id:
        try:
            cu = await auth_store.latest_user_by_id(user_id)
        except Exception as exc:  # noqa: BLE001 - 取不到就用兜底
            print(f"[takeover] 查询客户资料失败：{exc}", flush=True)
            cu = None
        if cu:
            phone = str(cu.get("phone") or "")
            # 账号登录用户库里存的是 account_<账号名> 占位值，不是真手机号，
            # 写进工单会让坐席按一个打不通的号码去联系客户。
            if not phone.startswith("account_"):
                customer_phone = phone[:32]
            customer_name = (str(cu.get("user_nickname") or "")
                             or str(cu.get("account_nickname") or "")
                             or str(cu.get("account_username") or ""))[:64]
    if not customer_name:
        customer_name = f"访客 {visitor or '未知'}"[:64]

    lead = Lead(
        session_id=session_id[:64],
        visitor_id=visitor,
        user_id=user_id,
        user_name=customer_name,
        contact_name=customer_name,
        contact_phone=customer_phone,
        question=question,
        reason="staff_takeover",
        priority=1,
        source="console",
        language=language,
    )
    try:
        saved, lead_id = await lead_store.save(lead)
    except Exception as exc:  # noqa: BLE001
        print(f"[takeover] 建单失败：{exc}", flush=True)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "message": "建单失败，请稍后重试。"})
    if not lead_id:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "message": "建单未落库，请稍后重试。"})

    await lead_store.mark_escalated(session_id, lead_id)
    await lead_store.assign_lead(lead_id, account, display)
    ahead, total = await lead_store.queue_position(lead_id)
    print(f"[takeover] 坐席 {account} 接入会话 {session_id}，建单 #{lead_id}",
          flush=True)
    return {"ok": True, "lead_id": lead_id, "reused": False,
            "queue_position": ahead + 1, "queue_ahead": ahead,
            "queue_total": total, "message": "已接入该客户的会话。"}


@app.post("/api/chat")
async def chat_api(req: ChatRequest, request: Request):
    if not req.session_id or not SESSION_RE.match(req.session_id):
        return JSONResponse(
            status_code=400,
            content={"reply": "会话标识不合法，请刷新页面后重试。", "product_image": None},
        )
    message = (req.message or "").strip()
    if not message:
        return {"reply": "您好，请问有什么可以帮您？", "product_image": None}

    # 登录校验
    guard = await _require_user(request)
    if guard is not None:
        return guard
    user = await _current_user(request)

    # 输入侧合规拦截：提示注入/明显违法内容直接拒绝，不进入大模型
    verdict = check_input(message, req.language)
    if verdict.blocked:
        print(f"[compliance] 输入拦截 category={verdict.category}", flush=True)
        return {
            "reply": verdict.message,
            "product_image": None,
            "sources": [],
            "intent": "reject",
            "blocked": verdict.category,
        }

    # 辱骂/人身攻击输入：绝不把客户的话转给模型（模型很可能被带着一起对骂），
    # 也不删客户的诉求——直接安抚 + 转人工，把冲突交给真人处理。
    abuse = scan_abuse(message)
    if abuse.hit:
        print(f"[compliance] 辱骂输入安抚 terms={abuse.summary}", flush=True)
        reply = abuse_reply_message(req.language)
        data = await _force_handoff(req.session_id, message, req.language, user)
        return {
            "reply": reply,
            "product_image": None,
            "sources": [],
            "intent": "handoff",
            "handoff": True,
            "blocked": "abuse",
            "lead_id": data.get("lead_id", 0),
        }

    ip = _client_ip(request)
    if _rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"reply": "您的咨询过于频繁，请稍后再试，或致电服务热线 400-108-7908。"},
        )

    assert semaphore is not None
    try:
        # 并发超限时不让请求无限排队
        await asyncio.wait_for(semaphore.acquire(), timeout=20)
    except asyncio.TimeoutError:
        return JSONResponse(
            status_code=503,
            content={"reply": "当前咨询人数较多，请稍后再试，或致电服务热线 400-108-7908。"},
        )

    meta = _request_meta(request, req.session_id, req.language, user)
    started = time.monotonic()
    try:
        async with _get_lock(req.session_id):
            _touch(req.session_id)
            await _record_question(req.session_id, message, meta)
            result = await asyncio.wait_for(
                achat_once(
                    message=message,
                    session_id=req.session_id,
                    language=req.language,
                    time_hint=_time_hint(req.language),
                ),
                timeout=REQUEST_TIMEOUT,
            )
        await _record_answer(
            req.session_id,
            message,
            result["reply"],
            result.get("sources", []),
            result.get("intent", ""),
            int((time.monotonic() - started) * 1000),
            meta,
        )
        # 会话内转人工升级：达到阈值才真正建单，前几次机器客服继续服务
        final_reply, esc = await _handle_escalation(
            req.session_id, message, req.language, user, result["reply"])
        return {
            "reply": final_reply,
            "product_image": result.get("product_image"),
            "sources": result.get("sources", []),
            "intent": result.get("intent", ""),
            "handoff": bool(result.get("handoff")),
            "compliance": result.get("compliance", ""),
            "confidence": result.get("confidence"),
            "escalation": esc.get("escalation", False),
            "intent_count": esc.get("intent_count", 0),
            "escalation_threshold": esc.get("threshold", HANDOFF_ESCALATE_THRESHOLD),
            "lead_id": esc.get("lead_id", 0),
            "queue_position": esc.get("queue_position", 0),
            "queue_ahead": esc.get("queue_ahead", 0),
        }
    except asyncio.TimeoutError:
        reply, esc = await _fallback_with_escalation(
            req.session_id, message, req.language, user,
            "抱歉，查询耗时较长，请稍后重试。")
        return {"reply": reply, "product_image": None,
                "escalation": esc.get("escalation", False),
                "intent_count": esc.get("intent_count", 0),
                "escalation_threshold": esc.get("threshold", HANDOFF_ESCALATE_THRESHOLD),
                "lead_id": esc.get("lead_id", 0),
                "queue_position": esc.get("queue_position", 0),
                "queue_ahead": esc.get("queue_ahead", 0)}
    except Exception as exc:  # noqa: BLE001 - 不向前端暴露技术报错
        print(f"[chat] 请求处理失败：{exc}", flush=True)
        reply, esc = await _fallback_with_escalation(
            req.session_id, message, req.language, user)
        return {"reply": reply, "product_image": None,
                "escalation": esc.get("escalation", False),
                "intent_count": esc.get("intent_count", 0),
                "escalation_threshold": esc.get("threshold", HANDOFF_ESCALATE_THRESHOLD),
                "lead_id": esc.get("lead_id", 0),
                "queue_position": esc.get("queue_position", 0),
                "queue_ahead": esc.get("queue_ahead", 0)}
    finally:
        semaphore.release()


def _json_default(obj):
    """SSE 序列化兜底：MySQL 的 DATETIME 列返回的是 datetime 对象，
    裸 json.dumps 会抛 "Object of type datetime is not JSON serializable"。
    普通接口走 FastAPI 的 jsonable_encoder 不受影响，只有 SSE 需要自己处理。
    """
    if isinstance(obj, datetime):
        return obj.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(obj, date):
        return obj.isoformat()
    return str(obj)


def _sse(event: dict) -> str:
    return "data: " + json.dumps(
        event, ensure_ascii=False, default=_json_default) + "\n\n"


@app.post("/api/chat/stream")
async def chat_stream_api(req: ChatRequest, request: Request):
    """流式聊天：SSE 逐字推送，首字到达即渲染，前端失败可降级到 /api/chat。"""
    if not req.session_id or not SESSION_RE.match(req.session_id):
        return JSONResponse(
            status_code=400,
            content={"reply": "会话标识不合法，请刷新页面后重试。", "product_image": None},
        )
    message = (req.message or "").strip()
    if not message:
        return JSONResponse(
            status_code=200,
            content={"reply": "您好，请问有什么可以帮您？", "product_image": None},
        )

    ip = _client_ip(request)
    if _rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"reply": "您的咨询过于频繁，请稍后再试，或致电服务热线 400-108-7908。"},
        )

    # 登录校验
    guard = await _require_user(request)
    if guard is not None:
        return guard
    user = await _current_user(request)

    # 输入侧合规拦截：提示注入/明显违法内容直接拒绝，不进入大模型
    verdict = check_input(message, req.language)
    if verdict.blocked:
        print(f"[compliance] 输入拦截 category={verdict.category}", flush=True)
        return JSONResponse(
            status_code=400,
            content={
                "reply": verdict.message,
                "product_image": None,
                "sources": [],
                "intent": "reject",
                "blocked": verdict.category,
            },
        )

    # 辱骂/人身攻击输入：不让模型参与这场对骂，直接安抚 + 转人工。
    # 与同步端点保持一致，否则用户走流式接口就能绕过防护。
    abuse = scan_abuse(message)
    if abuse.hit:
        print(f"[compliance] 辱骂输入安抚（stream）terms={abuse.summary}", flush=True)
        reply = abuse_reply_message(req.language)
        data = await _force_handoff(req.session_id, message, req.language, user)
        ahead = int(data.get("queue_ahead") or 0)
        return JSONResponse(
            status_code=200,
            content={
                "reply": reply,
                "product_image": None,
                "sources": [],
                "intent": "handoff",
                "handoff": True,
                "blocked": "abuse",
                "lead_id": int(data.get("lead_id") or 0),
                "queue_position": ahead + 1,
                "queue_ahead": ahead,
            },
        )

    assert semaphore is not None
    try:
        await asyncio.wait_for(semaphore.acquire(), timeout=20)
    except asyncio.TimeoutError:
        return JSONResponse(
            status_code=503,
            content={"reply": "当前咨询人数较多，请稍后再试，或致电服务热线 400-108-7908。"},
        )

    session_id = req.session_id
    language = req.language
    hint = _time_hint(language)
    meta = _request_meta(request, session_id, language, user)
    started = time.monotonic()

    async def event_stream():
        reply = ""
        sources: list = []
        intent = ""
        try:
            async with _get_lock(session_id):
                _touch(session_id)
                await _record_question(session_id, message, meta)
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    async for event in astream_chat(
                        message=message, session_id=session_id,
                        language=language, time_hint=hint,
                    ):
                        if event.get("type") == "done":
                            reply = event.get("reply", "") or ""
                            sources = event.get("sources", []) or []
                            intent = event.get("intent", "") or ""

                            # 会话内转人工升级在 done 之前判定：
                            # 未达阈值时给机器客服回复加引导语；
                            # 达到阈值时整条回复替换为转人工提示。
                            # 这样前端只需按 done 事件渲染一次，不用二次改写气泡。
                            final_reply, esc = await _handle_escalation(
                                session_id, message, language, user, reply)
                            if esc.get("escalation") or esc.get("retry"):
                                event = dict(event)
                                event["reply"] = final_reply
                                event["escalation"] = esc.get("escalation", False)
                                event["intent_count"] = esc.get("intent_count", 0)
                                event["escalation_threshold"] = esc.get(
                                    "threshold", HANDOFF_ESCALATE_THRESHOLD)
                                if esc.get("escalation"):
                                    event["lead_id"] = esc.get("lead_id", 0)
                                    event["queue_position"] = esc.get("queue_position", 0)
                                    event["queue_ahead"] = esc.get("queue_ahead", 0)
                            reply = final_reply
                        yield _sse(event)
            await _record_answer(
                session_id,
                message,
                reply,
                sources,
                intent,
                int((time.monotonic() - started) * 1000),
                meta,
            )
        except TimeoutError:
            # 模型超时：仍然识别转人工诉求（纯正则，不依赖网络），
            # 否则用户明确要人工却只等来一句"请致电热线"。
            fb_reply, fb_esc = await _fallback_with_escalation(
                session_id, message, language, user,
                "抱歉，查询耗时较长，请稍后重试。")
            await _record_answer(
                session_id, message, fb_reply, sources, "error",
                int((time.monotonic() - started) * 1000), meta)
            yield _sse({"type": "error", "content": fb_reply,
                        "escalation": fb_esc.get("escalation", False),
                        "intent_count": fb_esc.get("intent_count", 0),
                        "escalation_threshold": fb_esc.get(
                            "threshold", HANDOFF_ESCALATE_THRESHOLD),
                        "lead_id": fb_esc.get("lead_id", 0),
                        "queue_position": fb_esc.get("queue_position", 0),
                        "queue_ahead": fb_esc.get("queue_ahead", 0)})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 不向前端暴露技术报错
            print(f"[chat/stream] 请求处理失败：{exc}", flush=True)
            # 兜底回复也要落库，否则历史会话里会出现"只有提问没有回答"的空洞
            fb_reply, fb_esc = await _fallback_with_escalation(
                session_id, message, language, user)
            await _record_answer(
                session_id, message, fb_reply, sources, "error",
                int((time.monotonic() - started) * 1000), meta)
            yield _sse({"type": "error", "content": fb_reply,
                        "escalation": fb_esc.get("escalation", False),
                        "intent_count": fb_esc.get("intent_count", 0),
                        "escalation_threshold": fb_esc.get(
                            "threshold", HANDOFF_ESCALATE_THRESHOLD),
                        "lead_id": fb_esc.get("lead_id", 0),
                        "queue_position": fb_esc.get("queue_position", 0),
                        "queue_ahead": fb_esc.get("queue_ahead", 0)})
        finally:
            semaphore.release()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # 禁用 Nginx 缓冲，保证逐字到达
        },
    )


@app.post("/api/new")
async def new_session(req: NewSessionRequest):
    old = req.session_id.strip()
    if old and SESSION_RE.match(old):
        _drop_session(old)
        # 旧会话的问答明细已经入库，只清理 LangGraph 工作状态，历史记录保留可查
        await areset_session(old)
    new_id = "s-" + uuid.uuid4().hex[:16]
    _touch(new_id)
    return {"session_id": new_id}


# ------------------------------ 转人工 / 留资 ------------------------------

# 联系方式：国内 11 位手机号走 is_valid_phone，其余接受国际号码写法
_CONTACT_RE = re.compile(r"^\+?[0-9][0-9\s\-]{5,19}$")


class HandoffRequest(BaseModel):
    session_id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=64)
    phone: str = Field(default="", max_length=32)
    email: str = Field(default="", max_length=128)
    question: str = Field(default="", max_length=500)
    reason: str = Field(default="manual", max_length=64)
    language: str = Field(default="", max_length=16)
    priority: int = Field(default=0, ge=0, le=2)


class HandoffMessageRequest(BaseModel):
    """用户在转人工会话里补充/追问的一条消息。"""

    body: str = Field(default="", max_length=1000)
    language: str = Field(default="", max_length=16)


class RatingRequest(BaseModel):
    """人工服务结束后用户提交的评价。"""

    score: int = Field(default=5, ge=1, le=5)
    comment: str = Field(default="", max_length=500)


class AssignRequest(BaseModel):
    """管理员把工单指派给某个坐席。"""

    agent: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=200)


@app.get("/api/handoff/texts")
async def handoff_texts(lang: str = "zh-CN"):
    """转人工界面的多语言文案。

    文案唯一来源是 kb/handoff.py，前端不另存一份，避免两边不同步。
    """
    from kb.handoff import normalize_lang
    key = normalize_lang(lang)
    return {"lang": key, "texts": HANDOFF_TEXTS[key]}


@app.post("/api/handoff")
async def handoff_api(req: HandoffRequest, request: Request):
    """转人工留资。

    两条触发路径都会走这里：
    - 低置信拒答后，用户点「转人工」并留下联系方式
    - 用户任何时候主动点常驻的「转人工」入口

    留资写入 MySQL 的 handoff_leads 表，同时返回工单号与排队位置，
    让用户端立刻知道"排在第几位、前方还有几人"。
    """
    guard = await _require_user(request)
    if guard is not None:
        return guard
    user = await _current_user(request)

    phone = (req.phone or "").strip()
    if not phone or not (
        is_valid_phone(normalize_phone(phone)) or _CONTACT_RE.match(phone)
    ):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": handoff_text(req.language, "needContact")},
        )

    ip = _client_ip(request)
    if _rate_limited(ip):
        return JSONResponse(
            status_code=429,
            content={"ok": False, "message": handoff_text(req.language, "fail")},
        )

    # 工单归属：优先归给"留下联系方式的那个真实客户"。
    # 坐席代客户建单时（电话/现场受理），如果该手机号已注册，
    # 工单必须挂在客户名下——否则管理员自己名下会挂一堆别人的工单，
    # 客户在自己界面里也查不到这张单。
    owner_visitor = _my_visitor_id(user)
    owner_user_id = int((user or {}).get("user_id") or 0)
    owner_name = ((user or {}).get("nickname") or "")[:64]
    if auth_store is not None:
        try:
            owner = await auth_store.get_user_by_phone(normalize_phone(phone))
        except Exception as exc:  # noqa: BLE001
            print(f"[handoff] 按手机号查客户失败：{exc}", flush=True)
            owner = None
        if owner and int(owner.get("id") or 0) != owner_user_id:
            owner_user_id = int(owner.get("id") or 0)
            owner_visitor = f"u{owner_user_id}"
            owner_name = (owner.get("nickname") or req.name or "")[:64]

    lead = Lead(
        session_id=(req.session_id or "").strip()[:64],
        visitor_id=owner_visitor,
        user_id=owner_user_id,
        user_name=owner_name,
        contact_name=(req.name or "").strip()[:64],
        contact_phone=phone[:32],
        contact_email=(req.email or "").strip()[:128],
        question=(req.question or "").strip()[:500],
        reason=(req.reason or "manual")[:64],
        priority=int(req.priority or 0),
        source="web",
        client_ip=ip,
        language=req.language or "zh-CN",
    )
    saved = False
    lead_id = 0
    if lead_store is not None:
        saved, lead_id = await lead_store.save(lead)
    print(
        f"[handoff] 收到留资 id={lead_id} session={lead.session_id} "
        f"reason={lead.reason} phone={mask_phone(lead.contact_phone)} saved={saved}",
        flush=True,
    )

    # 计算排队位置：与工作台的处理顺序完全一致
    ahead, total = (0, 0)
    if lead_id and lead_store is not None:
        ahead, total = await lead_store.queue_position(lead_id)
    pos = ahead + 1 if lead_id else 0
    language = lead.language
    if lead_id and ahead == 0:
        queue_msg = handoff_text(language, "queuedFirst")
    elif lead_id:
        queue_msg = handoff_text(language, "queued").format(pos=pos, ahead=ahead)
    else:
        queue_msg = handoff_text(language, "ok")

    return {
        "ok": True,
        "saved": saved,
        "lead_id": lead_id,
        "queue_position": pos,
        "queue_ahead": ahead,
        "queue_total": total,
        "message": queue_msg,
    }


@app.get("/api/handoff/leads")
async def handoff_leads(request: Request, limit: int = 50, offset: int = 0):
    """管理端：转人工留资列表。"""
    _require_admin(request)
    if lead_store is None:
        return {"items": [], "count": 0, "storage": "disabled"}
    items = await lead_store.list_leads(limit=limit, offset=offset)
    return {
        "items": items,
        "count": len(items),
        "storage": "mysql" if lead_store.connected else "memory",
        "pending": await lead_store.count_pending(),
    }


# ------------------------------ 转人工联动 ------------------------------
#
# 完整闭环：
#   用户转人工 -> 工单落库 -> 管理员工作台实时收到 -> 接单 -> 回复
#   -> 用户端实时收到回复与排队位置变化
#
# 跨实例说明：服务同时跑在 8765/8766 两个进程，进程内消息队列无法跨进程送达，
# 因此实时推送全部基于 MySQL 增量轮询（工单 version 自增 + 消息 id 自增）。
# 任意实例产生的变更，任意实例都能在 1 秒内看到。

# 工作台轮询间隔（秒）。1 秒足够及时，又不至于压垮 MySQL。
_WORKBENCH_POLL_SECONDS = 1.0
# 单次增量拉取上限，避免异常情况下一次拉太多
_DELTA_LIMIT = 200


async def _require_staff(request: Request) -> tuple[dict | None, JSONResponse | None]:
    """工作台接口鉴权：必须是登录用户且具备坐席角色。

    返回 (user, None) 表示放行；(None, response) 表示拒绝。
    """
    user = await _current_user(request)
    if user is None:
        return None, JSONResponse(
            status_code=401,
            content={"ok": False, "message": "请先登录客服工作台。"},
        )
    if not is_staff_role(user.get("role") or ""):
        return None, JSONResponse(
            status_code=403,
            content={"ok": False, "message": "当前账号没有坐席权限。"},
        )
    return user, None


def _staff_display(user: dict) -> tuple[str, str]:
    """返回 (账号, 显示名)。"""
    account = (user.get("account_username") or "").strip()
    name = (user.get("nickname") or "").strip()
    if not account:
        account = f"u{user.get('user_id')}"
    if not name:
        name = account
    return account[:64], name[:64]


@app.get("/api/workbench/agents")
async def workbench_agents(request: Request):
    """工作台：可指派的坐席列表。

    管理员把工单指派给具体的客服专员，让不同的用户由不同的人跟进。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if auth_store is None:
        return {"ok": True, "items": []}
    accounts = await auth_store.list_accounts()
    items = []
    for acc in accounts:
        role = normalize_role(acc.get("role") or "")
        if not is_staff_role(role):
            continue
        if str(acc.get("status") or "active") != "active":
            continue
        items.append({
            "username": acc.get("username") or "",
            "nickname": acc.get("nickname") or acc.get("username") or "",
            "role": role,
        })
    return {"ok": True, "items": items}


@app.post("/api/workbench/leads/{lead_id}/assign")
async def workbench_assign(request: Request, lead_id: int, req: AssignRequest):
    """工作台：把工单指派给指定坐席。

    与「接单」的区别：接单是客服抢一个待处理的单，
    派单是管理员主动把某个用户的详细咨询交给指定的人。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})
    target = (req.agent or "").strip()
    if not target:
        return JSONResponse(status_code=400,
                            content={"ok": False, "message": "请选择要指派的坐席。"})

    # 目标坐席必须存在且具备坐席角色
    target_name = target
    if auth_store is not None:
        acc = await auth_store.get_account(target)
        if acc is None:
            return JSONResponse(status_code=404,
                                content={"ok": False, "message": "该坐席账号不存在。"})
        if not is_staff_role(normalize_role(acc.get("role") or "")):
            return JSONResponse(status_code=400,
                                content={"ok": False, "message": "该账号不是客服坐席。"})
        target_name = acc.get("nickname") or acc.get("username") or target

    ok = await lead_store.assign_lead(lead_id, target, target_name, req.note or "")
    if not ok:
        raise HTTPException(status_code=404, detail="lead not found")
    print(f"[handoff] 工单 #{lead_id} 指派给 {target}({target_name})", flush=True)
    lead = await lead_store.get_lead(lead_id)
    return {"ok": True, "lead": lead, "assigned_to": target,
            "assigned_name": target_name}


@app.get("/api/workbench/leads")
async def workbench_leads(request: Request, limit: int = 100):
    """工作台：当前工单队列。

    排序与用户端看到的排队位置完全一致：优先级高的在前，
    同优先级按提交时间先来后到。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return {"ok": True, "items": [], "stats": {}, "storage": "disabled"}
    items = await lead_store.list_leads(limit=limit)
    # 待处理的排前面（按优先级），处理中与已关闭随后
    order = {"pending": 0, "handling": 1, "closed": 2}
    items.sort(key=lambda x: (
        order.get(str(x.get("status")), 3),
        -int(x.get("priority") or 0),
        int(x.get("id") or 0),
    ))
    stats = await lead_store.stats()
    # 批量带上评价：管理员要一眼看到每个用户对本次服务的满意度
    ratings = await lead_store.list_ratings(
        [int(x.get("id") or 0) for x in items])
    for item in items:
        rating = ratings.get(int(item.get("id") or 0))
        item["rating"] = int(rating.get("score")) if rating else 0
        item["rating_comment"] = (rating.get("comment") or "") if rating else ""
    return {
        "ok": True,
        "items": items,
        "stats": stats,
        "storage": "mysql" if lead_store.connected else "memory",
        "viewer": {"account": _staff_display(user)[0], "name": _staff_display(user)[1],
                   "role": user.get("role")},
    }


@app.get("/api/workbench/leads/{lead_id}/messages")
async def workbench_lead_messages(request: Request, lead_id: int):
    """工作台：读取某个工单的完整对话记录。"""
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return {"ok": True, "items": []}
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    items = await lead_store.list_messages(lead_id)
    return {"ok": True, "lead": lead, "items": items}


@app.get("/api/workbench/sessions")
async def workbench_sessions(request: Request, limit: int = 50, offset: int = 0,
                             keyword: str = "", scope: str = "live",
                             active_within_minutes: int = 30,
                             before: str = ""):
    """控制台：会话列表（坐席权限，不依赖 admin token）。

    管理端控制台需要一块「实时会话」视图——看清此刻有哪些客户在聊、
    聊到哪一步了。这份数据原本只有 admin token 才能读，
    而坐席是按账号登录的，拿不到 admin token，
    于是"看得到工单、看不到会话"，信息是断的。
    这里用坐席权限开放同一份数据。

    scope=live（默认）：只看最近 active_within_minutes 分钟内仍有活动的会话，
        即"此刻正在聊"的客户；scope=history：全量归档会话，供检索与导出。
        两个视图必须区分开，否则「实时会话」只是「历史会话」的副本，
        坐席看不出谁在线——这是"实时"二字的全部意义。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if session_store is None:
        return {"ok": True, "items": [], "count": 0, "total": 0,
                "storage": "disabled"}
    scope = (scope or "live").strip().lower()
    if scope not in ("live", "history"):
        scope = "live"
    live_window = 0
    if scope == "live":
        live_window = max(1, min(int(active_within_minutes or 30), 1440))
    items = await session_store.list_sessions(
        limit=limit, offset=offset, keyword=keyword,
        active_within_minutes=live_window, before=before or "")
    total = await session_store.count_sessions()

    # 附带工单状态：坐席要一眼看出哪些客户已经转人工、可以立刻介入
    leads_by_session: dict[str, dict] = {}
    leads_by_visitor: dict[str, dict] = {}
    if lead_store is not None and items:
        try:
            leads_by_session = await lead_store.active_leads_for_sessions(
                [str(it.get("session_id") or "") for it in items])
        except Exception as exc:  # noqa: BLE001 - 工单状态只是附加信息
            print(f"[workbench] 查询会话工单状态失败：{exc}", flush=True)
        # 工单按访客归属：坐席接入客户的新会话时会复用他之前那张工单，
        # 那张单的 session_id 还是老会话。只按 session_id 关联的话，
        # 卡片会显示"接入该会话"，坐席以为自己没接入——按访客兜底一次。
        try:
            leads_by_visitor = await lead_store.active_leads_for_visitors(
                [str(it.get("visitor_id") or "") for it in items])
        except Exception as exc:  # noqa: BLE001
            print(f"[workbench] 查询访客工单状态失败：{exc}", flush=True)

    # 附带客户身份：会话表里只有 visitor_id（u<id>），坐席需要看到客户是谁
    users_by_id: dict[int, dict] = {}
    if auth_store is not None and items:
        uids = []
        for it in items:
            vid = str(it.get("visitor_id") or "")
            if vid.startswith("u") and vid[1:].isdigit():
                uids.append(int(vid[1:]))
        if uids:
            try:
                users_by_id = await auth_store.users_by_ids(uids)
            except Exception as exc:  # noqa: BLE001 - 展示信息缺失不影响主流程
                print(f"[workbench] 查询客户资料失败：{exc}", flush=True)

    for it in items:
        sid = str(it.get("session_id") or "")
        vid = str(it.get("visitor_id") or "")
        # 先按会话找，找不到再按访客找（工单跟随用户，复用时 session_id 可能不同）
        lead = leads_by_session.get(sid) or leads_by_visitor.get(vid)
        it["lead"] = (
            {"id": lead.get("id"), "status": lead.get("status"),
             "priority": lead.get("priority"),
             "assigned_name": lead.get("assigned_name")}
            if lead else None
        )
        vid = str(it.get("visitor_id") or "")
        uid = int(vid[1:]) if vid.startswith("u") and vid[1:].isdigit() else 0
        cu = users_by_id.get(uid) or {}
        it["visitor_name"] = cu.get("nickname") or ""
        it["visitor_phone_masked"] = cu.get("phone_masked") or ""
        it["visitor_account"] = cu.get("username") or ""

    return {"ok": True, "items": items, "count": len(items), "total": total,
            "scope": scope, "active_within_minutes": live_window,
            "storage": "mysql"}


@app.get("/api/workbench/sessions/{session_id}/messages")
async def workbench_session_messages(request: Request, session_id: str,
                                      limit: int = 500):
    """控制台：读取某个会话的完整问答明细（坐席权限）。"""
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if not SESSION_RE.match(session_id):
        raise HTTPException(status_code=400, detail="invalid session id")
    if session_store is None:
        return {"ok": True, "items": [], "count": 0, "storage": "disabled"}
    items = await session_store.get_messages(session_id, limit=limit)
    return {"ok": True, "items": items, "count": len(items),
            "storage": "mysql"}


@app.get("/api/workbench/sessions-export.csv")
async def workbench_sessions_export(request: Request, limit: int = 2000):
    """控制台：导出全部会话与问答为 CSV（UTF-8 BOM，Excel 直接打开不乱码）。

    与 /api/sessions-export.csv 的区别只是鉴权方式：这个走坐席账号，
    让普通客服专员也能导出自己辖区内的会话记录。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if session_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "MySQL 会话存储未启用"})
    rows = await session_store.list_sessions(limit=limit, offset=0, keyword="")
    lines = ["会话ID,访客,IP,语言,状态,轮次,消息数,创建时间,最后活跃,首问,末问"]
    for r in rows:
        lines.append(
            ",".join(
                _csv_cell(r.get(k, ""))
                for k in (
                    "session_id", "visitor_id", "client_ip", "language", "status",
                    "turn_count", "message_count", "created_at", "last_active_at",
                    "first_question", "last_question",
                )
            )
        )
        msgs = await session_store.get_messages(r["session_id"], limit=2000)
        for m in msgs:
            lines.append(
                ",".join(
                    _csv_cell(m.get(k, ""))
                    for k in ("session_id", "role", "seq", "content", "intent",
                              "latency_ms", "created_at")
                )
            )
    body = "\ufeff" + "\n".join(lines)
    return PlainTextResponse(body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition":
                                      'attachment; filename="huapu_sessions.csv"'})


@app.get("/api/workbench/leads/{lead_id}/conversation")
async def workbench_lead_conversation(request: Request, lead_id: int):
    """工作台：工单的完整对话时间线。

    管理员真正要看到的是「客户到底问了什么」，而不是留资表单里那一行字。
    所以这里把两处数据合并成一条时间线：
    - chat_messages：该会话里客户此前的提问 + 智能客服的回答
    - handoff_messages：转人工之后的人工双向对话

    每条都带 kind 字段，前端据此区分气泡左右与头像。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return {"ok": True, "lead": None, "timeline": []}
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")

    timeline: list[dict] = []
    session_id = (lead.get("session_id") or "").strip()

    # 1) 转人工之前的聊天记录
    if session_id and session_store is not None:
        try:
            rows = await session_store.get_messages(session_id, limit=300)
        except Exception as exc:  # noqa: BLE001 - 历史读不到不应阻断工作台
            print(f"[workbench] 读取会话历史失败 session={session_id}：{exc}", flush=True)
            rows = []
        for row in rows:
            role = str(row.get("role") or "")
            content = str(row.get("content") or "")
            if not content:
                continue
            if role == "user":
                kind, who = "user", "客户"
            elif role in ("assistant", "bot"):
                kind, who = "bot", "智能客服"
            else:
                continue
            timeline.append({
                "kind": kind,
                "who": who,
                "body": content,
                "masked": bool(row.get("masked")),
                "created_at": str(row.get("created_at") or ""),
                "source": "chat",
            })

    # 2) 转人工之后的人工对话
    for m in await lead_store.list_messages(lead_id):
        direction = str(m.get("direction") or "")
        body = str(m.get("body") or "")
        if direction == "user":
            kind, who = "user", "客户"
        elif direction == "system":
            # 系统消息（空闲提醒、自动/手动关单话术）是**写给客户看的**，
            # 坐席端不该看到这些面向用户的提示——工单状态在详情顶部已有
            # 徽章和"该工单已关闭"说明，再显示一遍用户话术既冗余又不合逻辑。
            # 内部标记 [idle-warning] 的提醒更是纯运维信号，对坐席无意义。
            continue
        else:
            kind, who = "agent", m.get("sender") or "人工客服"
        # 客户辱骂标记：让坐席知道这条是情绪化发言，
        # 回应时保持专业克制，不要跟着对骂。
        # 注意：**必须用存储层用原文判好的标记**——这里拿到的 body 已脱敏，
        # 拿"你是个**"再去识别是识别不出来的。
        abusive = (direction == "user" and bool(m.get("abusive")))
        timeline.append({
            "kind": kind,
            "who": who,
            "body": body,
            "abusive": abusive,
            # 原文已脱敏，界面只提示"有内容被隐去"，坐席看不到脏话原文。
            "masked": bool(m.get("masked")),
            "created_at": str(m.get("created_at") or ""),
            "source": "handoff",
        })

    timeline.sort(key=lambda x: x.get("created_at") or "")
    # 单独抽出客户的提问记录：管理员要逐条看清这个用户提过哪些问题，
    # 而不是把机器人的回答混在一起看。
    questions = [
        {"body": m["body"], "created_at": m["created_at"]}
        for m in timeline if m.get("kind") == "user"
    ]
    rating = await lead_store.get_rating(lead_id)
    return {
        "ok": True,
        "lead": lead,
        "timeline": timeline,
        "questions": questions,
        "rating": rating,
    }


@app.post("/api/workbench/leads/{lead_id}/claim")
async def workbench_claim(request: Request, lead_id: int):
    """工作台：客服接单。"""
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})
    account, name = _staff_display(user)
    ok = await lead_store.claim_lead(lead_id, account, name)
    if not ok:
        # 已被别人接走或工单不存在
        lead = await lead_store.get_lead(lead_id)
        if lead is None:
            raise HTTPException(status_code=404, detail="lead not found")
        return JSONResponse(
            status_code=409,
            content={"ok": False, "message": "该工单已被其他客服接走。",
                     "assigned_name": lead.get("assigned_name")},
        )
    print(f"[handoff] 客服 {account} 接单 #{lead_id}", flush=True)
    lead = await lead_store.get_lead(lead_id)
    return {"ok": True, "lead": lead}


@app.post("/api/workbench/leads/{lead_id}/reply")
async def workbench_reply(request: Request, lead_id: int):
    """工作台：客服回复用户。

    回复写入 handoff_messages，用户端通过 SSE 增量拉取实时看到。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    body = await request.json()
    text = str((body or {}).get("body") or "").strip()
    if not text:
        return JSONResponse(status_code=400,
                            content={"ok": False, "message": "回复内容不能为空。"})
    if len(text) > 4000:
        return JSONResponse(status_code=400,
                            content={"ok": False, "message": "回复内容过长。"})

    # 坐席回复审查：官网客服代表品牌形象，绝不能把辱骂发给客户。
    # 这里不是"机器客服替人做判断"，而是拦一道明显的红线——
    # 坐席与客户互骂一旦发出去就是公开的品牌事故。
    abuse = scan_abuse(text)
    if abuse.hit:
        print(f"[compliance] 坐席回复含辱骂，已拦截 lead=#{lead_id} "
              f"terms={abuse.summary}", flush=True)
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "message": "回复内容包含不礼貌/攻击性用语，已阻止发送。"
                           "请以专业、尊重客户的措辞重新组织。",
                "blocked": "abuse",
            })

    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    # 已关闭的工单不能再回复：否则用户端会在"本次人工服务已结束"之后
    # 又冒出一条"人工客服回复"，看起来像客服在已经结束的会话里说话。
    # 关单即服务周期终止，用户如有新问题应重新转人工建新单。
    if str(lead.get("status") or "") == "closed":
        return JSONResponse(status_code=409,
                            content={"ok": False, "message": "该工单已关闭，无法继续回复。请让用户重新发起转人工。"})

    account, name = _staff_display(user)
    msg_id = await lead_store.add_message(lead_id, "agent", text, name)
    if not msg_id:
        return JSONResponse(status_code=500,
                            content={"ok": False, "message": "回复保存失败，请重试。"})

    # 客服主动回复说明工单已在处理中；未接单的先自动接单，
    # 避免出现"用户以为有人在管、工单却还挂在待处理"的状态错位。
    if lead.get("status") == "pending":
        await lead_store.claim_lead(lead_id, account, name)
    print(f"[handoff] 客服 {account} 回复工单 #{lead_id}", flush=True)
    return {"ok": True, "message_id": msg_id, "lead_id": lead_id}


@app.post("/api/workbench/leads/{lead_id}/close")
async def workbench_close(request: Request, lead_id: int):
    """工作台：关闭工单。"""
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok = await lead_store.update_lead(
        lead_id, status="closed", closed_at=now,
    )
    if not ok:
        return JSONResponse(status_code=500,
                            content={"ok": False, "message": "关闭失败，请重试。"})
    # 写入一条系统消息：用户端据此弹出服务评价面板
    account, name = _staff_display(user)
    await lead_store.add_message(
        lead_id, "system", "本次人工服务已结束，感谢您的咨询，请为本次服务打个分。", name)
    # 重置该用户的升级状态：这次人工服务周期已经结束，
    # 用户若还有新问题，可以重新表达转人工诉求再次提交工单，
    # 而不是被上一轮的 escalated=1 永久挡住。
    try:
        await lead_store.reset_escalation(
            str(lead.get("session_id") or ""),
            str(lead.get("visitor_id") or ""))
    except Exception as exc:  # noqa: BLE001 - 重置失败不能阻断关单
        print(f"[handoff] 重置升级状态失败：{exc}", flush=True)
    print(f"[handoff] 工单 #{lead_id} 已关闭", flush=True)
    return {"ok": True, "lead_id": lead_id}


@app.post("/api/workbench/leads/{lead_id}/priority")
async def workbench_priority(request: Request, lead_id: int):
    """工作台：调整工单优先级。

    只有管理员可以改优先级——客服负责接单回复，排序规则由管理员掌握。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if normalize_role(user.get("role") or "") != "admin":
        return JSONResponse(
            status_code=403,
            content={"ok": False, "message": "只有管理员可以调整优先级。"},
        )
    body = await request.json()
    try:
        priority = int((body or {}).get("priority", 0))
    except (TypeError, ValueError):
        priority = 0
    priority = max(0, min(2, priority))
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})
    ok = await lead_store.update_lead(lead_id, priority=priority)
    if not ok:
        raise HTTPException(status_code=404, detail="lead not found")
    print(f"[handoff] 工单 #{lead_id} 优先级调整为 {priority}", flush=True)
    return {"ok": True, "lead_id": lead_id, "priority": priority}


@app.get("/api/workbench/stream")
async def workbench_stream(request: Request):
    """工作台实时推送通道（SSE）。

    客服专员 / 管理员登录后连上这条流，新工单、状态变化、回复都会即时到达。
    数据来源是 MySQL 增量轮询，所以 8765 与 8766 两个实例都能收到彼此产生的事件。
    """
    user, denied = await _require_staff(request)
    if denied is not None:
        return denied
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})

    async def event_stream():
        # 首次连接先推当前全量，之后只推增量
        last_version = 0
        last_msg_id = 0
        first = True
        idle = 0
        errors = 0
        while True:
            if await request.is_disconnected():
                break
            try:
                leads = await lead_store.delta_leads(
                    since_version=last_version, limit=_DELTA_LIMIT)
                messages = await lead_store.delta_messages(
                    since_id=last_msg_id, limit=_DELTA_LIMIT)
                if leads:
                    last_version = max(int(x.get("version") or 0) for x in leads)
                    yield _sse({
                        "type": "leads",
                        "items": leads,
                        "full": first,
                        "stats": await lead_store.stats(),
                    })
                if messages:
                    last_msg_id = max(int(x.get("id") or 0) for x in messages)
                    yield _sse({"type": "messages", "items": messages})
                first = False
                idle += 1
                errors = 0
                # 连续多轮没有变化时拉长轮询间隔，减少数据库压力
                delay = _WORKBENCH_POLL_SECONDS if idle < 10 else _WORKBENCH_POLL_SECONDS * 3
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 推送失败不应打断连接
                errors += 1
                print(f"[workbench/stream] 推送异常：{exc}", flush=True)
                if errors >= 3:
                    # 连续失败说明通道已经废了，明确告诉前端后断开，
                    # 不要静默重试让客户端以为还连着。
                    yield _sse({"type": "error",
                                "content": "实时通道异常，请刷新页面。"})
                    break
                await asyncio.sleep(2)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/handoff/status")
async def handoff_status(request: Request, session_id: str = ""):
    """用户端：查询自己会话下的人工工单状态。

    返回排队位置、当前状态、接单客服与全部回复，
    用于用户端在刷新或重连后恢复"我在排队第几位、客服说了什么"。
    """
    guard = await _require_user(request)
    if guard is not None:
        return guard
    if not session_id or not SESSION_RE.match(session_id):
        raise HTTPException(status_code=400, detail="invalid session id")
    if lead_store is None:
        return {"ok": True, "leads": [], "messages": []}
    # 按当前登录用户的归属过滤：排队位置这类信息只对该用户可见，
    # 别人即使拿到同一个 session_id 也查不到。
    # 工单跟随用户而非会话，用户换会话后仍能找回自己的工单。
    visitor = _my_visitor_id(await _current_user(request))
    leads = await lead_store.list_leads_for_visitor(visitor)
    out = []
    for lead in leads:
        ahead, total = await lead_store.queue_position(int(lead.get("id") or 0))
        pos = ahead + 1 if str(lead.get("status")) == "pending" else 0
        out.append({
            "id": lead.get("id"),
            "status": lead.get("status"),
            "priority": lead.get("priority"),
            "assigned_name": lead.get("assigned_name"),
            "queue_position": pos,
            "queue_ahead": ahead,
            "queue_total": total,
            "last_reply_at": lead.get("last_reply_at"),
            "created_at": lead.get("created_at"),
            "closed_at": lead.get("closed_at"),
        })
    messages = []
    # 只回当前活跃工单的消息：历史工单的旧对话重放出来会让用户
    # 看到"同一条客服回复出现多次"，也会把旧会话的记录混进当前窗口。
    active = [x for x in leads if str(x.get("status")) != "closed"]
    for lead in (active or leads[-1:]):
        messages.extend(await lead_store.list_messages(int(lead.get("id") or 0)))
    return {"ok": True, "leads": out, "messages": messages}


@app.get("/api/handoff/leads/{lead_id}/rating")
async def handoff_get_rating(request: Request, lead_id: int):
    """用户端：查看某工单的评价（自己的工单才能看）。"""
    guard = await _require_user(request)
    if guard is not None:
        return guard
    if lead_store is None:
        return {"ok": True, "rating": None}
    user = await _current_user(request)
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    mine = _my_visitor_id(user)
    if not mine or (lead.get("visitor_id") or "") != mine:
        return JSONResponse(status_code=403,
                            content={"ok": False, "message": "无权查看该工单。"})
    rating = await lead_store.get_rating(lead_id)
    return {"ok": True, "rating": rating}


@app.post("/api/handoff/leads/{lead_id}/rating")
async def handoff_submit_rating(request: Request, lead_id: int, req: RatingRequest):
    """用户端：提交人工服务评价。

    人工会话结束后由用户端弹出评价面板，提交后写入 handoff_rating，
    管理员在工作台可以看到该工单的评分，用于服务质量复盘。
    """
    guard = await _require_user(request)
    if guard is not None:
        return guard
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "评价服务暂不可用。"})
    user = await _current_user(request)
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    # 归属校验：只能评价自己的工单
    mine = _my_visitor_id(user)
    if not mine or (lead.get("visitor_id") or "") != mine:
        return JSONResponse(status_code=403,
                            content={"ok": False, "message": "无权评价该工单。"})
    # 只有已关闭的工单才能评价：服务没结束就评价没有意义
    if str(lead.get("status")) != "closed":
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": "人工服务尚未结束，暂时无法评价。"},
        )
    ok = await lead_store.save_rating(
        lead_id, int((user or {}).get("user_id") or 0),
        int(req.score), (req.comment or "").strip())
    if not ok:
        return JSONResponse(status_code=500,
                            content={"ok": False, "message": "评价提交失败，请稍后重试。"})
    print(f"[handoff] 工单 #{lead_id} 收到评价 {req.score} 星", flush=True)
    rating = await lead_store.get_rating(lead_id)
    return {"ok": True, "rating": rating}


@app.post("/api/handoff/leads/{lead_id}/message")
async def handoff_user_message(request: Request, lead_id: int, req: HandoffMessageRequest):
    """用户端：在转人工会话里给客服发消息。

    这是「客户与人工客服文字对话」的客户端入口：
    客户发出去的每一条都会进入 handoff_messages（direction=user），
    客服端通过 SSE 实时收到并可在同一界面回复。
    """
    guard = await _require_user(request)
    if guard is not None:
        return guard
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "人工客服通道暂不可用。"})
    body = (req.body or "").strip()
    if not body:
        return JSONResponse(status_code=400,
                            content={"ok": False, "message": "消息不能为空。"})

    user = await _current_user(request)
    lead = await lead_store.get_lead(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    # 归属校验：只能给自己的工单发消息
    owner = str(lead.get("visitor_id") or "")
    mine = _my_visitor_id(user)
    same_user = bool(mine) and owner == mine
    if not same_user:
        return JSONResponse(status_code=403,
                            content={"ok": False, "message": "无权操作该会话。"})

    name = (user or {}).get("nickname") or "客户"
    msg_id = await lead_store.add_message(lead_id, "user", body, name)
    if not msg_id:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "消息发送失败，请稍后重试。"})
    print(f"[handoff] 客户 {mine} 补充消息 lead=#{lead_id}", flush=True)
    return {"ok": True, "message_id": msg_id, "body": body,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


@app.get("/api/handoff/stream")
async def handoff_stream(request: Request, session_id: str = ""):
    """用户端实时通道（SSE）。

    用户提交转人工后连上这条流：
    - 排队位置变化时立刻更新（"您前面还有 N 人"）
    - 客服接入、回复、关单时立刻收到
    """
    guard = await _require_user(request)
    if guard is not None:
        return guard
    if not session_id or not SESSION_RE.match(session_id):
        raise HTTPException(status_code=400, detail="invalid session id")
    if lead_store is None:
        return JSONResponse(status_code=503,
                            content={"ok": False, "message": "留资存储不可用。"})

    # 工单跟随用户而非会话：用户换会话后仍要收到客服回复
    visitor = _my_visitor_id(await _current_user(request))

    async def event_stream():
        last_version = 0
        last_msg_id = 0
        idle = 0
        errors = 0
        while True:
            if await request.is_disconnected():
                break
            try:
                leads = await lead_store.delta_leads_for_visitor(
                    visitor, since_version=last_version, limit=_DELTA_LIMIT)
                if leads:
                    last_version = max(int(x.get("version") or 0) for x in leads)
                    enriched = []
                    for lead in leads:
                        ahead, total = await lead_store.queue_position(
                            int(lead.get("id") or 0))
                        pos = ahead + 1 if str(lead.get("status")) == "pending" else 0
                        item = dict(lead)
                        item["queue_position"] = pos
                        item["queue_ahead"] = ahead
                        item["queue_total"] = total
                        enriched.append(item)
                    yield _sse({"type": "leads", "items": enriched})
                # 只推本用户工单的消息：工单跟着人走，用户换会话后
                # 依然要能收到客服回复，所以按 visitor_id 而不是 session_id 过滤。
                # 但历史已关闭工单的旧消息不再重放，避免用户看到重复的旧对话。
                all_msgs = await lead_store.delta_messages(
                    since_id=last_msg_id, limit=_DELTA_LIMIT)
                if all_msgs:
                    last_msg_id = max(int(x.get("id") or 0) for x in all_msgs)
                    live_ids = set(await lead_store.active_lead_ids_for_visitor(visitor))
                    own_ids = set(await lead_store.lead_ids_for_session(session_id))
                    keep = live_ids | own_ids
                    mine = [m for m in all_msgs
                            if int(m.get("lead_id") or 0) in keep]
                    if mine:
                        yield _sse({"type": "messages", "items": mine})
                idle += 1
                errors = 0
                delay = _WORKBENCH_POLL_SECONDS if idle < 10 else _WORKBENCH_POLL_SECONDS * 3
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                errors += 1
                print(f"[handoff/stream] 推送异常：{exc}", flush=True)
                if errors >= 3:
                    yield _sse({"type": "error",
                                "content": "实时通道异常，请刷新页面。"})
                    break
                await asyncio.sleep(2)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ------------------------------ 会话记录查询 ------------------------------

def _admin_token() -> str:
    return os.getenv("ADMIN_TOKEN", "").strip()


def _require_admin(request: Request) -> None:
    """管理端接口鉴权：配置了 ADMIN_TOKEN 时必须带 X-Admin-Token 头。

    使用常量时间比较，避免通过响应时间差异逐字节猜测令牌。
    """
    token = _admin_token()
    if not token:
        return
    got = request.headers.get("x-admin-token") or request.query_params.get("token") or ""
    if not hmac.compare_digest(got, token):
        raise HTTPException(status_code=401, detail="invalid admin token")


@app.get("/api/sessions")
async def list_sessions(request: Request, limit: int = 20, offset: int = 0, keyword: str = ""):
    """管理端：会话列表（按最近活跃时间倒序）。"""
    _require_admin(request)
    if session_store is None:
        return {"items": [], "total": 0, "storage": "disabled"}
    items = await session_store.list_sessions(limit=limit, offset=offset, keyword=keyword)
    return {"items": items, "count": len(items), "storage": "mysql"}


# ------------------------------ 用户自己的历史会话 ------------------------------

def _my_visitor_id(user: dict | None) -> str:
    """登录用户在会话表里的归属标识（与入库时 _request_meta 保持一致）。"""
    if not user:
        return ""
    return f"u{int(user.get('user_id') or 0)}"


@app.get("/api/my/sessions")
async def my_sessions(request: Request, limit: int = 20, offset: int = 0):
    """当前登录用户的历史会话列表。

    与管理端的 /api/sessions 区分：这里只返回本人会话，靠 Bearer Token 鉴权，
    不需要管理端令牌。用于退出后重新登录仍能找回自己的对话。
    """
    user = await _current_user(request)
    if user is None:
        return JSONResponse(status_code=401, content={"ok": False, "msg": "请先登录后再查看历史会话。"})
    if session_store is None:
        return {"ok": True, "items": [], "total": 0, "storage": "disabled"}
    visitor = _my_visitor_id(user)
    items = await session_store.list_sessions(limit=limit, offset=offset, visitor_id=visitor)
    total = await session_store.count_sessions(visitor_id=visitor)
    # 只暴露展示需要的字段，不回传 IP / UA 等内部信息
    for it in items:
        it.pop("client_ip", None)
        it.pop("user_agent", None)
    return {"ok": True, "items": items, "count": len(items), "total": total, "storage": "mysql"}


@app.get("/api/my/sessions/{session_id}/messages")
async def my_session_messages(request: Request, session_id: str, limit: int = 500):
    """当前登录用户某个历史会话的完整问答明细。

    会做归属校验：会话不属于本人时返回 403，避免通过猜 session_id
    读取他人的对话内容。
    """
    user = await _current_user(request)
    if user is None:
        return JSONResponse(status_code=401, content={"ok": False, "msg": "请先登录后再查看历史会话。"})
    if not SESSION_RE.match(session_id):
        raise HTTPException(status_code=400, detail="invalid session id")
    if session_store is None:
        return {"ok": True, "items": [], "count": 0, "storage": "disabled"}
    meta = await session_store.get_session(session_id)
    if meta is None:
        # 会话还没入库（例如刚生成的新会话），这是正常情况而非错误。
        # 返回空列表而不是 404，避免前端控制台出现无意义的资源错误。
        return {"ok": True, "items": [], "count": 0, "exists": False, "storage": "mysql"}
    if (meta.get("visitor_id") or "") != _my_visitor_id(user):
        raise HTTPException(status_code=403, detail="无权访问该会话")
    items = await session_store.get_messages(session_id, limit=limit)
    for it in items:
        it.pop("client_ip", None)
    return {"ok": True, "items": items, "count": len(items), "exists": True, "storage": "mysql"}


@app.get("/api/sessions/{session_id}/messages")
async def session_messages(request: Request, session_id: str, limit: int = 500):
    """管理端：某个会话的全部提问与回复。"""
    _require_admin(request)
    if not SESSION_RE.match(session_id):
        raise HTTPException(status_code=400, detail="invalid session id")
    if session_store is None:
        return {"items": [], "storage": "disabled"}
    items = await session_store.get_messages(session_id, limit=limit)
    return {"items": items, "count": len(items), "storage": "mysql"}


@app.get("/api/sessions-export.csv")
async def export_sessions(request: Request, limit: int = 2000):
    """管理端：导出全部会话与问答为 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
    _require_admin(request)
    if session_store is None:
        return Response(status_code=503, content="MySQL 会话存储未启用")
    rows = await session_store.list_sessions(limit=limit, offset=0, keyword="")
    lines = ["会话ID,访客,IP,语言,状态,轮次,消息数,创建时间,最后活跃,首问,末问"]
    for r in rows:
        lines.append(
            ",".join(
                _csv_cell(r.get(k, ""))
                for k in (
                    "session_id", "visitor_id", "client_ip", "language", "status",
                    "turn_count", "message_count", "created_at", "last_active_at",
                    "first_question", "last_question",
                )
            )
        )
        msgs = await session_store.get_messages(r["session_id"], limit=2000)
        for m in msgs:
            lines.append(
                ",".join(
                    _csv_cell(m.get(k, ""))
                    for k in ("session_id", "role", "seq", "content", "intent", "latency_ms", "created_at")
                )
            )
    body = "\ufeff" + "\n".join(lines)
    return PlainTextResponse(body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="huapu_sessions.csv"'})


def _csv_cell(value: object) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    if any(ch in text for ch in (",", '"')):
        text = '"' + text.replace('"', '""') + '"'
    return text


MEDIA_FILE = Path(__file__).parent / "kb" / "data" / "media_library.json"
INDUSTRY_FILE = Path(__file__).parent / "kb" / "data" / "industries.json"


@app.get("/api/media")
async def media_library():
    """视频与应用文献清单（供前端展示入口）。"""
    try:
        items = json.loads(MEDIA_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 文件缺失时返回空列表，不影响客服主流程
        items = []
    return {"items": items, "videos": sum(1 for x in items if x.get("type") == "video"),
            "articles": sum(1 for x in items if x.get("type") == "article")}


@app.get("/api/industries")
async def industries():
    """八大应用领域介绍 + 相关应用方案（左侧行业标签点击后展示）。"""
    try:
        data = json.loads(INDUSTRY_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = []
    return {"items": data}


@app.get("/api/industry/{key}")
async def industry_detail(key: str):
    """单个行业详情：定位信息 + 应用方案 + RAG 检索补充说明。"""
    try:
        data = json.loads(INDUSTRY_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = []
    target = next((x for x in data if x.get("key") == key), None)
    if not target:
        raise HTTPException(status_code=404, detail="unknown industry")

    # 用知识库检索补充该行业的官方表述（失败不影响返回）
    extra: list[dict] = []
    try:
        ctx, sources, _conf = knowledge.search_with_sources(
            f"{target['label']} 华谱科仪 应用 解决方案 产品", top_k=4, max_chars=1200)
        for s in sources[:4]:
            extra.append({"title": s.get("title", ""), "url": s.get("url", "")})
    except Exception:  # noqa: BLE001
        extra = []

    return {"industry": target, "knowledge": extra, "context": ctx if extra else ""}


@app.get("/api/health")
async def health():
    meta = {}
    if rag.is_ready():
        meta = (rag.load_index() or {}).get("meta", {})
    sms_status = sms_sender.status()
    # 明确告诉运维：当前配置下真实用户能不能收到验证码
    sms_status["delivery_ready"] = sms_sender.production_ready()
    hint = sms_sender.production_hint()
    if hint:
        sms_status["hint"] = hint
    return {
        "status": "ok",
        "rag_ready": rag.is_ready(),
        "rag_chunks": meta.get("count", 0),
        "active_sessions": len(sessions),
        "max_concurrency": MAX_CONCURRENCY,
        "session_backend": persistence_backend(),
        "auth_required": AUTH_REQUIRED,
        "auth": auth_store.status() if auth_store is not None else {
            "enabled": False, "connected": False, "target": "",
        },
        "sms": sms_status,
        "database": session_store.status() if session_store is not None else {
            "enabled": False, "connected": False, "target": "",
        },
        "handoff": {
            "enabled": lead_store is not None,
            "connected": bool(lead_store and lead_store.connected),
            # 进程内累计成功写入次数（重启归零），不是表内当前条数
            "saved_total": lead_store.saved if lead_store is not None else 0,
            # 表内当前待处理条数
            "pending": await lead_store.count_pending() if lead_store is not None else 0,
            "min_confidence": RAG_MIN_CONFIDENCE,
        },
    }


# 前端静态页面托管（放在最后，避免吞掉 /api 路由）
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8766)
