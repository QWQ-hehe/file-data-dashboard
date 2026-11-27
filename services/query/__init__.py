# -*- coding: utf-8 -*-
"""Query 层对外接口。

约定：外部模块只允许从这里导入 query_dashboard 和 rebuild，禁止直接导入子模块。
"""
from services.query.aggregator import build as rebuild
from services.query.aggregator import query_dashboard

__all__ = ["query_dashboard", "rebuild"]
