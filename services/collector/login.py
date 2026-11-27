# -*- coding: utf-8 -*-
"""登录脚本：打开有头浏览器，用户手动登录各平台，登录态由 persistent context 自动持久化。

用法：
    python login.py                 # 登录全部三个平台
    python login.py meituan         # 只登录美团
    python login.py meituan eleme   # 登录美团和饿了么
    python login.py meituan --url https://ka.waimai.meituan.com/logon   # 登录美团营销平台
    注意：美团营销平台必须先保持「美团外卖商家版」登录态，否则只能走页面账号登录。

登录成功判定：URL 离开登录相关路径并稳定 3 秒。若未自动检测到，
用户登录完成后直接关闭浏览器窗口即可，状态同样会被保留。
"""
import argparse
import sys
from pathlib import Path

import services.collector.lib.env  # noqa: F401  必须在 import playwright 之前，固定浏览器路径

import time
from playwright.sync_api import sync_playwright

from services.collector.config.platforms import ALL_CHANNELS, PLATFORMS
from services.collector.lib.browser import launch_persistent, safe_close
from services.collector.lib.logger import get_logger

log = get_logger("login")


def login_platform(playwright, key: str, platform: dict, url: str = None):
    name = platform["name"]
    log.info(f"===== 开始登录 {name} ({key}) =====")
    context = launch_persistent(playwright, platform["profile_dir"], headless=False)
    page = context.pages[0] if context.pages else context.new_page()

    login_url = url or platform["login_url"]
    try:
        page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        log.warning(f"打开登录页超时/异常，继续等待用户操作: {e}")

    log.info(f"已打开 {name} 登录页: {login_url}")
    print(
        f"\n>>> 请在浏览器中手动登录【{name}】。\n"
        f">>> 登录完成后，请直接关闭浏览器窗口，脚本会自动保存登录态并继续下一个平台。\n"
        f">>> （最多等待 10 分钟，超时会自动保存当前状态并结束）"
    )

    # 不自动判定登录成功：各平台多为 SPA，未登录时 URL 也可能不变，会误判提前关闭。
    # 改为等待用户关闭浏览器窗口，persistent context 会自动把登录态写入磁盘。
    try:
        page.wait_for_event("close", timeout=600000)
        log.info(f"{name} 浏览器窗口已关闭，登录态已保存到 profile 目录")
    except Exception:
        log.warning(f"{name} 等待超时（10 分钟），保存当前状态后结束")
    finally:
        # 标记授权时间，供看板「取数工作台」读取
        try:
            (Path(platform["profile_dir"]) / ".authorized").write_text(
                time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8"
            )
        except Exception as e:
            log.warning(f"写入授权标记失败: {e}")

    safe_close(context)
    # 登录后顺手记录当前账号名，供看板卡片展示（只读名称）
    try:
        from services.collector.lib import accounts
        acct = accounts.fetch(key)
        if acct:
            log.info(f"{name} 当前账号已记录: {acct}")
    except Exception as e:
        log.warning(f"读取账号名称失败（不影响登录）: {e}")
    log.info(f"===== {name} 登录流程结束 =====")


def main():
    ap = argparse.ArgumentParser(description="手动登录并保存登录态")
    ap.add_argument("platforms", nargs="*", help="平台 key，缺省为全部")
    ap.add_argument("--url", help="覆盖默认登录地址（如美团营销平台）")
    ns = ap.parse_args()
    keys = ns.platforms or list(PLATFORMS.keys())
    invalid = [k for k in keys if k not in ALL_CHANNELS]
    if invalid:
        log.error(f"未知平台: {invalid}，可选: {list(ALL_CHANNELS.keys())}")
        sys.exit(1)
    if ns.url and len(keys) != 1:
        log.error("--url 只能与单个平台一起使用")
        sys.exit(1)

    with sync_playwright() as p:
        for key in keys:
            login_platform(p, key, ALL_CHANNELS[key], ns.url)

    print("\n全部平台登录流程结束。登录态已保存在 services/collector/storage/<平台>_profile/ 下。")


if __name__ == "__main__":
    main()
