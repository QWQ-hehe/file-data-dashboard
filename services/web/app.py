# -*- coding: utf-8 -*-
"""取数服务入口：起 HTTP 服务 + 后台调度线程。

启动：
    python -m services.web.app            # 默认 http://127.0.0.1:8788
    python -m services.web.app --port 9000
"""
import argparse
import threading
from http.server import ThreadingHTTPServer

from services.collector.scheduler import schedule_worker
from services.shared.paths import COLLECTOR_DIR, STATIC_DIR
from services.web.router import Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=schedule_worker, daemon=True).start()
    print(f"取数服务已启动: http://127.0.0.1:{args.port}/index.html")
    print(f"静态目录: {STATIC_DIR}")
    print(f"采集目录: {COLLECTOR_DIR}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
