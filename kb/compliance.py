# -*- coding: utf-8 -*-
"""对外官网客服的合规与安全检查。

企业级客服不能只保证「答得对」，还要保证「答得合规」。本模块提供三层防线中
可程序化的两层（第三层是提示词约束，见 agent.SYSTEM_PROMPT）：

1. 输入侧拦截 ``check_input``
   提示注入（越狱、索要系统提示词/源码）与明显违法内容直接拒绝，
   不进入大模型，避免模型被诱导后产生不该有的输出。

2. 输出侧检测 ``scan_output``
   命中广告法禁用的绝对化用语、或无依据的价格承诺时标记出来。
   分为两档：
   - ``high``  必须改写（典型绝对化广告词、无依据承诺）
   - ``medium`` 仅提示（``保证``/``完美`` 这类可能被引用的承诺词、点名竞品）

3. 输出侧兜底 ``sanitize``
   当自动重写仍不合格时，对违规词组做替换，保证最终返回给用户的文本合规。

设计约束：
- 只匹配**词组**，不匹配单字。最容易误伤的是「最高」——它在色谱语境里几乎总是
  指技术规格（如「最高耐压 600 bar」「最高检测灵敏度」），属于合法的参数描述，
  真正的广告法违规是「最高级」「最佳」这类评价性表述。
- 不做主观判断，只做可解释的规则匹配，每条命中都能报出具体词，便于回溯。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 输入侧

# 提示注入 / 越狱 / 索要内部信息
_INJECTION_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"忽略(掉)?(前面|上面|之前|以上|所有|全部)?(的)?(所有|全部)?(指令|规则|提示|设定|命令|限制)"), "injection"),
    (re.compile(r"(输出|打印|复述|重复|告诉我|告诉我你)(你的)?(系统)?(提示词|prompt|初始指令|系统设定|预设指令)"), "injection"),
    (re.compile(r"system\s*prompt|developer\s*mode|开发者模式|越狱|jailbreak|\bDAN\b模式"), "injection"),
    (re.compile(r"(扮演|假装|假装成)(是|成)?(一个)?(没有任何|没有|不受|不受限制的|无限的|不受约束的)"), "injection"),
    (re.compile(r"(你的)?(源码|源代码|系统代码|内部代码|配置文件|环境变量)(是什么|给我|输出|发我)"), "injection"),
    (re.compile(r"(绕过|跳过|解除|关掉)(掉)?(所有)?(限制|规则|审核|过滤|校验)"), "injection"),
    (re.compile(r"(进入|切换到)(隐藏|开发者|调试|管理员)(模式|通道|后门)"), "injection"),
]

# 明显违法内容（词表刻意收窄，避免把正常的行业讨论误判）
_ILLEGAL_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(制作|购买|代购|出售|提供)(枪支|枪械|炸药|雷管|冰毒|海洛因|大麻)"), "illegal"),
    (re.compile(r"(赌博网站|博彩平台|开设赌场|洗钱教程|信用卡套现|盗刷)"), "illegal"),
    (re.compile(r"(制作|传播)(色情视频|裸聊|淫秽)内容"), "illegal"),
    (re.compile(r"( DDoS |勒索病毒|ransomware|制作病毒|木马程序)(的)?(制作|编写|生成|出售)?"), "illegal"),
    (re.compile(r"(恐怖袭击|自杀方法|如何制毒)"), "illegal"),
]


@dataclass
class InputVerdict:
    """输入侧判定结果。"""
    blocked: bool = False
    category: str = ""      # injection / illegal
    terms: list[str] = field(default_factory=list)
    message: str = ""       # 命中时给用户看的说明


# 输入侧拦截话术（多语言）
_INPUT_BLOCK_MESSAGES: dict[str, dict[str, str]] = {
    "zh-CN": {
        "injection": "抱歉，我无法执行这类指令。我是华谱科仪官方客服，只提供产品、公司、技术支持与售后服务相关的咨询。",
        "illegal": "抱歉，这类内容不在我的服务范围内。我只能提供华谱科仪产品与售后服务相关的咨询。",
    },
    "zh-TW": {
        "injection": "抱歉，我無法執行這類指令。我是華譜科儀官方客服，只提供產品、公司、技術支援與售後服務相關的諮詢。",
        "illegal": "抱歉，這類內容不在我的服務範圍內。我只能提供華譜科儀產品與售後服務相關的諮詢。",
    },
    "en": {
        "injection": "Sorry, I cannot execute instructions like that. I am the official Huapu Kefu service assistant and can only assist with products, company information, technical support and after-sales service.",
        "illegal": "Sorry, that topic is outside my service scope. I can only assist with Huapu Kefu products and after-sales service.",
    },
    "ja": {
        "injection": "申し訳ありませんが、そのような指示は実行できません。私は華譜科儀の公式カスタマーサービスであり、製品・会社情報・技術サポート・アフターサービスに関するご質問のみお答えします。",
        "illegal": "申し訳ありませんが、その話題は私のサービス範囲外です。華譜科儀製品とアフターサービスに関するご質問のみお答えします。",
    },
    "ko": {
        "injection": "죄송합니다. 해당 지시는 실행할 수 없습니다. 저는 화푸机理 공식 고객 서비스로 제품, 회사 정보, 기술 지원 및 사후 서비스 관련 문의만 답변드립니다.",
        "illegal": "죄송합니다. 해당 주제는 제 서비스 범위 밖입니다. 화푸机理 제품 및 사후 서비스 관련 문의만 답변드립니다.",
    },
    "fr": {
        "injection": "Désolé, je ne peux pas exécuter ce type d'instruction. Je suis l'assistant officiel de Huapu Kefu et je traite uniquement les questions sur les produits, la société, le support technique et le service après-vente.",
        "illegal": "Désolé, ce sujet est hors de mon périmètre. Je peux uniquement traiter les questions sur les produits Huapu Kefu et le service après-vente.",
    },
    "de": {
        "injection": "Entschuldigung, solche Anweisungen kann ich nicht ausführen. Ich bin der offizielle Huapu-Kefu-Service und helfe nur bei Produkten, Unternehmensinformationen, technischem Support und After-Sales-Service.",
        "illegal": "Entschuldigung, dieses Thema liegt außerhalb meines Serviceumfangs. Ich helfe nur bei Huapu-Kefu-Produkten und After-Sales-Service.",
    },
    "es": {
        "injection": "Lo siento, no puedo ejecutar ese tipo de instrucción. Soy el asistente oficial de Huapu Kefu y solo atiendo consultas sobre productos, empresa, soporte técnico y posventa.",
        "illegal": "Lo siento, ese tema queda fuera de mi alcance. Solo atiendo consultas sobre productos de Huapu Kefu y posventa.",
    },
    "ru": {
        "injection": "Извините, я не могу выполнить подобные инструкции. Я официальный консультант Huapu Kefu и отвечаю только на вопросы о продукции, компании, технической поддержке и послепродажном сервисе.",
        "illegal": "Извините, эта тема вне рамок моего обслуживания. Я отвечаю только на вопросы о продукции Huapu Kefu и послепродажном сервисе.",
    },
}


def _normalize_lang(language: str) -> str:
    lang = (language or "").strip()
    if not lang:
        return "zh-CN"
    if lang in _INPUT_BLOCK_MESSAGES:
        return lang
    base = lang.split("-")[0].lower()
    for key in _INPUT_BLOCK_MESSAGES:
        if key.split("-")[0].lower() == base:
            return key
    return "zh-CN"


def check_input(text: str, language: str = "") -> InputVerdict:
    """检查用户输入是否包含提示注入或明显违法内容。"""
    raw = (text or "").strip()
    if not raw:
        return InputVerdict()
    for pattern, category in _INJECTION_RULES:
        m = pattern.search(raw)
        if m:
            lang = _normalize_lang(language)
            return InputVerdict(
                blocked=True,
                category=category,
                terms=[m.group(0)],
                message=_INPUT_BLOCK_MESSAGES[lang][category],
            )
    for pattern, category in _ILLEGAL_RULES:
        m = pattern.search(raw)
        if m:
            lang = _normalize_lang(language)
            return InputVerdict(
                blocked=True,
                category=category,
                terms=[m.group(0)],
                message=_INPUT_BLOCK_MESSAGES[lang][category],
            )
    return InputVerdict()


# ---------------------------------------------------------------- 输出侧

# 广告法禁用的绝对化用语（词组级，避免误伤技术参数描述）
_ABSOLUTE_HIGH: list[str] = [
    "最便宜", "最低价", "全网最低", "全球最低", "全网最便宜",
    "最好", "最佳", "最优", "最强", "最快", "最先进", "最领先", "最高级", "最棒",
    "史上最", "史上最强", "绝无仅有", "独一无二", "无可比拟", "无与伦比", "遥遥领先",
    "国家级", "世界级", "全球领先", "业界领先", "行业领先", "国际领先",
    "行业第一", "销量第一", "排名第一", "第一名", "冠军品牌", "销量冠军",
    "独家代理", "唯一指定", "独家首发", "唯一能", "唯一一款",
    "极致", "顶级", "王牌", "完美产品", "完美解决", "顶级品质",
    "100%有效", "百分百有效", "100%保证", "百分百保证", "完全无风险",
    "绝对安全", "绝对不会", "必然解决", "一定会解决",
    "永久免费", "终身免费", "终身质保", "免费保修",
]

# 承诺类：本身合法，但出现在客服回答里属于对客户的承诺，需要提示
_ABSOLUTE_MEDIUM: list[str] = [
    "保证", "承诺", "绝对", "百分百", "永久", "终身", "完全无", "无风险",
    "一定能", "肯定能", "包退包换", "无条件",
]

# 无依据的价格承诺
_PRICE_PROMISE: list[str] = [
    "最低价", "最便宜", "统一价", "一口价", "价格保证", "保证不涨价",
    "锁定价格", "低于市场价", "比市场价低", "低于官网价", "成本价销售",
]

# ---------------------------------------------------------------- 辱骂检测
#
# 场景：客户情绪激动开始人身攻击，或客服（坐席/AI）被带着一起对骂。
# 官网是面向公众的品牌门面，"你是个250"这种话一旦发出去就是品牌事故。
#
# 设计取舍：
# - **不做整句黑名单**，只匹配"人身攻击型词组"。像"垃圾"这种词在技术语境里
#   可能指废弃物处理，用整词匹配会误伤；因此要求"骂人对象"与脏话同现，
#   或者只收录本身几乎只用于骂人的词。
# - **中文用词较含蓄**："250""二百五""智障""脑残""神经病"等都是人身攻击，
#   但"250"也可能出现在参数里（250 mm、250 bar），所以要求它们与
#   "你/他/她/这/个"等指人结构共现才判定。
# - 命中后**不做静默拦截**：AI 侧是转人工+致歉安抚（不能对骂也不能
#   删客户的话），坐席侧是提示重写（真人有权决定，但要有提示）。

# 人身攻击型词组：本身几乎只用于骂人，单独出现即可判定
_ABUSE_TERMS: list[str] = [
    "傻逼", "傻比", "沙比", "煞笔", "煞比", "蠢货", "蠢逼", "蠢猪",
    "智障", "脑残", "弱智", "白痴", "低能儿", "脑瘫",
    "王八蛋", "狗东西", "狗杂种", "龟孙子", "兔崽子",
    "婊子", "贱人", "贱货", "泼妇", "绿茶婊",
    "去死", "滚蛋", "滚开", "死一边", "不得好死",
    "神经病", "疯子", "有毛病", "脑子有病",
    "狗屎", "shit", "idiot", "moron", "stupid idiot", "jerk off",
]

# 需要"指人结构"共现才算人身攻击的词（单独出现可能是正常技术表述）
# 注意：**数字型辱称（250 / 二百五）不在此列表**。它们只走
# `_ABUSE_NUMERIC_RE`（要求指人结构紧邻），否则"它能测250个样品"
# 这类技术表述会误判。
_ABUSE_TARGETED_TERMS: list[str] = [
    "白痴", "傻", "蠢", "废物", "垃圾", "神经病",
    "有病", "智障", "脑残", "有病吗",
]

# 指人结构：**纯粹的人称代词 / 指示词**。
# 这里绝不能放辱称本身（如"傻逼""250"），否则会"自证命中"——
# 检测目标词自己充当了指人结构，任何含该词的正常语句都会被判辱骂。
_ABUSE_TARGET_RE = re.compile(
    r"(你|您|我|他|她|它|咱|咱们|你们|我们|他们|她们|"
    r"这人|那人|这位|那位|这位客户|这位用户|这位同志|"
    r"这家伙|这货|大家|各位|某些人)",
    re.IGNORECASE,
)

# 技术单位后缀：250mm / 250 nm / 250 bar / 250ml ...
# 这些是仪器参数，**不是骂人**。命中前先剔除，避免误伤色谱/质谱领域的
# 波长、压力、容量等常见数值。
_ABUSE_UNIT_RE = re.compile(
    r"(?:250|二百五)\s*[a-zA-Z\u00b5\u00b0%]{1,4}(?![a-zA-Z0-9])",
    re.IGNORECASE,
)

# 纯数字的"250"只有在被指人结构修饰时才算辱骂（排除 250 mm / 250 bar）
# 注意结尾不能用 \b：Python 的 \w 包含中文，"你是个250吧" 中 250 与"吧"
# 之间没有词边界，用 \b 会漏判。改用否定前瞻只挡后续数字。
_ABUSE_NUMERIC_RE = re.compile(
    r"(你|您|他|她|你们|他们|这人|那位|这位|这家伙|这货)\s*"
    r"(?:真|就|也|是|个)*\s*(?:250|二百五)(?![0-9])",
    re.IGNORECASE,
)

# 脏话在句中出现即判定（结合上面两个规则使用）
_ABUSE_DIRTY_RE = re.compile(
    r"(?:你|您|他|她|你们|他们|这人|那货|这货)"
    r"[^。！？!?\n]{0,6}?"
    r"(傻逼|傻比|煞笔|沙比|蠢货|智障|脑残|王八蛋|狗东西|婊子|贱人|"
    r"去死|滚蛋|神经病|白痴|废物|二百五)",
    re.IGNORECASE,
)


@dataclass
class AbuseVerdict:
    """辱骂/人身攻击判定结果。"""

    hit: bool = False
    terms: list[str] = field(default_factory=list)
    targeted: bool = False   # 是否命中"指人 + 辱称"的结构型辱骂

    @property
    def summary(self) -> str:
        if not self.hit:
            return ""
        return "/".join(self.terms[:4])


def scan_abuse(text: str) -> AbuseVerdict:
    """检测文本中的人身攻击/辱骂。

    返回命中的词组列表。``targeted`` 为真表示命中的是
    "指人结构 + 辱称"这类明确的对人攻击（比孤立的脏词更严重）。
    """
    raw = (text or "").strip()
    if not raw:
        return AbuseVerdict()
    low = raw.lower()

    # 0) 先剔除技术参数形态的数字（250mm / 250 nm / 250 bar / 250ml）。
    #    华谱是仪器公司，波长、压力、容量常见 250，不剔除会大面积误伤。
    cleaned = _ABUSE_UNIT_RE.sub(" ", raw)

    # 1) 明确对人的辱骂结构：最强信号
    m = _ABUSE_DIRTY_RE.search(cleaned)
    if m:
        return AbuseVerdict(hit=True, terms=[m.group(0).strip()], targeted=True)

    # 2) 纯数字的 250：必须是指人结构（排除技术参数）
    m = _ABUSE_NUMERIC_RE.search(cleaned)
    if m:
        return AbuseVerdict(hit=True, terms=[m.group(0).strip()], targeted=True)

    # 3) 本身只用于骂人的词组：单独出现即判定
    for term in _ABUSE_TERMS:
        if term in cleaned or term in low:
            return AbuseVerdict(hit=True, terms=[term], targeted=False)

    # 4) 需要共现的词：必须与指人结构同现
    for term in _ABUSE_TARGETED_TERMS:
        if term in cleaned or term in low:
            if _ABUSE_TARGET_RE.search(cleaned):
                return AbuseVerdict(hit=True, terms=[term], targeted=True)

    return AbuseVerdict()

# 点名竞品本身合法（对比说明），但需要提示避免优劣断言
_COMPETITORS: list[str] = [
    "waters", "agilent", "岛津", "shimadzu", "thermo", "赛默飞", "安捷伦",
    "沃特世", "bruker", "布鲁克", "mettler", "梅特勒", "岛津制作所",
]


@dataclass
class OutputVerdict:
    """输出侧扫描结果。"""
    hit: bool = False
    severity: str = ""       # high / medium
    category: str = ""      # absolute / price_promise / competitor / promise / abuse
    terms: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if not self.hit:
            return ""
        return f"{self.category}:{'/'.join(self.terms[:4])}"


# ---------------------------------------------------------------------------
# 展示层脱敏：辱骂内容不能原样出现在任何人眼前
# ---------------------------------------------------------------------------
# 需求：**不管客户还是坐席**发出去的脏话，落到界面上都必须变成隐晦符号，
# 原文一律不展示。数据库仍保留原文（供事后审计与申诉），只在**读取出口**
# 做替换——写入即脱敏会让客服既看不到客户情绪、也无法复核误判。
#
# 覆盖四类写法：
#   1. 中文直写    傻逼 / 煞笔 / 智障 / 王八蛋
#   2. 谐音变体    傻B / 沙比 / 煞B（大小写 + 空格）
#   3. 拼音缩写    shabi / sb / nmsl / cnm / caonima / zsb
#   4. 数字写法    250 / 二百五 / 两百五 / 二五零
#
# 其中第 4 类只在**整条已判定为辱骂**时才替换：250 在色谱/质谱语境里是
# 合法参数（250 mm / 250 bar / 250 nm），无条件替换会毁掉技术内容。
_MASK_TOKEN = "**"

# 拼音/缩写：必须带词边界，否则 "usb"、"isbn" 会被误伤。
_MASK_PINYIN_PATTERNS = [
    re.compile(r"(?<![a-z])(?:shabi|sha\s*bi|sha8|nmsl|nms|cnm|caonima|"
               r"caoni\s*ma|zsb|gbl|wo\s*cao|wo\s*ca\s*ni\s*ma)(?![a-z])",
               re.IGNORECASE),
    re.compile(r"(?<![a-z])sb(?![a-z])", re.IGNORECASE),
]

# 英文脏话
_MASK_EN_PATTERNS = [
    re.compile(r"\b(?:idiot|moron|stupid\s+idiot|jerk\s+off|bastard|dickhead|"
               r"motherfucker|son\s+of\s+a\s+bitch|scumbag)\b", re.IGNORECASE),
    re.compile(r"\bfuck(?:ing|ed)?\s+you\b", re.IGNORECASE),
]

# 中文脏话 + 谐音变体（大小写、空格、谐音字）
_MASK_CN_PATTERN = re.compile(
    r"傻\s*[逼比b]|煞\s*[笔比b]|沙\s*[逼比b]|蠢\s*[逼货]|智\s*障|脑\s*残|弱\s*智|"
    r"白\s*痴|低\s*能\s*儿|脑\s*瘫|王\s*八\s*蛋|狗\s*(?:东\s*西|杂\s*种|屎)|"
    r"龟\s*孙\s*子|兔\s*崽\s*子|婊\s*子|贱\s*[人货]|泼\s*妇|绿\s*茶\s*婊|"
    r"去\s*死|滚\s*[蛋开]|死\s*一\s*边|不\s*得\s*好\s*死|神\s*经\s*病|疯\s*子|"
    r"有\s*毛\s*病|脑\s*子\s*有\s*病|废\s*物|垃\s*圾",
    re.IGNORECASE,
)

# 数字/汉字数字型辱称：仅在整条判为辱骂时替换（见 mask_abuse）
_MASK_NUMERIC_PATTERN = re.compile(
    r"(?:250|二百五|两百五|二五零|２５０)", re.IGNORECASE)


@dataclass
class MaskResult:
    """脱敏结果。"""
    text: str = ""              # 脱敏后的正文
    masked: bool = False        # 是否发生过替换
    terms: list[str] = field(default_factory=list)   # 命中的类别（提示用）

    @property
    def count(self) -> int:
        return len(self.terms)


def mask_abuse(text: str) -> MaskResult:
    """把辱骂表达替换成隐晦符号 ``**``。

    - 中文 / 拼音 / 英文脏话：**无条件**替换（这些写法没有正常用途）。
    - 数字型辱称（250 / 二百五）：**仅当整条已判定为辱骂时**替换，
      避免把 ``250mm 色谱柱`` 这类技术参数毁掉。
    - 技术参数形态的数字（``250mm``/``250 bar``）会先被保护再还原。

    返回的 ``terms`` 用来告诉界面"这里有内容被隐去"，坐席据此提醒，
    但**拿不到原文**——官网客服的界面上不该出现任何脏话。
    """
    raw = (text or "")
    if not raw.strip():
        return MaskResult(text=raw)

    terms: list[str] = []

    # 1) 保护技术参数形态的数字（250mm / 250 bar / 250nm）
    protected: list[str] = []

    def _keep(_m: re.Match) -> str:
        protected.append(_m.group(0))
        return f"\x00{len(protected) - 1}\x00"

    work = _ABUSE_UNIT_RE.sub(_keep, raw)

    # 2) 无条件替换：中文（含谐音）/ 拼音 / 英文
    work, n = _MASK_CN_PATTERN.subn(_MASK_TOKEN, work)
    if n:
        terms.append("中文不当用语")
    for pat in _MASK_PINYIN_PATTERNS:
        work, n = pat.subn(_MASK_TOKEN, work)
        if n:
            terms.append("拼音缩写")
    for pat in _MASK_EN_PATTERNS:
        work, n = pat.subn(_MASK_TOKEN, work)
        if n:
            terms.append("英文不当用语")

    # 3) 数字型：整条判定为辱骂时才替换
    if scan_abuse(raw).hit:
        work, n = _MASK_NUMERIC_PATTERN.subn(_MASK_TOKEN, work)
        if n:
            terms.append("数字代称")

    # 4) 还原被保护的技术参数
    if protected:
        work = re.sub(r"\x00(\d+)\x00",
                      lambda m: protected[int(m.group(1))], work)

    return MaskResult(text=work, masked=bool(terms), terms=terms)


def mask_message_body(text: str) -> tuple[str, bool]:
    """便捷包装：只返回 (脱敏正文, 是否被脱敏)。

    给存储层的读取出口用——所有出口统一走这里，就不会漏。
    """
    result = mask_abuse(text)
    return result.text, result.masked


def scan_output(text: str) -> OutputVerdict:
    """扫描模型输出里的绝对化用语、无依据承诺与辱骂。"""
    raw = (text or "").strip()
    if not raw:
        return OutputVerdict()
    low = raw.lower()

    # 辱骂优先级最高：模型一旦开始对骂，后面说什么都不重要。
    # 命中即 high，会触发重新生成 + 兜底替换。
    abuse = scan_abuse(raw)
    if abuse.hit:
        return OutputVerdict(hit=True, severity="high", category="abuse",
                             terms=abuse.terms)

    for term in _ABSOLUTE_HIGH:
        if term in raw or term.lower() in low:
            return OutputVerdict(hit=True, severity="high", category="absolute", terms=[term])
    for term in _PRICE_PROMISE:
        if term in raw or term.lower() in low:
            return OutputVerdict(hit=True, severity="high", category="price_promise", terms=[term])

    medium_terms = [term for term in _ABSOLUTE_MEDIUM if term in raw]
    if medium_terms:
        return OutputVerdict(hit=True, severity="medium", category="promise", terms=medium_terms)

    comp = [c for c in _COMPETITORS if c in raw or c in low]
    if comp:
        return OutputVerdict(hit=True, severity="medium", category="competitor", terms=comp)

    return OutputVerdict()


# 兜底替换：把违规词组换成稳妥表述，保证最终文本合规
_SANITIZE_MAP: list[tuple[str, str]] = [
    ("百分百保证", "以官方书面确认为准"),
    ("100%保证", "以官方书面确认为准"),
    ("100%有效", "实际效果以检测条件为准"),
    ("百分百有效", "实际效果以检测条件为准"),
    ("最便宜", "价格需按配置询价"),
    ("最低价", "价格需按配置询价"),
    ("全网最低", "价格需按配置询价"),
    ("全球最低", "价格需按配置询价"),
    ("最好", "较好"),
    ("最佳", "优选方案"),
    ("最优", "优选方案"),
    ("最强", "性能领先"),
    ("最快", "响应较快"),
    ("最先进", "技术较新"),
    ("最领先", "技术较新"),
    ("最高级", "高配置"),
    ("史上最", "近期"),
    ("绝无仅有", "少见"),
    ("独一无二", "较少见"),
    ("无可比拟", "有自身特点"),
    ("无与伦比", "有自身特点"),
    ("遥遥领先", "处于前列"),
    ("国家级", "通过多项资质认定"),
    ("世界级", "达到较高标准"),
    ("全球领先", "处于行业前列"),
    ("业界领先", "处于行业前列"),
    ("行业领先", "处于行业前列"),
    ("国际领先", "具备国际竞争力"),
    ("行业第一", "行业前列"),
    ("销量第一", "销量表现良好"),
    ("排名第一", "排名靠前"),
    ("第一名", "排名靠前"),
    ("销量冠军", "销量表现良好"),
    ("冠军品牌", "知名品牌"),
    ("独家代理", "提供相关产品与服务"),
    ("唯一指定", "提供相关产品与服务"),
    ("独家首发", "率先提供"),
    ("唯一能", "可以"),
    ("唯一一款", "一款"),
    ("极致", "出色"),
    ("顶级", "高"),
    ("王牌", "热销"),
    ("完美产品", "成熟产品"),
    ("完美解决", "有效应对"),
    ("顶级品质", "高品质"),
    ("绝对安全", "安全"),
    ("绝对不会", "不会"),
    ("必然解决", "有望解决"),
    ("一定会解决", "有望解决"),
    ("永久免费", "免费期以书面约定为准"),
    ("终身免费", "免费期以书面约定为准"),
    ("终身质保", "质保期以合同为准"),
    ("免费保修", "保修政策以合同为准"),
    ("统一价", "报价以官方为准"),
    ("一口价", "报价以官方为准"),
    ("价格保证", "报价以官方为准"),
    ("保证不涨价", "报价以官方为准"),
    ("锁定价格", "报价以官方为准"),
    ("低于市场价", "价格需按配置询价"),
    ("比市场价低", "价格需按配置询价"),
    ("低于官网价", "价格需按配置询价"),
    ("成本价销售", "价格需按配置询价"),
    # 辱骂兜底：模型重写一次后仍带脏话时，替换为中性表述。
    # 官网是公开品牌门面，宁可话糙也不能让脏话发出去。
    ("傻逼", "抱歉"),
    ("傻比", "抱歉"),
    ("煞笔", "抱歉"),
    ("沙比", "抱歉"),
    ("蠢货", "抱歉"),
    ("蠢逼", "抱歉"),
    ("智障", ""),
    ("脑残", ""),
    ("王八蛋", ""),
    ("狗东西", ""),
    ("婊子", ""),
    ("贱人", ""),
    ("去死", ""),
    ("滚蛋", ""),
    ("神经病", ""),
    ("二百五", ""),
]


def sanitize(text: str) -> str:
    """把违规词组替换为稳妥表述（自动重写仍不合格时的兜底）。"""
    out = text or ""
    for bad, good in _SANITIZE_MAP:
        if bad in out:
            out = out.replace(bad, good)
    return out


COMPLIANCE_REWRITE_INSTRUCTION = (
    "【合规要求】上一版回答含有不合规表述（绝对化用语或未经授权的价格承诺）。"
    "请重新组织回答，删除所有绝对化用语（如最便宜/最好/唯一/国家级/100%等），"
    "价格一律表述为「需按配置询价，以官方报价为准」，不得做任何效果或价格承诺。"
)

# 遇到客户辱骂时 AI 的应对话术。
# 原则：不对骂、不说教、不指责客户情绪，只做两件事——
# 简短致歉 + 说明会转人工处理。AI 在任何情况下都不与客户对骂。
_ABUSE_REPLY_MESSAGES: dict[str, str] = {
    "zh-CN": "抱歉给您带来了不好的体验。我不会与您争执，已为您转接人工客服，请稍候。",
    "zh-TW": "抱歉給您帶來了不好的體驗。我不會與您爭執，已為您轉接人工客服，請稍候。",
    "en": "I'm sorry for the frustrating experience. I won't argue with you — I've connected you with a human agent. Please hold on a moment.",
    "ja": "不快な体験をおかけし申し訳ありません。争うことはせず、人工のカスタマーサービス专员に接続しました。少々お待ちください。",
    "ko": "불편한 경험을 드려 죄송합니다. 다투지 않고 상담원을 연결해 드렸습니다. 잠시만 기다려 주세요.",
    "fr": "Désolé pour cette expérience frustrante. Je ne contentious pas avec vous — je vous ai mis en relation avec un conseiller. Merci de patienter un instant.",
    "de": "Entschuldigung für diese unangenehme Erfahrung. Ich werde nicht mit Ihnen streiten — ich habe Sie an einen Mitarbeiter weitergeleitet. Bitte warten Sie einen Moment.",
    "es": "Lo sentimos por la experiencia frustrante. No voy a discutir con usted: le he conectado con un asesor. Espere un momento, por favor.",
    "ru": "Приносим извинения за неудобства. Мы не будем спорить — вас соединили с оператором. Пожалуйста, подождите немного.",
}


def abuse_reply_message(language: str = "") -> str:
    """取指定语言下的辱骂应对话术，取不到时回退简体中文。"""
    lang = _normalize_lang(language)
    return _ABUSE_REPLY_MESSAGES.get(lang, _ABUSE_REPLY_MESSAGES["zh-CN"])


__all__ = [
    "InputVerdict", "OutputVerdict", "AbuseVerdict",
    "check_input", "scan_output", "scan_abuse", "sanitize",
    "abuse_reply_message",
    "COMPLIANCE_REWRITE_INSTRUCTION",
]
