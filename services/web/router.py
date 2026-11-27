# -*- coding: utf-8 -*-
"""HTTP 路由层：只做 参数解析 → 调业务函数 → 序列化响应。

业务实现全部在 services/collector 下，这里不得读写 tasks.json、不得起子进程。
"""
import json
import re
from datetime import date
from http.server import SimpleHTTPRequestHandler
from urllib.parse import parse_qs, quote, urlparse

from services.store import store_rel
from services.collector.config.platforms import PLATFORMS
from services.collector.pipeline import (
    build_message,
    compute_gaps,
    disconnect,
    fill_gaps,
    handle_upload,
    open_login,
    rebuild_dashboard,
    start_collect,
    status,
    wipe_data,
)
from services.collector.pipeline import dashboard as dashboard_query
from services.collector.scheduler import update_plan, view as schedule_view
from services.collector.state_store import recent_tasks, set_paused
from services.shared.paths import STATIC_DIR


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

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
                self._json(dashboard_query(filters))
            except Exception as exc:
                self._json({"error": str(exc)}, 500)
            return
        if self.path.startswith("/api/status"):
            self._json(status())
            return
        if self.path.startswith("/api/tasks"):
            self._json({"tasks": recent_tasks()})
            return
        if self.path.startswith("/api/schedule"):
            self._json(schedule_view())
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
                self._json(update_plan(payload))
            elif self.path.startswith("/api/upload"):
                self._json(handle_upload(payload))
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
