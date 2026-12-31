# -*- coding: utf-8 -*-
"""转人工 / 留资：企业客服必须的兜底闭环。

回答不上来时不能只说一句「不知道」，必须给用户一条能走通的路径：
  1. 低置信拒答 -> 自动在回复里给出转人工入口
  2. 用户随时可点常驻入口主动转人工
  3. 留资写入 MySQL 表 handoff_leads，供人工客服跟进

表结构（MySQL 5.5 兼容，不使用 JSON 类型）：
- handoff_leads      工单主表：谁在等、等什么、优先级、被谁接单、当前状态
- handoff_messages   工单消息表：用户与客服之间的双向对话记录

跨实例实时性
------------
服务同时跑在 8765 / 8766 两个进程里，进程内的 asyncio 队列无法跨进程送达。
因此所有实时推送都基于 MySQL 的增量轮询实现：
- 工单表的 version 列是一个**全局单调递增**的变更序号，每次工单新增或状态
  变更都会取到更大的值，管理员端按 version > last 拉增量
- 消息表的 id 自增，用户端按 id 拉增量
任何实例产生的变更，任意实例都能在 1 秒内看到，不依赖进程内状态。

全局序号由 handoff_seq 单行计数器表提供：用
`UPDATE ... SET v = LAST_INSERT_ID(v + 1)` 的行锁保证跨实例不重号，
比 `SELECT MAX(version)+1` 可靠（后者在并发下会撞号，导致增量漏推）。

写入策略：留资是低频且用户明确等待结果的写操作，直接落库并立即回执；
数据库不可用时降级为内存暂存，绝不让用户看到「提交失败」以外的异常。
"""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime

import aiomysql

from kb.compliance import mask_message_body, scan_abuse
from kb.mysql_config import MySQLConfig


def _mask_row(row: dict) -> dict:
    """给一条工单消息做展示层脱敏。

    脏话原文不落到任何界面；``masked`` 标记告诉界面"这里有内容被隐去"，
    坐席据此给个提示，但拿不到原文。

    ``abusive`` 必须**用原文判定**：脱敏后正文变成"你是个**"，
    再去识别已经认不出来了，情绪标记会跟着失效。
    """
    raw = str(row.get("body") or "")
    body, masked = mask_message_body(raw)
    row["body"] = body
    row["masked"] = masked
    row["abusive"] = bool(scan_abuse(raw).hit)
    return row

# 建库连接重试次数：多实例同时启动会争元数据锁，1213 死锁需要重试
_CONNECT_RETRY = 4

# ---------------------------------------------------------------- 表结构

SCHEMA_LEADS = """
CREATE TABLE IF NOT EXISTS handoff_leads (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id    VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '前端会话标识',
  visitor_id    VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '访客标识',
  user_id       INT NOT NULL DEFAULT 0 COMMENT '登录用户ID，0=未登录',
  user_name     VARCHAR(64) NOT NULL DEFAULT '' COMMENT '发起人昵称',
  contact_name  VARCHAR(64) NOT NULL DEFAULT '' COMMENT '联系人',
  contact_phone VARCHAR(32) NOT NULL DEFAULT '' COMMENT '联系电话',
  contact_email VARCHAR(128) NOT NULL DEFAULT '' COMMENT '联系邮箱',
  question      VARCHAR(500) NOT NULL DEFAULT '' COMMENT '原始问题',
  reason        VARCHAR(64) NOT NULL DEFAULT '' COMMENT '触发原因 low_confidence/manual/compliance',
  priority      INT NOT NULL DEFAULT 0 COMMENT '优先级 0普通 1加急 2VIP，数值越大越先处理',
  source        VARCHAR(32) NOT NULL DEFAULT 'web' COMMENT '来源渠道',
  status        VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT 'pending/handling/closed',
  assigned_to   VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '接单客服账号',
  assigned_name VARCHAR(64) NOT NULL DEFAULT '' COMMENT '接单客服显示名',
  assigned_at   DATETIME NULL COMMENT '接单时间',
  last_reply_at DATETIME NULL COMMENT '最后一次回复时间',
  closed_at     DATETIME NULL COMMENT '关闭时间',
  client_ip     VARCHAR(45) CHARACTER SET ascii NOT NULL DEFAULT '',
  language      VARCHAR(16) NOT NULL DEFAULT 'zh-CN' COMMENT '界面语言',
  version       INT NOT NULL DEFAULT 1 COMMENT '乐观版本号，每次变更自增，供增量拉取',
  created_at    DATETIME NOT NULL,
  updated_at    DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_status (status),
  KEY idx_created (created_at),
  KEY idx_session (session_id),
  KEY idx_user (user_id),
  KEY idx_version (version),
  KEY idx_priority (priority)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_MESSAGES = """
CREATE TABLE IF NOT EXISTS handoff_messages (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  lead_id     BIGINT UNSIGNED NOT NULL COMMENT '所属工单',
  direction   VARCHAR(16) NOT NULL DEFAULT 'agent' COMMENT 'user=用户补充 agent=客服回复 system=系统',
  body        TEXT NOT NULL COMMENT '消息正文',
  sender      VARCHAR(64) NOT NULL DEFAULT '' COMMENT '发送者账号或昵称',
  created_at  DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_lead (lead_id),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

SCHEMA_SEQ = """
CREATE TABLE IF NOT EXISTS handoff_seq (
  id TINYINT UNSIGNED NOT NULL DEFAULT 1,
  v  BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '全局变更序号',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# 会话内转人工升级计数：记录某个会话已经表达过几次转人工诉求。
# 用户在对话里说「转人工」不会立刻建单，先计数；
# 达到阈值（第 3 次）才真正转人工，前两次由机器客服继续回答。
SCHEMA_ESCALATION = """
CREATE TABLE IF NOT EXISTS handoff_escalation (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id    VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '会话标识',
  visitor_id    VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT '' COMMENT '访客标识',
  user_id       INT NOT NULL DEFAULT 0,
  intent_count  INT NOT NULL DEFAULT 0 COMMENT '本会话累计表达转人工诉求的次数',
  last_intent   VARCHAR(64) NOT NULL DEFAULT '' COMMENT '最近一次命中的意图标签',
  last_question VARCHAR(500) NOT NULL DEFAULT '' COMMENT '最近一次表达诉求时的原始提问',
  escalated     TINYINT NOT NULL DEFAULT 0 COMMENT '1=已真正转人工建单',
  lead_id       INT NOT NULL DEFAULT 0 COMMENT '转人工后创建的工单ID',
  language      VARCHAR(16) NOT NULL DEFAULT 'zh-CN',
  created_at    DATETIME NOT NULL,
  updated_at    DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_session (session_id),
  KEY idx_visitor (visitor_id),
  KEY idx_lead (lead_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# 人工服务评价：人工会话结束后用户对本次服务打分
SCHEMA_RATING = """
CREATE TABLE IF NOT EXISTS handoff_rating (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  lead_id    INT NOT NULL COMMENT '被评价的工单',
  user_id    INT NOT NULL DEFAULT 0,
  score      TINYINT NOT NULL DEFAULT 5 COMMENT '1-5 星',
  comment    VARCHAR(500) NOT NULL DEFAULT '' COMMENT '文字评价',
  created_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_lead (lead_id),
  KEY idx_score (score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

INSERT_LEAD_SQL = """
INSERT INTO handoff_leads
  (session_id, visitor_id, user_id, user_name, contact_name, contact_phone,
   contact_email, question, reason, priority, source, status, client_ip,
   language, version, created_at, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

LIST_LEADS_SQL = """
SELECT id, session_id, visitor_id, user_id, user_name, contact_name, contact_phone,
       contact_email, question, reason, priority, source, status, assigned_to,
       assigned_name, assigned_at, last_reply_at, closed_at, client_ip, language,
       version, created_at, updated_at
FROM handoff_leads
ORDER BY id DESC
LIMIT %s OFFSET %s
"""

COUNT_LEADS_SQL = "SELECT COUNT(*) FROM handoff_leads WHERE status = %s"

# 管理员端增量拉取：只取版本号变过的工单
DELTA_LEADS_SQL = """
SELECT id, session_id, visitor_id, user_id, user_name, contact_name, contact_phone,
       contact_email, question, reason, priority, source, status, assigned_to,
       assigned_name, assigned_at, last_reply_at, closed_at, client_ip, language,
       version, created_at, updated_at
FROM handoff_leads
WHERE version > %s
ORDER BY version ASC
LIMIT %s
"""

# 用户端增量拉取：只看自己会话下的工单
DELTA_USER_LEADS_SQL = """
SELECT id, session_id, status, priority, assigned_name, last_reply_at, closed_at,
       version, created_at, updated_at
FROM handoff_leads
WHERE session_id = %s AND version > %s
ORDER BY version ASC
LIMIT %s
"""

# 同上，但按访客（用户）维度：工单跟着人走，用户换会话也要收到状态变化
DELTA_VISITOR_LEADS_SQL = """
SELECT id, session_id, status, priority, assigned_name, last_reply_at, closed_at,
       version, created_at, updated_at
FROM handoff_leads
WHERE visitor_id = %s AND version > %s
ORDER BY version ASC
LIMIT %s
"""

# 排队位置：排在我前面的待处理工单数（同优先级按先来后到）
QUEUE_AHEAD_SQL = """
SELECT COUNT(*) FROM handoff_leads
WHERE status = 'pending'
  AND (priority > %s OR (priority = %s AND id < %s))
"""

QUEUE_TOTAL_SQL = "SELECT COUNT(*) FROM handoff_leads WHERE status = 'pending'"

MAX_VERSION_SQL = "SELECT COALESCE(MAX(version), 0) FROM handoff_leads"

INSERT_MESSAGE_SQL = """
INSERT INTO handoff_messages (lead_id, direction, body, sender, created_at)
VALUES (%s, %s, %s, %s, %s)
"""

LIST_MESSAGES_SQL = """
SELECT id, lead_id, direction, body, sender, created_at
FROM handoff_messages
WHERE lead_id = %s
ORDER BY id ASC
LIMIT %s
"""

DELTA_MESSAGES_SQL = """
SELECT id, lead_id, direction, body, sender, created_at
FROM handoff_messages
WHERE id > %s
ORDER BY id ASC
LIMIT %s
"""

MAX_MESSAGE_ID_SQL = "SELECT COALESCE(MAX(id), 0) FROM handoff_messages"

# 升级计数：原子自增 intent_count，并回传自增后的值。
# 用 ON DUPLICATE KEY UPDATE 保证并发下不丢计数。
ESCALATION_BUMP_SQL = """
INSERT INTO handoff_escalation
  (session_id, visitor_id, user_id, intent_count, last_intent, last_question,
   language, created_at, updated_at)
VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE
  intent_count = intent_count + 1,
  last_intent = VALUES(last_intent),
  last_question = VALUES(last_question),
  language = VALUES(language),
  updated_at = VALUES(updated_at)
"""

ESCALATION_SELECT_SQL = """
SELECT id, session_id, visitor_id, user_id, intent_count, last_intent,
       last_question, escalated, lead_id, language, created_at, updated_at
FROM handoff_escalation
WHERE session_id = %s
"""

ESCALATION_MARK_SQL = """
UPDATE handoff_escalation
SET escalated = 1, lead_id = %s, updated_at = %s
WHERE session_id = %s
"""

# 工单关闭后重置升级状态。
#
# 为什么需要这一步：`escalated=1` 原本是一个"终态"标记，一旦置位就再也不会
# 归零。后果是——用户第一次转人工建成工单 #106，客服关单后，用户在同一会话
# 里再表达转人工诉求时，`_handle_escalation()` 会因为 `escalated=1` 直接
# 早退，既不计数也不建单，用户就永远卡在"机器人答一遍请拨打热线"的死循环里。
#
# 重置后语义变成：升级计数绑定在「一次人工服务周期」上。关单即代表这次
# 服务周期结束，用户可以重新攒够次数再次提交工单。
ESCALATION_RESET_SQL = """
UPDATE handoff_escalation
SET intent_count = 0, escalated = 0, lead_id = 0, updated_at = %s
WHERE session_id = %s
"""

# 同一用户可能在别的会话里也留有升级记录（换设备、换会话），
# 这些记录也要一起重置，否则该用户仍会被旧标记挡住。
ESCALATION_RESET_BY_VISITOR_SQL = """
UPDATE handoff_escalation
SET intent_count = 0, escalated = 0, lead_id = 0, updated_at = %s
WHERE visitor_id = %s
"""

# 评价：一条工单只允许一条评价
RATING_INSERT_SQL = """
INSERT INTO handoff_rating (lead_id, user_id, score, comment, created_at)
VALUES (%s, %s, %s, %s, %s)
"""

RATING_SELECT_SQL = """
SELECT id, lead_id, user_id, score, comment, created_at
FROM handoff_rating
WHERE lead_id = %s
"""

# 批量取评价：工作台列表一次拿全，避免 N+1 查询
RATING_BULK_SQL = """
SELECT id, lead_id, user_id, score, comment, created_at
FROM handoff_rating
WHERE lead_id IN (%s)
"""

RATING_AVG_SQL = """
SELECT COUNT(*), COALESCE(AVG(score), 0) FROM handoff_rating
"""


# ---------------------------------------------------------------- 多语言文案

HANDOFF_TEXTS: dict[str, dict[str, str]] = {
    "zh-CN": {
        "refusal": "这个问题我暂时无法从官网资料中确认准确答案。为避免给您错误信息，建议转接人工工程师核实。您可以点击下方「转人工」留下联系方式，或直接拨打服务热线 400-108-7908。",
        "btn": "转人工",
        "title": "转接人工客服",
        "sub": "留下联系方式，工程师会尽快与您联系",
        "name": "您的称呼",
        "namePh": "怎么称呼您",
        "phone": "联系电话",
        "phonePh": "用于工程师回电",
        "email": "邮箱（选填）",
        "emailPh": "接收书面确认",
        "question": "需要咨询的问题",
        "questionPh": "简单描述您的问题",
        "submit": "提交并转人工",
        "submitting": "提交中…",
        "ok": "已收到，工程师会尽快与您联系。急需处理请直接拨打 400-108-7908。",
        "needContact": "请填写联系电话，方便工程师回电。",
        "fail": "提交失败，请稍后重试或直接拨打服务热线 400-108-7908。",
        "cancel": "取消",
        "hotline": "服务热线 400-108-7908",
        "compliance": "提示：该回复涉及未经确认的表述，请以官方书面确认或工程师答复为准。",
        "queued": "已提交人工请求，当前排在第 {pos} 位，前方还有 {ahead} 位用户等待。",
        "queuedFirst": "已提交人工请求，当前排在第 1 位，客服将优先为您服务。",
        "accepted": "{name} 已接入，正在为您处理。",
        "closed": "本次人工服务已结束，感谢您的咨询。",
        "replyReceived": "人工客服回复",
        "hint": "遇到解决不了的问题？在对话中说明需求即可转接人工客服。",
        "retryHint": "这个问题我先尽力为您解答；如果仍未解决，需要人工工程师协助时请在对话中说明需求。",
        "escalated": "已为您转接人工客服，请稍候，客服会尽快接入并回复您。",
        "escalatedQueued": "已为您转接人工客服，正在排队中，当前是第 {pos} 位，前方还有 {ahead} 位用户等待。客服会按优先级依次处理。",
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
        "refusal": "此問題我暫時無法從官網資料確認準確答案。為避免提供錯誤資訊，建議轉接人工工程師核實。您可以點擊下方「轉人工」留下聯絡方式，或直接撥打服務熱線 400-108-7908。",
        "btn": "轉人工",
        "title": "轉接人工客服",
        "sub": "留下聯絡方式，工程師會盡快與您聯繫",
        "name": "您的稱呼",
        "namePh": "怎麼稱呼您",
        "phone": "聯絡電話",
        "phonePh": "用於工程師回電",
        "email": "信箱（選填）",
        "emailPh": "接收書面確認",
        "question": "需要諮詢的問題",
        "questionPh": "簡單描述您的問題",
        "submit": "提交並轉人工",
        "submitting": "提交中…",
        "ok": "已收到，工程師會盡快與您聯繫。急需處理請直接撥打 400-108-7908。",
        "needContact": "請填寫聯絡電話，方便工程師回電。",
        "fail": "提交失敗，請稍後重試或直接撥打服務熱線 400-108-7908。",
        "cancel": "取消",
        "hotline": "服務熱線 400-108-7908",
        "compliance": "提示：此回覆涉及未經確認的表述，請以官方書面確認或工程師答覆為準。",
        "queued": "已提交人工請求，目前排在第 {pos} 位，前方還有 {ahead} 位使用者等待。",
        "queuedFirst": "已提交人工請求，目前排在第 1 位，客服將優先為您服務。",
        "accepted": "{name} 已接入，正在為您處理。",
        "closed": "本次人工服務已結束，感謝您的諮詢。",
        "replyReceived": "人工客服回覆",
        "hint": "遇到解決不了的問題？在對話中說明需求即可轉接人工客服。",
        "retryHint": "這個問題我先盡力為您解答；若仍未解決，需要人工工程師協助時請在對話中說明需求。",
        "escalated": "已為您轉接人工客服，請稍候，客服會盡快接入並回覆您。",
        "escalatedQueued": "已為您轉接人工客服，正在排隊中，目前是第 {pos} 位，前方還有 {ahead} 位使用者等待。客服會按優先級依次處理。",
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
        "refusal": "I cannot confirm this accurately from the website materials. To avoid giving you incorrect information, I recommend transferring you to an engineer. Click \"Talk to a human\" below to leave your contact details, or call 400-108-7908 directly.",
        "btn": "Talk to a human",
        "title": "Transfer to a human agent",
        "sub": "Leave your contact details and an engineer will get back to you",
        "name": "Your name",
        "namePh": "How should we address you",
        "phone": "Phone number",
        "phonePh": "For the engineer to call back",
        "email": "Email (optional)",
        "emailPh": "To receive written confirmation",
        "question": "Your question",
        "questionPh": "Briefly describe your question",
        "submit": "Submit and transfer",
        "submitting": "Submitting…",
        "ok": "Received. An engineer will contact you as soon as possible. For urgent matters call 400-108-7908.",
        "needContact": "Please provide a phone number so the engineer can call back.",
        "fail": "Submission failed. Please try again later or call 400-108-7908.",
        "cancel": "Cancel",
        "hotline": "Service hotline 400-108-7908",
        "compliance": "Note: this reply contains statements that are not officially confirmed. Please rely on official written confirmation or the engineer's answer.",
        "queued": "Your request has been submitted. You are number {pos} in the queue, with {ahead} user(s) ahead of you.",
        "queuedFirst": "Your request has been submitted. You are next in line — an agent will attend to you shortly.",
        "accepted": "{name} has joined and is handling your case now.",
        "closed": "This support session has ended. Thank you for contacting us.",
        "replyReceived": "Support agent reply",
        "hint": "Can't resolve it? Describe what you need in the chat and we'll connect you with a human agent.",
        "retryHint": "Let me try to answer this first. If it's still unresolved, let me know what you need and I'll get you a human engineer.",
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
        "refusal": "この質問は公式資料から正確に確認できません。誤った情報をお伝えしないため、担当エンジニアへ直接ご相談いただく。以下の「人間に相談」を押してご連絡先を残すか、400-108-7908 にお電話ください。",
        "btn": "人間に相談",
        "title": "人工窓口へ引き継ぎ",
        "sub": "連絡先を入力いただくと、担当者がご連絡します",
        "name": "お名前",
        "namePh": "呼び方",
        "phone": "電話番号",
        "phonePh": "担当者からの折り返し用",
        "email": "メール（任意）",
        "emailPh": "書面での確認",
        "question": "ご相談内容",
        "questionPh": "ご用件を簡単にご記入ください",
        "submit": "送信して人工窓口へ",
        "submitting": "送信中…",
        "ok": "承りました。担当者よりご連絡いたします。お急ぎの場合は 400-108-7908 へお電話ください。",
        "needContact": "折り返しのため電話番号をご記入ください。",
        "fail": "送信に失敗しました。しばらくしてから再度お試しいただくか、400-108-7908 にお電話ください。",
        "cancel": "キャンセル",
        "hotline": "サービスホットライン 400-108-7908",
        "compliance": "注意：本回答には未確認の表述が含まれています。公式の書面確認または担当者の回答をご確認ください。",
        "queued": "人工窓口に送信しました。現在 {pos} 位で、前方には {ahead} 名の方が待機しています。",
        "queuedFirst": "人工窓口に送信しました。現在 1 位です。担当者が出席します。",
        "accepted": "{name} が出席し、ご対応を開始しました。",
        "closed": "本次人工窓口対応は終了しました。ご連絡ありがとうございました。",
        "replyReceived": "担当者からの返信",
        "hint": "解決できない場合は、会話でご要望をお書きください。人工弊社がおつなぎします。",
        "retryHint": "まずこちらで解決できるか確認します。解決しない場合は、ご要望をお書きください。エンジニアがお対応します。",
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
        "refusal": "이 질문은 공식 자료만으로 정확히 확인하기 어렵습니다. 잘못된 정보를 드리지 않도록 엔지니어 상담을 권장합니다. 아래 \"상담 요청\"을 눌러 연락처를 남기거나 400-108-7908로 전화 주세요.",
        "btn": "상담 요청",
        "title": "상담 요청",
        "sub": "연락처를 남겨주시면 엔지니어가 곧 연락드립니다",
        "name": "성함",
        "namePh": "어떻게 불러드릴까요",
        "phone": "연락처",
        "phonePh": "엔지니어 회신을 위해",
        "email": "이메일 (선택)",
        "emailPh": "서면 확인 받기",
        "question": "문의 내용",
        "questionPh": "간단히 적어주세요",
        "submit": "제출하고 상담 요청",
        "submitting": "제출 중…",
        "ok": "접수되었습니다. 엔지니어가 곧 연락드립니다. 급하신 경우 400-108-7908로 전화 주세요.",
        "needContact": "회신을 위해 연락처를 입력해 주세요.",
        "fail": "제출하지 못했습니다. 잠시 후 다시 시도하시거나 400-108-7908로 전화 주세요.",
        "cancel": "취소",
        "hotline": "서비스 핫라인 400-108-7908",
        "compliance": "알림: 본 답변에는 확인되지 않은 표현이 포함되어 있습니다. 공식 서면 확인 또는 엔지니어 답변을 기준으로 삼아 주세요.",
        "queued": "상담 요청이 접수되었습니다. 현재 {pos}번째이며, 앞에는 {ahead}명이 대기 중입니다.",
        "queuedFirst": "상담 요청이 접수되었습니다. 현재 1번째로, 곧 담당자가 처리합니다.",
        "accepted": "{name} 님이 연결되어 지금 처리 중입니다.",
        "closed": "상담이 종료되었습니다. 문의해 주셔서 감사합니다.",
        "replyReceived": "상담 담당자 답변",
        "hint": "해결되지 않는 문제가 있으면 대화로 요구 사항을 알려 주세요. 상담원에게 연결해 드립니다.",
        "retryHint": "먼저 제가 최대한 도와드리겠습니다. 해결되지 않으면 요구 사항을 알려 주시면 엔지니어가 도와드리겠습니다.",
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
        "refusal": "Je ne peux pas confirmer précisément cette question à partir du site officiel. Pour ne pas vous induire en erreur, je vous conseille de transférer à un ingénieur. Cliquez sur « Parler à un conseiller » ci-dessous pour laisser vos coordonnées, ou appelez le 400-108-7908.",
        "btn": "Parler à un conseiller",
        "title": "Transfert vers un conseiller",
        "sub": "Laissez vos coordonnées, un ingénieur vous rappellera",
        "name": "Votre nom",
        "namePh": "Comment vous appeler",
        "phone": "Téléphone",
        "phonePh": "Pour le rappel de l'ingénieur",
        "email": "E-mail (facultatif)",
        "emailPh": "Pour une confirmation écrite",
        "question": "Votre question",
        "questionPh": "Décrivez brièvement votre question",
        "submit": "Envoyer et transférer",
        "submitting": "Envoi…",
        "ok": "Bien reçu, un ingénieur vous contactera rapidement. Pour urgent, appelez le 400-108-7908.",
        "needContact": "Merci d'indiquer un numéro de téléphone pour le rappel.",
        "fail": "Échec de l'envoi. Réessayez plus tard ou appelez le 400-108-7908.",
        "cancel": "Annuler",
        "hotline": "Service après-vente 400-108-7908",
        "compliance": "Remarque : cette réponse contient des formulations non confirmées. Référez-vous à la confirmation écrite officielle ou à la réponse de l'ingénieur.",
        "queued": "Votre demande a été transmise. Vous êtes le {pos}e de la file, {ahead} utilisateur(s) vous précèdent.",
        "queuedFirst": "Votre demande a été transmise. Vous êtes le prochain, un conseiller va vous répondre.",
        "accepted": "{name} a pris en charge votre demande.",
        "closed": "Cette session de support est terminée. Merci de nous avoir contactés.",
        "replyReceived": "Réponse du conseiller",
        "hint": "Vous ne parvenez pas à résoudre votre problème ? Décrivez votre besoin dans la conversation et nous vous mettons en relation avec un conseiller.",
        "retryHint": "Je vais d'abord essayer de vous aider. Si ce n'est pas suffisant, indiquez votre besoin et je vous mets en relation avec un ingénieur.",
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
        "refusal": "Diese Frage kann ich anhand der offiziellen Unterlagen nicht zuverlässig bestätigen. Um Ihnen falsche Informationen zu ersparen, empfehle ich die Weiterleitung an einen Ingenieur. Klicken Sie unten auf \"Mit Mitarbeiter sprechen\", um Ihre Kontaktdaten zu hinterlassen, oder rufen Sie 400-108-7908 an.",
        "btn": "Mit Mitarbeiter sprechen",
        "title": "Weiterleitung an einen Mitarbeiter",
        "sub": "Hinterlassen Sie Ihre Kontaktdaten, ein Ingenieur meldet sich",
        "name": "Ihr Name",
        "namePh": "Wie dürfen wir Sie ansprechen",
        "phone": "Telefonnummer",
        "phonePh": "Für den Rückruf des Ingenieurs",
        "email": "E-Mail (optional)",
        "emailPh": "Für eine schriftliche Bestätigung",
        "question": "Ihre Frage",
        "questionPh": "Beschreiben Sie kurz Ihr Anliegen",
        "submit": "Absenden und weiterleiten",
        "submitting": "Wird gesendet…",
        "ok": "Erhalten. Ein Ingenieur meldet sich so bald wie möglich. In dringenden Fällen rufen Sie 400-108-7908 an.",
        "needContact": "Bitte geben Sie eine Telefonnummer für den Rückruf an.",
        "fail": "Übermittlung fehlgeschlagen. Bitte später erneut versuchen oder 400-108-7908 anrufen.",
        "cancel": "Abbrechen",
        "hotline": "Service-Hotline 400-108-7908",
        "compliance": "Hinweis: Diese Antwort enthält nicht bestätigte Formulierungen. Bitte die offizielle schriftliche Bestätigung oder die Auskunft des Ingenieurs zugrunde legen.",
        "queued": "Ihre Anfrage wurde übermittelt. Sie sind Position {pos}, {ahead} Nutzer vor Ihnen.",
        "queuedFirst": "Ihre Anfrage wurde übermittelt. Sie sind als Nächstes dran, ein Mitarbeiter meldet sich.",
        "accepted": "{name} hat Ihre Anfrage übernommen.",
        "closed": "Diese Beratung ist abgeschlossen. Vielen Dank für Ihre Anfrage.",
        "replyReceived": "Antwort des Mitarbeiters",
        "hint": "Kommt Ihr nicht weiter? Beschreiben Sie Ihr Anliegen im Chat, wir verbinden Sie mit einem Mitarbeiter.",
        "retryHint": "Ich versuche zunächst, Ihnen zu helfen. Falls das nicht ausreicht, nennen Sie mir Ihr Anliegen und ich verbinde Sie mit einem Ingenieur.",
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
        "refusal": "No puedo confirmar esta pregunta con precisión a partir del material del sitio web. Para no darle información incorrecta, le recomiendo pasar con un ingeniero. Pulse «Hablar con un asesor» abajo para dejar sus datos o llame al 400-108-7908.",
        "btn": "Hablar con un asesor",
        "title": "Traspaso a un asesor",
        "sub": "Deje sus datos y un ingeniero se pondrá en contacto con usted",
        "name": "Su nombre",
        "namePh": "Cómo podemos dirigirnos a usted",
        "phone": "Teléfono",
        "phonePh": "Para la devolución de llamada",
        "email": "Correo electrónico (opcional)",
        "emailPh": "Para confirmación escrita",
        "question": "Su consulta",
        "questionPh": "Describa brevemente su consulta",
        "submit": "Enviar y traspasar",
        "submitting": "Enviando…",
        "ok": "Recibido. Un ingeniero se pondrá en contacto lo antes posible. Para urgencias, llame al 400-108-7908.",
        "needContact": "Indique un teléfono para la devolución de llamada.",
        "fail": "No se pudo enviar. Inténtelo más tarde o llame al 400-108-7908.",
        "cancel": "Cancelar",
        "hotline": "Servicio posventa 400-108-7908",
        "compliance": "Nota: esta respuesta contiene afirmaciones no confirmadas. Consulte la confirmación escrita oficial o la respuesta del ingeniero.",
        "queued": "Su solicitud ha sido enviada. Usted es el número {pos} de la cola, con {ahead} usuario(s) por delante.",
        "queuedFirst": "Su solicitud ha sido enviada. Usted es el siguiente, un asesor atenderá su consulta.",
        "accepted": "{name} ha tomado su consulta.",
        "closed": "Esta sesión de soporte ha finalizado. Gracias por contactar con nosotros.",
        "replyReceived": "Respuesta del asesor",
        "hint": "¿No pudo resolver su problema? Describa su necesidad en el chat y le conectaremos con un asesor.",
        "retryHint": "Primero intentaré ayudarle. Si no se resuelve, indíqueme su necesidad y le conectaré con un ingeniero.",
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
        "refusal": "Я не могу достоверно подтвердить это по материалам официального сайта. Чтобы не дать вам неверную информацию, рекомендую передать вопрос инженеру. Нажмите «Связаться с оператором» ниже, чтобы оставить контакты, или позвоните 400-108-7908.",
        "btn": "Связаться с оператором",
        "title": "Передача вопроса оператору",
        "sub": "Оставьте контакты — инженер свяжется с вами",
        "name": "Ваше имя",
        "namePh": "Как к вам обращаться",
        "phone": "Телефон",
        "phonePh": "Для обратного звонка инженера",
        "email": "E-mail (необязательно)",
        "emailPh": "Для письменного подтверждения",
        "question": "Ваш вопрос",
        "questionPh": "Кратко опишите вопрос",
        "submit": "Отправить и передать оператору",
        "submitting": "Отправка…",
        "ok": "Заявка принята. Инженер свяжется с вами как можно скорее. Срочные вопросы — 400-108-7908.",
        "needContact": "Укажите телефон для обратного звонка.",
        "fail": "Не удалось отправить. Повторите позже или позвоните 400-108-7908.",
        "cancel": "Отмена",
        "hotline": "Сервис 400-108-7908",
        "compliance": "Примечание: ответ содержит неподтверждённые формулировки. Ориентируйтесь на официальное письменное подтверждение или ответ инженера.",
        "queued": "Ваш запрос принят. Вы {pos}-й в очереди, перед вами {ahead} пользователей.",
        "queuedFirst": "Ваш запрос принят. Вы следующий в очереди, оператор скоро ответит.",
        "accepted": "{name} принял ваш запрос и приступает к работе.",
        "closed": "Обращение завершено. Спасибо за обращение.",
        "replyReceived": "Ответ оператора",
        "hint": "Не удалось решить вопрос? Опишите вашу задачу в чате, и мы соединим вас с оператором.",
        "retryHint": "Сначала попробую помочь. Если не получится, опишите вашу задачу, и я привлеку инженера.",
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


def normalize_lang(language: str) -> str:
    """把界面语言代码归一到文案字典的键。"""
    lang = (language or "").strip()
    if not lang:
        return "zh-CN"
    if lang in HANDOFF_TEXTS:
        return lang
    base = lang.split("-")[0].lower()
    for key in HANDOFF_TEXTS:
        if key.split("-")[0].lower() == base:
            return key
    return "zh-CN"


def handoff_text(language: str, key: str) -> str:
    """取指定语言下的文案，取不到时回退到简体中文。"""
    lang = normalize_lang(language)
    table = HANDOFF_TEXTS[lang]
    if key in table:
        return table[key]
    return HANDOFF_TEXTS["zh-CN"].get(key, "")


# ---------------------------------------------------------------- 存储

@dataclass
class Lead:
    session_id: str = ""
    visitor_id: str = ""
    user_id: int = 0
    user_name: str = ""
    contact_name: str = ""
    contact_phone: str = ""
    contact_email: str = ""
    question: str = ""
    reason: str = "manual"
    priority: int = 0
    source: str = "web"
    client_ip: str = ""
    language: str = "zh-CN"
    status: str = "pending"
    created_at: str = ""


@dataclass
class HandoffMessage:
    lead_id: int = 0
    direction: str = "agent"
    body: str = ""
    sender: str = ""
    created_at: str = ""


class LeadStore:
    """转人工留资的 MySQL 存储。"""

    def __init__(self, cfg: MySQLConfig | None = None) -> None:
        self.cfg = cfg or MySQLConfig.from_env()
        self.pool: aiomysql.Pool | None = None
        self.connected = False
        self.last_error = ""
        self.saved = 0
        self._memory: list[Lead] = []   # 数据库不可用时的降级暂存
        # 数据库不可用时的降级计数：session_id -> 升级状态
        self._memory_escalation: dict[str, dict] = {}

    async def start(self) -> bool:
        """连接数据库并建表。

        多个实例（8765/8766）同时启动时，建表阶段会争 MySQL 元数据锁，
        可能撞上 1213 死锁。这里做退避重试：第一次失败说明多半是并发
        建表而不是真的连不上，多半秒后重试就能连上。
        """
        if not self.cfg.enabled:
            self.last_error = "MySQL 已通过 MYSQL_ENABLED=0 关闭"
            return False
        last_exc: Exception | None = None
        for attempt in range(1, _CONNECT_RETRY + 1):
            try:
                await self._ensure_database()
                self.pool = await aiomysql.create_pool(
                    host=self.cfg.host,
                    port=self.cfg.port,
                    user=self.cfg.user,
                    password=self.cfg.password,
                    db=self.cfg.database,
                    minsize=1,
                    maxsize=5,
                    connect_timeout=self.cfg.connect_timeout,
                    autocommit=False,
                    charset=self.cfg.charset,
                )
                await self._init_schema()
                self.connected = True
                self.last_error = ""
                if attempt > 1:
                    print(f"[lead-store] 第 {attempt} 次重试后连接成功", flush=True)
                print(f"[lead-store] 转人工留资存储已连接：{self.cfg.safe_dsn}", flush=True)
                return True
            except Exception as exc:  # noqa: BLE001 - 数据库不可用不应阻断服务启动
                last_exc = exc
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                await self.close()
                if attempt < _CONNECT_RETRY:
                    # 指数退避：并发建表造成的锁等待通常几秒内就会释放
                    delay = 0.5 * attempt
                    print(f"[lead-store] 第 {attempt} 次连接失败（{exc}），"
                          f"{delay:.1f} 秒后重试", flush=True)
                    await asyncio.sleep(delay)
        print(f"[lead-store] 连接失败，留资将暂存内存：{self.last_error}", flush=True)
        return False

    async def close(self) -> None:
        if self.pool is not None:
            try:
                self.pool.terminate()
                await self.pool.wait_closed()
            except Exception:  # noqa: BLE001
                try:
                    self.pool.close()
                    await self.pool.wait_closed()
                except Exception:  # noqa: BLE001
                    pass
            self.pool = None
        self.connected = False

    @asynccontextmanager
    async def _conn(self):
        """借出连接并保证事务结束，避免连接回池时仍持有元数据锁。"""
        async with self.pool.acquire() as conn:
            try:
                yield conn
            finally:
                try:
                    await conn.rollback()
                except Exception:  # noqa: BLE001
                    pass

    async def _ensure_database(self) -> None:
        try:
            conn = await aiomysql.connect(
                host=self.cfg.host,
                port=self.cfg.port,
                user=self.cfg.user,
                password=self.cfg.password,
                connect_timeout=self.cfg.connect_timeout,
                autocommit=True,
                charset=self.cfg.charset,
            )
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "CREATE DATABASE IF NOT EXISTS `%s` DEFAULT CHARACTER SET utf8mb4"
                        % self.cfg.database.replace("`", "")
                    )
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - 没权限就交给建表步骤报错
            self.last_error = f"自动建库跳过：{exc}"

    async def _init_schema(self) -> None:
        """建表前先查 information_schema，避免多实例热重载同时 DDL 触发元数据锁等待。

        每个查询都要用独立的 cursor：aiomysql 的 cursor 在 `async with` 退出后
        就被关闭，复用会抛 "ProgrammingError: Cursor closed"。
        """
        tables = (
            ("handoff_leads", SCHEMA_LEADS),
            ("handoff_messages", SCHEMA_MESSAGES),
            ("handoff_seq", SCHEMA_SEQ),
            ("handoff_escalation", SCHEMA_ESCALATION),
            ("handoff_rating", SCHEMA_RATING),
        )
        for table_name, ddl in tables:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT COUNT(*) FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                        (self.cfg.database, table_name),
                    )
                    row = await cur.fetchone()
                    exists = bool(row and row[0])
                if not exists:
                    async with conn.cursor() as cur:
                        await cur.execute(ddl)
                    await conn.commit()
                    print(f"[lead-store] 已创建 {table_name} 表", flush=True)
        await self._migrate_columns()

    async def _migrate_columns(self) -> None:
        """给 handoff_leads 补齐后加的列。

        CREATE TABLE IF NOT EXISTS 在表已存在时不会补字段，
        所以新增列必须单独检查后再 ALTER，否则老库上会报 Unknown column。
        """
        wanted = [
            ("user_name", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("priority", "INT NOT NULL DEFAULT 0"),
            ("assigned_to", "VARCHAR(64) CHARACTER SET ascii NOT NULL DEFAULT ''"),
            ("assigned_name", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("assigned_at", "DATETIME NULL"),
            ("last_reply_at", "DATETIME NULL"),
            ("closed_at", "DATETIME NULL"),
            ("version", "INT NOT NULL DEFAULT 1"),
            ("updated_at", "DATETIME NOT NULL"),
        ]
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                for column, ddl in wanted:
                    try:
                        await cur.execute(
                            "SELECT COUNT(*) FROM information_schema.columns "
                            "WHERE table_schema=DATABASE() AND table_name='handoff_leads' "
                            "AND column_name=%s",
                            (column,),
                        )
                        row = await cur.fetchone()
                        if row and int(row[0]) == 0:
                            await cur.execute(
                                f"ALTER TABLE `handoff_leads` ADD COLUMN `{column}` {ddl}"
                            )
                            await conn.commit()
                            print(f"[lead-store] 已为 handoff_leads 补充字段 {column}",
                                  flush=True)
                    except Exception as exc:  # noqa: BLE001 - 迁移失败不阻断启动
                        print(f"[lead-store] 字段迁移 handoff_leads.{column} 失败：{exc}",
                              flush=True)
                # updated_at 是 NOT NULL 但无默认值，老数据需要一个回填
                try:
                    await cur.execute(
                        "UPDATE handoff_leads SET updated_at = created_at "
                        "WHERE updated_at IS NULL OR updated_at = '0000-00-00 00:00:00'"
                    )
                    await conn.commit()
                except Exception:  # noqa: BLE001
                    await conn.rollback()

        # 序号表初始化：起点必须高于历史工单的 version，否则新序号会
        # 落在旧数据区间里，被已经推进过游标的客户端跳过。
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute("INSERT IGNORE INTO handoff_seq (id, v) VALUES (1, 0)")
                await cur.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM handoff_leads")
                row = await cur.fetchone()
                max_version = int(row[0]) if row else 0
                await cur.execute(
                    "UPDATE handoff_seq SET v = %s WHERE id = 1 AND v < %s",
                    (max_version, max_version),
                )
                await conn.commit()

    async def _next_version(self, conn) -> int:
        """取下一个全局变更序号（自增且跨实例不重号）。

        用 `LAST_INSERT_ID(v + 1)` 把自增和取值合并成一条语句，
        行锁保证两个实例同时调用也不会拿到同一个号。
        """
        async with conn.cursor() as cur:
            await cur.execute("INSERT IGNORE INTO handoff_seq (id, v) VALUES (1, 0)")
            await cur.execute(
                "UPDATE handoff_seq SET v = LAST_INSERT_ID(v + 1) WHERE id = 1")
            await cur.execute("SELECT LAST_INSERT_ID()")
            row = await cur.fetchone()
        value = int(row[0]) if row and row[0] else 0
        return value if value > 0 else 1

    async def save(self, lead: Lead) -> tuple[bool, int]:
        """写入一条留资。返回 (是否落库成功, 工单ID)。

        落库失败时降级为内存暂存并返回 id=0。
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lead.created_at = lead.created_at or now
        if self.pool is None:
            self._memory.append(lead)
            return False, 0
        try:
            async with self._conn() as conn:
                version = await self._next_version(conn)
                async with conn.cursor() as cur:
                    await cur.execute(INSERT_LEAD_SQL, (
                        lead.session_id, lead.visitor_id, int(lead.user_id or 0),
                        lead.user_name[:64], lead.contact_name[:64],
                        lead.contact_phone[:32], lead.contact_email[:128],
                        lead.question[:500], lead.reason[:64], int(lead.priority or 0),
                        lead.source[:32], lead.status[:16], lead.client_ip[:45],
                        lead.language[:16], version, lead.created_at, now,
                    ))
                    lead_id = int(cur.lastrowid)
                await conn.commit()
            self.saved += 1
            return True, lead_id
        except Exception as exc:  # noqa: BLE001 - 留资失败不能影响主流程
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._memory.append(lead)
            print(f"[lead-store] 留资写入失败，已暂存内存：{exc}", flush=True)
            return False, 0

    async def list_leads(self, limit: int = 50, offset: int = 0) -> list[dict]:
        """管理端：按时间倒序查询留资。"""
        if self.pool is None:
            return [self._lead_to_dict(x) for x in reversed(self._memory)]
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(LIST_LEADS_SQL, (max(1, limit), max(0, offset)))
                rows = await cur.fetchall()
        keys = ["id", "session_id", "visitor_id", "user_id", "user_name",
                "contact_name", "contact_phone", "contact_email", "question",
                "reason", "priority", "source", "status", "assigned_to",
                "assigned_name", "assigned_at", "last_reply_at", "closed_at",
                "client_ip", "language", "version", "created_at", "updated_at"]
        return [dict(zip(keys, row)) for row in rows]

    async def count_pending(self) -> int:
        """待处理留资数量。"""
        if self.pool is None:
            return len(self._memory)
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(COUNT_LEADS_SQL, ("pending",))
                row = await cur.fetchone()
        return int(row[0]) if row else 0

    # ------------------------------------------------------------ 工单操作

    async def get_lead(self, lead_id: int) -> dict | None:
        """按 ID 取单个工单。"""
        if self.pool is None or lead_id <= 0:
            return None
        async with self._conn() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(
                    "SELECT id, session_id, visitor_id, user_id, user_name, "
                    "contact_name, contact_phone, contact_email, question, reason, "
                    "priority, source, status, assigned_to, assigned_name, "
                    "assigned_at, last_reply_at, closed_at, client_ip, language, "
                    "version, created_at, updated_at FROM handoff_leads WHERE id=%s",
                    (lead_id,),
                )
                row = await cur.fetchone()
        return dict(row) if row else None

    async def update_lead(self, lead_id: int, **fields) -> bool:
        """更新工单字段并分配新的全局变更序号。

        version 是跨实例增量拉取的游标：任何实例改了工单，
        其他实例按 version > last 就能拿到变化。
        """
        if self.pool is None or lead_id <= 0:
            return False
        allowed = {
            "status", "priority", "assigned_to", "assigned_name", "assigned_at",
            "last_reply_at", "closed_at",
        }
        sets = []
        args: list = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"`{key}`=%s")
            args.append(value)
        if not sets:
            return False
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sets.append("version=%s")
        sets.append("updated_at=%s")
        args.append(lead_id)
        sql = f"UPDATE handoff_leads SET {', '.join(sets)} WHERE id=%s"
        try:
            async with self._conn() as conn:
                version = await self._next_version(conn)
                # 占位符顺序：字段值..., version, updated_at, id
                args.insert(len(args) - 1, version)
                args.insert(len(args) - 1, now)
                async with conn.cursor() as cur:
                    await cur.execute(sql, args)
                    changed = cur.rowcount
                await conn.commit()
            return changed > 0
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 更新工单 {lead_id} 失败：{exc}", flush=True)
            return False

    async def claim_lead(self, lead_id: int, agent: str, agent_name: str) -> bool:
        """客服接单：把工单置为 handling 并记录处理人。

        用条件更新保证并发安全：只有仍是 pending 的工单才能被接走，
        两个客服同时点不会重复接单。
        """
        if self.pool is None or lead_id <= 0:
            return False
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._conn() as conn:
                version = await self._next_version(conn)
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE handoff_leads SET status='handling', assigned_to=%s, "
                        "assigned_name=%s, assigned_at=%s, version=%s, updated_at=%s "
                        "WHERE id=%s AND status='pending'",
                        (agent[:64], agent_name[:64], now, version, now, lead_id),
                    )
                    changed = cur.rowcount
                await conn.commit()
            return changed > 0
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 接单 {lead_id} 失败：{exc}", flush=True)
            return False

    async def assign_lead(self, lead_id: int, agent: str, agent_name: str,
                          note: str = "") -> bool:
        """把工单指派给指定坐席（管理员分配 / 转派）。

        与 claim_lead 的区别：claim_lead 是「抢单」，只能接 pending 的单；
        assign_lead 是「派单」，可以改派已经有人在处理的工单，
        用于把某个用户的详细咨询交给指定的客服专员。
        """
        if self.pool is None or lead_id <= 0:
            return False
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._conn() as conn:
                version = await self._next_version(conn)
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE handoff_leads SET status='handling', assigned_to=%s, "
                        "assigned_name=%s, assigned_at=%s, version=%s, updated_at=%s "
                        "WHERE id=%s",
                        (agent[:64], agent_name[:64], now, version, now, lead_id),
                    )
                    changed = cur.rowcount
                await conn.commit()
            # 派单信息也写进消息流，客户与新坐席都能看到交接上下文
            if note:
                await self.add_message(
                    lead_id, "system",
                    f"工单已指派给 {agent_name} 处理。{note}".strip(), agent_name)
            return changed > 0
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 派单 {lead_id} 失败：{exc}", flush=True)
            return False

    # ------------------------------------------------------------ 消息

    async def add_message(self, lead_id: int, direction: str, body: str,
                          sender: str = "") -> int:
        """追加一条工单消息，返回消息ID（失败返回 0）。"""
        if self.pool is None or lead_id <= 0:
            return 0
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._conn() as conn:
                version = await self._next_version(conn)
                async with conn.cursor() as cur:
                    await cur.execute(
                        INSERT_MESSAGE_SQL,
                        (lead_id, (direction or "agent")[:16], body or "", sender[:64], now),
                    )
                    msg_id = int(cur.lastrowid)
                    # 客服回复时刷新"最后回复时间"，用于工作台排序；
                    # 两种方向都要推进 version，否则客户追问不会触发客服端刷新
                    if direction == "agent":
                        await cur.execute(
                            "UPDATE handoff_leads SET last_reply_at=%s, "
                            "version=%s, updated_at=%s WHERE id=%s",
                            (now, version, now, lead_id),
                        )
                    elif direction == "system":
                        # 系统消息（空闲提醒/自动关单）不能刷新 updated_at：
                        # updated_at 是"最后一次**对话**时间"，空闲 watchdog 靠它算 idle。
                        # 如果系统提醒自己刷新了 updated_at，等于把计时器清零，
                        # 倒计时显示的秒数与工单真正被关单的时刻就对不上了。
                        # 这里只推进 version，保证坐席端能看到新消息。
                        await cur.execute(
                            "UPDATE handoff_leads SET version=%s WHERE id=%s",
                            (version, lead_id),
                        )
                    else:
                        await cur.execute(
                            "UPDATE handoff_leads SET version=%s, updated_at=%s WHERE id=%s",
                            (version, now, lead_id),
                        )
                await conn.commit()
            return msg_id
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 写入工单消息失败：{exc}", flush=True)
            return 0

    async def handling_leads_with_idle(self) -> list[dict]:
        """列出处理中的工单及其空闲秒数（按 updated_at 计算）。

        任何一方的消息都会推进 updated_at，所以它代表"最后一次对话距今多久"。
        只扫 handling：排队中的客户还没被服务，不能因为等待就关掉他的工单。
        """
        if self.pool is None:
            return []
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, session_id, visitor_id, user_name, "
                        "assigned_name, updated_at FROM handoff_leads "
                        "WHERE status='handling'")
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 查询空闲工单失败：{exc}", flush=True)
            return []
        keys = ["id", "session_id", "visitor_id", "user_name", "assigned_name", "updated_at"]
        now = datetime.now()
        out = []
        for row in rows:
            item = dict(zip(keys, row))
            try:
                updated = datetime.strptime(
                    str(item.get("updated_at") or ""), "%Y-%m-%d %H:%M:%S")
                item["idle_seconds"] = max(0, int((now - updated).total_seconds()))
            except (ValueError, TypeError):
                item["idle_seconds"] = 0
            out.append(item)
        return out

    async def has_system_marker(self, lead_id: int, marker: str,
                                limit: int = 30) -> bool:
        """最近的系统消息里是否出现过指定标记（用于空闲提醒去重）。"""
        if self.pool is None or lead_id <= 0 or not marker:
            return False
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT body FROM handoff_messages WHERE lead_id=%s "
                        "AND direction='system' ORDER BY id DESC LIMIT %s",
                        (lead_id, max(1, min(int(limit), 100))))
                    rows = await cur.fetchall()
            return any(marker in str(r[0] or "") for r in rows)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 查询系统消息标记失败：{exc}", flush=True)
            return False

    async def has_marker_after_activity(self, lead_id: int, marker: str) -> bool:
        """最近一次**真实对话**之后是否已经发过带标记的系统消息。

        空闲提醒必须"每个空闲周期只发一次"，而不是"每个工单只发一次"：
        用户收到提醒后如果又说了话，空闲计时被重置，他完全可能再次沉默；
        这时必须重新提醒，否则用户永远看不到第二次倒计时，
        只能在毫无提示的情况下被自动关单。

        实现上取"最后一个非 system 方向的消息 ID"作为活动水位线，
        只看它之后有没有 system 消息带该标记。用 ID 而不是时间戳，
        避免同秒内连续写消息时的时间戳相等导致误判。
        """
        if self.pool is None or lead_id <= 0 or not marker:
            return False
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT MAX(id) FROM handoff_messages "
                        "WHERE lead_id=%s AND direction<>'system'",
                        (lead_id,))
                    row = await cur.fetchone()
                    last_activity_id = int(row[0] or 0) if row else 0
                    if last_activity_id <= 0:
                        # 还没有任何真实对话，说明这是首个空闲周期：
                        # 只要历史上发过提醒就不再重复发。
                        return await self.has_system_marker(lead_id, marker)
                    await cur.execute(
                        "SELECT COUNT(*) FROM handoff_messages "
                        "WHERE lead_id=%s AND direction='system' AND id>%s "
                        "AND body LIKE %s",
                        (lead_id, last_activity_id, f"%{marker}%"))
                    row = await cur.fetchone()
                    return int(row[0] or 0) > 0 if row else False
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 查询空闲提醒周期状态失败：{exc}", flush=True)
            return False

    async def list_messages(self, lead_id: int, limit: int = 200) -> list[dict]:
        """取某个工单的完整消息记录。

        出口统一脱敏：脏话原文不落到任何界面（用户端和控制台端都看不到），
        但数据库保留原文，便于事后复核与申诉。
        """
        if self.pool is None or lead_id <= 0:
            return []
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(LIST_MESSAGES_SQL, (lead_id, max(1, limit)))
                rows = await cur.fetchall()
        keys = ["id", "lead_id", "direction", "body", "sender", "created_at"]
        return [_mask_row(dict(zip(keys, row))) for row in rows]

    async def delta_messages(self, since_id: int = 0, limit: int = 100) -> list[dict]:
        """增量拉取消息（按 id 递增）。"""
        if self.pool is None:
            return []
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(DELTA_MESSAGES_SQL, (max(0, since_id), max(1, limit)))
                rows = await cur.fetchall()
        keys = ["id", "lead_id", "direction", "body", "sender", "created_at"]
        return [_mask_row(dict(zip(keys, row))) for row in rows]

    async def active_leads_for_visitors(self, visitor_ids: list[str]
                                        ) -> dict[str, dict]:
        """批量取一组访客名下"仍在进行中"的工单，返回 {visitor_id: lead}。

        工单按 **访客** 归属（一个用户同时只有一张活跃工单），所以坐席在
        「实时会话」里接入某位客户的新会话时，会**复用**他之前那张工单——
        那张工单的 session_id 还是老会话。这里按访客再查一次，
        免得坐席明明已经接入，卡片却还显示"接入该会话"。
        """
        if self.pool is None or not visitor_ids:
            return {}
        vids = [str(v)[:64] for v in visitor_ids if v]
        if not vids:
            return {}
        keys = ["id", "session_id", "visitor_id", "status", "priority",
                "assigned_name", "last_reply_at", "version", "created_at"]
        placeholders = ",".join(["%s"] * len(vids))
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, session_id, visitor_id, status, priority, "
                        "assigned_name, last_reply_at, version, created_at "
                        "FROM handoff_leads "
                        f"WHERE status <> 'closed' AND visitor_id IN ({placeholders}) "
                        "ORDER BY id ASC", vids)
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {}
        out: dict[str, dict] = {}
        for row in rows:
            item = dict(zip(keys, row))
            # 同一位访客可能有多张活跃单，取最早那张（与复用逻辑保持一致）
            out.setdefault(str(item.get("visitor_id") or ""), item)
        return out

    async def max_message_id(self) -> int:
        """当前最大消息 ID，用于增量起点。"""
        if self.pool is None:
            return 0
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(MAX_MESSAGE_ID_SQL)
                row = await cur.fetchone()
        return int(row[0]) if row else 0

    # ------------------------------------------------------------ 增量拉取

    async def max_version(self) -> int:
        """当前最大工单版本号。"""
        if self.pool is None:
            return 0
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(MAX_VERSION_SQL)
                row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def delta_leads(self, since_version: int = 0, limit: int = 100) -> list[dict]:
        """管理员端：增量拉取版本号变过的工单。"""
        if self.pool is None:
            return []
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(DELTA_LEADS_SQL, (max(0, since_version), max(1, limit)))
                rows = await cur.fetchall()
        keys = ["id", "session_id", "visitor_id", "user_id", "user_name",
                "contact_name", "contact_phone", "contact_email", "question",
                "reason", "priority", "source", "status", "assigned_to",
                "assigned_name", "assigned_at", "last_reply_at", "closed_at",
                "client_ip", "language", "version", "created_at", "updated_at"]
        return [dict(zip(keys, row)) for row in rows]

    async def delta_leads_for_session(self, session_id: str, since_version: int = 0,
                                      limit: int = 50) -> list[dict]:
        """用户端：增量拉取自己会话下变动的工单。"""
        if self.pool is None or not session_id:
            return []
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    DELTA_USER_LEADS_SQL,
                    (session_id[:64], max(0, since_version), max(1, limit)),
                )
                rows = await cur.fetchall()
        keys = ["id", "session_id", "status", "priority", "assigned_name",
                "last_reply_at", "closed_at", "version", "created_at", "updated_at"]
        return [dict(zip(keys, row)) for row in rows]

    async def delta_leads_for_visitor(self, visitor_id: str,
                                      since_version: int = 0,
                                      limit: int = 50) -> list[dict]:
        """用户端：按访客增量拉取变动的工单。

        工单跟随用户而非会话，用户换了会话也必须能收到排队位置、
        客服接入、关单等状态变化。
        """
        if self.pool is None or not visitor_id:
            return []
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        DELTA_VISITOR_LEADS_SQL,
                        (visitor_id[:64], max(0, since_version), max(1, limit)),
                    )
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        keys = ["id", "session_id", "status", "priority", "assigned_name",
                "last_reply_at", "closed_at", "version", "created_at", "updated_at"]
        return [dict(zip(keys, row)) for row in rows]

    async def active_lead_ids_for_visitor(self, visitor_id: str) -> list[int]:
        """该用户尚未关闭的工单 ID。

        SSE 只推这些工单的新消息：历史已关闭工单的旧对话不该
        在用户的新会话里反复重放。
        """
        if self.pool is None or not visitor_id:
            return []
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id FROM handoff_leads WHERE visitor_id=%s "
                        "AND status IN ('pending','handling')",
                        (visitor_id[:64],),
                    )
                    rows = await cur.fetchall()
            return [int(r[0]) for r in rows]
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    async def lead_ids_for_visitor(self, visitor_id: str) -> list[int]:
        """按访客标识取该用户全部工单 ID。

        用户可能换会话（刷新页面、新开标签），但工单是跟着人走的。
        SSE 要按这个集合过滤，否则用户在另一个会话里收不到客服回复。
        """
        if self.pool is None or not visitor_id:
            return []
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id FROM handoff_leads WHERE visitor_id=%s",
                        (visitor_id[:64],),
                    )
                    rows = await cur.fetchall()
            return [int(r[0]) for r in rows]
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    async def lead_ids_for_session(self, session_id: str) -> list[int]:
        """用户端：取自己会话下的全部工单 ID。

        消息是全库增量拉取的，必须用这个集合过滤，
        否则会把其他用户的消息推给当前用户。
        """
        if self.pool is None or not session_id:
            return []
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id FROM handoff_leads WHERE session_id=%s",
                        (session_id[:64],),
                    )
                    rows = await cur.fetchall()
            return [int(r[0]) for r in rows]
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    async def find_active_lead_for_visitor(self, visitor_id: str) -> dict | None:
        """按访客标识找该用户尚未关闭的工单。

        同一个用户可能开多个会话（比如刷新页面、新开标签），
        但他只应有一张"待处理"的工单：新会话再次表达转人工时
        复用这张单，把新问题并进去，而不是在工作台里堆出多张重复卡片。
        """
        if self.pool is None or not visitor_id:
            return None
        try:
            async with self._conn() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(
                        "SELECT id, session_id, visitor_id, user_id, user_name, "
                        "contact_name, contact_phone, contact_email, question, "
                        "reason, priority, source, status, assigned_to, "
                        "assigned_name, assigned_at, last_reply_at, closed_at, "
                        "client_ip, language, version, created_at, updated_at "
                        "FROM handoff_leads WHERE visitor_id=%s "
                        "AND status IN ('pending','handling') "
                        "ORDER BY id ASC LIMIT 1",
                        (visitor_id[:64],),
                    )
                    row = await cur.fetchone()
            if not row:
                return None
            keys = ["id", "session_id", "visitor_id", "user_id", "user_name",
                    "contact_name", "contact_phone", "contact_email", "question",
                    "reason", "priority", "source", "status", "assigned_to",
                    "assigned_name", "assigned_at", "last_reply_at", "closed_at",
                    "client_ip", "language", "version", "created_at", "updated_at"]
            return {k: row.get(k) for k in keys}
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 查询用户活跃工单失败：{exc}", flush=True)
            return None

    async def append_question_to_lead(self, lead_id: int, question: str) -> bool:
        """把新问题并入已有工单。

        工单的主问题保留最初的表述，新问题追加到 question 字段末尾，
        这样管理员在工作台能看到这个客户一共提过哪些事。
        """
        if self.pool is None or not lead_id:
            return False
        question = (question or "").strip()[:500]
        if not question:
            return False
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE handoff_leads SET question = CONCAT("
                        "  CASE WHEN question = '' THEN '' ELSE CONCAT(question, ' | ') END, %s), "
                        "  updated_at = NOW() WHERE id = %s",
                        (question, int(lead_id)),
                    )
                await conn.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False

    async def list_leads_for_visitor(self, visitor_id: str) -> list[dict]:
        """按访客标识取该用户全部工单（按时间正序）。

        工单跟随用户而不是会话：用户刷新页面或另开标签后，
        依然要能看到自己正在排队的那张单。
        """
        if self.pool is None or not visitor_id:
            return []
        keys = ["id", "session_id", "status", "priority", "assigned_name",
                "last_reply_at", "closed_at", "version", "created_at", "updated_at"]
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, session_id, status, priority, assigned_name, "
                        "last_reply_at, closed_at, version, created_at, updated_at "
                        "FROM handoff_leads WHERE visitor_id=%s ORDER BY id ASC",
                        (visitor_id[:64],),
                    )
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        return [dict(zip(keys, row)) for row in rows]

    async def list_leads_for_session(self, session_id: str,
                                     visitor_id: str = "") -> list[dict]:
        """用户端：取自己会话下的全部工单（按时间正序）。

        带 visitor_id 时额外按归属过滤：同一 session_id 若被他人拿着
        （比如管理员误用用户 session_id 查询），不应看到对方的工单。
        """
        if self.pool is None or not session_id:
            return []
        keys = ["id", "session_id", "status", "priority", "assigned_name",
                "last_reply_at", "closed_at", "version", "created_at", "updated_at"]
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    if visitor_id:
                        await cur.execute(
                            "SELECT id, session_id, status, priority, assigned_name, "
                            "last_reply_at, closed_at, version, created_at, updated_at "
                            "FROM handoff_leads WHERE session_id=%s AND visitor_id=%s "
                            "ORDER BY id ASC",
                            (session_id[:64], visitor_id[:64]),
                        )
                    else:
                        await cur.execute(
                            "SELECT id, session_id, status, priority, assigned_name, "
                            "last_reply_at, closed_at, version, created_at, updated_at "
                            "FROM handoff_leads WHERE session_id=%s ORDER BY id ASC",
                            (session_id[:64],),
                        )
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        return [dict(zip(keys, row)) for row in rows]

    async def active_leads_for_sessions(self, session_ids: list[str]
                                        ) -> dict[str, dict]:
        """批量取一组会话下"仍在进行中"的工单，返回 {session_id: lead}。

        控制台的「实时会话」视图要同时显示几十条会话及其工单状态，
        逐条查询会打出几十次 DB 往返，这里合并成一次 IN 查询。
        只取未关闭的工单（closed 视为该会话的人工服务已结束）。
        """
        if self.pool is None or not session_ids:
            return {}
        sids = [str(s)[:64] for s in session_ids if s]
        if not sids:
            return {}
        keys = ["id", "session_id", "status", "priority", "assigned_name",
                "last_reply_at", "version", "created_at"]
        placeholders = ",".join(["%s"] * len(sids))
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, session_id, status, priority, assigned_name, "
                        "last_reply_at, version, created_at FROM handoff_leads "
                        f"WHERE status <> 'closed' AND session_id IN ({placeholders}) "
                        "ORDER BY id ASC", sids)
                    rows = await cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {}
        out: dict[str, dict] = {}
        for row in rows:
            item = dict(zip(keys, row))
            out[str(item.get("session_id") or "")] = item
        return out

    # ------------------------------------------------------------ 排队

    async def queue_position(self, lead_id: int) -> tuple[int, int]:
        """返回 (前面还有几个, 队列总数)。

        排序规则：优先级高的先排，同优先级按提交时间先来后到。
        与工作台的处理顺序完全一致，用户看到的排队号才有意义。
        """
        if self.pool is None:
            return 0, 0
        lead = await self.get_lead(lead_id)
        if not lead:
            return 0, 0
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    QUEUE_AHEAD_SQL,
                    (int(lead.get("priority") or 0), int(lead.get("priority") or 0),
                     int(lead_id)),
                )
                row = await cur.fetchone()
                ahead = int(row[0]) if row else 0
                await cur.execute(QUEUE_TOTAL_SQL)
                row = await cur.fetchone()
                total = int(row[0]) if row else 0
        return ahead, total

    # ------------------------------------------------- 会话内转人工升级计数

    async def bump_escalation(self, session_id: str, visitor_id: str,
                              user_id: int, intent: str, question: str,
                              language: str = "zh-CN") -> dict:
        """记录一次转人工诉求并返回当前会话的升级状态。

        返回 {count, escalated, lead_id, last_question, last_intent}。
        count 是本会话累计表达转人工诉求的次数：
        前两次由机器客服继续回答，第 3 次才真正转人工。
        """
        if self.pool is None:
            # 数据库不可用时退化为进程内计数，至少保证单实例可用
            key = session_id or "anon"
            state = self._memory_escalation.setdefault(
                key, {"count": 0, "escalated": False, "lead_id": 0,
                      "last_question": "", "last_intent": ""})
            state["count"] += 1
            state["last_intent"] = intent
            state["last_question"] = (question or "")[:500]
            return dict(state)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(ESCALATION_BUMP_SQL, (
                        (session_id or "")[:64], (visitor_id or "")[:64],
                        int(user_id or 0), (intent or "")[:64],
                        (question or "")[:500], (language or "zh-CN")[:16],
                        now, now,
                    ))
                await conn.commit()
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(ESCALATION_SELECT_SQL, ((session_id or "")[:64],))
                    row = await cur.fetchone()
            if not row:
                return {"count": 1, "escalated": False, "lead_id": 0,
                        "last_question": (question or "")[:500], "last_intent": intent}
            return {
                "count": int(row.get("intent_count") or 0),
                "escalated": bool(row.get("escalated")),
                "lead_id": int(row.get("lead_id") or 0),
                "last_question": row.get("last_question") or "",
                "last_intent": row.get("last_intent") or "",
            }
        except Exception as exc:  # noqa: BLE001 - 计数失败不能阻断对话
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 升级计数写入失败：{exc}", flush=True)
            key = session_id or "anon"
            state = self._memory_escalation.setdefault(
                key, {"count": 0, "escalated": False, "lead_id": 0,
                      "last_question": "", "last_intent": ""})
            state["count"] += 1
            return dict(state)

    async def get_escalation(self, session_id: str) -> dict | None:
        """读取会话的升级状态，不存在返回 None。"""
        if self.pool is None:
            return self._memory_escalation.get(session_id or "anon")
        try:
            async with self._conn() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(ESCALATION_SELECT_SQL, ((session_id or "")[:64],))
                    row = await cur.fetchone()
            if not row:
                return None
            return {
                "count": int(row.get("intent_count") or 0),
                "escalated": bool(row.get("escalated")),
                "lead_id": int(row.get("lead_id") or 0),
                "last_question": row.get("last_question") or "",
                "last_intent": row.get("last_intent") or "",
            }
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    async def mark_escalated(self, session_id: str, lead_id: int) -> bool:
        """标记会话已完成升级（已建单转人工）。"""
        if self.pool is None:
            state = self._memory_escalation.get(session_id or "anon")
            if state is not None:
                state["escalated"] = True
                state["lead_id"] = int(lead_id or 0)
            return True
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(ESCALATION_MARK_SQL,
                                      (int(lead_id or 0), now, (session_id or "")[:64]))
                await conn.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False

    async def reset_escalation(self, session_id: str,
                               visitor_id: str = "") -> bool:
        """工单关闭后重置升级状态，让用户可以再次提交新工单。

        只重置计数与标记，不删除记录——保留意图历史便于排查，
        下次表达诉求时从 1 重新计数。

        ``visitor_id`` 非空时会把该用户在**所有会话**下的升级记录一起重置：
        用户可能在另一个会话里也留有 escalated=1 的旧记录，
        只重置当前会话的话，用户换个会话依然会被旧标记挡住。
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sid = (session_id or "")[:64]
        vid = (visitor_id or "")[:64]

        if self.pool is None:
            for key, state in list(self._memory_escalation.items()):
                if sid and key != sid and not (
                        vid and state.get("visitor_id") == vid):
                    continue
                state["count"] = 0
                state["escalated"] = False
                state["lead_id"] = 0
            return True

        try:
            async with self._conn() as conn:
                async with conn.cursor() as cur:
                    if vid:
                        await cur.execute(
                            ESCALATION_RESET_BY_VISITOR_SQL, (now, vid))
                    elif sid:
                        await cur.execute(ESCALATION_RESET_SQL, (now, sid))
                await conn.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 重置升级状态失败：{exc}", flush=True)
            return False

    # ------------------------------------------------------------ 评价

    async def save_rating(self, lead_id: int, user_id: int, score: int,
                          comment: str = "") -> bool:
        """保存人工服务评价。一条工单只保留一条评价，重复提交会覆盖。

        写入后会推进工单的 version，让工作台的 SSE 增量能感知到
        评分变化——管理员不必刷新页面就能看到用户刚给的分。
        """
        if self.pool is None or lead_id <= 0:
            return False
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self._conn() as conn:
                version = await self._next_version(conn)
                async with conn.cursor() as cur:
                    await cur.execute(RATING_INSERT_SQL, (
                        int(lead_id), int(user_id or 0),
                        max(1, min(5, int(score or 5))),
                        (comment or "")[:500], now,
                    ))
                    await cur.execute(
                        "UPDATE handoff_leads SET version=%s, updated_at=%s "
                        "WHERE id=%s",
                        (version, now, int(lead_id)),
                    )
                await conn.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[lead-store] 评价写入失败：{exc}", flush=True)
            return False

    async def get_rating(self, lead_id: int) -> dict | None:
        """取某工单的评价，没有返回 None。"""
        if self.pool is None or lead_id <= 0:
            return None
        async with self._conn() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(RATING_SELECT_SQL, (int(lead_id),))
                row = await cur.fetchone()
        return dict(row) if row else None

    async def list_ratings(self, lead_ids: list[int]) -> dict[int, dict]:
        """批量取评价，返回 {lead_id: {...}}。工作台列表用它避免 N+1 查询。"""
        ids = [int(x) for x in lead_ids if int(x or 0) > 0]
        if not ids:
            return {}
        if self.pool is None:
            return {}
        placeholders = ",".join(["%s"] * len(ids))
        async with self._conn() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(
                    f"SELECT id, lead_id, user_id, score, comment, created_at "
                    f"FROM handoff_rating WHERE lead_id IN ({placeholders})", ids)
                rows = await cur.fetchall()
        return {int(r["lead_id"]): dict(r) for r in rows}

    async def rating_summary(self) -> dict:
        """评价汇总：总数与平均分，供工作台展示服务质量。"""
        if self.pool is None:
            return {"count": 0, "avg": 0}
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(RATING_AVG_SQL)
                row = await cur.fetchone()
        return {
            "count": int(row[0]) if row else 0,
            "avg": round(float(row[1]), 2) if row and row[1] else 0,
        }

    async def stats(self) -> dict:
        """工作台统计。"""
        if self.pool is None:
            return {"pending": 0, "handling": 0, "closed": 0, "total": 0,
                    "rating_count": 0, "rating_avg": 0}
        async with self._conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT status, COUNT(*) FROM handoff_leads GROUP BY status"
                )
                rows = await cur.fetchall()
            async with conn.cursor() as cur:
                await cur.execute("SELECT COUNT(*) FROM handoff_leads")
                row = await cur.fetchone()
            async with conn.cursor() as cur:
                await cur.execute(RATING_AVG_SQL)
                rating_row = await cur.fetchone()
        by_status = {str(r[0]): int(r[1]) for r in rows}
        return {
            "pending": by_status.get("pending", 0),
            "handling": by_status.get("handling", 0),
            "closed": by_status.get("closed", 0),
            "total": int(row[0]) if row else 0,
            "rating_count": int(rating_row[0]) if rating_row else 0,
            "rating_avg": round(float(rating_row[1]), 2) if rating_row and rating_row[1] else 0,
        }

    @staticmethod
    def _lead_to_dict(lead: Lead) -> dict:
        return {
            "id": 0,
            "session_id": lead.session_id,
            "visitor_id": lead.visitor_id,
            "user_id": lead.user_id,
            "user_name": lead.user_name,
            "contact_name": lead.contact_name,
            "contact_phone": lead.contact_phone,
            "contact_email": lead.contact_email,
            "question": lead.question,
            "reason": lead.reason,
            "priority": lead.priority,
            "source": lead.source,
            "status": lead.status,
            "client_ip": lead.client_ip,
            "language": lead.language,
            "version": 1,
            "created_at": lead.created_at,
            "updated_at": lead.created_at,
        }


__all__ = [
    "Lead", "HandoffMessage", "LeadStore", "HANDOFF_TEXTS", "handoff_text",
    "normalize_lang",
]