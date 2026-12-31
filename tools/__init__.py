# -*- coding: utf-8 -*-
"""智能客服工具包"""
from tools.business import (
    query_company_info,
    query_product_list,
    query_product_detail,
    query_support_info,
    query_news,
    query_knowledge_base,
    query_customer_orders,
    query_order_detail,
)
from tools.general import get_current_time

BUSINESS_TOOLS = [
    query_company_info,
    query_product_list,
    query_product_detail,
    query_support_info,
    query_news,
    query_knowledge_base,
    query_customer_orders,
    query_order_detail,
    get_current_time,
]
