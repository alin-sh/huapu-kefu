# -*- coding: utf-8 -*-
"""大模型客户端（从项目根目录的 .env 读取密钥，不依赖启动目录）"""
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

llm = ChatOpenAI(
    model="glm-5.3-Flash",
    api_key=os.getenv("ZHIPU_API_KEY"),
    base_url=os.getenv("ZHIPU_BASE_URL") or "https://open.bigmodel.cn/api/paas/v4",
    temperature=0.3,
    timeout=60,
    max_retries=2,
    max_tokens=520,  # 客服回复以简洁为先，避免长篇生成拖慢响应
)
