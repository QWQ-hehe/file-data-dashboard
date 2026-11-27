# -*- coding: utf-8 -*-
"""任务 / 状态 / 采集计划的 JSON 持久化。

Web 线程与后台采集线程共享同一份文件与同一把锁，
跨模块读写必须统一走这里，避免各自 new 一把锁导致并发写坏 JSON。
"""
import json
import threading

from services.shared.paths import RUNTIME_DIR

RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
TASKS_FILE = RUNTIME_DIR / "tasks.json"
STATE_FILE = RUNTIME_DIR / "state.json"
SCHEDULE_FILE = RUNTIME_DIR / "schedule.json"

# 进程内共享锁：任务队列的读改写必须持有它
LOCK = threading.Lock()


def load_tasks():
    if not TASKS_FILE.exists():
        return []
    try:
        return json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_tasks(tasks):
    TASKS_FILE.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")


def recent_tasks(limit=30):
    """最近 N 条任务，新的在前。"""
    return load_tasks()[-limit:][::-1]


def load_state():
    if not STATE_FILE.exists():
        return {"paused": {}}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        data.setdefault("paused", {})
        return data
    except Exception:
        return {"paused": {}}


def save_state(data):
    STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def set_paused(key, paused):
    data = load_state()
    data["paused"][key] = bool(paused)
    save_state(data)
