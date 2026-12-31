# -*- coding: utf-8 -*-
"""短信验证码发送网关。

设计成可插拔：默认 SMS_PROVIDER=console，把验证码打到服务端日志与控制台，
方便内网直接演示；接入真实服务商时只需在 .env 里配置，无需改动业务代码。

支持的方式：
- console  把验证码打印到服务端日志（默认，零依赖）
- log     追加写入 logs/sms.log（便于运维查看）
- webhook POST 到 SMS_WEBHOOK_URL，body 为 {"phone": ..., "code": ..., "scene": ...}

并发安全：webhook 使用 httpx 的异步客户端，不会阻塞事件循环——
短信网关响应慢时，客服问答接口依然能正常服务其他用户。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

try:  # httpx 为可选依赖，缺失时自动退回线程池执行同步请求
    import httpx
except ImportError:  # pragma: no cover - 依赖缺失时的降级路径
    httpx = None  # type: ignore[assignment]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SMS_LOG = PROJECT_ROOT / "logs" / "sms.log"


class SmsSender:
    """短信发送器。"""

    def __init__(self) -> None:
        self.provider = (os.getenv("SMS_PROVIDER", "console") or "console").strip().lower()
        self.webhook = (os.getenv("SMS_WEBHOOK_URL", "") or "").strip()
        self.timeout = float(os.getenv("SMS_WEBHOOK_TIMEOUT", "8") or 8)
        # 调用方网关的鉴权令牌（可选），会以 Authorization 头发送
        self.token = (os.getenv("SMS_WEBHOOK_TOKEN", "") or "").strip()
        # 额外自定义请求头，形如 {"X-App-Id": "xxx"}（可选）
        self.headers = self._parse_headers(os.getenv("SMS_WEBHOOK_HEADERS", ""))
        self.sent = 0
        self.failed = 0
        self.last_error = ""

    # ------------------------------------------------------------ 配置解析

    @staticmethod
    def _parse_headers(raw: str) -> dict[str, str]:
        """解析 SMS_WEBHOOK_HEADERS，格式为 JSON 对象或 "K:V,K2:V2"。"""
        raw = (raw or "").strip()
        if not raw:
            return {}
        if raw.startswith("{"):
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                return {}
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
            return {}
        headers: dict[str, str] = {}
        for pair in raw.split(","):
            if ":" not in pair:
                continue
            key, _, value = pair.partition(":")
            key, value = key.strip(), value.strip()
            if key:
                headers[key] = value
        return headers

    def _request_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        headers.update(self.headers)
        if self.token:
            headers.setdefault("Authorization", f"Bearer {self.token}")
        return headers

    def _payload(self, phone: str, code: str, scene: str) -> bytes:
        return json.dumps(
            {"phone": phone, "code": code, "scene": scene,
             "timestamp": datetime.now().isoformat(timespec="seconds")},
            ensure_ascii=False,
        ).encode("utf-8")

    # ------------------------------------------------------------ 发送入口

    async def send_async(self, phone: str, code: str, scene: str = "login") -> bool:
        """异步发送验证码。成功返回 True。

        这是生产环境应当使用的入口：webhook 走 httpx 异步客户端，
        不会阻塞事件循环。
        """
        try:
            if self.provider in ("console", "log", "file"):
                self._write_file(phone, code, scene)
                print(
                    f"[sms] provider=console 手机号={phone} 场景={scene} 验证码={code}",
                    flush=True,
                )
            elif self.provider == "webhook":
                if not self.webhook:
                    self.last_error = "SMS_PROVIDER=webhook 但未配置 SMS_WEBHOOK_URL"
                    self.failed += 1
                    return False
                await self._post_webhook_async(phone, code, scene)
            else:
                self.last_error = f"未知的 SMS_PROVIDER：{self.provider}"
                self.failed += 1
                return False
            self.sent += 1
            self.last_error = ""
            return True
        except Exception as exc:  # noqa: BLE001 - 短信失败不应让接口 500
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.failed += 1
            print(f"[sms] 发送失败：{self.last_error}", flush=True)
            return False

    def send(self, phone: str, code: str, scene: str = "login") -> bool:
        """同步发送验证码（仅供脚本/测试调用；服务中请用 send_async）。"""
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            return asyncio.run(self.send_async(phone, code, scene))
        # 已在事件循环中却调用了同步版本：退回线程池，避免阻塞事件循环
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, self.send_async(phone, code, scene)).result()

    # ------------------------------------------------------------ 内部实现

    def _write_file(self, phone: str, code: str, scene: str) -> None:
        try:
            SMS_LOG.parent.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with SMS_LOG.open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp}\t{phone}\t{scene}\t{code}\n")
        except Exception:  # noqa: BLE001 - 写文件失败不影响控制台输出
            pass

    async def _post_webhook_async(self, phone: str, code: str, scene: str) -> None:
        payload = self._payload(phone, code, scene)
        headers = self._request_headers()
        if httpx is not None:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(self.webhook, content=payload, headers=headers)
            if resp.status_code >= 300:
                raise RuntimeError(f"短信网关返回 HTTP {resp.status_code}")
            return
        # httpx 不可用时退回线程池执行同步请求
        import asyncio

        await asyncio.get_running_loop().run_in_executor(
            None, self._post_webhook_sync, payload, headers
        )

    def _post_webhook_sync(self, payload: bytes, headers: dict[str, str]) -> None:
        import urllib.request

        req = urllib.request.Request(
            self.webhook, data=payload, headers=headers, method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"短信网关返回 HTTP {resp.status}")

    # ------------------------------------------------------------ 状态

    def status(self) -> dict:
        return {
            "provider": self.provider,
            "sent": self.sent,
            "failed": self.failed,
            "last_error": self.last_error,
        }

    def production_ready(self) -> bool:
        """当前配置能否让真实用户收到验证码。

        console 模式只把验证码打到服务端日志，真实用户收不到，
        因此不能算作生产可用。
        """
        if self.provider in ("console", "log", "file"):
            return False
        if self.provider == "webhook":
            return bool(self.webhook)
        return False

    def production_hint(self) -> str:
        if self.production_ready():
            return ""
        if self.provider == "webhook":
            return "SMS_PROVIDER=webhook 但未配置 SMS_WEBHOOK_URL，真实用户收不到验证码。"
        return (
            "SMS_PROVIDER=console：验证码只写入服务端日志，真实用户无法收到。"
            "上线前请改为 webhook 并配置 SMS_WEBHOOK_URL（可另配 SMS_WEBHOOK_TOKEN）。"
        )


__all__ = ["SmsSender"]
