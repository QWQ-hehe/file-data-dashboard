# -*- coding: utf-8 -*-
"""职责：区域维度的查询与过滤。

边界：不互相 import 维度模块、不做聚合、不直接读文件。
依赖：依赖 extractor。

说明：省市名称归一化（normalize_region + REGION_ALIASES）是纯清洗函数，
同时被 stores（维表城市/省份）与聚合层（筛选参数）使用；为避免 stores → regions
的维度模块互相依赖，当前放在 extractor 作为基础清洗工具。本模块留待
Commit 4 接入区域维度的筛选/分组逻辑。
"""
