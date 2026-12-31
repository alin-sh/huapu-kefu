# -*- coding: utf-8 -*-
"""订单数据：全部挂靠在客户账户名下（模拟登录态/CRM），没有游离的示例订单

安全约定：订单详情查询必须同时通过「订单号 + 归属客户凭证（客户编号 KH… 或下单手机号）」
双重校验，两项都匹配才返回明细。任何单独持有订单号的人都查不到他人订单。
"""

import re

CUSTOMER_ORDERS_DB = {
    "KH20260088": {"客户名称": "苏州精密检测科技有限公司", "订单列表": ["SO2026120001", "SO2026120002"]},
    "13800001234": {"客户名称": "苏州精密检测科技有限公司", "订单列表": ["SO2026120001", "SO2026120002"]},
}

ORDER_DETAIL_DB = {
    "SO2026120001": {"产品型号": "S6000高效液相色谱仪", "订单状态": "已发货（物流单号 SF1234567890）", "预计送达": "2026-12-10"},
    "SO2026120002": {"产品型号": "Chromloong色谱信息管理系统", "订单状态": "生产中", "预计发货": "2026-12-18"},
}

# 反向索引：订单号 -> 拥有该订单的客户凭证集合
_ORDER_OWNERS: dict[str, set[str]] = {}
for _cust_key, _cust in CUSTOMER_ORDERS_DB.items():
    for _oid in _cust["订单列表"]:
        _ORDER_OWNERS.setdefault(_oid.upper(), set()).add(_cust_key.upper())
        if _cust_key.isdigit():
            _ORDER_OWNERS[_oid.upper()].add(_cust_key)

_ORDER_ID_RE = re.compile(r"^SO\d{8,}$", re.I)
_CUSTOMER_ID_RE = re.compile(r"^(KH\d{6,}|\d{11})$", re.I)


def normalize_customer_id(raw: str) -> str:
    """归一化客户凭证：去空格；KH 编号转大写，手机号原样保留。"""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    return s.upper() if s.upper().startswith("KH") else s


def order_owned_by(order_id: str, customer_id: str) -> bool:
    """判断某客户凭证是否拥有该订单。订单号与凭证都必须合法且相互匹配。"""
    oid = str(order_id or "").strip().upper()
    cid = normalize_customer_id(customer_id)
    if not _ORDER_ID_RE.match(oid) or not _CUSTOMER_ID_RE.match(cid):
        return False
    owners = _ORDER_OWNERS.get(oid)
    if not owners:
        return False
    return cid in owners
