# -*- coding: utf-8 -*-
"""往 i18n.js 的 9 个语言块中补齐「历史会话」相关文案。

在每个语言块的 accountLoginFailed 行之后插入 13 个新键。
从后往前处理，避免行号偏移导致插错位置。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
I18N = ROOT / "frontend" / "i18n.js"

KEYS = [
    "historyTitle", "historyNew", "historyRefresh", "historyEmpty", "historyEmptyHint",
    "historyUntitled", "historyTurns", "historyToday", "historyYesterday",
    "historyForbidden", "historyLoadFailed", "historyNoMessages", "historyNewWelcome",
]

TEXTS: dict[str, dict[str, str]] = {
    "zh-CN": {
        "historyTitle": "历史会话",
        "historyNew": "＋ 新建会话",
        "historyRefresh": "刷新",
        "historyEmpty": "还没有历史会话",
        "historyEmptyHint": "开始提问后，这里会自动保存你的对话记录",
        "historyUntitled": "（无标题会话）",
        "historyTurns": "轮对话",
        "historyToday": "今天",
        "historyYesterday": "昨天",
        "historyForbidden": "该会话不属于当前账号，无法查看",
        "historyLoadFailed": "历史会话加载失败，请稍后重试",
        "historyNoMessages": "该会话暂无对话记录。",
        "historyNewWelcome": "您好！我是华谱科仪官方智能客服，请输入您的问题。",
    },
    "zh-TW": {
        "historyTitle": "歷史會話",
        "historyNew": "＋ 新建會話",
        "historyRefresh": "重新整理",
        "historyEmpty": "尚無歷史會話",
        "historyEmptyHint": "開始提問後，這裡會自動儲存您的對話記錄",
        "historyUntitled": "（無標題會話）",
        "historyTurns": "輪對話",
        "historyToday": "今天",
        "historyYesterday": "昨天",
        "historyForbidden": "該會話不屬於目前帳號，無法檢視",
        "historyLoadFailed": "歷史會話載入失敗，請稍後再試",
        "historyNoMessages": "該會話暫無對話記錄。",
        "historyNewWelcome": "您好！我是華譜科儀官方智慧客服，請輸入您的問題。",
    },
    "en": {
        "historyTitle": "History",
        "historyNew": "＋ New chat",
        "historyRefresh": "Refresh",
        "historyEmpty": "No conversations yet",
        "historyEmptyHint": "Your conversations are saved here as soon as you start asking questions",
        "historyUntitled": "(Untitled chat)",
        "historyTurns": "turns",
        "historyToday": "Today",
        "historyYesterday": "Yesterday",
        "historyForbidden": "This conversation belongs to another account and cannot be viewed.",
        "historyLoadFailed": "Failed to load history. Please try again later.",
        "historyNoMessages": "This conversation has no messages yet.",
        "historyNewWelcome": "Hello! I am the official AI customer service of ACHROM. How can I help you?",
    },
    "ja": {
        "historyTitle": "履歴",
        "historyNew": "＋ 新しいチャット",
        "historyRefresh": "更新",
        "historyEmpty": "まだ会話履歴がありません",
        "historyEmptyHint": "質問を始めると、会話記録がここに保存されます",
        "historyUntitled": "（無題のチャット）",
        "historyTurns": "往復",
        "historyToday": "今日",
        "historyYesterday": "昨日",
        "historyForbidden": "この会話は現在のアカウントのものではないため、閲覧できません。",
        "historyLoadFailed": "履歴の読み込みに失敗しました。後でもう一度お試しください。",
        "historyNoMessages": "この会話にはまだメッセージがありません。",
        "historyNewWelcome": "こんにちは！アクロム公式AIカスタマーサポートです。ご質問をお聞かせください。",
    },
    "ko": {
        "historyTitle": "대화 기록",
        "historyNew": "＋ 새 대화",
        "historyRefresh": "새로고침",
        "historyEmpty": "아직 대화가 없습니다",
        "historyEmptyHint": "질문을 시작하면 대화가 여기에 자동으로 저장됩니다",
        "historyUntitled": "(제목 없는 대화)",
        "historyTurns": "회",
        "historyToday": "오늘",
        "historyYesterday": "어제",
        "historyForbidden": "이 대화는 현재 계정의 것이 아니므로 볼 수 없습니다.",
        "historyLoadFailed": "대화 기록을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.",
        "historyNoMessages": "이 대화에는 아직 메시지가 없습니다.",
        "historyNewWelcome": "안녕하세요! 아크롬 공식 AI 고객센터입니다. 무엇을 도와드릴까요?",
    },
    "fr": {
        "historyTitle": "Historique",
        "historyNew": "＋ Nouvelle conversation",
        "historyRefresh": "Actualiser",
        "historyEmpty": "Aucune conversation",
        "historyEmptyHint": "Vos conversations sont enregistrées ici dès que vous posez une question",
        "historyUntitled": "(Conversation sans titre)",
        "historyTurns": "échanges",
        "historyToday": "Aujourd'hui",
        "historyYesterday": "Hier",
        "historyForbidden": "Cette conversation appartient à un autre compte et ne peut pas être consultée.",
        "historyLoadFailed": "Échec du chargement de l'historique. Veuillez réessayer plus tard.",
        "historyNoMessages": "Cette conversation ne contient encore aucun message.",
        "historyNewWelcome": "Bonjour ! Je suis le service client IA officiel d'ACHROM. Comment puis-je vous aider ?",
    },
    "de": {
        "historyTitle": "Verlauf",
        "historyNew": "＋ Neuer Chat",
        "historyRefresh": "Aktualisieren",
        "historyEmpty": "Noch keine Unterhaltungen",
        "historyEmptyHint": "Ihre Unterhaltungen werden hier gespeichert, sobald Sie Fragen stellen",
        "historyUntitled": "(Chat ohne Titel)",
        "historyTurns": "Beiträge",
        "historyToday": "Heute",
        "historyYesterday": "Gestern",
        "historyForbidden": "Diese Unterhaltung gehört einem anderen Konto und kann nicht angezeigt werden.",
        "historyLoadFailed": "Verlauf konnte nicht geladen werden. Bitte später erneut versuchen.",
        "historyNoMessages": "Diese Unterhaltung enthält noch keine Nachrichten.",
        "historyNewWelcome": "Hallo! Ich bin der offizielle KI-Kundenservice von ACHROM. Wie kann ich Ihnen helfen?",
    },
    "es": {
        "historyTitle": "Historial",
        "historyNew": "＋ Nueva conversación",
        "historyRefresh": "Actualizar",
        "historyEmpty": "Aún no hay conversaciones",
        "historyEmptyHint": "Sus conversaciones se guardan aquí en cuanto empieza a preguntar",
        "historyUntitled": "(Conversación sin título)",
        "historyTurns": "turnos",
        "historyToday": "Hoy",
        "historyYesterday": "Ayer",
        "historyForbidden": "Esta conversación pertenece a otra cuenta y no se puede consultar.",
        "historyLoadFailed": "No se pudo cargar el historial. Inténtelo de nuevo más tarde.",
        "historyNoMessages": "Esta conversación todavía no tiene mensajes.",
        "historyNewWelcome": "¡Hola! Soy el servicio de atención al cliente con IA de ACHROM. ¿En qué puedo ayudarle?",
    },
    "ru": {
        "historyTitle": "История",
        "historyNew": "＋ Новый чат",
        "historyRefresh": "Обновить",
        "historyEmpty": "Пока нет диалогов",
        "historyEmptyHint": "Ваши диалоги сохраняются здесь, как только вы зададите вопрос",
        "historyUntitled": "(Диалог без названия)",
        "historyTurns": "обменов",
        "historyToday": "Сегодня",
        "historyYesterday": "Вчера",
        "historyForbidden": "Этот диалог принадлежит другому аккаунту, просмотр недоступен.",
        "historyLoadFailed": "Не удалось загрузить историю. Повторите попытку позже.",
        "historyNoMessages": "В этом диалоге пока нет сообщений.",
        "historyNewWelcome": "Здравствуйте! Я официальный ИИ-сервис поддержки ACHROM. Чем могу помочь?",
    },
}

ANCHOR = "accountLoginFailed"


def main() -> int:
    src = I18N.read_text(encoding="utf-8")
    lines = src.split("\n")

    lang_starts: list[tuple[str, int]] = []
    for idx, line in enumerate(lines):
        m = re.match(r'^\s{2}"([a-zA-Z-]+)":\s*\{\s*$', line)
        if m:
            lang_starts.append((m.group(1), idx))
    if not lang_starts:
        print("[失败] 未在 i18n.js 中找到语言块")
        return 1

    blocks: list[tuple[str, int, int]] = []
    for i, (lang, start) in enumerate(lang_starts):
        end = lang_starts[i + 1][1] if i + 1 < len(lang_starts) else len(lines)
        blocks.append((lang, start, end))

    done = 0
    for lang, start, end in reversed(blocks):
        if lang not in TEXTS:
            continue
        texts = TEXTS[lang]
        block = lines[start:end]

        # 已补过就跳过，保证脚本可重复执行
        if any(re.match(rf"^\s*{re.escape(k)}\s*:", line) for line in block for k in ("historyTitle",)):
            continue

        idx_anchor = None
        for i, line in enumerate(block):
            if re.match(rf"^\s*{ANCHOR}\s*:", line):
                idx_anchor = i
                break
        if idx_anchor is None:
            print(f"[跳过] {lang}: 未找到 {ANCHOR}")
            continue

        indent = re.match(r"^(\s*)", block[idx_anchor]).group(1)
        extra = [f'{indent}{k}: "{texts[k]}",' for k in KEYS]
        block[idx_anchor + 1:idx_anchor + 1] = extra
        lines[start:end] = block
        done += 1

    I18N.write_text("\n".join(lines), encoding="utf-8")
    print(f"[完成] 已为 {done} 种语言补齐历史会话文案")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
