# -*- coding: utf-8 -*-
"""可观测下载闭环。

经验教训：下载失败必须先分岔——
  - 未触发 download 事件：问题在导出动作未生效 / 弹窗未处理 / 请求被拦截
  - 已触发但文件为空：问题在 saveAs 异常 / 路径不可写 / 过滤过严
不要靠盲目延长等待和扩大搜索范围兜底。
"""
from pathlib import Path
from typing import Callable, Optional

from services.collector.lib.logger import get_logger

log = get_logger("download")


def do_export_and_download(
    page,
    trigger_action: Callable[[], None],
    target_path: Path,
    timeout: int = 180000,
) -> Optional[str]:
    """包裹导出触发动作，监听 download 事件并保存到 target_path。

    返回保存成功的绝对路径字符串；失败返回 None。
    用 context.expect_download 替代 page.expect_download，确保跨 iframe 下载也能捕获。
    """
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    log.info(f"注册下载监听，目标文件: {target_path}")
    try:
        with page.expect_download(timeout=timeout) as dl_info:
            trigger_action()
        download = dl_info.value
    except Exception as e:
        log.error(
            f"未触发 download 事件（导出动作可能未生效 / 有确认弹窗未处理 / 请求被拦截）: {e}"
        )
        return None

    suggested = download.suggested_filename
    log.info(f"download 事件已触发 -> suggested_filename={suggested}")
    suggested_suffix = Path(suggested).suffix
    if suggested_suffix and target_path.suffix.lower() != suggested_suffix.lower():
        target_path = target_path.with_suffix(suggested_suffix)
        log.info(f"按服务器实际格式调整扩展名: {target_path}")

    try:
        download.save_as(str(target_path))
    except Exception as e:
        log.error(f"saveAs 失败: {e}")
        return None

    if target_path.exists() and target_path.stat().st_size > 0:
        size = target_path.stat().st_size
        log.info(f"下载确认成功: {target_path} ({size} bytes)")
        return str(target_path)

    log.error(f"下载失败：文件不存在或为空 -> {target_path}")
    return None
