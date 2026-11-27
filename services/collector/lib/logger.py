# -*- coding: utf-8 -*-
"""日志工具：同时输出到控制台和按天滚动的日志文件。"""
import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from services.collector.config.platforms import LOG_DIR

_LOGGER_CACHE = {}


def get_logger(name: str = "exporter") -> logging.Logger:
    if name in _LOGGER_CACHE:
        return _LOGGER_CACHE[name]

    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    fh = TimedRotatingFileHandler(
        LOG_DIR / f"{name}.log", when="midnight", backupCount=14, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    _LOGGER_CACHE[name] = logger
    return logger
