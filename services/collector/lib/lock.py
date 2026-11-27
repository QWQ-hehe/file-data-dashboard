# -*- coding: utf-8 -*-
"""采集互斥锁：同一平台的采集任务串行执行，避免并发抢占同一个浏览器配置。

实现：基于 Windows 文件锁（msvcrt.locking），跨进程生效；
进程退出（含崩溃）时系统自动释放，不会残留死锁。
"""
import msvcrt
import time
from contextlib import contextmanager

from services.collector.lib.logger import get_logger
from services.shared.paths import STORAGE_DIR

log = get_logger("lock")

LOCK_DIR = STORAGE_DIR


@contextmanager
def platform_lock(key: str, timeout: int = 900, poll: float = 3.0):
    """获取指定平台的独占采集锁；等待超时抛 RuntimeError。"""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = LOCK_DIR / f".lock_{key}"
    fh = open(path, "a+b")
    deadline = time.time() + timeout
    waited = False
    while True:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if not waited:
                log.warning(f"{key} 已有采集任务在运行，等待其结束（最多 {timeout // 60} 分钟）")
                waited = True
            if time.time() >= deadline:
                fh.close()
                raise RuntimeError(f"{key} 采集锁等待超时：另一个采集任务仍在运行")
            time.sleep(poll)
    try:
        yield
    finally:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        fh.close()
