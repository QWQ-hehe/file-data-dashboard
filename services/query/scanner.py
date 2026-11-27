# -*- coding: utf-8 -*-
"""职责：扫描发现数据源文件/目录。

边界：不解析内容、不做维度过滤、不读取文件内容。
依赖：无内部依赖（最底层）。
"""
from services.shared.paths import DOWNLOAD_DIR, RAW_DIR


def scan_files():
    files = []
    for folder, source in ((DOWNLOAD_DIR, "auto"), (RAW_DIR, "upload")):
        if not folder.exists():
            continue
        for f in folder.rglob("*"):
            if f.suffix.lower() in (".csv", ".xls", ".xlsx"):
                files.append((f, source, f.stat().st_mtime))
    files.sort(key=lambda x: x[2])
    return files
