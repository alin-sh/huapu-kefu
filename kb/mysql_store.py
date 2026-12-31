# -*- coding: utf-8 -*-
"""会话存储：把每一个会话及其全部问答明细写入远程 MySQL。

表结构（MySQL 5.5 兼容：不使用 JSON 类型，也不依赖 JSON 函数）：
- chat_sessions  一个会话一行，记录访客、IP、轮次、首末问题、时间等
- chat_messages  会话内的每一条提问/回复一行，按 seq 顺序还原完整对话

写入策略：
- 请求线程只做“入队”，真正的落库由后台批处理任务完成，不阻塞 SSE 流式输出
- 批量合并会话行（同一会话只保留最后一次元数据），消息批量 INSERT
- 连接断开自动重连；单批失败保留在待写队列里，下一轮继续重试
- 数据库完全不可用时降级为“仅内存记录”，绝不阻断客服主流程
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import aiomysql

from kb.compliance import mask_message_body
from kb.mysql_config import MySQLConfig

# 建库连接重试次数：多实例同时启动会争元数据锁，1213 死锁需要重试
_CONNECT_RETRY = 4

# ---------------------------------------------------------------- 表结构

SCHEMA_SESSIONS = """
CREATE TABLE IF NOT EXISTS chat_sessions (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id     VARCHAR(64) CHARACTER SET ascii NOT NULL COMMENT '前端会话标识',
  visitor_id     VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '访客标识',
  client_ip      VARCHAR(45) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '客户端IP',
  user_agent     VARCHAR(255) NOT NULL DEFAULT '' COMMENT '浏览器UA',
  language       VARCHAR(16) NOT NULL DEFAULT 'zh-CN' COMMENT '界面语言',
  channel        VARCHAR(32) NOT NULL DEFAULT 'web' COMMENT '来源渠道',
  status         VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active/closed',
  turn_count     INT NOT NULL DEFAULT 0 COMMENT '问答轮次',
  message_count  INT NOT NULL DEFAULT 0 COMMENT '消息条数',
  total_chars    INT NOT NULL DEFAULT 0 COMMENT '累计字符数',
  first_question VARCHAR(500) NOT NULL DEFAULT '' COMMENT '首个问题',
  last_question  VARCHAR(500) NOT NULL DEFAULT '' COMMENT '最新问题',
  created_at     DATETIME NOT NULL,
  last_active_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_session_id (session_id),
  KEY idx_last_active (last_active_at),
  KEY idx_visitor (visitor_id),
  KEY idx_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_MESSAGES = """
CREATE TABLE IF NOT EXISTS chat_messages (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id  VARCHAR(64) CHARACTER SET ascii NOT NULL,
  seq         INT NOT NULL DEFAULT 0 COMMENT '会话内序号',
  role        VARCHAR(16) NOT NULL COMMENT 'user/assistant/system/tool',
  content     LONGTEXT NOT NULL COMMENT '提问或回复正文',
  sources     LONGTEXT COMMENT '引用来源(JSON)',
  intent      VARCHAR(32) NOT NULL DEFAULT '' COMMENT '意图路由结果',
  latency_ms  INT NOT NULL DEFAULT 0 COMMENT '本轮耗时(毫秒)',
  client_ip   VARCHAR(45) CHARACTER SET ascii NOT NULL DEFAULT '',
  created_at  DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_session_seq (session_id, seq),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# 会话行采用“增量累加”写法，进程重启后计数也不会倒退
UPSERT_SESSION_SQL = """
INSERT INTO chat_sessions
  (session_id, visitor_id, client_ip, user_agent, language, channel, status,
   turn_count, message_count, total_chars, first_question, last_question,
   created_at, last_active_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE
  visitor_id     = VALUES(visitor_id),
  client_ip      = VALUES(client_ip),
  user_agent     = VALUES(user_agent),
  language       = VALUES(language),
  channel        = VALUES(channel),
  status         = VALUES(status),
  turn_count     = turn_count + VALUES(turn_count),
  message_count  = message_count + VALUES(message_count),
  total_chars    = total_chars + VALUES(total_chars),
  first_question = IF(first_question = '', VALUES(first_question), first_question),
  last_question  = VALUES(last_question),
  last_active_at = VALUES(last_active_at)
"""

INSERT_MESSAGE_SQL = """
INSERT INTO chat_messages
  (session_id, seq, role, content, sources, intent, latency_ms, client_ip, created_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

MAX_SEQ_SQL = "SELECT MAX(seq) FROM chat_messages WHERE session_id = %s"


class MySQLSessionStore:
    """会话 + 问答明细的 MySQL 存储。"""

    def __init__(self, cfg: MySQLConfig | None = None) -> None:
        self.cfg = cfg or MySQLConfig.from_env()
        self.pool: aiomysql.Pool | None = None
        self.worker: asyncio.Task | None = None
        self.queue: asyncio.Queue | None = None
        self.connected = False
        self.last_error = ""
        self.sessions_written = 0
        self.messages_written = 0
        self.failed_batches = 0
        self.dropped = 0
        self._seq: dict[str, int] = {}
        # 待落库的数据（失败时保留，下一轮重试）
        self._pend_sessions: dict[str, tuple] = {}
        self._pend_messages: list[tuple] = []

    # ------------------------------------------------------------ 生命周期

    async def start(self) -> bool:
        """建立连接池、建表并拉起后台写入任务。成功返回 True。

        多实例同时启动会争 MySQL 元数据锁，可能撞 1213 死锁，
        这里做退避重试，避免偶发的并发建表把会话记录降级成内存。
        """
        if not self.cfg.enabled:
            self.last_error = "MySQL 已通过 MYSQL_ENABLED=0 关闭"
            print("[mysql-store] MySQL 已关闭，会话记录仅保留在内存中", flush=True)
            return False
        for attempt in range(1, _CONNECT_RETRY + 1):
            try:
                await self._ensure_database()
                self.pool = await aiomysql.create_pool(
                    host=self.cfg.host,
                    port=self.cfg.port,
                    user=self.cfg.user,
                    password=self.cfg.password,
                    db=self.cfg.database,
                    minsize=self.cfg.minsize,
                    maxsize=self.cfg.maxsize,
                    connect_timeout=self.cfg.connect_timeout,
                    autocommit=False,
                    charset=self.cfg.charset,
                )
                await self._init_schema()
                self.queue = asyncio.Queue(maxsize=5000)
                self.worker = asyncio.create_task(self._run_writer())
                self.connected = True
                self.last_error = ""
                if attempt > 1:
                    print(f"[mysql-store] 第 {attempt} 次重试后连接成功", flush=True)
                print(f"[mysql-store] 会话存储已连接：{self.cfg.safe_dsn}", flush=True)
                return True
            except Exception as exc:  # noqa: BLE001 - 数据库不可用不应阻断服务启动
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                await self._close_pool()
                if attempt < _CONNECT_RETRY:
                    delay = 0.5 * attempt
                    print(f"[mysql-store] 第 {attempt} 次连接失败（{exc}），"
                          f"{delay:.1f} 秒后重试", flush=True)
                    await asyncio.sleep(delay)
        print(f"[mysql-store] 连接失败，会话记录降级为仅内存：{self.last_error}", flush=True)
        return False

    async def stop(self) -> None:
        """停止后台任务并把剩余数据落库。"""
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self.worker = None
        await self.flush()
        await self._close_pool()
        self.connected = False

    async def _close_pool(self) -> None:
        if self.pool is not None:
            try:
                # terminate 会连同正在使用的连接一起关掉，避免事件循环结束后
                # 残留连接在 __del__ 里报错
                self.pool.terminate()
                await self.pool.wait_closed()
            except Exception:  # noqa: BLE001
                try:
                    self.pool.close()
                    await self.pool.wait_closed()
                except Exception:  # noqa: BLE001
                    pass
            self.pool = None

    @asynccontextmanager
    async def _conn(self):
        """借出连接，并保证事务一定会被结束。

        连接池使用 autocommit=False，若某条读语句执行后没有 commit/rollback，
        连接回到池中时事务仍未结束——这会让它一直持有表的元数据锁（MDL）。
        而建表 DDL 需要排他 MDL，一旦被它挡住就会触发 MySQL 的
        “pending DDL 阻塞该表所有后续访问”，表现为：
        会话列表查询、写入全部卡死。

        因此这里统一在退出时 rollback：
        - 读路径：结束只读事务，释放元数据锁
        - 写路径：已显式 commit，rollback 不会撤销已提交的数据
        - 异常路径：回滚半截事务，避免脏状态随连接回到池里
        """
        async with self.pool.acquire() as conn:
            try:
                yield conn
            finally:
                try:
                    await conn.rollback()
                except Exception:  # noqa: BLE001 - 连接已断开时忽略
                    pass

    async def _ensure_database(self) -> None:
        """库不存在时尝试自动创建（需要建库权限）。"""
        try:
            conn = await aiomysql.connect(
                host=self.cfg.host,
                port=self.cfg.port,
                user=self.cfg.user,
                password=self.cfg.password,
                connect_timeout=self.cfg.connect_timeout,
                autocommit=True,
                charset=self.cfg.charset,
            )
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "CREATE DATABASE IF NOT EXISTS `%s` DEFAULT CHARACTER SET utf8mb4"
                        % self.cfg.database.replace("`", "")
                    )
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - 没权限就交给下面的建表步骤报错
            self.last_error = f"自动建库跳过：{exc}"

    async def _init_schema(self) -> None:
        """确保会话表存在。

        这里刻意不无条件执行 CREATE TABLE IF NOT EXISTS：
        DDL 需要表的排他元数据锁（MDL），一旦被其它连接上未结束的事务挡住，
        MySQL 5.5 会让这个挂起的 DDL 继续阻塞该表的**所有**后续读写
        （包括本进程自己的查询），表现为整个会话存储被冻结。

        因此先查 information_schema，表已存在就直接跳过 DDL；
        只有确实缺表时才建表，并给 DDL 设一个元数据锁等待上限，
        让它在拿不到锁时快速失败，而不是无限期挂起。
        """
        assert self.pool is not None
        missing: list[tuple[str, str]] = []
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                # 元数据锁等待上限（秒）：拿不到锁就快速失败，不拖垮整张表
                try:
                    await cur.execute("SET SESSION lock_wait_timeout = 10")
                except Exception:  # noqa: BLE001 - 低版本不支持时忽略
                    pass
                missing = []
                for table, schema in (
                    ("chat_sessions", SCHEMA_SESSIONS),
                    ("chat_messages", SCHEMA_MESSAGES),
                ):
                    await cur.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema=%s AND table_name=%s",
                        (self.cfg.database, table),
                    )
                    row = await cur.fetchone()
                    if not row or int(row[0]) == 0:
                        missing.append((table, schema))
                for _table, schema in missing:
                    await cur.execute(schema)
            await conn.commit()
        if missing:
            print(f"[mysql-store] 已创建缺失的表：{[t for t, _ in missing]}", flush=True)

    # ------------------------------------------------------------ 写入接口

    async def touch_session(
        self,
        session_id: str,
        *,
        visitor_id: str = "",
        client_ip: str = "",
        user_agent: str = "",
        language: str = "",
        channel: str = "web",
        status: str = "active",
        turn_delta: int = 0,
        message_delta: int = 0,
        chars_delta: int = 0,
        question: str = "",
    ) -> None:
        """登记/更新一个会话。请求路径只入队，不等待数据库。"""
        if not self.queue:
            return
        now = datetime.now()
        row = (
            session_id[:64],
            (visitor_id or "")[:64],
            (client_ip or "")[:45],
            (user_agent or "")[:255],
            (language or "zh-CN")[:16],
            (channel or "web")[:32],
            (status or "active")[:16],
            int(turn_delta),
            int(message_delta),
            int(chars_delta),
            (question or "")[:500],
            (question or "")[:500],
            now,
            now,
        )
        try:
            self.queue.put_nowait(("session", row))
        except asyncio.QueueFull:
            self.dropped += 1
            print("[mysql-store] 写入队列已满，丢弃一条会话更新", flush=True)

    async def record_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        sources: list[dict] | None = None,
        intent: str = "",
        latency_ms: int = 0,
        client_ip: str = "",
    ) -> None:
        """记录一条提问或回复。"""
        if not self.queue:
            return
        seq = await self._next_seq(session_id)
        payload = json.dumps(sources or [], ensure_ascii=False)
        row = (
            session_id[:64],
            seq,
            (role or "user")[:16],
            content or "",
            payload,
            (intent or "")[:32],
            int(latency_ms or 0),
            (client_ip or "")[:45],
            datetime.now(),
        )
        try:
            self.queue.put_nowait(("message", row))
        except asyncio.QueueFull:
            self.dropped += 1
            print("[mysql-store] 写入队列已满，丢弃一条消息", flush=True)

    async def _next_seq(self, session_id: str) -> int:
        """会话内自增序号；首次出现时从库里取一次最大值。"""
        seq = self._seq.get(session_id)
        if seq is None:
            seq = 0
            try:
                async with self._conn() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(MAX_SEQ_SQL, (session_id,))
                        row = await cur.fetchone()
                if row and row[0]:
                    seq = int(row[0])
            except Exception:  # noqa: BLE001 - 取不到就按 0 起算
                seq = 0
            self._seq[session_id] = seq
        seq += 1
        self._seq[session_id] = seq
        return seq

    # ------------------------------------------------------------ 后台写入

    async def _run_writer(self) -> None:
        """后台批处理：攒够一批或超时即落库。"""
        assert self.queue is not None
        while True:
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=self.cfg.flush_interval)
            except asyncio.TimeoutError:
                item = None
            except asyncio.CancelledError:
                raise

            if item is not None:
                kind, payload = item
                if kind == "session":
                    self._merge_session(payload)
                else:
                    self._pend_messages.append(payload)

            if len(self._pend_messages) >= self.cfg.batch_size or len(self._pend_sessions) >= 20:
                await self.flush()
            elif item is None and (self._pend_sessions or self._pend_messages):
                await self.flush()

    def _merge_session(self, row: tuple) -> None:
        """合并同一会话的多条会话更新。

        同一个会话在一轮问答里会被登记多次（提问时登记一次、回复后登记一次），
        而待写缓冲按 session_id 去重。若直接覆盖，后一次会把前一次的
        轮次/消息累计值抹掉，库里 turn_count 永远停在 1。
        这里改为累加：计数类字段求和，首问保留最早的非空值，最新问题取最新的非空值。
        """
        sid = row[0]
        old = self._pend_sessions.get(sid)
        if old is None:
            self._pend_sessions[sid] = row
            return
        merged = (
            sid,
            row[1],          # visitor_id：取最新
            row[2],          # client_ip：取最新
            row[3],          # user_agent：取最新
            row[4],          # language：取最新
            row[5],          # channel：取最新
            row[6],          # status：取最新
            old[7] + row[7],  # turn_count：累加
            old[8] + row[8],  # message_count：累加
            old[9] + row[9],  # total_chars：累加
            old[10] or row[10],  # first_question：保留最早的非空值
            row[11] or old[11],  # last_question：取最新的非空值
            old[12],         # created_at：保留最早
            row[13],         # last_active_at：取最新
        )
        self._pend_sessions[sid] = merged

    async def flush(self) -> bool:
        """把待写数据一次性落库。成功返回 True。

        会先把队列里已入队的条目全部收进待写缓冲，保证“入队即可见”——
        否则调用方刚入队就 flush 的话，数据还躺在队列里没被写入。
        """
        if self.queue is not None:
            while True:
                try:
                    kind, payload = self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if kind == "session":
                    self._merge_session(payload)
                else:
                    self._pend_messages.append(payload)
        if not self._pend_sessions and not self._pend_messages:
            return True
        if not self.pool:
            return False
        sessions = list(self._pend_sessions.values())
        messages = list(self._pend_messages)
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    if sessions:
                        await cur.executemany(UPSERT_SESSION_SQL, sessions)
                    if messages:
                        await cur.executemany(INSERT_MESSAGE_SQL, messages)
                await conn.commit()
        except Exception as exc:  # noqa: BLE001 - 保留数据等下一轮重试
            self.failed_batches += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.connected = False
            return False
        self._pend_sessions.clear()
        self._pend_messages.clear()
        self.sessions_written += len(sessions)
        self.messages_written += len(messages)
        self.connected = True
        self.last_error = ""
        return True

    # ------------------------------------------------------------ 查询接口

    async def list_sessions(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        keyword: str = "",
        visitor_id: str = "",
        active_within_minutes: int = 0,
        before: str = "",
    ) -> list[dict]:
        """按最近活跃时间倒序列出会话。

        visitor_id 非空时只返回该访客（登录用户形如 u<id>）自己的会话，
        用于「我的历史会话」；为空时是管理端的全量视图。

        active_within_minutes > 0 时只返回「最近 N 分钟仍有活动」的会话——
        控制台的「实时会话」视图用它界定"此刻正在聊"的客户。
        before 非空时只返回该时刻之前结束的会话（历史归档检索用）。
        """
        if not self.pool:
            return []
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        sql = (
            "SELECT session_id, visitor_id, client_ip, user_agent, language, status, "
            "turn_count, message_count, total_chars, first_question, last_question, "
            "created_at, last_active_at FROM chat_sessions"
        )
        where: list[str] = []
        args: list[Any] = []
        if keyword:
            where.append("(session_id LIKE %s OR first_question LIKE %s OR last_question LIKE %s)")
            kw = f"%{keyword}%"
            args += [kw, kw, kw]
        if visitor_id:
            where.append("visitor_id = %s")
            args.append(visitor_id)
        if active_within_minutes > 0:
            where.append("last_active_at >= DATE_SUB(NOW(), INTERVAL %s MINUTE)")
            args.append(int(active_within_minutes))
        if before:
            where.append("last_active_at <= %s")
            args.append(before)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY last_active_at DESC, id DESC LIMIT %s OFFSET %s"
        args += [limit, offset]
        async with self._conn() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, args)
                rows = await cur.fetchall()
        return [_row_to_dict(r) for r in rows]

    async def count_sessions(self, *, visitor_id: str = "") -> int:
        """统计会话数，用于「我的历史会话」的分页总数。"""
        if not self.pool:
            return 0
        sql = "SELECT COUNT(*) FROM chat_sessions"
        args: list[Any] = []
        if visitor_id:
            sql += " WHERE visitor_id = %s"
            args.append(visitor_id)
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, args)
                row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def get_session(self, session_id: str) -> dict | None:
        """取单个会话的元信息（用于校验会话归属）。"""
        if not self.pool or not session_id:
            return None
        try:
            async with self._conn() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT session_id, visitor_id, language, status, turn_count, "
                        "message_count, first_question, last_question, created_at, "
                        "last_active_at FROM chat_sessions WHERE session_id = %s",
                        (session_id,),
                    )
                    row = await cur.fetchone()
            return _row_to_dict(row) if row else None
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    async def get_messages(self, session_id: str, *, limit: int = 500) -> list[dict]:
        """管理端：读取某个会话的完整问答明细。"""
        if not self.pool:
            return []
        limit = max(1, min(int(limit), 2000))
        async with self._conn() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(
                    "SELECT id, session_id, seq, role, content, sources, intent, "
                    "latency_ms, client_ip, created_at FROM chat_messages "
                    "WHERE session_id = %s ORDER BY seq ASC, id ASC LIMIT %s",
                    (session_id, limit),
                )
                rows = await cur.fetchall()
        out = []
        for r in rows:
            item = _row_to_dict(r)
            raw = item.get("sources") or "[]"
            try:
                item["sources"] = json.loads(raw)
            except (TypeError, ValueError):
                item["sources"] = []
            # 展示层脱敏：会话历史里客户/机器人的不当用语同样不落界面。
            # 客户侧尤其重要——自己的脏话回显出来很难看。
            content, masked = mask_message_body(str(item.get("content") or ""))
            item["content"] = content
            item["masked"] = masked
            out.append(item)
        return out

    async def stats(self) -> dict:
        """管理端：总体统计。"""
        if not self.pool:
            return {"sessions": 0, "messages": 0}
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT COUNT(*) FROM chat_sessions")
                s = (await cur.fetchone())[0]
                await cur.execute("SELECT COUNT(*) FROM chat_messages")
                m = (await cur.fetchone())[0]
        return {"sessions": int(s), "messages": int(m)}

    # ------------------------------------------------------------ 状态

    def status(self) -> dict:
        return {
            "enabled": self.cfg.enabled,
            "connected": self.connected,
            "target": self.cfg.safe_dsn,
            "sessions_written": self.sessions_written,
            "messages_written": self.messages_written,
            "pending_sessions": len(self._pend_sessions),
            "pending_messages": len(self._pend_messages),
            "failed_batches": self.failed_batches,
            "dropped": self.dropped,
            "last_error": self.last_error,
        }


def _row_to_dict(row: Any) -> dict:
    """DictCursor 行 -> 普通 dict，并把时间转成字符串。"""
    if isinstance(row, dict):
        data = dict(row)
    else:  # pragma: no cover - 兜底
        data = {"value": row}
    for key in ("created_at", "last_active_at"):
        val = data.get(key)
        if isinstance(val, datetime):
            data[key] = val.strftime("%Y-%m-%d %H:%M:%S")
    return data


__all__ = ["MySQLSessionStore", "SCHEMA_SESSIONS", "SCHEMA_MESSAGES"]
