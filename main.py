# -*- coding: utf-8 -*-
"""华谱科仪官方智能客服 - 命令行入口（薄封装）

架构说明：
- agent.py      LangGraph 工作流（意图分类 / RAG 检索 / 工具调用 / 校验）
- kb/           RAG 索引与结构化业务数据
- tools/        业务与通用工具
- server.py     异步 HTTP 服务（前端页面 + /api/chat）
- scripts/      官网抓取与 RAG 索引构建
"""
from datetime import datetime

from agent import chat_once

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def main():
    print("=" * 60)
    print("华谱科仪官方智能客服助手（输入 exit / 退出 结束对话）")
    print("=" * 60)
    while True:
        try:
            user_input = input("\n客户: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n客服: 感谢您的咨询，再见！")
            break
        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit", "退出"):
            print("客服: 感谢您的咨询，如还有其他华谱科仪产品或售后相关问题，欢迎随时联系我们。再见！")
            break
        now = datetime.now()
        hint = (f"[系统信息] 当前服务器时间：{now.strftime('%Y年%m月%d日 %H:%M:%S')} "
                f"{WEEKDAYS[now.weekday()]}。")
        result = chat_once(user_input, session_id="cli", time_hint=hint)
        print(f"\n客服: {result['reply']}")
        if result.get("sources"):
            titles = "、".join(s["title"] for s in result["sources"][:2])
            print(f"（参考来源：{titles}）")


if __name__ == "__main__":
    main()
