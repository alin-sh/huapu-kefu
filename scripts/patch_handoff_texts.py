# -*- coding: utf-8 -*-
"""给 kb/handoff.py 的 HANDOFF_TEXTS 批量追加新文案键。

新增文案覆盖会话内转人工的新链路：
- retryHint  第 1、2 次表达转人工诉求时，机器客服继续回答的引导语
- escalated  第 3 次真正转人工时的提示
- rating*    人工服务结束后的评价相关文案
- assign*    管理员派单相关文案

单独写脚本而不是手改 9 个语言块，是为了保证 9 种语言的键集合完全一致，
不会出现某个语言漏键导致前端拿到空串。
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

NEW_TEXTS: dict[str, dict[str, str]] = {
    "zh-CN": {
        "retryHint": "我理解您希望由人工工程师为您解答。本次我先尽力为您解答；如果仍未解决，请再回复一次「转人工」，我会立即为您转接人工客服（再问一次即可转接）。",
        "escalated": "已为您转接人工客服，请稍候，客服会尽快接入并回复您。",
        "escalatedQueued": "已为您转接人工客服，当前排在第 {pos} 位，前方还有 {ahead} 位用户等待。客服会按优先级依次处理。",
        "ratingTitle": "本次人工服务已结束",
        "ratingPrompt": "请为本次人工服务打分，您的评价将帮助我们改进：",
        "ratingStars": "评分",
        "ratingComment": "补充说明（选填）",
        "ratingCommentPh": "说说您的感受，例如响应速度、解答是否清楚",
        "ratingSubmit": "提交评价",
        "ratingSubmitting": "提交中…",
        "ratingDone": "感谢您的评价！",
        "ratingFailed": "评价提交失败，请稍后重试。",
        "ratingRequired": "请先选择评分。",
        "assignNote": "工单已指派给 {name} 处理。",
    },
    "zh-TW": {
        "retryHint": "我理解您希望由人工工程師為您解答。本次我先盡力為您解答；若仍未解決，請再回覆一次「轉人工」，我會立即為您轉接人工客服（再問一次即可轉接）。",
        "escalated": "已為您轉接人工客服，請稍候，客服會盡快接入並回覆您。",
        "escalatedQueued": "已為您轉接人工客服，目前排在第 {pos} 位，前方還有 {ahead} 位使用者等待。客服會按優先級依次處理。",
        "ratingTitle": "本次人工服務已結束",
        "ratingPrompt": "請為本次人工服務打分，您的評價將協助我們改進：",
        "ratingStars": "評分",
        "ratingComment": "補充說明（選填）",
        "ratingCommentPh": "說說您的感受，例如回應速度、解答是否清楚",
        "ratingSubmit": "提交評價",
        "ratingSubmitting": "提交中…",
        "ratingDone": "感謝您的評價！",
        "ratingFailed": "評價提交失敗，請稍後重試。",
        "ratingRequired": "請先選擇評分。",
        "assignNote": "工單已指派給 {name} 處理。",
    },
    "en": {
        "retryHint": "I understand you'd like to speak with a human engineer. Let me try to help first; if this still doesn't resolve it, reply with \"transfer to human\" once more and I will connect you to a live agent immediately.",
        "escalated": "You have been connected to a human agent. Please wait, an agent will pick up shortly.",
        "escalatedQueued": "You have been connected to a human agent. You are number {pos} in the queue, with {ahead} customer(s) ahead of you. Agents work by priority.",
        "ratingTitle": "This human support session has ended",
        "ratingPrompt": "Please rate this support session to help us improve:",
        "ratingStars": "Rating",
        "ratingComment": "Additional comments (optional)",
        "ratingCommentPh": "Tell us about the response speed, clarity of the answer, etc.",
        "ratingSubmit": "Submit rating",
        "ratingSubmitting": "Submitting…",
        "ratingDone": "Thank you for your feedback!",
        "ratingFailed": "Failed to submit the rating. Please try again later.",
        "ratingRequired": "Please choose a rating first.",
        "assignNote": "This ticket has been assigned to {name}.",
    },
    "ja": {
        "retryHint": "人工エンジニアとのご相談ですね。まず私で解決できるか確認します。解決しない場合は、もう一度「人工」とご入力ください。すぐに人工へ繋ぎます。",
        "escalated": "人工エンジニアにつないでいます。まもなく担当者よりご連絡いたします。",
        "escalatedQueued": "人工エンジニアにつないでいます。現在 {pos} 番目、お待ちの方は前に {ahead} 名ございます。優先度の高い順に対応しております。",
        "ratingTitle": "今回のサポートは終了しました",
        "ratingPrompt": "今回のサポートを評価してください。改善に役立てます:",
        "ratingStars": "評価",
        "ratingComment": "コメント（任意）",
        "ratingCommentPh": "対応の速さや回答の分かりやすさなどをご記入ください",
        "ratingSubmit": "評価を送信",
        "ratingSubmitting": "送信中…",
        "ratingDone": "ご評価ありがとうございました。",
        "ratingFailed": "評価の送信に失敗しました。後ほど再度お試しください。",
        "ratingRequired": "評価を選択してください。",
        "assignNote": "チケットは {name} に割り当てられました。",
    },
    "ko": {
        "retryHint": "인공지능 엔지니어의 답변을 원하시는군요. 우선 제가 최대한 도와드리겠습니다. 해결되지 않으면 「상담원」이라고 한 번 더 답해 주시면 바로 인 상담원에게 연결해 드리겠습니다.",
        "escalated": "인 상담원에게 연결되었습니다. 잠시만 기다려 주세요.",
        "escalatedQueued": "인 상담원에게 연결되었습니다. 현재 대기 순서는 {pos}번째이며, 앞에 {ahead}명이 기다리고 있습니다. 우선순위 순으로 처리됩니다.",
        "ratingTitle": "상담이 종료되었습니다",
        "ratingPrompt": "이번 상담을 평가해 주세요. 서비스 개선에 도움이 됩니다:",
        "ratingStars": "평가",
        "ratingComment": "추가 의견 (선택)",
        "ratingCommentPh": "응답 속도나 답변의 정확도 등 의견을 적어 주세요",
        "ratingSubmit": "평가 제출",
        "ratingSubmitting": "제출 중…",
        "ratingDone": "의견 주셔서 감사합니다!",
        "ratingFailed": "평가 제출에 실패했습니다. 잠시 후 다시 시도해 주세요.",
        "ratingRequired": "먼저 점수를 선택해 주세요.",
        "assignNote": "티켓이 {name}에게 배정되었습니다.",
    },
    "fr": {
        "retryHint": "Je comprends que vous souhaitez parler à un ingénieur. Je vais d'abord essayer de vous aider ; si cela ne suffit pas, répondez « transférer à un humain » une nouvelle fois et je vous mets en relation avec un conseiller.",
        "escalated": "Vous avez été mis en relation avec un conseiller. Un conseiller va vous répondre.",
        "escalatedQueued": "Vous avez été mis en relation avec un conseiller. Vous êtes le {pos}e dans la file d'attente, avec {ahead} client(s) devant vous. Les conseillers traitent par priorité.",
        "ratingTitle": "Cette session de support est terminée",
        "ratingPrompt": "Évaluez cette session pour nous aider à nous améliorer :",
        "ratingStars": "Note",
        "ratingComment": "Commentaire (facultatif)",
        "ratingCommentPh": "Rapidité de réponse, clarté de la réponse, etc.",
        "ratingSubmit": "Envoyer l'évaluation",
        "ratingSubmitting": "Envoi…",
        "ratingDone": "Merci pour votre retour !",
        "ratingFailed": "Échec de l'envoi de l'évaluation. Réessayez plus tard.",
        "ratingRequired": "Choisissez d'abord une note.",
        "assignNote": "Ce ticket a été assigné à {name}.",
    },
    "de": {
        "retryHint": "Ich verstehe, dass Sie einen Mitarbeiter sprechen möchten. Zunächst versuche ich, Ihnen zu helfen; falls das nicht ausreicht, antworten Sie noch einmal mit „an Mitarbeiter verbinden“ und ich verbinde Sie sofort mit einem Berater.",
        "escalated": "Sie wurden mit einem Berater verbunden. Ein Berater meldet sich in Kürze.",
        "escalatedQueued": "Sie wurden mit einem Berater verbunden. Sie stehen an Position {pos}, vor Ihnen warten {ahead} Kunde(n). Berater bearbeiten nach Priorität.",
        "ratingTitle": "Diese Support-Sitzung ist beendet",
        "ratingPrompt": "Bewerten Sie diese Sitzung, damit wir uns verbessern können:",
        "ratingStars": "Bewertung",
        "ratingComment": "Zusätzlicher Kommentar (optional)",
        "ratingCommentPh": "Reaktionszeit, Verständlichkeit der Antwort usw.",
        "ratingSubmit": "Bewertung senden",
        "ratingSubmitting": "Wird gesendet…",
        "ratingDone": "Vielen Dank für Ihre Rückmeldung!",
        "ratingFailed": "Bewertung konnte nicht gesendet werden. Bitte später erneut versuchen.",
        "ratingRequired": "Bitte wählen Sie zuerst eine Bewertung.",
        "assignNote": "Dieses Ticket wurde {name} zugewiesen.",
    },
    "es": {
        "retryHint": "Entiendo que desea hablar con un ingeniero. Primero intentaré ayudarle; si no se resuelve, responda «transferir a un humano» una vez más y le conectaré con un asesor de inmediato.",
        "escalated": "Se le ha conectado con un asesor. Un asesor atenderá su consulta en breve.",
        "escalatedQueued": "Se le ha conectado con un asesor. Usted es el número {pos} en la cola, con {ahead} cliente(s) por delante. Los asesores atienden por prioridad.",
        "ratingTitle": "Esta sesión de soporte ha finalizado",
        "ratingPrompt": "Valore esta sesión para ayudarnos a mejorar:",
        "ratingStars": "Valoración",
        "ratingComment": "Comentario adicional (opcional)",
        "ratingCommentPh": "Velocidad de respuesta, claridad de la respuesta, etc.",
        "ratingSubmit": "Enviar valoración",
        "ratingSubmitting": "Enviando…",
        "ratingDone": "¡Gracias por su valoración!",
        "ratingFailed": "No se pudo enviar la valoración. Inténtelo de nuevo más tarde.",
        "ratingRequired": "Elija primero una valoración.",
        "assignNote": "Este ticket se ha asignado a {name}.",
    },
    "ru": {
        "retryHint": "Понимаю, что вы хотите поговорить с инженером. Сначала я попробую помочь вам; если это не решит вопрос, ответьте «перевести на человека» ещё раз, и я сразу соединяю вас с оператором.",
        "escalated": "Вас соединили с оператором. Оператор ответит в ближайшее время.",
        "escalatedQueued": "Вас соединили с оператором. Вы {pos}-й в очереди, перед вами {ahead} клиент(ов). Операторы работают по приоритету.",
        "ratingTitle": "Сессия поддержки завершена",
        "ratingPrompt": "Оцените эту сессию, чтобы мы стали лучше:",
        "ratingStars": "Оценка",
        "ratingComment": "Дополнительный комментарий (необязательно)",
        "ratingCommentPh": "Скорость ответа, понятность ответа и т. д.",
        "ratingSubmit": "Отправить оценку",
        "ratingSubmitting": "Отправка…",
        "ratingDone": "Спасибо за вашу оценку!",
        "ratingFailed": "Не удалось отправить оценку. Попробуйте позже.",
        "ratingRequired": "Сначала выберите оценку.",
        "assignNote": "Тикет назначен на {name}.",
    },
}


def main() -> int:
    path = ROOT / "kb" / "handoff.py"
    text = path.read_text(encoding="utf-8")

    if "retryHint" in text:
        print("文案已存在，跳过")
        return 0

    for lang, items in NEW_TEXTS.items():
        # 定位该语言块的结尾 "    }," —— 取该语言块内最后一个键的位置
        marker = f'"{lang}": {{'
        start = text.index(marker)
        # 找到该块的闭合：下一个 "\n    },\n" 或 "\n    }\n"
        end = text.index("\n    }", start)
        block = text[start:end]
        if "replyReceived" not in block:
            print(f"[warn] {lang} 块结构异常", file=sys.stderr)
            return 1
        # 在 replyReceived 行后插入新键
        lines = block.split("\n")
        new_lines = []
        for line in lines:
            new_lines.append(line)
            if '"replyReceived"' in line:
                indent = " " * 8
                for key, value in items.items():
                    esc = value.replace("\\", "\\\\").replace('"', '\\"')
                    new_lines.append(f'{indent}"{key}": "{esc}",')
        text = text[:start] + "\n".join(new_lines) + text[end:]

    path.write_text(text, encoding="utf-8")
    print("已写入", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
