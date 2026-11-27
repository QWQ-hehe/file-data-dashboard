# -*- coding: utf-8 -*-
"""本机取数服务：静态看板 + 采集 API。

用途：
    1. 托管 dashboard 静态文件（避免 file:// 无法 fetch）。
    2. 向「取数工作台」提供平台授权状态、可采集报表、任务队列。
    3. 调用 exporter/export.py 完成真实导出，调用 login.py 打开登录窗口。

启动：
    python server.py            # 默认 http://127.0.0.1:8788
    python server.py --port 9000
"""
import argparse
import csv
import json
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

BASE = Path(__file__).resolve().parent
EXPORTER = (BASE.parent / "exporter").resolve()
sys.path.insert(0, str(EXPORTER))
sys.path.insert(0, str(BASE))
import store_rel
from lib import accounts

from config.platforms import DOWNLOAD_DIR, PLATFORMS, STORAGE_DIR  # noqa: E402

RUNTIME = BASE / ".runtime"
RUNTIME.mkdir(exist_ok=True)
TASKS_FILE = RUNTIME / "tasks.json"
STATE_FILE = RUNTIME / "state.json"
SCHEDULE_FILE = RUNTIME / "schedule.json"
LOCK = threading.Lock()

sys.path.insert(0, str(BASE))
from build_data import query_dashboard, rebuild  # noqa: E402


def rebuild_dashboard():
    """汇总原始表 → data.js；失败不影响采集/上传主流程。"""
    try:
        return rebuild()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def build_message(summary):
    if not summary.get("ok"):
        return f"；看板汇总失败：{summary.get('error')}"
    k = summary.get("kpis") or {}
    gmv = k.get("gmv")
    orders = k.get("orders")
    if gmv is None:
        return "；看板暂无可用数据"
    mapping = summary.get("mapping") or {}
    match_text = (f" · 统一编码 {mapping['matchedUnifiedStores']} 家 / 待匹配 {mapping['unmatchedStores']} 个平台门店"
                  if "matchedUnifiedStores" in mapping else "")
    return (f"；看板已更新：营收 {gmv:,.2f} 元 · {orders or 0:,.0f} 单{match_text}"
            f"（刷新页面查看）")


ROOT = BASE.parent
RAW_DIR = ROOT / "data" / "raw"


def _clear_folder(folder: Path) -> int:
    """删除 folder 下所有文件与子目录，保留 folder 本身；返回删除项数。"""
    if not folder.exists():
        folder.mkdir(parents=True, exist_ok=True)
        return 0
    n = 0
    for child in list(folder.iterdir()):
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            try:
                child.unlink()
            except FileNotFoundError:
                pass
        n += 1
    return n


def wipe_data(include_login: bool = False, include_schedule: bool = False):
    """清空已采集/上传的数据并重建空看板。

    include_login=True ：同时清除三平台登录态（.authorized 标记），需重新登录。
    include_schedule=True ：同时重置自动采集计划为默认（未启用）。
    """
    counts = {}
    for key in list(PLATFORMS.keys()) + ["qimai"]:
        counts[f"download/{key}"] = _clear_folder(DOWNLOAD_DIR / key)
        counts[f"raw/{key}"] = _clear_folder(RAW_DIR / key)
    save_tasks([])
    save_state({"paused": {}})
    if include_schedule and SCHEDULE_FILE.exists():
        try:
            SCHEDULE_FILE.unlink()
        except FileNotFoundError:
            pass
        counts["schedule"] = 1
    if include_login:
        done = 0
        for key in PLATFORMS:
            try:
                disconnect(key)
                done += 1
            except Exception:
                pass
        counts["login"] = done
    summary = rebuild_dashboard()
    return {"ok": True, "counts": counts, "summary": summary}


CHANNEL = {"meituan": "美团外卖", "eleme": "饿了么", "jd": "京东秒送", "qimai": "企迈"}
COLOR = {"meituan": "#FFC300", "eleme": "#0085FF", "jd": "#E23A32", "qimai": "#00B578"}

# UI 报表清单：第二项为 exporter 的 report key；None 表示尚未接入
UI_REPORTS = {
    "meituan": [
        ("门店", "business"), ("订单", "orders"), ("商品", "goods"),
        ("评价", "review_traffic"),
        ("效果数据-标准推广", "effect_std"), ("效果数据-一站推广", "effect_uni"),
        ("品牌数据-标准推广", "brand_std"), ("品牌数据-一站推广", "brand_uni"),
    ],
    "eleme": [
        ("门店下载", "store"), ("订单下载", "orders"), ("商品下载", "goods"),
        ("评价下载", "review"), ("商家成长", "growth"), ("推广数据表", "promo"),
    ],
    "jd": [
        ("门店日报", "business"), ("订单明细", "orders"), ("商品数据", "goods"),
        ("评价明细", "review"), ("店铺评分", "store_score"),
    ],
    "qimai": [
        ("自助营业取数", "business"), ("自助商品取数", "goods"),
    ],
}


def _mtime_str(p: Path) -> str:
    if not p or not p.exists():
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))


def _latest_csv(key: str):
    folder = DOWNLOAD_DIR / key
    if not folder.exists():
        return None
    files = sorted(folder.glob("*.csv"), key=lambda f: f.stat().st_mtime)
    return files[-1] if files else None


def load_tasks():
    if not TASKS_FILE.exists():
        return []
    try:
        return json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_tasks(tasks):
    TASKS_FILE.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")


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


def _close_profile_browsers(profile_dir: Path):
    """结束正在使用该 profile 的 Chrome 进程，否则 cookie 文件被占用无法清除。"""
    if sys.platform != "win32":
        return
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{profile_dir}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=30,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception:
        pass


def _clear_profile(profile_dir: Path):
    """清空 profile 目录内容（cookie、会话、本地存储），保留目录本身。"""
    profile_dir.mkdir(parents=True, exist_ok=True)
    failed = []
    for child in list(profile_dir.iterdir()):
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        except Exception:
            failed.append(child.name)
    if failed:
        raise ValueError("登录数据仍被浏览器占用，请关闭该平台的浏览器窗口后重试")


def disconnect(key):
    """断开授权：关闭该 profile 的浏览器并清空登录数据，真正退出登录。"""
    if key not in PLATFORMS:
        raise ValueError("未知平台")
    busy = [t for t in load_tasks()
            if t.get("platform") == key and t.get("status") == "running"]
    if busy:
        raise ValueError("该平台正在采集，请等采集结束后再断开授权")

    profile = Path(PLATFORMS[key]["profile_dir"])
    _close_profile_browsers(profile)
    time.sleep(1.5)
    _clear_profile(profile)
    accounts.clear(key)
    set_paused(key, False)


def _authorized(key: str) -> bool:
    # login.py 在登录窗口关闭后写入 .authorized 标记；无标记即视为未授权
    return (Path(PLATFORMS[key]["profile_dir"]) / ".authorized").exists()


SCHEDULE_TIMES = ["06:00", "07:30", "09:00", "09:30", "10:00", "12:00", "14:30", "18:00", "21:00"]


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
        except Exception:
            pass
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


def _looks_truncated(text) -> bool:
    """原因缺失或明显被截断（过短且无结束标点）。"""
    t = (text or "").strip()
    return len(t) < 12 and not t.endswith(("。", "！", "？", "；", "!", ".", "?", ";"))


def _report_reason(task, report):
    """从整批任务消息「报表: 原因；报表: 原因」中拆出某报表的失败原因；无则返回空串。"""
    for seg in re.split(r"[；;]", (task.get("message") or "")):
        seg = seg.strip()
        if not (seg.startswith(f"{report}:") or seg.startswith(f"{report}：")):
            continue
        reason = seg.split(":", 1)[-1] if ":" in seg else seg.split("：", 1)[-1]
        reason = _clean_reason(reason)
        reason = reason.replace("，详见日志", "").replace(",详见日志", "").strip("，,。 ")
        return (reason or "失败")[:160]
    return ""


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


def _norm_date(v):
    s = str(v).strip()
    m = re.match(r"^(20\d{2})[-/.]?(\d{1,2})[-/.]?(\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None


def inspect_upload(path: Path, ext: str):
    """读取上传表：定位「日期」列，返回行数与日期覆盖情况。"""
    days, rows, cols = [], 0, 0
    try:
        if ext == ".csv":
            text = None
            for enc in ("gb18030", "utf-8-sig", "utf-8"):
                try:
                    text = path.read_text(encoding=enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                raise ValueError("无法识别文件编码")
            grid = list(csv.reader(text.splitlines()))
        else:
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            grid = [list(r) for r in wb[wb.sheetnames[0]].iter_rows(values_only=True)]
            wb.close()
        if not grid:
            return {"rows": 0, "cols": 0, "hasDate": False, "days": [], "from": "", "to": ""}
        rows = max(len(grid) - 1, 0)
        cols = len(grid[0])
        head = [str(c).strip() if c is not None else "" for c in grid[0]]
        idx = next((i for i, h in enumerate(head) if "日期" in h), None)
        if idx is not None:
            for line in grid[1:]:
                if idx < len(line):
                    d = _norm_date(line[idx])
                    if d:
                        days.append(d)
        days = sorted(set(days))
        return {"rows": rows, "cols": cols, "hasDate": idx is not None,
                "days": days[:60], "dayCount": len(days),
                "from": days[0] if days else "", "to": days[-1] if days else ""}
    except Exception as e:
        return {"rows": rows, "cols": cols, "hasDate": False, "days": [],
                "from": "", "to": "", "parseError": str(e)}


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


def _marker_time(key: str) -> str:
    marker = Path(PLATFORMS[key]["profile_dir"]) / ".authorized"
    if not marker.exists():
        return ""
    text = marker.read_text(encoding="utf-8-sig", errors="ignore").strip()
    return text[:16] if text else _mtime_str(marker)


def status():
    tasks = load_tasks()
    paused = load_state()["paused"]
    plats = []
    for key, pf in PLATFORMS.items():
        authorized = _authorized(key)
        last = _latest_csv(key)
        last_task = next((t for t in reversed(tasks) if t.get("platform") == key), None)
        account = accounts.get(key)
        if authorized and not account:
            accounts.ensure_async(key)  # 首次缺缓存时后台读取，不阻塞接口
        plats.append({
            "key": key,
            "name": pf["name"],
            "channel": CHANNEL.get(key, pf["name"]),
            "color": COLOR.get(key, "#1B6FF2"),
            "authorized": authorized,
            "account": account,
            "paused": bool(paused.get(key)),
            "lastLogin": _marker_time(key) if authorized else "",
            "lastCollect": _mtime_str(last),
            "lastResult": _last_result_text(last_task),
            "reports": [{"t": t, "key": k} for t, k in UI_REPORTS.get(key, [])],
        })
    return {
        "generatedAt": time.strftime("%Y-%m-%d %H:%M"),
        "platforms": plats,
        "tasks": tasks[-30:][::-1],
    }


def _last_result_text(task) -> str:
    """平台卡片「最近采集」摘要：成功的报表不再附带报错，只列失败原因。"""
    if not task:
        return ""
    names = {k: t for t, k in UI_REPORTS.get(task.get("platform"), []) if k}

    def _detail(failed):
        """相同原因合并展示，避免多条重复文本把摘要挤满。"""
        groups = {}
        for r, m in failed:
            groups.setdefault(m or "未成功", []).append(names.get(r, r))
        if len(groups) == 1:
            reason, reps = next(iter(groups.items()))
            return f"{'、'.join(reps)}：{reason}" if len(reps) <= 3 else f"原因：{reason}"
        return "；".join(f"{names.get(r, r)}：{m or '未成功'}" for r, m in failed)

    results = task.get("reportResults") or []
    if results:
        failed = [(r.get("report"), r.get("message")) for r in results
                  if r.get("status") != "success"]
        if not failed:
            return f"全部报表采集成功（{len(results)} 项）"
        return (f"成功 {len(results) - len(failed)} 项，失败 {len(failed)} 项；"
                f"{_detail(failed)}")[:300]

    # 旧任务：用产出文件判定成功项，仅对未产出文件的报表显示原因
    reports = task.get("reports") or []
    files = task.get("files") or []

    def _ok(r):
        return any(f"_{r}_" in Path(f).name for f in files)

    if task.get("status") == "success" or (reports and all(_ok(r) for r in reports)):
        return f"全部报表采集成功（{len(reports)} 项）" if reports else (task.get("message") or "")
    failed = []
    for r in reports:
        if _ok(r):
            continue
        reason = _report_reason(task, r)
        if not files and _looks_truncated(reason):
            reason = _report_reason(task, reports[0]) or _failure_reason(task.get("message", ""))
        failed.append((r, reason))
    if failed:
        return (f"成功 {len(reports) - len(failed)} 项，失败 {len(failed)} 项；"
                f"{_detail(failed)}")[:300]
    return _failure_reason(task.get("message")) if task.get("message") else ""


def _date_span(a: str, b: str, cap: int = 400):
    out = []
    d0, d1 = date.fromisoformat(a), date.fromisoformat(b)
    while d0 <= d1 and len(out) < cap:
        out.append(d0.isoformat())
        d0 += timedelta(days=1)
    return out


def _covered_dates(key: str, report: str):
    folder = DOWNLOAD_DIR / key
    dates = set()
    if not folder.exists():
        return dates
    for f in sorted(folder.glob(f"*_{report}_*.csv")):
        got = False
        try:
            with open(f, encoding="gb18030", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, None) or []
                idx = header.index("日期") if "日期" in header else -1
                if idx >= 0:
                    for row in reader:
                        if len(row) > idx:
                            d = row[idx].strip()
                            if len(d) == 8 and d.isdigit():
                                dates.add(f"{d[:4]}-{d[4:6]}-{d[6:]}")
                                got = True
        except Exception:
            continue
        if not got:
            m = re.search(r"_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})_", f.name)
            if m:
                dates.update(_date_span(m.group(1), m.group(2)))
    return dates


def compute_gaps(start=None, end=None, platform="all", report="all"):
    """按 平台 × 报表 × 日期 核对已导出文件覆盖情况。"""
    enabled = {p: [k for _, k in UI_REPORTS[p] if k] for p in PLATFORMS}
    names = {(p, k): t for p in UI_REPORTS for t, k in UI_REPORTS[p] if k}
    cover, earliest = {}, ""
    for p, reps in enabled.items():
        for k in reps:
            ds = _covered_dates(p, k)
            cover[(p, k)] = ds
            if ds:
                m = min(ds)
                earliest = m if (not earliest or m < earliest) else earliest

    yesterday = (date.today() - timedelta(days=1)).isoformat()
    start = start or earliest or yesterday
    end = end or yesterday
    if end > yesterday:
        end = yesterday
    if start > end:
        start = end
    days = _date_span(start, end)

    pairs = [(p, k) for p, reps in enabled.items() if platform in ("all", p)
             for k in reps if report in ("all", k)]
    gaps = [{"platform": p, "report": k, "reportName": names.get((p, k), k),
             "date": d, "type": "缺文件"}
            for p, k in pairs for d in days if d not in cover[(p, k)]]
    return {"start": start, "end": end, "checkedAt": datetime_now(),
            "total": len(pairs) * len(days), "gaps": gaps}


def fill_gaps(items):
    groups = {}
    for it in items or []:
        p, k, d = it.get("platform"), it.get("report"), it.get("date")
        if p in PLATFORMS and k and d:
            groups.setdefault((p, k), []).append(d)
    ids = []
    for (p, k), dates in groups.items():
        dates.sort()
        task = start_collect({"platform": p, "reports": [k], "start": dates[0],
                              "end": dates[-1], "source": "real"})
        ids.append(task["id"])
    return ids


def start_collect(payload):
    platform = payload.get("platform")
    if platform not in PLATFORMS:
        raise ValueError("未知平台")
    if load_state()["paused"].get(platform):
        raise ValueError("该平台已暂停采集，请先恢复采集")
    reports = [r for r in payload.get("reports") or []]
    if not reports:
        raise ValueError("请至少选择一个报表")
    start = payload.get("start")
    end = payload.get("end")
    if not start or not end:
        raise ValueError("请选择日期范围")
    if start > end:
        raise ValueError("起始日期不能晚于结束日期")

    task = {
        "id": f"t{int(time.time() * 1000)}",
        "platform": platform,
        "reports": reports,
        "start": start,
        "end": end,
        "source": payload.get("source", "real"),
        "status": "running",
        "message": "已提交，等待采集器启动",
        "reportResults": [],
        "files": [],
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "finishedAt": "",
    }
    with LOCK:
        tasks = load_tasks()
        tasks.append(task)
        save_tasks(tasks)
    threading.Thread(target=_run_task, args=(task["id"],), daemon=True).start()
    return task


def _update_task(task_id, **fields):
    with LOCK:
        tasks = load_tasks()
        for t in tasks:
            if t["id"] == task_id:
                t.update(fields)
                break
        save_tasks(tasks)


def _failure_reason(out: str) -> str:
    """从导出日志中提取一条可读的失败原因，忽略通用的「详见日志」提示。"""
    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    lines = [l for l in lines if "详见日志" not in l and not l.startswith("⚠️")]
    for line in reversed(lines):
        if re.search(r"(RuntimeError|TimeoutError|Error|错误|失败|未完成|超时|不存在|无权限|未检测到)", line):
            return _clean_reason(line)
    return _clean_reason(lines[-1]) if lines else "未知错误"


def _clean_reason(text: str) -> str:
    """去掉日志时间戳与「[级别] 模块:」前缀，只保留可读原因。"""
    t = re.sub(r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\s*", "", (text or "").strip())
    t = re.sub(r"^\[[A-Z]+\]\s*[\w.]+\s*[:：]\s*", "", t)
    t = re.sub(r"^playwright\._impl\._errors\.", "", t)
    return t[:160]


def _run_task(task_id):
    task = next((t for t in load_tasks() if t["id"] == task_id), None)
    if not task:
        return
    key = task["platform"]
    if task["source"] == "local":
        last = _latest_csv(key)
        if last:
            _update_task(task_id, status="success", finishedAt=datetime_now(),
                         message="本地样例：复用已有导出文件", files=[str(last)])
        else:
            _update_task(task_id, status="failed", finishedAt=datetime_now(),
                         message="本地样例：downloads 目录下没有可用文件")
        return

    files, errors, results = [], [], []
    for idx, report in enumerate(task["reports"]):
        if idx > 0:
            # 报表之间随机停顿，避免同一平台连续高频请求
            gap = round(random.uniform(5.0, 15.0), 1)
            _update_task(task_id, message=f"等待 {gap}s 后继续采集 {report} ...")
            time.sleep(gap)
        _update_task(task_id, message=f"正在采集 {report} ...")
        cmd = [sys.executable, str(EXPORTER / "export.py"), "--platform", key,
               "--report", report, "--start", task["start"], "--end", task["end"], "--headless"]
        try:
            proc = subprocess.run(cmd, cwd=str(EXPORTER), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=1800)
        except subprocess.TimeoutExpired:
            errors.append(f"{report}: 超时")
            results.append({"report": report, "status": "failed",
                            "message": "超时（超过 30 分钟）", "file": ""})
            continue
        out = (proc.stdout or "") + (proc.stderr or "")
        target = ""
        for line in out.splitlines():
            if "导出成功:" in line:
                target = line.split("导出成功:", 1)[1].strip()
        if proc.returncode == 0 and target:
            files.append(target)
            results.append({"report": report, "status": "success",
                            "message": "", "file": target})
        else:
            reason = _failure_reason(out)
            errors.append(f"{report}: {reason}")
            results.append({"report": report, "status": "failed",
                            "message": reason, "file": ""})

    if errors and not files:
        status, message = "failed", "；".join(errors)[:300]
    elif errors:
        status, message = "partial", "部分成功；" + "；".join(errors)[:200]
    else:
        status, message = "success", f"采集完成，导入 {len(files)} 个文件"

    if files:
        summary = rebuild_dashboard()
        message = (message + build_message(summary))[:300]
    _update_task(task_id, status=status, finishedAt=datetime_now(),
                 message=message, files=files, reportResults=results)


def datetime_now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def open_login(platform):
    if platform not in PLATFORMS:
        raise ValueError("未知平台")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([sys.executable, str(EXPORTER / "login.py"), platform],
                     cwd=str(EXPORTER), creationflags=flags,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        # 看板数据与页面每次刷新都取最新，避免浏览器缓存旧 data.js
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/api/dashboard"):
            q = parse_qs(urlparse(self.path).query)
            filters = {k: (q.get(k) or [""])[0].strip()
                       for k in ("platform", "store", "start", "end", "province", "city", "operator")}
            for key, label in (("start", "起始日期"), ("end", "结束日期")):
                value = filters[key]
                if value:
                    try:
                        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                            raise ValueError
                        date.fromisoformat(value)
                    except ValueError:
                        self._json({"error": f"{label}格式不正确，请使用 YYYY-MM-DD 格式（例如 2026-11-24）"}, 400)
                        return
            if filters["start"] and filters["end"] and filters["start"] > filters["end"]:
                self._json({"error": "起始日期不能晚于结束日期"}, 400)
                return
            try:
                self._json(query_dashboard(filters))
            except Exception as exc:
                self._json({"error": str(exc)}, 500)
            return
        if self.path.startswith("/api/status"):
            self._json(status())
            return
        if self.path.startswith("/api/tasks"):
            self._json({"tasks": load_tasks()[-30:][::-1]})
            return
        if self.path.startswith("/api/schedule"):
            plans = load_schedule()["plans"]
            self._json({"plans": plans, "progress": schedule_progress(),
                        "times": SCHEDULE_TIMES, "reports": UI_REPORTS})
            return
        if self.path.startswith("/api/store/"):
            self._store_get()
            return
        if self.path.startswith("/api/gaps"):
            q = parse_qs(urlparse(self.path).query)
            self._json(compute_gaps(
                (q.get("start") or [""])[0] or None,
                (q.get("end") or [""])[0] or None,
                (q.get("platform") or ["all"])[0],
                (q.get("report") or ["all"])[0],
            ))
            return
        super().do_GET()

    def _store_get(self):
        q = parse_qs(urlparse(self.path).query)
        tab = (q.get("tab") or ["info"])[0]
        path = self.path.split("?")[0].rstrip("/")
        try:
            if path.endswith("/list"):
                store_rel.seed_if_empty()
                filt = {k[2:]: v[0] for k, v in q.items() if k.startswith("f_") and v and v[0]}
                self._json(store_rel.list_rows(tab, (q.get("kw") or [""])[0], filt))
            elif path.endswith("/schema"):
                store_rel.seed_if_empty()
                self._json(store_rel.schema(tab))
            elif path.endswith("/template"):
                data = store_rel.template_xlsx(tab)
                name = "门店信息表模板.xlsx" if tab == "info" else "门店活动配置模板.xlsx"
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''" + quote(name))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self._json({"error": "未知操作"}, 404)
        except Exception as exc:
            self._json({"error": str(exc)}, 400)

    def _store_post(self, payload):
        path = self.path.split("?")[0].rstrip("/")
        tab = payload.get("tab") or "info"
        try:
            if path.endswith("/create"):
                self._json(store_rel.create_row(tab, payload.get("row") or {}))
            elif path.endswith("/update"):
                self._json(store_rel.update_row(tab, payload.get("id"), payload.get("row") or {}))
            elif path.endswith("/delete"):
                self._json(store_rel.delete_rows(tab, payload.get("ids")))
            elif path.endswith("/bulk"):
                self._json(store_rel.bulk_update(tab, payload.get("ids"), payload.get("row") or {}))
            elif path.endswith("/schema/add"):
                self._json(store_rel.add_column(tab, payload.get("name"),
                                                payload.get("type") or "TEXT"))
            elif path.endswith("/schema/drop"):
                self._json(store_rel.drop_column(tab, payload.get("name")))
            elif path.endswith("/schema/update"):
                self._json(store_rel.update_schema(tab, payload.get("columns")))
            elif path.endswith("/schema/check"):
                self._json(store_rel.update_schema(tab, payload.get("columns"), validate_only=True))
            elif path.endswith("/import"):
                import base64
                content = base64.b64decode(payload.get("content") or "")
                self._json(store_rel.import_xlsx(tab, content))
            elif path.endswith("/options"):
                self._json(store_rel.set_options(tab, payload.get("field"), payload.get("values")))
            elif path.endswith("/mapping/sync"):
                self._json(store_rel.sync_mapping())
            elif path.endswith("/mapping/autolink"):
                self._json(store_rel.auto_link())
            elif path.endswith("/mapping/bind"):
                self._json(store_rel.bind_mapping(payload.get("id"), payload.get("code")))
            elif path.endswith("/mapping/unbind"):
                self._json(store_rel.unbind_mapping(payload.get("id")))
            else:
                self._json({"error": "未知操作"}, 404)
        except Exception as exc:
            self._json({"error": str(exc)}, 400)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._json({"error": "请求体不是合法 JSON"}, 400)
            return
        try:
            if self.path.startswith("/api/store/"):
                self._store_post(payload)
                return
            if self.path.startswith("/api/schedule"):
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
                self._json({"ok": True, "plans": data["plans"], "progress": schedule_progress()})
            elif self.path.startswith("/api/upload"):
                import base64
                name = str(payload.get("filename") or "").strip()
                ext = Path(name).suffix.lower()
                if ext not in (".xls", ".xlsx", ".csv"):
                    raise ValueError("仅支持 xls / xlsx / csv 格式的表格文件")
                key = payload.get("platform")
                if key not in PLATFORMS:
                    raise ValueError("未知平台")
                raw = base64.b64decode(payload.get("data") or "")
                if not raw:
                    raise ValueError("文件内容为空")
                if len(raw) > 100 * 1024 * 1024:
                    raise ValueError("单个文件不能超过 100MB")
                dest_dir = BASE.parent / "data" / "raw" / key
                dest_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                dest = dest_dir / f"{Path(name).stem}_{stamp}{ext}"
                dest.write_bytes(raw)
                info = inspect_upload(dest, ext)
                msg = f"已归档 {dest.name}"
                if info.get("hasDate"):
                    msg += f"，共 {info['rows']} 行，日期 {info['from'] or '—'} 至 {info['to'] or '—'}"
                else:
                    msg += f"，共 {info['rows']} 行，未找到「日期」列"
                if payload.get("updateDb", True) and info.get("rows"):
                    msg += build_message(rebuild_dashboard())
                self._json({"ok": True, "file": str(dest), "message": msg,
                            "platform": key, "report": payload.get("report") or "", **info})
            elif self.path.startswith("/api/rebuild"):
                summary = rebuild_dashboard()
                self._json({"ok": bool(summary.get("ok")),
                            "message": build_message(summary).lstrip("；"),
                            "summary": summary})
            elif self.path.startswith("/api/clear"):
                r = wipe_data(include_login=False, include_schedule=False)
                self._json({**r, "message": "已清除采集与上传数据，登录态和采集计划已保留"})
            elif self.path.startswith("/api/reset"):
                r = wipe_data(include_login=True, include_schedule=True)
                self._json({**r, "message": "已全部重置：数据、登录态、采集计划均已清空，需重新登录后采集"})
            elif self.path.startswith("/api/gaps/fill"):
                self._json({"ok": True, "ids": fill_gaps(payload.get("items"))})
            elif self.path.startswith("/api/collect"):
                self._json({"ok": True, "task": start_collect(payload)})
            elif self.path.startswith("/api/auth"):
                open_login(payload.get("platform"))
                self._json({"ok": True, "message": "已打开登录窗口"})
            elif self.path.startswith("/api/pause"):
                key = payload.get("platform")
                if key not in PLATFORMS:
                    raise ValueError("未知平台")
                set_paused(key, payload.get("paused"))
                self._json({"ok": True, "paused": bool(payload.get("paused"))})
            elif self.path.startswith("/api/disconnect"):
                disconnect(payload.get("platform"))
                self._json({"ok": True, "message": "已断开授权，登录态已失效"})
            else:
                self._json({"error": "未知接口"}, 404)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": f"服务异常: {e}"}, 500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=schedule_worker, daemon=True).start()
    print(f"取数服务已启动: http://127.0.0.1:{args.port}/index.html")
    print(f"exporter 目录: {EXPORTER}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
