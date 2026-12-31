# -*- coding: utf-8 -*-
"""MySQL 版 LangGraph checkpointer（兼容 MySQL 5.5）。

为什么不用官方 langgraph-checkpoint-mysql：
    官方实现的建表语句用了 JSON 列类型，查询里用了 json_extract / json_table /
    json_arrayagg / json_contains 以及 WITH 子句，这些都是 MySQL 5.7.8+ 才有的特性。
    本机数据库是 MySQL 5.5.53，直接使用会全部报错，因此这里按 SQLite 版 checkpointer
    的思路自己实现一份：checkpoint 本体序列化后存 LONGBLOB，读取时反序列化，
    全程只用最基础的 SQL，不依赖任何 JSON 类型与 JSON 函数。

表结构：
- checkpoints          每个检查点的完整状态（thread_id + checkpoint_ns + checkpoint_id 唯一）
- checkpoint_writes    节点执行过程中产生的中间写入（pending writes）

checkpoint_ns 可能很长，直接进主键会超过 InnoDB 767 字节的索引上限，
因此主键里放一个 MD5 二进制摘要（Python 侧计算），原值仍完整保存在列里。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

import aiomysql
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    PendingWrite,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)
from langgraph.checkpoint.serde.base import SerializerProtocol

SCHEMA_CHECKPOINTS = """
CREATE TABLE IF NOT EXISTS checkpoints (
  thread_id           VARCHAR(64) CHARACTER SET ascii NOT NULL,
  checkpoint_ns       VARCHAR(2000) CHARACTER SET utf8mb4 NOT NULL DEFAULT '',
  checkpoint_ns_hash  BINARY(16) NOT NULL,
  checkpoint_id       VARCHAR(64) CHARACTER SET ascii NOT NULL,
  parent_checkpoint_id VARCHAR(64) CHARACTER SET ascii DEFAULT NULL,
  type                VARCHAR(32) NOT NULL DEFAULT '',
  checkpoint          LONGBLOB,
  metadata            LONGBLOB,
  PRIMARY KEY (thread_id, checkpoint_ns_hash, checkpoint_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_WRITES = """
CREATE TABLE IF NOT EXISTS checkpoint_writes (
  thread_id          VARCHAR(64) CHARACTER SET ascii NOT NULL,
  checkpoint_ns      VARCHAR(2000) CHARACTER SET utf8mb4 NOT NULL DEFAULT '',
  checkpoint_ns_hash BINARY(16) NOT NULL,
  checkpoint_id      VARCHAR(64) CHARACTER SET ascii NOT NULL,
  task_id            VARCHAR(64) CHARACTER SET ascii NOT NULL,
  task_path          VARCHAR(200) NOT NULL DEFAULT '',
  idx                INT NOT NULL,
  channel            VARCHAR(128) NOT NULL,
  type               VARCHAR(32) DEFAULT NULL,
  value              LONGBLOB,
  PRIMARY KEY (thread_id, checkpoint_ns_hash, checkpoint_id, task_id, idx)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

UPSERT_CHECKPOINT_SQL = """
INSERT INTO checkpoints
  (thread_id, checkpoint_ns, checkpoint_ns_hash, checkpoint_id, parent_checkpoint_id,
   type, checkpoint, metadata)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE
  parent_checkpoint_id = VALUES(parent_checkpoint_id),
  type                = VALUES(type),
  checkpoint          = VALUES(checkpoint),
  metadata            = VALUES(metadata)
"""

UPSERT_WRITE_SQL = """
INSERT INTO checkpoint_writes
  (thread_id, checkpoint_ns, checkpoint_ns_hash, checkpoint_id, task_id, task_path,
   idx, channel, type, value)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE
  channel = VALUES(channel),
  type    = VALUES(type),
  value   = VALUES(value)
"""

INSERT_IGNORE_WRITE_SQL = """
INSERT IGNORE INTO checkpoint_writes
  (thread_id, checkpoint_ns, checkpoint_ns_hash, checkpoint_id, task_id, task_path,
   idx, channel, type, value)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

PENDING_WRITES_SQL = """
SELECT task_id, channel, type, value, task_path, idx FROM checkpoint_writes
WHERE thread_id = %s AND checkpoint_ns_hash = %s AND checkpoint_id = %s
"""


def ns_hash(namespace: str) -> bytes:
    """checkpoint_ns 的 16 字节摘要，用于放进主键。"""
    return hashlib.md5(namespace.encode("utf-8")).digest()


def _load_pending_writes(rows: Sequence[Any], serde: SerializerProtocol) -> list[PendingWrite]:
    """按 LangGraph 的排序规则还原 pending writes。"""
    return [
        (task_id, channel, serde.loads_typed((type_, value)))
        for task_id, channel, type_, value, task_path, idx in sorted(
            rows, key=lambda r: writes_sort_key(r[4], r[0], r[5])
        )
    ]


class MySQLSaver(BaseCheckpointSaver[str]):
    """把 LangGraph 会话状态持久化到 MySQL。"""

    def __init__(self, pool: aiomysql.Pool, *, serde: SerializerProtocol | None = None) -> None:
        super().__init__(serde=serde)
        self.pool = pool
        self.lock = asyncio.Lock()
        self.loop = asyncio.get_running_loop()
        self.is_setup = False

    # ------------------------------------------------------------ 建表

    @asynccontextmanager
    async def _conn(self):
        """借出连接并保证事务一定结束，避免连接带着未提交事务回到池里。

        池使用 autocommit=False，读语句后若不结束事务，连接会一直持有
        表的元数据锁（MDL）；后续任何 DDL 都会被它挡住，而 MySQL 5.5 中
        挂起的 DDL 又会阻塞该表的全部读写，表现为会话存储整体冻结。
        """
        async with self.pool.acquire() as conn:
            try:
                yield conn
            finally:
                try:
                    await conn.rollback()
                except Exception:  # noqa: BLE001 - 连接已断开时忽略
                    pass

    async def setup(self) -> None:
        """确保 checkpoint 表存在（幂等，且不产生多余 DDL）。

        与会话表同理：只在表确实缺失时才建表，并为 DDL 设置元数据锁等待上限，
        避免 DDL 挂起后把整张表的访问一起堵死。
        """
        async with self.lock:
            if self.is_setup:
                return
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    try:
                        await cur.execute("SET SESSION lock_wait_timeout = 10")
                    except Exception:  # noqa: BLE001 - 低版本不支持时忽略
                        pass
                    for table, schema in (
                        ("checkpoints", SCHEMA_CHECKPOINTS),
                        ("checkpoint_writes", SCHEMA_WRITES),
                    ):
                        await cur.execute(
                            "SELECT COUNT(*) FROM information_schema.tables "
                            "WHERE table_schema=DATABASE() AND table_name=%s",
                            (table,),
                        )
                        row = await cur.fetchone()
                        if not row or int(row[0]) == 0:
                            await cur.execute(schema)
                await conn.commit()
            self.is_setup = True

    # ------------------------------------------------------------ 同步桥接

    def _run_sync(self, coro):
        """把协程丢回事件循环执行（只能在另一个线程调用）。"""
        try:
            if asyncio.get_running_loop() is self.loop:
                raise asyncio.InvalidStateError(
                    "同步接口只能在事件循环之外调用，请在异步代码里使用 await 版本。"
                )
        except RuntimeError:
            pass
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return self._run_sync(self.aget_tuple(config))

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        aiter_ = self.alist(config, filter=filter, before=before, limit=limit)
        while True:
            try:
                yield self._run_sync(aiter_.__anext__())
            except StopAsyncIteration:
                break

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return self._run_sync(self.aput(config, checkpoint, metadata, new_versions))

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._run_sync(self.aput_writes(config, writes, task_id, task_path))

    def delete_thread(self, thread_id: str) -> None:
        self._run_sync(self.adelete_thread(thread_id))

    # ------------------------------------------------------------ 读

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        await self.setup()
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        ns_digest = ns_hash(checkpoint_ns)
        thread_id = str(config["configurable"]["thread_id"])

        sql = (
            "SELECT thread_id, checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata "
            "FROM checkpoints WHERE thread_id = %s AND checkpoint_ns_hash = %s"
        )
        args: list[Any] = [thread_id, ns_digest]
        if checkpoint_id := get_checkpoint_id(config):
            sql += " AND checkpoint_id = %s"
            args.append(checkpoint_id)
        sql += " ORDER BY checkpoint_id DESC LIMIT 1"

        async with self.lock:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(sql, args)
                    row = await cur.fetchone()
                    if not row:
                        return None
                    (
                        row_thread_id,
                        row_checkpoint_id,
                        parent_checkpoint_id,
                        type_,
                        checkpoint_blob,
                        metadata_blob,
                    ) = row
                    await cur.execute(PENDING_WRITES_SQL, (row_thread_id, ns_digest, row_checkpoint_id))
                    write_rows = await cur.fetchall()

        if not get_checkpoint_id(config):
            config = {
                "configurable": {
                    "thread_id": row_thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": row_checkpoint_id,
                }
            }

        return CheckpointTuple(
            config,
            self.serde.loads_typed((type_, checkpoint_blob)),
            cast(CheckpointMetadata, json.loads(metadata_blob) if metadata_blob else {}),
            (
                {
                    "configurable": {
                        "thread_id": row_thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": parent_checkpoint_id,
                    }
                }
                if parent_checkpoint_id
                else None
            ),
            _load_pending_writes(write_rows, self.serde),
        )

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        await self.setup()
        wheres: list[str] = []
        args: list[Any] = []
        if config is not None:
            wheres.append("thread_id = %s")
            args.append(str(config["configurable"]["thread_id"]))
            ns = config["configurable"].get("checkpoint_ns")
            if ns is not None:
                wheres.append("checkpoint_ns_hash = %s")
                args.append(ns_hash(ns))
            if checkpoint_id := get_checkpoint_id(config):
                wheres.append("checkpoint_id = %s")
                args.append(checkpoint_id)
        if before is not None:
            wheres.append("checkpoint_id < %s")
            args.append(get_checkpoint_id(before))

        sql = (
            "SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, "
            "checkpoint, metadata FROM checkpoints"
        )
        if wheres:
            sql += " WHERE " + " AND ".join(wheres)
        sql += " ORDER BY checkpoint_id DESC"
        if limit is not None:
            sql += " LIMIT %s"
            args.append(int(limit))

        async with self.lock:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(sql, args)
                    rows = await cur.fetchall()

        for row in rows:
            (
                row_thread_id,
                row_ns,
                row_checkpoint_id,
                parent_checkpoint_id,
                type_,
                checkpoint_blob,
                metadata_blob,
            ) = row
            meta = json.loads(metadata_blob) if metadata_blob else {}
            # MySQL 5.5 没有 JSON 函数，元数据过滤放到 Python 侧做
            if filter and not _metadata_match(meta, filter):
                continue
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        PENDING_WRITES_SQL,
                        (row_thread_id, ns_hash(row_ns or ""), row_checkpoint_id),
                    )
                    write_rows = await cur.fetchall()
            yield CheckpointTuple(
                {
                    "configurable": {
                        "thread_id": row_thread_id,
                        "checkpoint_ns": row_ns,
                        "checkpoint_id": row_checkpoint_id,
                    }
                },
                self.serde.loads_typed((type_, checkpoint_blob)),
                cast(CheckpointMetadata, meta),
                (
                    {
                        "configurable": {
                            "thread_id": row_thread_id,
                            "checkpoint_ns": row_ns,
                            "checkpoint_id": parent_checkpoint_id,
                        }
                    }
                    if parent_checkpoint_id
                    else None
                ),
                _load_pending_writes(write_rows, self.serde),
            )

    # ------------------------------------------------------------ 写

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        await self.setup()
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        type_, serialized_checkpoint = self.serde.dumps_typed(checkpoint)
        serialized_metadata = json.dumps(
            get_checkpoint_metadata(config, metadata), ensure_ascii=False
        ).encode("utf-8", "ignore")
        async with self.lock:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        UPSERT_CHECKPOINT_SQL,
                        (
                            thread_id,
                            checkpoint_ns,
                            ns_hash(checkpoint_ns),
                            str(checkpoint["id"]),
                            config["configurable"].get("checkpoint_id"),
                            type_,
                            serialized_checkpoint,
                            serialized_metadata,
                        ),
                    )
                await conn.commit()
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await self.setup()
        if not writes:
            return
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = str(config["configurable"].get("checkpoint_id", ""))
        digest = ns_hash(checkpoint_ns)
        # 与 SQLite 版保持一致：全是普通通道时覆盖写，分支通道时忽略重复
        sql = (
            UPSERT_WRITE_SQL
            if all(w[0] in WRITES_IDX_MAP for w in writes)
            else INSERT_IGNORE_WRITE_SQL
        )
        rows = [
            (
                thread_id,
                checkpoint_ns,
                digest,
                checkpoint_id,
                str(task_id),
                str(task_path),
                WRITES_IDX_MAP.get(channel, idx),
                channel,
                *self.serde.dumps_typed(value),
            )
            for idx, (channel, value) in enumerate(writes)
        ]
        async with self.lock:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.executemany(sql, rows)
                await conn.commit()

    async def adelete_thread(self, thread_id: str) -> None:
        await self.setup()
        async with self.lock:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM checkpoints WHERE thread_id = %s", (str(thread_id),)
                    )
                    await cur.execute(
                        "DELETE FROM checkpoint_writes WHERE thread_id = %s", (str(thread_id),)
                    )
                await conn.commit()

    def get_next_version(self, current: str | None, channel: None) -> str:
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(current.split(".")[0])
        next_v = current_v + 1
        next_h = random.random()
        return f"{next_v:032}.{next_h:016}"


def _metadata_match(meta: dict, filter: dict) -> bool:
    """简易元数据过滤：键存在且值相等（字符串化后比较）。"""
    for key, expected in (filter or {}).items():
        if key not in meta:
            return False
        actual = meta[key]
        if isinstance(expected, str) or isinstance(actual, str):
            if str(actual) != str(expected):
                return False
        elif actual != expected:
            return False
    return True


__all__ = ["MySQLSaver", "SCHEMA_CHECKPOINTS", "SCHEMA_WRITES", "ns_hash"]
