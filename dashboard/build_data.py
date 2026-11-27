# -*- coding: utf-8 -*-
"""兼容层：看板数据构建已迁移至 services/query/。

本文件不再包含业务实现，仅保留两个旧入口供既有调用方使用，
Commit 5 清理完引用后删除。
"""
from services.query.aggregator import build as rebuild
from services.query.aggregator import query_dashboard

__all__ = ["query_dashboard", "rebuild"]

if __name__ == "__main__":
    import json
    print(json.dumps(rebuild(), ensure_ascii=False, indent=2))
