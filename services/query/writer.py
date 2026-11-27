# -*- coding: utf-8 -*-
"""职责：输出 data.js 等产物。

边界：不做聚合、不读原始文件。
依赖：无内部依赖（旁路）。
"""
import json

from services.shared.paths import DASHBOARD_DIR

OUT = DASHBOARD_DIR / "data.js"


def write_dashboard(data, path=OUT):
    body = ("/* 由 dashboard/build_data.py 自动生成，请勿手工编辑。\n"
            " * 口径：营业/门店汇总表 → 门店日指标；订单明细 → 结构/异常；推广花费每日单报表。\n"
            " * 生成时间：" + data["generatedAt"] + " */\n"
            "window.DASHBOARD = " +
            json.dumps(data, ensure_ascii=False, indent=1) + ";\n")
    path.write_text(body, encoding="utf-8")
