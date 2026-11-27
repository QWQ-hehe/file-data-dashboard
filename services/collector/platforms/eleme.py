# -*- coding: utf-8 -*-
"""饿了么报表导出（商家版「数据中心 → 数据下载」）。

页面结构：外层 melody.shop.ele.me，报表内容在 melody-stats-next 的 iframe 内。
流程：进入下载中心 → 选报表页签 → 选日期范围（日历点选）→ 下载数据。
"""
import csv
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from services.collector.lib.logger import get_logger

log = get_logger("eleme")

DOWNLOAD_CENTER_URL = (
    "https://melody.shop.ele.me/app/chain/96568395/downloadCenter"
    "#app.chainshop.downloadCenter"
)

# report key -> 页面页签文本
REPORT_CONFIG = {
    "store": "门店下载",
    "orders": "订单下载",
    "goods": "商品下载",
    "review": "评价下载",
    "growth": "商家成长",
}

PROMO_REPORT_NAME = "门店维度分日期数据"


def _stats_frame(page, timeout: int = 40):
    """等待并返回可见的报表 iframe（页面切换页签时 iframe 会重建）。"""
    for _ in range(timeout):
        for fr in page.frames:
            if "melody-stats-next" not in fr.url:
                continue
            try:
                if "数据下载" in fr.evaluate(
                    "() => document.body ? document.body.innerText.slice(0, 200) : ''"
                ):
                    return fr
            except Exception:
                continue
        page.wait_for_timeout(1000)
    raise RuntimeError("饿了么下载中心未加载（未找到 melody-stats-next iframe）")


def _visible_picker(frame):
    pickers = frame.locator(".ant-picker-range")
    for i in range(pickers.count()):
        if pickers.nth(i).is_visible():
            return pickers.nth(i)
    raise RuntimeError("未找到可见的日期范围选择器")


def _panel_months(frame):
    views = frame.locator(".ant-picker-header-view").filter(visible=True)
    months = []
    for i in range(views.count()):
        text = views.nth(i).inner_text().replace(" ", "")
        m = re.search(r"(\d{4})年(\d{1,2})月", text)
        if m:
            months.append((int(m.group(1)), int(m.group(2))))
    return months


def _goto_month(frame, page, target: datetime):
    want = (target.year, target.month)
    cell = frame.locator(f'td[title="{target:%Y-%m-%d}"]')
    for _ in range(36):
        if cell.count() and cell.first.is_visible():
            return
        months = _panel_months(frame)
        if not months:
            raise RuntimeError("日历月份读取失败")
        if want < months[0]:
            frame.locator(".ant-picker-header-prev-btn").first.click()
        else:
            frame.locator(".ant-picker-header-next-btn").last.click()
        page.wait_for_timeout(400)
    raise RuntimeError(f"日历中找不到日期 {target:%Y-%m-%d}")


def _pick_dates(frame, page, start_date: str, end_date: str):
    picker = _visible_picker(frame)
    picker.click()
    page.wait_for_timeout(1000)
    frame = _stats_frame(page)

    for date_str in (start_date, end_date):
        target = datetime.strptime(date_str, "%Y-%m-%d")
        _goto_month(frame, page, target)
        frame.locator(f'td[title="{target:%Y-%m-%d}"]').first.click()
        page.wait_for_timeout(600)
        frame = _stats_frame(page)

    inputs = frame.locator("input[placeholder='开始日期'],input[placeholder='结束日期']")
    try:
        shown = " ~ ".join(
            inputs.nth(i).input_value() for i in range(min(2, inputs.count()))
        )
    except Exception:
        shown = ""
    log.info(f"日期输入框回读: {shown or '（为空）'}")


def _xlsx_to_csv(xlsx: Path, csv_path: Path):
    import openpyxl

    wb = openpyxl.load_workbook(xlsx, data_only=True)
    ws = wb["data"] if "data" in wb.sheetnames else wb.active
    log.info(f"xlsx 工作表: {wb.sheetnames}，使用 {ws.title}（{ws.max_row} 行）")
    with open(csv_path, "w", encoding="gb18030", newline="") as fh:
        writer = csv.writer(fh)
        for row in ws.iter_rows(values_only=True):
            writer.writerow([
                int(v) if isinstance(v, float) and v.is_integer() else ("" if v is None else v)
                for v in row
            ])
    wb.close()


def _export_report(
    page, report: str, start_date: str, end_date: str, download_dir: Path
) -> str:
    tab = REPORT_CONFIG[report]
    page.goto(DOWNLOAD_CENTER_URL, wait_until="domcontentloaded", timeout=60000)
    frame = _stats_frame(page)
    page.wait_for_timeout(2500)

    frame.get_by_text(tab, exact=True).click(timeout=10000)
    page.wait_for_timeout(2500)
    frame = _stats_frame(page)
    log.info(f"已切换到页签: {tab}")

    # 门店范围固定为「全部门店」，避免沿用上次勾选的部分门店
    try:
        frame.locator("li", has_text="全部门店").first.click(timeout=6000)
        page.wait_for_timeout(1500)
        frame = _stats_frame(page)
    except Exception:
        log.warning("未找到「全部门店」选项，按页面当前门店范围导出")

    _pick_dates(frame, page, start_date, end_date)

    stamp = int(time.time())
    xlsx_path = download_dir / f"eleme_{report}_{start_date}_{end_date}_{stamp}.xlsx"
    log.info(f"注册下载监听，目标文件: {xlsx_path}")
    try:
        with page.expect_download(timeout=180000) as dl_info:
            frame.get_by_role("button", name="下载数据", exact=True).click()
        download = dl_info.value
    except Exception as e:
        raise RuntimeError(f"{tab} 未触发下载: {e}")

    suggested = download.suggested_filename or ""
    expect_token = f"{start_date.replace('-', '')}至{end_date.replace('-', '')}"
    log.info(f"download 事件已触发 -> {suggested}")
    if expect_token not in suggested:
        raise RuntimeError(
            f"{tab} 下载文件日期不符: 期望含 {expect_token}，实际 {suggested}"
        )
    download.save_as(str(xlsx_path))
    if not xlsx_path.exists() or xlsx_path.stat().st_size == 0:
        raise RuntimeError(f"{tab} 下载文件为空")
    log.info(f"下载完成: {xlsx_path} ({xlsx_path.stat().st_size} 字节)")

    csv_path = xlsx_path.with_suffix(".csv")
    _xlsx_to_csv(xlsx_path, csv_path)
    xlsx_path.unlink(missing_ok=True)
    log.info(f"已转换 CSV: {csv_path}")
    return str(csv_path)


def _promo_frame(page, timeout: int = 40):
    """推广数据页内容所在的 frame（新版推广工作台 doujin-isv-manage）。"""
    for _ in range(timeout):
        for fr in page.frames:
            try:
                txt = fr.evaluate(
                    "() => document.body ? document.body.innerText.slice(0, 3000) : ''"
                )
            except Exception:
                continue
            if "下载中心" in txt and ("推广消费" in txt or "推广概览" in txt):
                return fr
        page.wait_for_timeout(1000)
    raise RuntimeError("饿了么推广数据页未加载")


def _pick_promo_dates(frame, page, start_date: str, end_date: str):
    frame.get_by_text("自定义", exact=True).first.click(timeout=8000)
    page.wait_for_timeout(1200)
    frame.locator("input[placeholder='开始日期']").first.click()
    page.wait_for_timeout(1200)

    for date_str in (start_date, end_date):
        target = datetime.strptime(date_str, "%Y-%m-%d")
        _goto_month(frame, page, target)
        frame.locator(f'td[title="{target:%Y-%m-%d}"]').first.click()
        page.wait_for_timeout(700)

    try:
        shown = frame.evaluate(
            """() => {
              const el = [...document.querySelectorAll('div')]
                .filter(e => /已选时间/.test(e.innerText || '') && !e.querySelector('div'))
                .pop();
              return el ? el.innerText.replace(/\\s+/g, ' ').slice(0, 60) : '';
            }"""
        )
    except Exception:
        shown = ""
    log.info(f"推广页已选时间: {shown or '（未读取到）'}")


def _export_promo(page, start_date: str, end_date: str, download_dir: Path) -> str:
    # 新版推广工作台：直接进入「推广数据」页（旧版菜单入口已下线）
    page.goto(
        "https://melody.shop.ele.me/app/chain/96568395/promotion-data-center"
        "#app.chainshop.promotion-data-center",
        wait_until="domcontentloaded",
        timeout=60000,
    )
    page.wait_for_timeout(9000)

    frame = _promo_frame(page)
    _pick_promo_dates(frame, page, start_date, end_date)

    try:
        frame.get_by_text("按门店查看", exact=True).first.click(timeout=5000)
        page.wait_for_timeout(2000)
    except Exception:
        log.warning("未找到「按门店查看」，按默认视图导出")

    frame.get_by_text("导出数据", exact=True).first.click(timeout=8000)
    export_at = time.strftime("%Y-%m-%d %H:%M")
    for _ in range(30):
        page.wait_for_timeout(1000)
        txt = frame.evaluate("() => document.body.innerText")
        if "数据导出完成" in txt or "导出成功，可在下载中心" in txt:
            break

    frame.get_by_text("下载中心", exact=True).first.click(timeout=8000)
    page.wait_for_timeout(3000)

    rows = frame.locator("tr").filter(has_text=PROMO_REPORT_NAME).filter(has_text="导出成功")
    # 只取本次导出后生成的文件（页面仅保留最近 1 天记录，按操作时间过滤）
    for _ in range(12):
        rows = frame.locator("tr").filter(has_text=PROMO_REPORT_NAME).filter(has_text="导出成功")
        target = None
        for i in range(rows.count()):
            text = rows.nth(i).inner_text()
            m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", text)
            if m and m.group(1) >= export_at:
                target = rows.nth(i)
                break
        if target is not None:
            break
        try:
            frame.get_by_text("刷 新", exact=True).first.click(timeout=3000)
        except Exception:
            pass
        page.wait_for_timeout(5000)
    else:
        target = rows.first if rows.count() else None
    if target is None:
        raise RuntimeError("下载中心没有可用的推广数据文件")
    href = target.get_by_text("下载", exact=True).first.evaluate(
        "el => { const a = el.closest('a'); return a ? a.href : (el.href || ''); }"
    )
    if not href:
        raise RuntimeError("下载中心未取到文件链接")

    resp = page.context.request.get(href, timeout=120000)
    if resp.status != 200 or not resp.body():
        raise RuntimeError(f"下载文件失败，HTTP {resp.status}")

    xlsx_path = download_dir / f"eleme_promo_{start_date}_{end_date}_{int(time.time())}.xlsx"
    xlsx_path.write_bytes(resp.body())
    log.info(f"下载完成: {xlsx_path} ({xlsx_path.stat().st_size} 字节)")

    csv_path = xlsx_path.with_suffix(".csv")
    _xlsx_to_csv(xlsx_path, csv_path)
    xlsx_path.unlink(missing_ok=True)
    log.info(f"已转换 CSV: {csv_path}")
    return str(csv_path)


def run(page, report: str, start_date: str, end_date: str, download_dir: Path) -> Optional[str]:
    """执行饿了么指定报表导出，返回 CSV 路径。"""
    if report == "promo":
        return _export_promo(page, start_date, end_date, download_dir)
    if report not in REPORT_CONFIG:
        log.warning(f"饿了么暂不支持报表类型: {report}")
        return None
    return _export_report(page, report, start_date, end_date, download_dir)
