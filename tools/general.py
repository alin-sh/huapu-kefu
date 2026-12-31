# -*- coding: utf-8 -*-
"""通用工具"""
from datetime import datetime

from langchain_core.tools import tool


@tool
def get_current_time() -> str:
    """获取当前服务器本地时间（年月日、时分秒、星期几），用于回答时间类问题。"""
    now = datetime.now()
    weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    return f"当前时间：{now.strftime('%Y年%m月%d日 %H:%M:%S')} {weekdays[now.weekday()]}"
