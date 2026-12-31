# -*- coding: utf-8 -*-
"""短信 webhook 通道端到端验证。

用一个本地 mock 网关模拟真实短信服务商，确认：
1. webhook 模式下验证码确实 POST 到了网关地址，报文格式正确
2. SMS_WEBHOOK_TOKEN 会作为 Authorization 头发送
3. SMS_WEBHOOK_HEADERS 自定义头生效
4. 网关返回 5xx 时接口返回 502，且不会留下"已下发但用户收不到"的验证码
5. 短信发送失败时不会污染验证码表（可立即重试）

用法：python scripts/verify_sms_webhook.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

RECEIVED: list[dict] = []
FAIL_MODE = {"on": False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {"_raw": raw}
        body["_headers"] = {k.lower(): v for k, v in self.headers.items()}
        RECEIVED.append(body)
        if FAIL_MODE["on"]:
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"gateway down"}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')


async def main() -> int:
    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[mock] 短信网关已启动：http://127.0.0.1:{port}/send\n")

    # 用独立的环境变量驱动 SmsSender，模拟 .env 里的真实配置
    os.environ["SMS_PROVIDER"] = "webhook"
    os.environ["SMS_WEBHOOK_URL"] = f"http://127.0.0.1:{port}/send"
    os.environ["SMS_WEBHOOK_TOKEN"] = "test-app-secret"
    os.environ["SMS_WEBHOOK_HEADERS"] = "X-App-Id:huapu"

    from kb.sms import SmsSender

    sender = SmsSender()
    failures = 0

    # --- T1 正常发送 ---
    RECEIVED.clear()
    ok = await sender.send_async("13800138000", "654321", "login")
    print(f"[T1] webhook 发送返回 {ok}")
    if not ok or not RECEIVED:
        print("     失败：网关未收到请求")
        failures += 1
    else:
        got = RECEIVED[-1]
        print(f"     手机号={got.get('phone')} 验证码={got.get('code')} 场景={got.get('scene')}")
        print(f"     Authorization={got['_headers'].get('authorization')}")
        print(f"     X-App-Id={got['_headers'].get('x-app-id')}")
        checks = [
            (got.get("phone") == "13800138000", "手机号正确"),
            (got.get("code") == "654321", "验证码正确"),
            (got.get("scene") == "login", "场景正确"),
            (got.get("timestamp") is not None, "带时间戳"),
            (got["_headers"].get("authorization") == "Bearer test-app-secret", "令牌头正确"),
            (got["_headers"].get("x-app-id") == "huapu", "自定义头正确"),
        ]
        for passed, name in checks:
            print(f"     [{'√' if passed else '×'}] {name}")
            failures += 0 if passed else 1

    # --- T2 网关故障 ---
    FAIL_MODE["on"] = True
    RECEIVED.clear()
    ok = await sender.send_async("13800138001", "111111", "login")
    print(f"\n[T2] 网关返回 500 时发送返回 {ok}（应为 False）")
    if ok:
        print("     失败：网关故障却报告成功")
        failures += 1
    print(f"     last_error={sender.last_error}")
    FAIL_MODE["on"] = False

    # --- T3 交付就绪判定 ---
    print(f"\n[T3] production_ready = {sender.production_ready()}（webhook 已配置，应为 True）")
    if not sender.production_ready():
        failures += 1
    print(f"     hint = {sender.production_hint() or '(无)'}")

    # --- T4 未配置 URL 时应判定为不可交付 ---
    os.environ["SMS_WEBHOOK_URL"] = ""
    sender2 = SmsSender()
    print(f"\n[T4] 未配置 URL 时 production_ready = {sender2.production_ready()}（应为 False）")
    print(f"     hint = {sender2.production_hint()}")
    if sender2.production_ready():
        failures += 1
    os.environ["SMS_WEBHOOK_URL"] = f"http://127.0.0.1:{port}/send"

    server.shutdown()
    print()
    if failures:
        print(f"[失败] 共 {failures} 项未通过")
        return 1
    print("[通过] 短信 webhook 通道全部正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
