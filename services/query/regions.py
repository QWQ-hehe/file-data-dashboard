# -*- coding: utf-8 -*-
"""职责：区域维度的查询与过滤。

边界：不互相 import 维度模块、不做聚合、不直接读文件。
依赖：依赖 extractor。

说明：省市名称归一化（normalize_region + REGION_ALIASES）是纯清洗函数，
同时被 stores（维表城市/省份）与聚合层（筛选参数）使用；为避免 stores → regions
的维度模块互相依赖，当前放在 extractor 作为基础清洗工具。本模块留待
Commit 4 接入区域维度的筛选/分组逻辑。
"""
from services.query.extractor import normalize_region


def region_options(store_list):
    """从门店清单推导去重排序的省份/城市选项。"""
    return {
        "provinces": sorted({x["province"] for x in store_list if x["province"]}),
        "cities": sorted({x["city"] for x in store_list if x["city"]}),
    }


def region_match(rec, provinces, cities):
    """地区筛选谓词：入参为已归一化的多选集合，空集合表示不限。"""
    if provinces:
        if normalize_region(rec.get("province") or "", province=True) not in provinces:
            return False
    if cities:
        if normalize_region(rec.get("city") or "") not in cities:
            return False
    return True
