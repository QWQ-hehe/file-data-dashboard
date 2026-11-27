# -*- coding: utf-8 -*-
"""导出主入口：参数化调用各平台导出模块。

用法：
    python export.py --platform meituan --report orders --start 2026-11-17 --end 2026-11-23
    python export.py --platform eleme --report business --start 2026-11-01 --end 2026-11-23 --headless

首次使用前需先运行 login.py 保存对应平台的登录态。
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib.env  # noqa: E402  固定浏览器路径，必须在 playwright 之前

from playwright.sync_api import sync_playwright  # noqa: E402

from config.platforms import DOWNLOAD_DIR, PLATFORMS, REPORT_TYPES  # noqa: E402
from lib import human  # noqa: E402
from lib.browser import launch_persistent, safe_close  # noqa: E402
from lib.lock import platform_lock  # noqa: E402
from lib.logger import get_logger  # noqa: E402

log = get_logger("export")


def _check_date(s: str) -> str:
    datetime.strptime(s, "%Y-%m-%d")
    return s


def _is_login_page(page, platform) -> bool:
    url = (page.url or "").lower()
    return any(kw in url for kw in platform.get("login_url_keywords", []))


def _run_export(args, pf, mod, download_dir):
    """在已持有平台锁的前提下执行一次报表导出。"""
    result = None
    with sync_playwright() as p:
        context = launch_persistent(p, pf["profile_dir"], headless=args.headless)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(pf["home_url"], wait_until="domcontentloaded", timeout=60000)
            human.pause_page(page, 2.0, 4.0, "首页加载后")
            if _is_login_page(page, pf):
                log.error(
                    f"未检测到 {pf['name']} 登录态！当前 URL={page.url}。"
                    f"请先运行: python login.py {args.platform}"
                )
                safe_close(context)
                sys.exit(2)
            log.info(f"登录态有效，当前 URL={page.url}")
            result = mod.run(page, args.report, args.start, args.end, download_dir)
        except SystemExit:
            raise
        except Exception as e:
            log.exception(f"导出过程异常: {e}")
            result = None
        finally:
            safe_close(context)
    return result


def main():
    parser = argparse.ArgumentParser(description="多平台运营数据导出")
    parser.add_argument("--platform", required=True, choices=list(PLATFORMS.keys()))
    parser.add_argument("--report", required=True, choices=list(REPORT_TYPES.keys()))
    parser.add_argument("--start", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument(
        "--headless", action="store_true", help="无头模式（默认有头，便于观察）"
    )
    args = parser.parse_args()

    for d in (args.start, args.end):
        try:
            _check_date(d)
        except ValueError:
            log.error(f"日期格式错误: {d}，应为 YYYY-MM-DD")
            sys.exit(1)
    if args.start > args.end:
        log.error("起始日期不能晚于结束日期")
        sys.exit(1)

    pf = PLATFORMS[args.platform]
    report_name = REPORT_TYPES[args.report]
    log.info(
        f"===== 导出 {pf['name']} - {report_name} ({args.start} ~ {args.end}) ====="
    )

    mod = __import__(f"platforms.{args.platform}", fromlist=["run"])
    download_dir = DOWNLOAD_DIR / args.platform
    download_dir.mkdir(parents=True, exist_ok=True)

    result = None
    try:
        with platform_lock(args.platform):
            result = _run_export(args, pf, mod, download_dir)
    except RuntimeError as e:
        log.error(str(e))
        sys.exit(3)

    if result:
        log.info(f"导出成功: {result}")
        print(f"\n✅ 导出成功: {result}")
    else:
        log.warning("导出未完成（可能尚未实现或执行失败），详见日志")
        print("\n⚠️ 导出未完成，详见 exporter/logs/export.log")


if __name__ == "__main__":
    main()
