# -*- coding: utf-8 -*-
"""职责：门店维度的查询与过滤。

边界：不互相 import 维度模块、不做聚合、不直接读文件。
依赖：依赖 extractor。
"""
import sqlite3

from services.query.extractor import INCLUDE, norm_id, normalize_region
from services.shared.paths import DB_PATH

STORE_ID_FIELDS = {"meituan": "M门店id", "eleme": "E门店id", "jd": "J门店id"}


def load_store_map():
    """门店信息维护表 → 各平台门店 ID 映射；重复 ID 不做猜测匹配。"""
    maps = {p: {} for p in INCLUDE}
    if not DB_PATH.exists():
        return maps
    with sqlite3.connect(str(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            'SELECT "统一编码", "统一名称", "省份", "城市", "操盘手", "状态", '
            '"M门店id", "E门店id", "J门店id" FROM "dim_store_relation"'
        ).fetchall()
    for row in rows:
        code = str(row["统一编码"] or "").strip()
        if not code:
            continue
        rel = {"code": code, "name": str(row["统一名称"] or "").strip(),
               "city": normalize_region(row["城市"]), "province": normalize_region(row["省份"], province=True),
               "operator": str(row["操盘手"] or "").strip(),
               "closed": str(row["状态"] or "").strip() == "闭店"}
        for platform, field in STORE_ID_FIELDS.items():
            sid = norm_id(row[field])
            if not sid:
                continue
            previous = maps[platform].get(sid)
            if previous is not None and previous.get("code") != code:
                maps[platform][sid] = None
            elif sid not in maps[platform]:
                maps[platform][sid] = rel
    return maps


def store_identity(platform, sid, store, store_map):
    """附加统一编码；未匹配门店使用平台内独立键，保证数据不丢失。"""
    sid = norm_id(sid)
    store = str(store or "").strip()
    rel = store_map.get(platform, {}).get(sid)
    has_store = bool(sid or store)
    if rel:
        return {"storeKey": rel["code"], "storeCode": rel["code"],
                "store": rel["name"] or store, "platformStore": store,
                "platformStoreId": sid, "matched": True,
                "city": rel["city"], "province": rel["province"],
                "operator": rel["operator"], "closed": rel.get("closed", False)}
    fallback = sid or store
    return {"storeKey": f"{platform}:{fallback}" if has_store else "",
            "storeCode": "", "store": store, "platformStore": store,
            "platformStoreId": sid, "matched": False if has_store else None,
            "city": "", "province": "", "operator": "", "closed": False}
