# -*- coding: utf-8 -*-
"""拟人化随机延时：给自动化点击之间加入不规则的停顿，避免机械化的固定节奏。"""
import random
import time

from services.collector.lib.logger import get_logger

log = get_logger("human")


def pause_page(page, lo: float = 1.0, hi: float = 2.5, reason: str = "") -> float:
    """页面上随机等待（走 wait_for_timeout，保持事件循环继续派发）。"""
    d = round(random.uniform(lo, hi), 2)
    page.wait_for_timeout(int(d * 1000))
    if reason:
        log.debug(f"随机停顿 {d}s（{reason}）")
    return d


def pause(lo: float = 1.0, hi: float = 2.5, reason: str = "") -> float:
    """无页面上下文时的随机等待。"""
    d = round(random.uniform(lo, hi), 2)
    time.sleep(d)
    if reason:
        log.debug(f"随机停顿 {d}s（{reason}）")
    return d


def report_interval(lo: float = 5.0, hi: float = 15.0) -> float:
    """两个报表之间的随机间隔。"""
    d = round(random.uniform(lo, hi), 1)
    log.info(f"报表间隔：随机等待 {d}s")
    time.sleep(d)
    return d
