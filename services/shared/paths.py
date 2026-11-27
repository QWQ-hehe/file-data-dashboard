# -*- coding: utf-8 -*-
"""统一路径常量。

规则：项目内所有路径都必须从这里派生，禁止再用 BASE.parent / dirname(__file__) 反推目录。
"""
from pathlib import Path

# 项目根目录（services/shared/paths.py 向上三级）
ROOT = Path(__file__).resolve().parents[2]

SERVICES_DIR = ROOT / "services"
COLLECTOR_DIR = SERVICES_DIR / "collector"
SHARED_DIR = SERVICES_DIR / "shared"

# 数据（原始表 + 汇总库 + 导出/下载 + 人工归集）
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DB_PATH = DATA_DIR / "unified.db"
EXPORT_DIR = DATA_DIR / "export"
DOWNLOAD_DIR = DATA_DIR / "downloads"

# 前端静态资源
WEB_DIR = ROOT / "web"
STATIC_DIR = WEB_DIR

# 看板运行时（任务队列 / 状态 / 采集计划 / 缓存）
RUNTIME_DIR = ROOT / "runtime"
CACHE_DIR = RUNTIME_DIR / "cache"

# 采集侧工作目录
STORAGE_DIR = COLLECTOR_DIR / "storage"
PROFILES_DIR = STORAGE_DIR
LOG_DIR = COLLECTOR_DIR / "logs"
SCREENSHOT_DIR = LOG_DIR / "screenshots"
PW_BROWSERS_DIR = COLLECTOR_DIR / ".pw-browsers"
