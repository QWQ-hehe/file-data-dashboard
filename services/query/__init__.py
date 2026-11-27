# -*- coding: utf-8 -*-
"""Query 层对外接口。

约定：外部模块只允许从这里导入 query_dashboard 和 rebuild，禁止直接导入子模块。
当前阶段：暂时桥接旧的 dashboard.build_data，待各子模块搬迁完成后切换内部实现。

桥接采用惰性加载（PEP 562）：dashboard.build_data 会反向依赖本包的子模块，
若在包初始化时立即 import 它会形成循环导入。
"""

__all__ = ["query_dashboard", "rebuild"]


def __getattr__(name):
    if name in __all__:
        from dashboard.build_data import query_dashboard, rebuild
        return {"query_dashboard": query_dashboard, "rebuild": rebuild}[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
