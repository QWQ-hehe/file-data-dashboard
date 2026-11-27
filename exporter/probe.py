# -*- coding: utf-8 -*-
"""页面侦查工具：复用登录态打开平台页面，截图 + dump 元素 + 可选点击，用于定位导出按钮。

用法：
    python probe.py meituan                                  # 打开首页
    python probe.py meituan --click 订单管理                  # 点击“订单管理”后截图
    python probe.py meituan --click 订单管理 --click 订单查询  # 连续点击
    python probe.py meituan https://xxx/report               # 直接打开指定 URL
截图保存在 logs/screenshots/，元素文本输出到日志。
"""
import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib.env  # noqa: E402

from playwright.sync_api import sync_playwright  # noqa: E402

from config.platforms import ALL_CHANNELS, DOWNLOAD_DIR, SCREENSHOT_DIR  # noqa: E402
from lib.browser import launch_persistent, safe_close  # noqa: E402
from lib.download import do_export_and_download  # noqa: E402
from lib.logger import get_logger  # noqa: E402

log = get_logger("probe")

DUMP_JS = r"""() => {
  const els = [...document.querySelectorAll(
    'a, button, input, td, span, [role=button], [role=link], [role=menuitem], [role=tab], li, '
    + '[class*=export], [class*=download], [class*=btn], [class*=menu], '
    + '[class*=date], [class*=calendar]'
  )];
  return els.map(el => ({
    tag: el.tagName,
    text: (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 50),
    cls: (el.className || '').toString().slice(0, 80),
    id: el.id || '',
    value: el.value || '',
    placeholder: el.placeholder || '',
    title: el.title || '',
    visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
  })).filter(x => (x.text || x.tag === 'INPUT') && x.visible).slice(0, 350);
}"""


def click_any_frame(page, text, exact=False, wait_ms=30000):
    """在所有 frame 中查找并点击指定文本（目标常在 iframe 内）。优先按按钮角色匹配，避免命中同名标题。

    报表页通常是 iframe 异步加载，这里在 wait_ms 内轮询重试。
    """
    deadline = time.time() + wait_ms / 1000
    last_err = None
    while True:
        for frame in page.frames:
            for loc in (
                frame.get_by_role("button", name=text, exact=exact),
                frame.get_by_text(text, exact=exact),
            ):
                try:
                    loc.filter(visible=True).first.click(timeout=3000)
                    return
                except Exception as e:
                    last_err = e
        if time.time() >= deadline:
            break
        page.wait_for_timeout(1000)
    raise Exception(f"所有 frame 均未成功点击 [{text}]: {last_err}")


def snapshot(page, platform_key, tag=""):
    """截图 + 遍历所有 frame dump 元素 + 记录 URL/标题（内容常在 iframe 内）。"""
    page.wait_for_timeout(2500)  # 等页面稳定
    shot = SCREENSHOT_DIR / f"{platform_key}_{tag}_{int(time.time())}.png"
    page.screenshot(path=str(shot), full_page=True)
    log.info(f"截图: {shot}")
    for fi, frame in enumerate(page.frames):
        try:
            texts = frame.evaluate(DUMP_JS)
        except Exception as e:
            log.warning(f"Frame[{fi}] dump 失败: {e}")
            continue
        if texts:
            log.info(f"Frame[{fi}] url={frame.url[:90]} 可见可点元素 ({len(texts)} 个):")
            for t in texts:
                extra = f" value={t['value']} placeholder={t['placeholder']}" if t['tag'] == 'INPUT' else ""
                title = f" title={t['title']}" if t['title'] else ""
                log.info(f"  [{t['tag']}] {t['text']} | cls={t['cls']} id={t['id']}{extra}{title}")
    log.info(f"当前 URL: {page.url} | 标题: {page.title()}")
    print(f"截图: {shot}")


def main():
    parser = argparse.ArgumentParser(description="页面侦查工具")
    parser.add_argument("platform", choices=list(ALL_CHANNELS.keys()))
    parser.add_argument("url", nargs="?", default=None)
    parser.add_argument("--click", action="append", default=[], help="点击指定文本，可多次")
    parser.add_argument("--download", help="精确点击指定下载文本并保存文件")
    parser.add_argument("--click-input", type=int, help="点击最后一个 frame 中指定序号的可见输入框")
    parser.add_argument("--select-day", action="append", help="日历展开后依次点击起止日期")
    parser.add_argument("--submit", action="store_true", help="点击下载数据并记录提交后的接口")
    args = parser.parse_args()

    pf = ALL_CHANNELS[args.platform]
    target_url = args.url or pf["home_url"]

    with sync_playwright() as p:
        context = launch_persistent(p, pf["profile_dir"], headless=True)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            log.info(f"[{pf['name']}] 导航到: {target_url}")
            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                log.warning(f"导航异常（继续）: {e}")

            if args.download:
                page.wait_for_timeout(5000)  # 等报表页渲染完成再点下载

            if not args.click and not args.download:
                snapshot(page, args.platform, "home")
            else:
                for i, text in enumerate(args.click):
                    log.info(f"点击: {text}")
                    before_pages = set(context.pages)
                    try:
                        click_any_frame(page, text)
                    except Exception as e:
                        log.error(f"点击 [{text}] 失败: {e}")
                        snapshot(page, args.platform, f"clickfail{i}")
                        break
                    # 检测是否打开了新标签页（数据中心常新窗口打开）
                    page.wait_for_timeout(2000)
                    new_pages = [pg for pg in context.pages if pg not in before_pages]
                    if new_pages:
                        page = new_pages[-1]
                        log.info(f"切换到新标签页: {page.url}")
                        try:
                            page.wait_for_load_state("domcontentloaded", timeout=30000)
                        except Exception:
                            pass
                    snapshot(page, args.platform, f"step{i}")
                if args.click_input is not None:
                    for frame in page.frames:
                        inputs = frame.locator("input").filter(visible=True)
                        if inputs.count() >= max(2, args.click_input + 1):
                            log.info(f"点击日期输入框 {args.click_input}: frame={frame.url[:80]}")
                            inputs.nth(args.click_input).click(timeout=5000)
                            page.wait_for_timeout(1000)
                            candidates = frame.evaluate(r"""() => [...document.querySelectorAll('*')]
                                .filter(el => /^\d{1,2}$/.test((el.textContent || '').trim())
                                    && el.children.length === 0
                                    && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length))
                                .map(el => (el.parentElement || el).outerHTML.slice(0, 500))""")
                            for html in candidates:
                                log.info(f"日期叶节点: {html}")
                            headers = frame.locator(".roo-datepicker-header").evaluate_all(
                                "els => els.map(el => el.outerHTML)"
                            )
                            for html in headers:
                                log.info(f"日历表头: {html}")
                            break
                    else:
                        raise Exception("未找到包含日期输入框的 frame")
                    snapshot(page, args.platform, "input")
                if args.select_day:
                    for day in args.select_day:
                        days = frame.locator(
                            "td:not(.disabled) a", has_text=re.compile(rf"^{re.escape(day)}$")
                        ).filter(visible=True)
                        log.info(f"选择日历日期: {day}，候选数={days.count()}")
                        days.first.click(timeout=5000)
                        page.wait_for_timeout(500)
                    snapshot(page, args.platform, "dateselected")
                if args.submit:
                    def log_response(response):
                        if response.request.resource_type in ("xhr", "fetch"):
                            log.info(
                                f"提交后接口: {response.request.method} {response.status} {response.url}"
                            )
                            if "/gw/bizdata/report/download" in response.url:
                                try:
                                    log.info(f"提交业务响应: {response.text()[:2000]}")
                                    log.info(f"提交请求参数: {response.request.post_data}")
                                except Exception as e:
                                    log.warning(f"读取提交响应失败: {e}")

                    page.on("response", log_response)
                    frame.get_by_role("button", name="下载数据", exact=True).click()
                    page.wait_for_timeout(5000)
                    snapshot(page, args.platform, "submitted")
                    page.remove_listener("response", log_response)
                if args.download:
                    target = DOWNLOAD_DIR / args.platform / f"probe_{int(time.time())}.xlsx"
                    result = do_export_and_download(
                        page,
                        lambda: click_any_frame(page, args.download, exact=True),
                        target,
                    )
                    print(f"下载结果: {result or '失败'}")
        finally:
            safe_close(context)


if __name__ == "__main__":
    main()
