# -*- coding: utf-8 -*-
"""Query 层对外接口。

约定：外部模块只允许从这里导入 query_dashboard 和 rebuild，禁止直接导入子模块。
当前阶段：暂时桥接旧的 dashboard.build_data，待各子模块搬迁完成后切换内部实现。
"""

# 临时桥接，确保 commit 1~4 期间外部调用不报错
from dashboard.build_data import query_dashboard, rebuild

__all__ = ["query_dashboard", "rebuild"]
