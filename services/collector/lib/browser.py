# -*- coding: utf-8 -*-
"""浏览器启动封装。统一使用 persistent context，登录态自动持久化到 profile 目录，
下次启动直接复用，无需手动保存/加载 storageState。
"""
from pathlib import Path

from services.collector.lib.logger import get_logger

log = get_logger("browser")

DEFAULT_ARGS = [
    "--start-maximized",
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
]


def launch_persistent(playwright, user_data_dir, headless: bool = False,
                      downloads_path: Path = None):
    """启动一个带持久化用户数据目录的 chromium context。"""
    user_data_dir = Path(user_data_dir)
    user_data_dir.mkdir(parents=True, exist_ok=True)
    if downloads_path is None:
        downloads_path = user_data_dir.parent / "_downloads"
    downloads_path = Path(downloads_path)
    downloads_path.mkdir(parents=True, exist_ok=True)
    log.info(f"启动 persistent context: profile={user_data_dir} headless={headless} "
             f"downloads={downloads_path}")
    kwargs = dict(
        user_data_dir=str(user_data_dir),
        headless=headless,
        args=DEFAULT_ARGS,
        locale="zh-CN",
        viewport=None,  # 配合 --start-maximized 使用窗口大小
        accept_downloads=True,
        downloads_path=str(downloads_path),
    )
    try:
        context = playwright.chromium.launch_persistent_context(**kwargs)
    except Exception as e:
        if "Executable doesn't exist" not in str(e):
            raise
        log.warning("内置 Chromium 缺失，回退到本机 Chrome 启动")
        context = playwright.chromium.launch_persistent_context(channel="chrome", **kwargs)
    # 保存下载目录路径，供后续使用
    context._downloads_path = downloads_path
    return context


def safe_close(context):
    """关闭 context，吞掉 TargetClosedError 等异常，避免清理路径报错。"""
    try:
        if context is not None:
            context.close()
    except Exception as e:
        log.warning(f"关闭 context 时异常（忽略）: {e}")
