# -*- coding: utf-8 -*-
"""采集计划：读写 schedule.json、到点下发采集、进度汇总。

从 dashboard/server.py 原样迁出，供 Web 路由与后台调度线程共用。
"""
import json
import time
from datetime import date, timedelta
from pathlib import Path

from services.collector.config.platforms import PLATFORMS
from services.collector.lib.logger import get_logger
from services.collector.pipeline import (
    UI_REPORTS,
    _failure_reason,
    _looks_truncated,
    _report_reason,
    datetime_now,
    start_collect,
)
from services.collector.state_store import (
    SCHEDULE_FILE,
    load_state,
    load_tasks,
)


SCHEDULE_TIMES = ["06:00", "07:30", "09:00", "09:30", "10:00", "12:00", "14:30", "18:00", "21:00"]

logger = get_logger("scheduler")


def _default_schedule():
    plans = {}
    for key in PLATFORMS:
        plans[key] = {
            "enabled": False,
            "time": {"meituan": "09:30", "eleme": "10:00", "jd": "10:30", "qimai": "11:00"}.get(key, "09:30"),
            "reports": [k for _, k in UI_REPORTS.get(key, []) if k],
            "lastRunDate": "",
            "lastRunAt": "",
            "lastError": "",
        }
    return {"plans": plans}


def load_schedule():
    data = _default_schedule()
    if SCHEDULE_FILE.exists():
        try:
            saved = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            for key, plan in (saved.get("plans") or {}).items():
                if key in data["plans"]:
                    data["plans"][key].update(plan)
        except json.JSONDecodeError as exc:
            # 文件被截断/多写括号等：回退默认计划，但不能静默
            logger.warning("采集计划文件内容损坏，已回退默认计划：%s (%s)", SCHEDULE_FILE, exc)
        except Exception as exc:
            logger.warning("采集计划文件读取失败，已回退默认计划：%s (%s)", SCHEDULE_FILE, exc)
    return data


def save_schedule(data):
    SCHEDULE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _next_run(plan):
    if not plan.get("enabled"):
        return ""
    now = time.localtime()
    today = date.today().isoformat()
    if plan.get("lastRunDate") != today and time.strftime("%H:%M") < plan.get("time", "00:00"):
        return f"{today} {plan['time']}"
    return f"{(date.today() + timedelta(days=1)).isoformat()} {plan.get('time', '')}"


def schedule_progress():
    """按计划报表统计近 7 天内最近一次任务的完成情况，供进度面板使用。"""
    plans = load_schedule()["plans"]
    since = (date.today() - timedelta(days=6)).isoformat()
    tasks = [t for t in load_tasks() if (t.get("createdAt") or "")[:10] >= since]
    out = {}
    for key, plan in plans.items():
        names = {k: t for t, k in UI_REPORTS.get(key, []) if k}
        items = []
        for report in plan["reports"]:
            matched = next(
                (t for t in reversed(tasks)
                 if t.get("platform") == key and report in (t.get("reports") or [])),
                None,
            )
            status = "待执行"
            message = ""
            if matched:
                # 优先使用该报表自己的执行结果，避免整批任务的消息串到成功项上
                per = next((r for r in (matched.get("reportResults") or [])
                            if r.get("report") == report), None)
                if per:
                    status = {"success": "已完成", "failed": "失败"}.get(
                        per.get("status"), "待执行")
                    message = "" if per.get("status") == "success" else (per.get("message") or "")
                else:
                    # 旧任务没有 reportResults：以该任务产出的文件判断成功与否
                    raw = matched.get("status")
                    files = matched.get("files") or []
                    has_file = any(f"_{report}_" in Path(f).name for f in files)
                    if has_file or raw == "success":
                        status, message = "已完成", ""
                    elif raw in ("partial", "failed"):
                        status = "失败"
                        message = _report_reason(matched, report)
                        if not files and _looks_truncated(message):
                            # 整批未产出文件时原因一致；消息被截断则取首个报表的完整原因
                            first = (matched.get("reports") or [""])[0]
                            message = (_report_reason(matched, first)
                                       or _failure_reason(matched.get("message", "")))
                    else:
                        status = {"running": "进行中"}.get(raw, "待执行")
            items.append({
                "report": report,
                "name": names.get(report, report),
                "status": status,
                "when": (matched or {}).get("finishedAt") or (matched or {}).get("createdAt", ""),
                "taskId": (matched or {}).get("id", ""),
                "message": message,
                "date": (matched or {}).get("start", ""),
                "files": [Path(f).name for f in (matched or {}).get("files", [])],
            })
        done = sum(1 for i in items if i["status"] == "已完成")
        latest = next((t for t in reversed(tasks) if t.get("platform") == key), None)
        out[key] = {
            "name": PLATFORMS[key]["name"],
            "total": len(items),
            "done": done,
            "items": items,
            "enabled": bool(plan.get("enabled")),
            "time": plan.get("time", ""),
            "lastRunAt": plan.get("lastRunAt", ""),
            "lastError": plan.get("lastError", ""),
            "nextRun": _next_run(plan),
            "window": {"from": since, "to": date.today().isoformat()},
            "latest": {
                "id": latest.get("id", ""), "status": latest.get("status", ""),
                "createdAt": latest.get("createdAt", ""), "finishedAt": latest.get("finishedAt", ""),
                "start": latest.get("start", ""), "end": latest.get("end", ""),
                "message": latest.get("message", ""),
            } if latest else None,
        }
    return out


def schedule_worker():
    """每 20 秒检查一次计划；到点且当日未执行时自动下发采集（取昨天）。"""
    while True:
        try:
            hhmm = time.strftime("%H:%M")
            today = date.today().isoformat()
            data = load_schedule()
            paused = load_state()["paused"]
            changed = False
            for key, plan in data["plans"].items():
                if not plan.get("enabled") or plan.get("lastRunDate") == today:
                    continue
                if plan.get("time") != hhmm or paused.get(key):
                    continue
                yesterday = (date.today() - timedelta(days=1)).isoformat()
                try:
                    start_collect({"platform": key, "reports": plan["reports"],
                                   "start": yesterday, "end": yesterday, "source": "auto"})
                    plan["lastError"] = ""
                except Exception as e:
                    plan["lastError"] = str(e)
                plan["lastRunDate"] = today
                plan["lastRunAt"] = datetime_now()
                changed = True
            if changed:
                save_schedule(data)
        except Exception:
            pass
        time.sleep(20)


def view():
    """计划面板数据：各平台计划 + 近 7 天进度 + 可选时间 + 报表清单。"""
    plans = load_schedule()["plans"]
    return {"plans": plans, "progress": schedule_progress(),
            "times": SCHEDULE_TIMES, "reports": UI_REPORTS}


def update_plan(payload):
    """更新单个平台的采集计划（启用/时间/报表），返回更新后的计划与进度。"""
    key = payload.get("platform")
    data = load_schedule()
    plan = data["plans"].get(key)
    if not plan:
        raise ValueError("该平台暂不支持自动取数")
    if "enabled" in payload:
        plan["enabled"] = bool(payload["enabled"])
    if payload.get("time"):
        if payload["time"] not in SCHEDULE_TIMES:
            raise ValueError("执行时间不在可选范围")
        plan["time"] = payload["time"]
        plan["lastRunDate"] = ""
    if "reports" in payload:
        valid = {k for _, k in UI_REPORTS.get(key, []) if k}
        reports = [r for r in payload["reports"] if r in valid]
        if not reports:
            raise ValueError("请至少选择一张表")
        plan["reports"] = reports
    save_schedule(data)
    return {"ok": True, "plans": data["plans"], "progress": schedule_progress()}
