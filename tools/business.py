# -*- coding: utf-8 -*-
"""华谱科仪业务查询工具（全部数据来自 kb 知识库，模型不得编造）"""
from langchain_core.tools import tool

from kb.company import COMPANY_DB, CONTACT_SUMMARY
from kb.knowledge import search
from kb.news import NEWS_DB
from kb.orders import CUSTOMER_ORDERS_DB, ORDER_DETAIL_DB, normalize_customer_id, order_owned_by
from kb.products import PRODUCT_LINES_DB
from kb.support import SUPPORT_DB

NOT_FOUND = "未查询到相关信息。"


@tool
def query_company_info(topic: str = "") -> str:
    """查询华谱科仪公司信息：公司简介、企业文化、资质荣誉、发展历程、公司地址、服务热线、传真、邮箱、官网、备案、应用领域等。topic 为具体条目（可选），不传则返回全部。涉及联系方式的提问必须调用本工具并完整给到地址、电话、邮箱、官网。"""
    if topic and str(topic).strip():
        t = str(topic).strip()
        if t in COMPANY_DB:
            return f"{t}：{COMPANY_DB[t]}"
        return NOT_FOUND
    return "华谱科仪公司信息：\n" + "\n".join(f"- {k}：{v}" for k, v in COMPANY_DB.items())


@tool
def query_contact_info() -> str:
    """查询华谱科仪完整联系方式（服务热线、邮箱、传真、地址、官网、留言渠道）。任何涉及电话、地址、邮箱、官网、如何联系的问题都必须调用本工具，并将返回内容完整告知用户。"""
    return CONTACT_SUMMARY


@tool
def query_product_list(line: str = "") -> str:
    """查询华谱科仪产品目录。line 为产品线名称（可选）：液相色谱仪、专用仪器、色谱耗材、液质联用仪、色谱信息管理系统、气质联用仪；不传则返回全部产品线及旗下产品清单。"""
    if line and str(line).strip():
        key = str(line).strip()
        if key not in PRODUCT_LINES_DB:
            return NOT_FOUND
        info = PRODUCT_LINES_DB[key]
        lines = [f"- {p['名称']}（型号：{p['型号']}）" for p in info["产品"]]
        return f"产品线「{key}」：{info['产品线简介']}\n旗下产品：\n" + "\n".join(lines)
    parts = []
    for key, info in PRODUCT_LINES_DB.items():
        names = "、".join(p["型号"] for p in info["产品"])
        parts.append(f"- {key}：{info['产品线简介']}（旗下型号：{names}，配图文件：{info['配图']}）")
    return "华谱科仪共 6 大产品线：\n" + "\n".join(parts)


@tool
def query_product_detail(keyword: str) -> str:
    """查询具体产品/型号的详细介绍。keyword 为产品名称或型号关键词（必填），如：S6000、S6000ULTRA、HPMS-TQ、Chromloong、Alphasil、StarCore。"""
    k = (keyword or "").strip()
    if not k:
        return NOT_FOUND
    for line, info in PRODUCT_LINES_DB.items():
        for p in info["产品"]:
            if (k.upper() in p["型号"].upper()) or (k in p["名称"]):
                return (
                    f"产品：{p['名称']}\n型号：{p['型号']}\n产品线：{line}\n"
                    f"介绍：{p['介绍']}\n配图文件：{info['配图']}"
                )
    return NOT_FOUND


@tool
def query_support_info(topic: str = "") -> str:
    """查询华谱科仪技术支持与售后服务：售后服务、技术服务、应用中心、培训服务。topic 为具体条目（可选），不传则返回全部。"""
    if topic and str(topic).strip():
        t = str(topic).strip()
        if t in SUPPORT_DB:
            return f"{t}：{SUPPORT_DB[t]}"
        return NOT_FOUND
    return "华谱科仪技术支持与售后服务：\n" + "\n".join(f"- {k}：{v}" for k, v in SUPPORT_DB.items())


@tool
def query_news(index: str = "") -> str:
    """查询华谱科仪新闻资讯。index 为新闻序号（可选，如 1、2）；不传则返回近期新闻标题列表供用户选择。"""
    if index and str(index).strip():
        try:
            i = int(str(index).strip()) - 1
        except ValueError:
            return NOT_FOUND
        if i < 0 or i >= len(NEWS_DB):
            return NOT_FOUND
        n = NEWS_DB[i]
        return f"新闻{i + 1}｜{n['标题']}\n日期：{n['日期']}\n内容：{n['摘要']}"
    lines = [f"{i + 1}. [{n['日期']}] {n['标题']}" for i, n in enumerate(NEWS_DB)]
    return "华谱科仪近期新闻：\n" + "\n".join(lines) + "\n请告诉我序号，为您查看新闻详细内容。"


@tool
def query_knowledge_base(keywords: str) -> str:
    """检索华谱科仪官网全站知识库（含产品详情、应用方法、谱图文集、中药检测方法、技术文章、新闻正文等）。keywords 为检索关键词（必填），可含多个关键词用空格分隔，如：黄芩苷 检测方法、S6000 参数、QuEChERS。当其他工具查不到、用户问具体应用方法、检测方案、技术细节时优先使用本工具。"""
    if not keywords or not str(keywords).strip():
        return "请提供检索关键词。"
    kws = str(keywords).strip().split()
    return search(kws)


@tool
def query_customer_orders(customer_id: str) -> str:
    """查询客户名下订单列表。customer_id 为客户编号或下单手机号，必填，如 KH20260088。返回该客户名下的订单列表；未查到客户或无关联订单时如实返回。"""
    if not customer_id or not str(customer_id).strip():
        return NOT_FOUND
    key = normalize_customer_id(customer_id)
    if key not in CUSTOMER_ORDERS_DB:
        return "未查询到该客户名下的关联订单。如客户记得订单号，可以手动提供订单号进行查询。"
    c = CUSTOMER_ORDERS_DB[key]
    lines = [f"- 订单号 {oid}：{ORDER_DETAIL_DB[oid]['产品型号']}（{ORDER_DETAIL_DB[oid]['订单状态']}）"
             for oid in c["订单列表"] if oid in ORDER_DETAIL_DB]
    return f"客户「{c['客户名称']}」名下共 {len(c['订单列表'])} 个关联订单：\n" + "\n".join(lines)


@tool
def query_order_detail(order_id: str, customer_id: str) -> str:
    """查询订单详情（产品型号、订单状态、预计送达/发货）。必须同时提供订单号与归属客户凭证。order_id 为订单编号（如 SO2026120001），customer_id 为下单时的客户编号（KH 开头）或下单手机号（11 位）。两项校验都通过才返回明细，否则只提示补充信息，不泄露任何订单内容。"""
    if not order_id or not str(order_id).strip():
        return NOT_FOUND
    oid = str(order_id).strip().upper()
    if not customer_id or not str(customer_id).strip():
        return ("为保护客户信息，查询订单详情需要同时提供下单时的客户编号（KH 开头）或下单手机号。"
                "请补充这两项信息，我再为您查询。")
    if oid not in ORDER_DETAIL_DB:
        return "未查询到该订单号对应的订单，请核对订单号是否正确，或致电服务热线 400-108-7908 核实。"
    if not order_owned_by(oid, customer_id):
        # 不回显任何凭证内容，避免模型在后续回复中复述用户身份信息
        return ("订单号与客户编号/手机号不匹配，无法查询该订单详情。"
                "请核对信息是否正确，或致电服务热线 400-108-7908 由人工协助核实。")
    o = ORDER_DETAIL_DB[oid]
    field = "预计送达" if o.get("预计送达") else "预计发货"
    return f"订单号：{oid}\n产品型号：{o['产品型号']}\n订单状态：{o['订单状态']}\n{field}：{o.get('预计送达') or o.get('预计发货')}"
