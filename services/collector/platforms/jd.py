# -*- coding: utf-8 -*-
"""京东秒送（store.jddj.com）报表导出。

报表映射：
    business       门店日报（常规下载 → 门店 tab）
    orders         订单（常规下载 → 订单 tab）
    goods          商品（常规下载 → 商品 tab）
    review         评价明细（评价管理 → 第二个「导出」，直接下载 xls）
    store_score    店铺评分（评价管理 → 第一个「导出」，直接下载 xls）

常规下载为异步流程：点击「下载数据」→ 弹窗「前往下载列表」→ 点列表中最新下载按钮。
评价/评分为直接下载（同步）。
"""
import csv
import time
import urllib.request
from pathlib import Path
from typing import Optional

from services.collector.lib import human
from services.collector.lib.download import do_export_and_download
from services.collector.lib.logger import get_logger

log = get_logger("jd")

REPORT_PAGE = "https://store.jddj.com/frame/4734/5087"
EVAL_PAGE = "https://store.jddj.com/plus/evaluate/index"

# 报表 key → 常规下载页 tab 名称（iframe 内）
_TAB_BY_REPORT = {
    "business": "门店",
    "orders": "订单",
    "goods": "商品",
}


def _frame_loaded(page, url_contains: str, timeout: int = 60):
    end = time.time() + timeout
    while time.time() < end:
        for fr in page.frames:
            if url_contains in fr.url:
                return fr
        page.wait_for_timeout(2000)
    raise RuntimeError(f"等待包含 [{url_contains}] 的 iframe 超时")


def _pick_date_cell(dropdown, page, date_str: str) -> bool:
    """在日期下拉面板中点选指定日期（必要时翻月）。"""
    ty, tm = int(date_str[:4]), int(date_str[5:7])
    for _ in range(24):
        cell = dropdown.locator(f"td[title='{date_str}']")
        if cell.count():
            cell.first.click()
            human.pause_page(page, 0.4, 0.8)
            return True
        header = dropdown.locator(".ant-picker-header-view").first
        try:
            txt = header.inner_text().strip()          # 形如 2026年11月
            cy, cm = int(txt[:4]), int(txt.split("年")[1].split("月")[0])
        except Exception:
            return False
        if (ty, tm) < (cy, cm):
            dropdown.locator(".ant-picker-header-prev-btn:visible").first.click()
        elif (ty, tm) > (cy, cm):
            dropdown.locator(".ant-picker-header-next-btn:visible").first.click()
        else:
            return False                                 # 月份已对但仍无该日，放弃
        human.pause_page(page, 0.3, 0.6)
    return False


def _set_date_range(bi, page, start_date: str, end_date: str) -> bool:
    """设置 BI 报表日期范围（控件为 readonly RangePicker，只能点日历单元格）。"""
    _dismiss_overlays(page)
    start = bi.locator("input[placeholder='开始日期']:visible").first
    end = bi.locator("input[placeholder='结束日期']:visible").first
    start.click(force=True)
    human.pause_page(page, 1.0, 1.6)
    dropdown = bi.locator(".ant-picker-dropdown:visible").first
    if not dropdown.count():
        # 个别 tab 的日期框可直接输入（非 readonly），回退到 fill
        log.info("日期面板未打开，回退为直接输入")
        try:
            start.fill(start_date, timeout=5000, force=True)
            page.keyboard.press("Enter")
            human.pause_page(page, 0.3, 0.7)
            end.fill(end_date, timeout=5000, force=True)
            page.keyboard.press("Enter")
            human.pause_page(page, 0.3, 0.7)
        except Exception as e:
            log.warning(f"直接输入日期失败: {' '.join(str(e).splitlines()[:2])[:100]}")
        real_start, real_end = start.input_value(), end.input_value()
        log.info(f"日期范围: {real_start} ~ {real_end}")
        return real_start == start_date and real_end == end_date
    _pick_date_cell(dropdown, page, start_date)
    if end.input_value() != end_date:
        if not bi.locator(".ant-picker-dropdown:visible").count():
            end.click(force=True)
            human.pause_page(page, 0.8, 1.2)
            dropdown = bi.locator(".ant-picker-dropdown:visible").first
        _pick_date_cell(dropdown, page, end_date)
    page.keyboard.press("Escape")
    human.pause_page(page, 0.3, 0.6)
    real_start, real_end = start.input_value(), end.input_value()
    log.info(f"日期范围: {real_start} ~ {real_end}")
    return real_start == start_date and real_end == end_date


def _dismiss_overlays(page_or_frame):
    """关闭京东页面上可能存在的提示弹窗、引导气泡等遮罩（主页面 + iframe 内）。"""
    selectors = (
        ".jd-overlay-message-box",
        ".jd-overlay-dialog",
        "div[role='dialog'][aria-modal='true']",
        ".ant-modal",
    )
    # 关闭按钮优先级：先点对话框的"取消"/关闭，再点"确定"（有些弹窗需要关闭而非确认）
    close_sels_force = (
        ".jd-message-box__headerbtn",   # 京东消息框右上角 ×
        ".ant-modal-close",
        "[aria-label='Close']",
        "[aria-label='关闭']",
    )
    close_sels_secondary = (
        "button:visible:has-text('取消')",
        "button:visible:has-text('关闭')",
    )
    confirm_sels = (
        "button:visible:has-text('确定')",
        "button:visible:has-text('确认')",
        "button:visible:has-text('我知道了')",
    )

    def _close_in(loc_root, label: str):
        try:
            for cand in selectors:
                locs = loc_root.locator(cand).filter(visible=True)
                for i in range(locs.count()):
                    try:
                        box = locs.nth(i)
                        closed = False
                        # 先找关闭按钮
                        for cs in close_sels_force:
                            c = box.locator(cs).first
                            if c.count():
                                c.click(timeout=1500, force=True)
                                closed = True
                                break
                        if not closed:
                            for cs in close_sels_secondary:
                                c = box.locator(cs).first
                                if c.count():
                                    c.click(timeout=1500, force=True)
                                    closed = True
                                    break
                        if not closed:
                            for cs in confirm_sels:
                                c = box.locator(cs).first
                                if c.count():
                                    c.click(timeout=1500, force=True)
                                    closed = True
                                    break
                        if closed:
                            log.info(f"[{label}] 已关闭弹窗 ({cand})")
                    except Exception as e:
                        log.debug(f"[{label}] 关闭弹窗失败: {e}")
            loc_root.page.wait_for_timeout(300)
        except Exception:
            pass

    # 主页面
    _close_in(page_or_frame, "main")
    # 所有 iframe
    if hasattr(page_or_frame, "frames"):
        for f in page_or_frame.frames:
            _close_in(f, f.url.split("/")[-1][:40])
    # 按 Escape 兜底
    try:
        page_or_frame.keyboard.press("Escape")
        page_or_frame.wait_for_timeout(300)
    except Exception:
        pass
    page_or_frame.wait_for_timeout(500) if not hasattr(page_or_frame, "page") else page_or_frame.page.wait_for_timeout(500)


def _wait_click(frame, text: str, timeout_ms: int = 30000, prefer_button: bool = True):
    """轮询点击（目标常在 iframe 内异步渲染）。

    prefer_button=True 时优先匹配 role=button 的元素，避免误点页面 title/div。
    """
    end = time.time() + timeout_ms / 1000
    last = None
    while time.time() < end:
        # 优先 button role
        if prefer_button:
            try:
                frame.get_by_role("button", name=text, exact=True).filter(visible=True).first.click(
                    timeout=3000, force=True
                )
                return
            except Exception as e:
                last = e
        # 然后精确文本
        try:
            frame.get_by_text(text, exact=True).filter(visible=True).first.click(timeout=3000, force=True)
            return
        except Exception as e:
            last = e
        frame.page.wait_for_timeout(800)
    raise RuntimeError(f"未找到可点击元素 [{text}]: {last}")


def _get_download_list_frame(page):
    """下载列表可能在 BI iframe 内，也可能切到「下载列表」tab 后就在 BI iframe 里。"""
    # 优先找 report-download（BI iframe）
    for fr in page.frames:
        if "report-download" in fr.url:
            return fr
    # 退而求其次：除 main frame 外的第一个 iframe
    for fr in page.frames:
        if fr != page.main_frame:
            return fr
    return page.frames[-1]


def _wait_for_excel_response(page, timeout: int = 120) -> Optional[bytes]:
    """在 context 级别注册 response handler，等待返回 Excel 的 response。

    必须在触发下载的点击**之前**注册，然后点击后等待 handler 捕获。
    """
    captured = []

    def _on_response(resp):
        url = resp.url.lower()
        # 扩大匹配范围：任何 content-type 是 excel 或 octet-stream 的，或 URL 含 download/export
        ct = (resp.headers.get("content-type") or "").lower()
        try:
            if (any(x in ct for x in ("excel", "spreadsheet", "ms-excel"))
                    or ("download" in url or "export" in url)
                    or (".xlsx" in url or ".xls" in url)):
                body = resp.body()
                if body and len(body) > 500:
                    captured.append(body)
                    log.info(f"[response] 拦截到潜在下载: url={resp.url[:100]} size={len(body)} ct={ct}")
        except Exception as e:
            log.debug(f"[response] handler error: {e}")

    ctx = page.context
    ctx.on("response", _on_response)
    try:
        end = time.time() + timeout
        while time.time() < end:
            if captured:
                break
            time.sleep(1)
    finally:
        try:
            ctx.remove_listener("response", _on_response)
        except Exception:
            pass
    return captured[-1] if captured else None


def _poll_and_download_new_file(page, target_path: Path, timeout: int = 180) -> Optional[str]:
    """wrapper: 注册 response handler → 等待 → 保存。

    注意：调用方必须在**调用此函数之前**先点一下下载按钮（或 trigger_action 已被调用）。
    因为 response handler 只能捕获 handler 注册之后的新 response。
    实际上更好的做法是：调用方先注册 handler，再 click，再单独等。
    """
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    body = _wait_for_excel_response(page, timeout=timeout)
    if not body:
        log.error(f"{timeout}s 内未拦截到 Excel 下载 response")
        return None

    # 猜测扩展名
    magic = body[:4]
    if magic == b"PK\x03\x04":  # xlsx 是 zip
        target_path = target_path.with_suffix(".xlsx")
    elif magic == b"\xd0\xcf\x11\xe0":  # xls
        target_path = target_path.with_suffix(".xls")
    elif magic == b"ID\x03\x00":
        target_path = target_path.with_suffix(".xls")

    target_path.write_bytes(body)
    log.info(f"保存成功: {target_path} ({target_path.stat().st_size} bytes)")
    return str(target_path)


def _xlsx_to_csv(xlsx_path: Path, csv_path: Path):
    import openpyxl

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb.active
    with open(csv_path, "w", encoding="gb18030", newline="") as fh:
        writer = csv.writer(fh)
        for row in ws.iter_rows(values_only=True):
            writer.writerow(
                [
                    int(v) if isinstance(v, float) and v.is_integer() else ("" if v is None else v)
                    for v in row
                ]
            )
    wb.close()


def _xls_to_csv(xls_path: Path, csv_path: Path):
    import xlrd

    wb = xlrd.open_workbook(str(xls_path))
    ws = wb.sheet_by_index(0)
    with open(csv_path, "w", encoding="gb18030", newline="") as fh:
        writer = csv.writer(fh)
        for r in range(ws.nrows):
            writer.writerow([ws.cell_value(r, c) for c in range(ws.ncols)])


def _download_async_report(page, tab_text: str, start_date: str, end_date: str,
                           download_dir: Path, out_name: str, global_s3_urls=None) -> str:
    """常规下载页异步流程。完全对齐诊断脚本 v8 的成功流程。"""
    log.info(f"打开常规下载页")
    page.goto(REPORT_PAGE, wait_until="domcontentloaded", timeout=60000)
    human.pause_page(page, 1.8, 3.2, "下载页加载后")

    # 关掉页面上可能挡点击的提示弹窗
    _dismiss_overlays(page)

    # 等 BI iframe 出现
    bi = _frame_loaded(page, "report-download", timeout=45)
    log.info(f"BI iframe 就绪: url={bi.url[:100]}")

    # 切到对应内层 tab（门店/订单/商品）
    # 注意：tab 上 force=True 点击不会生效（会落到被覆盖的元素），必须用原生点击
    def _active_tab() -> str:
        try:
            texts = bi.locator("[role='tab'][aria-selected='true']").all_inner_texts()
            return ",".join(t.strip() for t in texts)
        except Exception:
            return ""

    # 等 BI 面板渲染完成，否则 tab 点击会被未就绪的遮罩拦截
    human.pause_page(page, 3.0, 4.5, "BI 面板渲染")

    if tab_text not in _active_tab():
        for attempt in range(4):
            _dismiss_overlays(page)
            try:
                tab = bi.get_by_text(tab_text, exact=True).filter(visible=True).first
                tab.scroll_into_view_if_needed(timeout=5000)
                tab.click(timeout=10000)
            except Exception as e:
                msg = " ".join(str(e).splitlines()[:2])[:160]
                log.warning(f"切 tab 失败（第 {attempt + 1} 次）: {msg}")
            human.pause_page(page, 1.5, 2.5, f"等待 {tab_text} tab 加载")
            if tab_text in _active_tab():
                break
        if tab_text not in _active_tab():
            raise RuntimeError(f"无法切换到 [{tab_text}] tab，当前选中: {_active_tab()}")
    log.info(f"当前选中 tab: {_active_tab()}")

    # 设置日期范围（readonly 范围选择器，只能点日历；「提示」弹窗会反复挡点击）
    ok = False
    for attempt in range(3):
        try:
            if _set_date_range(bi, page, start_date, end_date):
                ok = True
                break
        except Exception as e:
            log.warning(f"设置日期失败（第 {attempt + 1} 次）: {' '.join(str(e).splitlines()[:2])[:120]}")
        human.pause_page(page, 1.0, 2.0)
    if not ok:
        raise RuntimeError(f"设置日期范围失败（期望 {start_date} ~ {end_date}）")
    page.wait_for_timeout(1200)

    # 点「下载数据」按钮（先清一次遮罩，失败则关闭弹窗重试）
    log.info(f"点击「下载数据」按钮...")
    _dismiss_overlays(page)
    download_btn = bi.get_by_role("button", name="下载数据", exact=True).first
    try:
        download_btn.click(timeout=15000)
    except Exception as e:
        log.warning(f"首次点击被遮挡（{str(e).splitlines()[0][:80]}），关闭弹窗后重试")
        _dismiss_overlays(page)
        human.pause_page(page, 0.8, 1.6)
        download_btn.click(timeout=15000, force=True)
    human.pause_page(page, 1.5, 2.8, "点击下载数据后")

    # 关键：点完后可能又弹出「自动播放音频提示」弹窗（jd-overlay-message-box）挡住确认弹窗
    # 必须先关掉所有 jd-overlay-message-box！
    for _ in range(3):  # 最多重试 3 次
        closed = False
        # 主页面
        for sel in (".jd-overlay-message-box:visible",
                    ".jd-message-box__headerbtn:visible",
                    ".ant-modal-close:visible"):
            try:
                btn = page.locator(sel).first
                if btn.count():
                    btn.click(timeout=1000, force=True)
                    log.info(f"关主页面弹窗 via {sel}")
                    closed = True
                    human.pause_page(page, 0.3, 0.8)
            except Exception:
                pass
        # iframe 内
        for sel in (".jd-overlay-message-box:visible",
                    ".jd-message-box__headerbtn:visible",
                    ".ant-modal-close:visible"):
            try:
                btn = bi.locator(sel).first
                if btn.count():
                    btn.click(timeout=1000, force=True)
                    log.info(f"关 iframe 弹窗 via {sel}")
                    closed = True
                    human.pause_page(page, 0.3, 0.8)
            except Exception:
                pass
        if not closed:
            break
    time.sleep(0.5)

    # 等待并点确认弹窗内的「前往下载列表」
    modal = bi.locator(".ant-modal-confirm:visible").first
    if modal.count():
        log.info("检测到下载确认弹窗")
        go_btn = modal.get_by_text("前往下载列表", exact=True).first
        if go_btn.count():
            go_btn.click(timeout=5000)
            log.info("已点「前往下载列表」→ 跳转下载列表")
        else:
            log.warning("弹窗内未找到「前往下载列表」，尝试点最后一个按钮")
            btns = modal.locator("button:visible")
            if btns.count():
                btns.last.click()
    else:
        # 没弹窗，手动切外层下载列表 tab
        log.info("无确认弹窗，手动切外层下载列表 tab...")
        outer_tabs = bi.locator("[role='tab']")
        for i in range(outer_tabs.count()):
            t = outer_tabs.nth(i)
            try:
                if t.inner_text().strip() == "下载列表":
                    t.click(timeout=5000, force=True)
                    log.info(f"点击外层下载列表 tab (index={i})")
                    break
            except Exception:
                continue

    human.pause_page(page, 2.5, 4.5, "跳转下载列表后")
    log.info("已到达下载列表")

    # 打印所有 frames URL 方便调试
    for i, f in enumerate(page.frames):
        log.info(f"  frame[{i}]: url={f.url[:120]}")

    dl_fr = _get_download_list_frame(page)
    log.info(f"选中下载列表 frame: url={dl_fr.url[:120]}")

    # 轮询等待列表刷新 → 等最新行 → 点击下载 → 拦截 S3 URL 用 urllib 下载
    # 多天区间的门店/订单报表京东后端生成较慢，最长等 25 分钟
    deadline = time.time() + 1500
    result_path = None
    last_top_text = ""
    while time.time() < deadline:
        try:
            rows = dl_fr.locator("tbody tr").filter(visible=True)
            n = rows.count()
            if n >= 1:
                top = rows.first
                top_text = top.inner_text()[:150]
                if top_text != last_top_text:
                    log.info(f"下载列表最新行: {top_text}")
                    last_top_text = top_text

                # 策略：handler 在后台收集 S3 URL，每次循环只做两件事：
                #   1. 检查有没有现成的 S3 URL → 有就 urllib 下载
                #   2. 没有就 JS dispatchEvent 点下载 span 触发新的 → 等 5 秒让 handler 捕获
                # 这样不用等京东后端那漫长的处理时间

                target = download_dir / out_name

                # 1. 先检查有没有现成的 URL
                if global_s3_urls is not None and global_s3_urls:
                    s3_url = global_s3_urls.pop()  # 取出最新的 URL（一次性消费）
                    log.info(f"拿到 S3 URL（已在队列中）: {s3_url[:100]}...")
                    log.info("urllib 下载中...")
                    req = urllib.request.Request(s3_url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        data = resp.read()
                    target.write_bytes(data)
                    if target.exists() and target.stat().st_size > 1000:
                        result_path = str(target)
                        log.info(f"urllib 下载成功: {target} ({target.stat().st_size} bytes)")
                        break
                    else:
                        log.warning(f"下载文件太小: {target.stat().st_size} bytes，尝试点新的")
                        # 文件太小，可能是上次点的旧 URL，继续点新的

                # 2. 点下载 span 触发新的
                dl_td = top.locator("td").nth(2)
                dl_span = dl_td.locator("span").filter(visible=True).first
                if dl_span.count():
                    # JS dispatchEvent（对齐诊断脚本 v8）
                    top.evaluate("""el => {
                        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                        let node;
                        while (node = walker.nextNode()) {
                            if (node.textContent.trim() === '下载') {
                                const span = node.parentElement;
                                const rect = span.getBoundingClientRect();
                                for (const type of ['mousedown', 'mouseup', 'click']) {
                                    span.dispatchEvent(new MouseEvent(type, {
                                        bubbles: true, cancelable: true, view: window,
                                        clientX: rect.left + rect.width/2,
                                        clientY: rect.top + rect.height/2
                                    }));
                                }
                                return true;
                            }
                        }
                        return false;
                    }""")
                    log.info("已点下载 span，handler 在后台等 S3 URL...")
                else:
                    log.info("未找到下载 span")
        except Exception as e:
            log.debug(f"下载列表轮询: {e}")
        page.wait_for_timeout(5000)
    if not result_path:
        raise RuntimeError(f"等待下载列表刷新或 S3 response 超时（{tab_text}）")
    log.info(f"已下载: {result_path}")
    return str(result_path)


def _download_direct(page, start_date: str, end_date: str, download_dir: Path,
                     out_name_prefix: str, btn_index: int) -> str:
    """评价/店铺评分页的直接下载（同步，返回 xls）。"""
    page.goto(EVAL_PAGE, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    _dismiss_overlays(page)
    btns = page.get_by_role("button", name="导出", exact=True)
    if btns.count() <= btn_index:
        raise RuntimeError(f"评价页仅发现 {btns.count()} 个导出按钮，未找到第 {btn_index + 1} 个")
    target = download_dir / out_name_prefix
    result = do_export_and_download(page, lambda: btns.nth(btn_index).click(), target)
    if not result:
        raise RuntimeError("评价/评分下载失败")
    return str(result)


def run(page, report: str, start_date: str, end_date: str, download_dir: Path) -> Optional[str]:
    """京东秒送导出主入口。"""
    stamp = int(time.time())

    # 在 run() 最开头注册全局 response handler（对齐诊断脚本）
    # 只收集 S3 xlsx URL，不在 handler 里调 body()（CDP 会释放 body）
    global_s3_urls = []

    def _global_on_resp(resp):
        url = resp.url
        # 只匹配京东报表下载的 S3 URL（newdada-dwdata 是下载服务专属路径，含 .xlsx）
        if "newdada-dwdata" in url and ".xlsx" in url:
            global_s3_urls.append(url)
            log.info(f"[GLOBAL] 捕获到 S3 xlsx URL: {url[:150]}")

    page.context.on("response", _global_on_resp)
    log.info("已注册全局 response handler（只收集 S3 xlsx URL）")

    if report in _TAB_BY_REPORT:
        tab = _TAB_BY_REPORT[report]
        out = f"jd_{report}_{start_date}_{end_date}_{stamp}.xlsx"
        try:
            xlsx = _download_async_report(page, tab, start_date, end_date, download_dir, out, global_s3_urls)
        except Exception as e:
            log.error(f"异步导出 {report} 失败: {e}")
            return None
        # 转 csv（GB18030），与美团饿了么保持一致
        csv_path = download_dir / f"jd_{report}_{start_date}_{end_date}_{stamp}.csv"
        try:
            _xlsx_to_csv(Path(xlsx), csv_path)
            Path(xlsx).unlink(missing_ok=True)
            log.info(f"已转换为 CSV: {csv_path}")
            return str(csv_path)
        except Exception as e:
            log.error(f"xlsx → csv 转换失败: {e}")
            return xlsx

    if report == "review":
        # 第二个「导出」= 评价明细
        out = f"jd_{report}_{start_date}_{end_date}_{stamp}.xls"
        result = _download_direct(page, start_date, end_date, download_dir, out, btn_index=1)
        csv_path = download_dir / f"jd_{report}_{start_date}_{end_date}_{stamp}.csv"
        try:
            _xls_to_csv(Path(result), csv_path)
            Path(result).unlink(missing_ok=True)
            return str(csv_path)
        except Exception as e:
            log.error(f"xls → csv 转换失败: {e}")
            return result

    if report == "store_score":
        out = f"jd_{report}_{start_date}_{end_date}_{stamp}.xls"
        result = _download_direct(page, start_date, end_date, download_dir, out, btn_index=0)
        csv_path = download_dir / f"jd_{report}_{start_date}_{end_date}_{stamp}.csv"
        try:
            _xls_to_csv(Path(result), csv_path)
            Path(result).unlink(missing_ok=True)
            return str(csv_path)
        except Exception as e:
            log.error(f"xls → csv 转换失败: {e}")
            return result

    log.warning(f"京东暂未支持的报表: {report}")
    return None
