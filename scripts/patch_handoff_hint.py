# -*- coding: utf-8 -*-
"""给 kb/handoff.py 的 HANDOFF_TEXTS 追加 hint 键（会话内转人工引导语）。

会话内转人工后，低置信拒答的气泡下方要给出引导：
告诉用户"在对话中说明需求即可转接人工客服"。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HINTS = {
    "zh-CN": "如需人工工程师解答，请在对话中说明您的需求，再次表达即可转接人工客服。",
    "zh-TW": "如需人工工程師解答，請在對話中說明您的需求，再次表達即可轉接人工客服。",
    "en": "If you need an engineer, describe your issue in the chat and ask again to be transferred to a human agent.",
    "ja": "エンジニアにご相談になりたい場合は、会話でご要望をお書きください。もう一度おっしゃれば人工につながります。",
    "ko": "엔지니어의 도움이 필요하시면 대화로 요구 사항을 알려 주세요. 다시 말씀하시면 인 상담원으로 연결됩니다.",
    "fr": "Si vous avez besoin d'un ingénieur, décrivez votre besoin dans la conversation et demandez à nouveau pour être transféré à un conseiller.",
    "de": "Wenn Sie einen Berater benötigen, beschreiben Sie Ihr Anliegen im Chat und fragen Sie erneut an, um weitergeleitet zu werden.",
    "es": "Si necesita un asesor, describa su necesidad en el chat y pida de nuevo para ser transferido a un asesor.",
    "ru": "Если вам нужен специалист, опишите запрос в чате и повторите вопрос — вас переведут к оператору.",
}


def main() -> int:
    path = ROOT / "kb" / "handoff.py"
    text = path.read_text(encoding="utf-8")
    if '"hint":' in text:
        print("hint 已存在，跳过")
        return 0

    for lang, hint in HINTS.items():
        marker = f'"{lang}": {{'
        start = text.index(marker)
        end = text.index("\n    }", start)
        block = text[start:end]
        lines = block.split("\n")
        new_lines = []
        for line in lines:
            new_lines.append(line)
            if '"replyReceived"' in line:
                esc = hint.replace("\\", "\\\\").replace('"', '\\"')
                new_lines.append(f'        "hint": "{esc}",')
        text = text[:start] + "\n".join(new_lines) + text[end:]

    path.write_text(text, encoding="utf-8")
    print("已写入 hint 文案")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
