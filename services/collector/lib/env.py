# -*- coding: utf-8 -*-
"""环境变量初始化：固定 Playwright 浏览器安装路径到采集目录内（避开沙箱限制）。
必须在 import playwright 之前加载。
"""
import os

from services.shared.paths import PW_BROWSERS_DIR

# 浏览器驱动装在采集目录内，避免写入沙箱外的 AppData
os.environ.setdefault(
    "PLAYWRIGHT_BROWSERS_PATH", str(PW_BROWSERS_DIR)
)
# 国内镜像加速浏览器下载
os.environ.setdefault(
    "PLAYWRIGHT_DOWNLOAD_HOST", "https://cdn.npmmirror.com/binaries/playwright"
)
