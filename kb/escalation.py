# -*- coding: utf-8 -*-
"""会话内转人工意图识别。

背景
----
企业客服的真实链路不是「用户点一个按钮、填一张表」，而是用户在对话里
反复说「转人工」「找客服」「要真人」。这里把自然语言里的转人工诉求
识别出来，交给上层做**升级计数**：

- 第 1 次、第 2 次表达转人工诉求：仍然由机器客服继续回答（附引导语）
- 第 3 次表达转人工诉求：才真正建单，转到人工坐席

实现方式
--------
纯规则匹配，不调用大模型。原因有三：
1. 大模型调用有额度与延迟，不适合放在每条消息的关键路径上；
2. 「转人工」是高频固定短语，规则命中率高且可解释；
3. 规则可以给出**可读的命中原因**，写进工单记录，便于管理员追溯。

识别分两级：
- **强模式**：单独出现即命中（转人工、人工客服、真人客服…）
- **弱模式**：动词 + 对象组合（转接工程师、联系售后…），并排除
  「客服电话是多少」这类反向用法，避免把正常咨询误判成转人工。
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- 中文

# 强模式：单独出现即判定为转人工诉求
_ZH_STRONG = [
    "转人工", "转接人工", "人工客服", "人工坐席", "人工服务", "人工咨询",
    "真人客服", "真人服务", "真人咨询", "找真人", "要真人", "叫真人",
    "接人工", "找人工", "要人工", "叫人工", "换人工", "请人工",
    "接客服", "找客服", "要客服", "叫客服", "换客服", "请客服",
    "接工程师", "找工程师", "要工程师", "叫工程师",
    "接售后", "找售后", "要售后",
    "人工接待", "人工解答", "找个人", "要个人",
]

# 繁体：与简体共用同一套判定逻辑
_ZH_STRONG_TW = [
    "轉人工", "轉接人工", "轉給人工", "人工客服", "人工坐席", "人工服務", "人工諮詢",
    "真人客服", "真人服務", "真人諮詢", "找真人", "要真人", "叫真人",
    "接人工", "找人工", "要人工", "叫人工", "換人工", "請人工",
    "接客服", "找客服", "要客服", "叫客服", "換客服", "請客服",
    "接工程師", "找工程師", "要工程師", "叫工程師",
    "接售後", "找售後", "要售後",
    "人工接待", "人工解答", "找個人", "要個人",
]

# 弱模式：动词 + 对象，中间允许少量字符
_ZH_WEAK = re.compile(
    r"(转|接|找|要|叫|换|请|联系|安排|派|叫来|安排一下|找个人)"
    r".{0,4}(客服|工程师|人工|真人|坐席|顾问|售后|老师|个人)"
)

# 排除词：命中这些说明用户其实在问客服的联系方式/时间，而不是要转人工
_ZH_EXCLUDE = [
    "电话", "号码", "热线", "官网", "地址", "邮箱", "微信", "在哪",
    "几点", "时间", "上班", "营业", "怎么联系", "如何联系", "客服电话",
    "联系方式", "联络方式", "联系方法",
]


# ---------------------------------------------------------------- 其他语言

# 每种语言的强模式短语（小写匹配）
_STRONG_PHRASES: dict[str, list[str]] = {
    "en": [
        "human agent", "real person", "live agent", "talk to a person",
        "speak to a person", "transfer me", "escalate", "human support",
        "customer service representative", "live representative",
    ],
    "ja": [
        "オペレーター", "有人対応", "人間に対応", "直接話",
        "誰か対応", "担当者に",
    ],
    "ko": [
        "상담원", "실제 사람", "사람과 통화", "상담팀", "담당자",
    ],
    "fr": [
        "vrai personne", "conseiller", "parler à un humain", "humain",
        "transférer", "service client humain",
    ],
    "de": [
        "echte person", "mitarbeiter", "berater", "mit einem menschen",
        "weiterverbinden", "menschliche",
    ],
    "es": [
        "persona real", "humano", "asesor", "hablar con una persona",
        "transferir", "agente humano",
    ],
    "ru": [
        "живого человека", "оператор", "менеджер", "перевести",
        "человека", "специалиста",
    ],
}

# 每种语言的弱模式（动词 + 对象）
_WEAK_PATTERNS: dict[str, re.Pattern] = {
    "en": re.compile(
        r"(get|want|talk|speak|connect|transfer|escalate|put me through|"
        r"reach|arrange|switch)"
        r".{0,24}(human|agent|person|representative|advisor|operator|"
        r"consultant|specialist)", re.I),
    "ja": re.compile(
        r"(つないで|つない|代わって|交換|繋が|直接把話|人間|誰か|担当者)"
        r".{0,10}(人間|人|オペレーター|担当者|スタッフ)", re.I),
    "ko": re.compile(
        r"(연결|통화|옮겨|바꿔|연결해|상담)"
        r".{0,12}(사람|상담원|담당자|직원)", re.I),
    "fr": re.compile(
        r"(parler|transférer|mettre|joindre|connecter|obtenir)"
        r".{0,24}(humain|personne|conseiller|agent|opérateur)", re.I),
    "de": re.compile(
        r"(verbinden|weiterleiten|durchstellen|sprechen|mit|überweisen)"
        r".{0,24}(mensch|person|berater|mitarbeiter|sachbearbeiter)", re.I),
    "es": re.compile(
        r"(hablar|transferir|conectar|pasar|poner)"
        r".{0,24}(persona|humano|asesor|agente|operador)", re.I),
    "ru": re.compile(
        r"(перевести|соединить|поговорить|дать|позвонить)"
        r".{0,24}(человек|оператор|менеджер|специалист|консультант)", re.I),
}

# 每种语言的排除词
_EXCLUDE_WORDS: dict[str, list[str]] = {
    "en": ["number", "phone", "email", "address", "website", "hours",
           "how to contact", "contact info"],
    "ja": ["電話番号", "メール", "住所", "営業時間", "連絡先"],
    "ko": ["전화번호", "이메일", "주소", "운영시간", "연락처"],
    "fr": ["numéro", "téléphone", "email", "adresse", "horaires", "site web"],
    "de": ["nummer", "telefon", "e-mail", "adresse", "öffnungszeiten", "website"],
    "es": ["número", "teléfono", "correo", "dirección", "horario", "web"],
    "ru": ["номер", "телефон", "почта", "адрес", "часы", "сайт"],
}

def _normalize_lang(language: str) -> str:
    """把界面语言码归一到 base 形式（zh / en / ja …）。

    注意这里只取 base：「zh-CN」与「zh-TW」的中文词表相同，
    都走 _detect_zh 分支。繁体判断另外用 _is_traditional 处理。
    """
    lang = (language or "").strip().lower()
    if not lang:
        return "zh"
    return lang.split("-")[0].lower()


def _is_traditional(language: str) -> bool:
    """判断是不是繁体中文界面。"""
    lang = (language or "").strip().lower()
    return lang in ("zh-tw", "zh-hant", "zh-hk", "zh-mo")


def detect_handoff_intent(text: str, language: str = "zh-CN") -> str | None:
    """识别文本里的转人工诉求。

    返回命中的意图标签（如 ``zh_translate``、``en_human``），
    未命中返回 ``None``。标签会写进工单的 reason 字段，
    让管理员知道这条工单是用户主动要人工还是低置信兜底。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    base = _normalize_lang(language)

    if base == "zh":
        return _detect_zh(raw, traditional=_is_traditional(language))

    lowered = raw.lower()

    # 强模式
    for phrase in _STRONG_PHRASES.get(base, []):
        if phrase.lower() in lowered:
            return f"{base}_{phrase.split()[0].strip('_')}"

    # 弱模式：命中动词+对象，且不含排除词
    pattern = _WEAK_PATTERNS.get(base)
    if pattern and pattern.search(raw):
        for word in _EXCLUDE_WORDS.get(base, []):
            if word in lowered:
                return None
        return f"{base}_request"

    return None


def _detect_zh(text: str, traditional: bool = False) -> str | None:
    """中文转人工意图。

    ``traditional=True`` 时使用繁体词表（zh-TW）。
    排除规则统一为「整句含联系方式类词汇即不算转人工诉求」，
    因为「你们人工客服的联系方式」这类句子里，
    「人工客服」出现在联系方式前面，位置判断会漏掉。
    """
    lowered = text.lower()
    strong = _ZH_STRONG_TW if traditional else _ZH_STRONG

    # 强模式优先。繁体界面下简体词（人工客服、真人客服）同样能命中，
    # 所以繁体时两套词表都扫一遍。
    for phrase in strong:
        if phrase in text:
            # 「你们人工客服的联系方式」这类是在问客服信息，不是要求转人工
            if _zh_asks_contact(text, lowered):
                continue
            return f"zh_{_slug(phrase)}"
    if traditional:
        for phrase in _ZH_STRONG:
            if phrase in text:
                if _zh_asks_contact(text, lowered):
                    continue
                return f"zh_{_slug(phrase)}"

    # 弱模式
    match = _ZH_WEAK.search(text)
    if match:
        if _zh_asks_contact(text, lowered):
            return None
        return f"zh_{_slug(match.group(0))}"

    return None


def _zh_asks_contact(text: str, lowered: str) -> bool:
    """整句是否在询问客服的联系方式/服务时间。

    「你们人工客服的联系方式」里，转人工短语出现在联系方式之前，
    只看短语后缀会漏判，所以按整句判断。
    """
    for word in _ZH_EXCLUDE:
        if word in lowered:
            # 「客服电话」本身已经被当成转人工短语，这里要排除的是
            # 「联系方式/几点上班」这类明显的问询语境
            if word in ("电话", "号码", "热线"):
                # 只有当句子里还出现「多少/是什么/在哪/几」时才算问号码
                if any(q in text for q in ("多少", "是什么", "在哪", "几号", "哪个")):
                    return True
                continue
            return True
    return False


def _slug(phrase: str) -> str:
    """把中文短语转成可读的 ASCII 标签（存进 reason 字段便于排查）。"""
    mapping = {
        "转人工": "transfer", "人工客服": "human_service", "人工坐席": "human_service",
        "人工服务": "human_service", "人工咨询": "human_service", "人工接待": "human_service",
        "人工解答": "human_service", "真人客服": "real_person", "真人服务": "real_person",
        "真人咨询": "real_person", "接客服": "request_human", "找客服": "request_human",
        "要客服": "request_human", "叫客服": "request_human", "换客服": "request_human",
        "请客服": "request_human", "接工程师": "request_human", "找工程师": "request_human",
        "要工程师": "request_human", "叫工程师": "request_human", "接售后": "request_human",
        "找售后": "request_human", "要售后": "request_human", "接人工": "transfer",
        "找人工": "transfer", "要人工": "transfer", "叫人工": "transfer",
        "换人工": "transfer", "请人工": "transfer", "找真人": "real_person",
        "要真人": "real_person", "叫真人": "real_person", "找个人": "request_human",
        "要个人": "request_human",
        # 繁体
        "轉人工": "transfer", "轉接人工": "transfer", "人工服務": "human_service",
        "人工諮詢": "human_service", "真人服務": "real_person", "真人諮詢": "real_person",
        "接工程師": "request_human", "找工程師": "request_human", "要工程師": "request_human",
        "叫工程師": "request_human", "接售後": "request_human", "找售後": "request_human",
        "要售後": "request_human", "換人工": "transfer", "請人工": "transfer",
        "換客服": "request_human", "請客服": "request_human", "找個人": "request_human",
        "要個人": "request_human",
    }
    if phrase in mapping:
        return mapping[phrase]
    # 弱模式命中的是组合片段，取动词部分做标签
    for verb in ("转接", "安排", "联系", "转", "接", "找", "要", "叫", "换", "请"):
        if phrase.startswith(verb):
            return "request_human"
    return "request_human"
