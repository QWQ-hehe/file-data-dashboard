# -*- coding: utf-8 -*-
"""采集编排与状态汇总。

从 dashboard/server.py 原样迁出：任务执行、授权/断开、清空数据、缺口核对、
平台状态汇总、上传表检查。不含 HTTP 路由与定时调度。
"""
import csv
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from dashboard.build_data import rebuild
from services.collector.config.platforms import DOWNLOAD_DIR, PLATFORMS
from services.collector.lib import accounts
from services.collector.state_store import (
    LOCK,
    SCHEDULE_FILE,
    load_state,
    load_tasks,
    save_state,
    save_tasks,
    set_paused,
)
from services.shared.paths import RAW_DIR, ROOT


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
        cmd = [sys.executable, "-m", "services.collector.export", "--platform", key,
               "--report", report, "--start", task["start"], "--end", task["end"], "--headless"]
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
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
    subprocess.Popen([sys.executable, "-m", "services.collector.login", platform],
                     cwd=str(ROOT), creationflags=flags,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def dashboard(filters):
    """看板筛选查询入口（步骤 3 迁入 services/query 后改为 re-export）。"""
    from dashboard.build_data import query_dashboard
    return query_dashboard(filters)


def handle_upload(payload):
    """保存上传表格到 data/raw/<平台>，返回归档信息与看板刷新提示。"""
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
    dest_dir = RAW_DIR / key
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
    return {"ok": True, "file": str(dest), "message": msg,
            "platform": key, "report": payload.get("report") or "", **info}
