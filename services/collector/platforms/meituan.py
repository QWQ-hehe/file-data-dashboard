# -*- coding: utf-8 -*-
"""美团外卖报表导出。"""
import csv
import re
import time
from datetime import datetime, timedelta

# 美团订单/商品单次导出有跨度上限，超过按 5 天分段，导出后合并
CHUNK_DAYS = 5
from pathlib import Path
from typing import Optional

from services.collector.lib.download import do_export_and_download
from services.collector.lib.logger import get_logger

log = get_logger("meituan")


def _click_any_frame(page, text: str):
    for frame in page.frames:
        try:
            frame.get_by_text(text, exact=False).filter(visible=True).first.click(timeout=4000)
            return
        except Exception:
            continue
    raise RuntimeError(f"未找到可点击元素: {text}")


def _open_report_center(page):
    # 菜单名随版本变化：旧版「经营罗盘」，新版「经营分析」
    opened = False
    for menu in ("经营分析", "经营罗盘"):
        try:
            _click_any_frame(page, menu)
            opened = True
            break
        except Exception:
            continue
    if not opened:
        raise RuntimeError("未找到「经营分析/经营罗盘」入口")
    page.wait_for_timeout(1000)
    _click_any_frame(page, "报表下载")
    page.wait_for_timeout(4000)
    for frame in page.frames:
        if "bizdata_pc/report/download" in frame.url:
            return frame
    raise RuntimeError("报表下载中心未加载")


def _click_tab(frame, text: str):
    frame.get_by_text(text, exact=True).filter(visible=True).first.click(timeout=5000)
    frame.page.wait_for_timeout(2000)


def _first_task(frame) -> Optional[str]:
    lines = frame.locator("body").inner_text().splitlines()
    for line in lines:
        line = line.strip()
        if re.match(r"^(门店|订单|商品|评价)_", line):
            return line
    return None


MONTH_NAMES = [
    "一月", "二月", "三月", "四月", "五月", "六月",
    "七月", "八月", "九月", "十月", "十一月", "十二月",
]


def _select_date(frame, date_str: str):
    target = datetime.strptime(date_str, "%Y-%m-%d").date()
    panels = frame.locator(".roo-datepicker-data-panel.datepicker-days").filter(
        visible=True
    )

    for _ in range(240):
        visible_months = []
        for i in range(panels.count()):
            panel = panels.nth(i)
            labels = panel.locator(".roo-datepicker-header").filter(
                visible=True
            ).locator(".action-select a").all_inner_texts()
            if len(labels) != 2:
                continue
            year = int(labels[0])
            month = MONTH_NAMES.index(labels[1]) + 1
            visible_months.append((year, month))
            if (year, month) != (target.year, target.month):
                continue

            day = str(target.day)
            cells = panel.locator(
                "td:not(.old):not(.new):not(.disabled)",
                has_text=re.compile(rf"^{day}$"),
            ).filter(visible=True)
            if cells.count() != 1:
                raise RuntimeError(
                    f"日期 {date_str} 不可选择（候选 {cells.count()} 个）"
                )
            cells.first.click()
            frame.page.wait_for_timeout(500)
            log.info(f"已选择日期: {date_str}")
            return

        if not visible_months:
            raise RuntimeError("未读取到可见日历月份")
        header = panels.nth(0).locator(".roo-datepicker-header").filter(visible=True)
        if (target.year, target.month) < visible_months[0]:
            header.locator(".action-pre .roo-icon-chevron-left-new").click()
        else:
            header.locator(".action-next .roo-icon-chevron-right-new").click()
        frame.page.wait_for_timeout(500)

    raise RuntimeError(f"日历翻页超过 240 次，仍未定位日期 {date_str}")


def _set_date_range(frame, start_date: str, end_date: str):
    inputs = frame.locator("input.roo-input").filter(visible=True)
    if inputs.count() != 2:
        raise RuntimeError(f"日期输入框数量异常: {inputs.count()}")

    inputs.nth(0).click()
    frame.page.wait_for_timeout(1000)
    _select_date(frame, start_date)
    _select_date(frame, end_date)

    actual = [inputs.nth(0).input_value(), inputs.nth(1).input_value()]
    log.info(f"日期回读: {actual[0]} ~ {actual[1]}")
    if actual != [start_date, end_date]:
        raise RuntimeError(f"日期回读不符: 期望 {start_date} ~ {end_date}，实际 {actual}")


REPORT_CONFIG = {
    "business": "门店",
    "orders": "订单",
    "goods": "商品",
    "review_traffic": "评价",
}

# 营销平台：效果数据 / 品牌数据，每种报表按推广模式分「标准推广」「一站推广」两份
KA_PAGES = {
    "effect": "https://ka.waimai.meituan.com/new#/subapp/datareport/history",
    "brand": "https://ka.waimai.meituan.com/new#/subapp/datareport/review",
}
KA_CONFIG = {
    "effect_std": ("effect", "标准推广"),
    "effect_uni": ("effect", "一站推广"),
    "brand_std": ("brand", "标准推广"),
    "brand_uni": ("brand", "一站推广"),
}


def _export_report(
    page, report: str, start_date: str, end_date: str, download_dir: Path
) -> str:
    frame = _open_report_center(page)
    category = REPORT_CONFIG[report]
    _click_tab(frame, category)

    _click_tab(frame, "下载列表")
    old_top = _first_task(frame)
    old_rows = set(frame.locator("tr").all_inner_texts())
    log.info(f"生成前列表首条任务: {old_top or '无'}")
    _click_tab(frame, "报表下载")

    _set_date_range(frame, start_date, end_date)
    frame.get_by_text("全选", exact=True).filter(visible=True).first.click()
    frame.page.wait_for_timeout(500)
    log.info("已勾选全部可选指标")

    with frame.page.expect_response(
        lambda r: r.request.method == "POST" and "/gw/bizdata/report/download" in r.url,
        timeout=15000,
    ) as response_info:
        frame.get_by_role("button", name="下载数据", exact=True).click()
    payload = response_info.value.json()
    log.info(f"提交业务响应: {payload}")
    if not payload.get("success"):
        raise RuntimeError(f"生成报表失败: {payload.get('message') or payload}")
    log.info(f"已提交{category}报表生成任务")
    frame.get_by_role("button", name="前往下载", exact=True).click()
    frame.page.wait_for_timeout(2000)

    new_top = None
    download_buttons = None
    # 多天区间报表生成较慢，最多等 10 分钟
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        new_top = _first_task(frame)
        # 用「提交前不存在的、以本次报表名开头的新行」定位本任务，
        # 避免依赖门店范围（全部门店/自定义门店）导致匹配不到。
        for i in range(frame.locator("tr").count()):
            row = frame.locator("tr").nth(i)
            try:
                text = row.inner_text()
            except Exception:
                continue
            if text in old_rows or not text.strip().startswith(f"{category}_"):
                continue
            buttons = row.get_by_text("下载", exact=True).filter(visible=True)
            if buttons.count():
                download_buttons = buttons
                new_top = text.splitlines()[0].strip()
                break
        if download_buttons is not None:
            break
        frame.page.wait_for_timeout(10000)
        log.info("目标任务尚未可下载，刷新下载列表")
        _click_tab(frame, "报表下载")
        _click_tab(frame, "下载列表")
    else:
        raise RuntimeError(f"等待新报表生成完成超时，当前首条: {new_top or '无'}")
    log.info(f"新任务已生成并可下载: {new_top}")

    target = download_dir / (
        f"meituan_{report}_{start_date}_{end_date}_{int(time.time())}.csv"
    )
    result = do_export_and_download(
        frame.page,
        lambda: download_buttons.click(),
        target,
    )
    if not result:
        raise RuntimeError("报表任务已生成，但文件下载失败")
    return result


def _split_ranges(start_date: str, end_date: str, days: int = CHUNK_DAYS):
    """按 days 天切分日期区间，返回 [(起, 止), ...]。"""
    d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_date, "%Y-%m-%d").date()
    out = []
    while d0 <= d1:
        seg_end = min(d0 + timedelta(days=days - 1), d1)
        out.append((d0.isoformat(), seg_end.isoformat()))
        d0 = seg_end + timedelta(days=1)
    return out


def _merge_csv(chunks, target: Path) -> Path:
    """按表头合并多段 CSV（GB18030），用于分段导出后的整段文件。"""
    header = None
    with open(target, "w", encoding="gb18030", newline="") as out:
        writer = None
        for p in chunks:
            with open(p, encoding="gb18030", newline="") as fh:
                reader = csv.reader(fh)
                head = next(reader, None)
                if not head:
                    continue
                if writer is None:
                    header = head
                    writer = csv.writer(out)
                    writer.writerow(header)
                elif head != header:
                    log.warning(f"分段时间表头不一致，跳过: {p}")
                    continue
                for row in reader:
                    if any(str(c).strip() for c in row):
                        writer.writerow(row)
    return target


def run(page, report: str, start_date: str, end_date: str, download_dir: Path) -> Optional[str]:
    """执行美团指定报表导出，返回下载文件路径。"""
    if report in KA_CONFIG:
        return _export_ka(page, report, start_date, end_date, download_dir)
    if report not in REPORT_CONFIG:
        log.warning(f"美团不支持报表类型: {report}")
        return None

    span = (datetime.strptime(end_date, "%Y-%m-%d")
            - datetime.strptime(start_date, "%Y-%m-%d")).days + 1
    if report in ("orders", "goods") and span > CHUNK_DAYS:
        segs = _split_ranges(start_date, end_date)
        log.info(f"{report} 跨度 {span} 天，超限，按 {CHUNK_DAYS} 天分 {len(segs)} 段导出")
        chunks = []
        for s, e in segs:
            log.info(f"分段导出 {report}: {s} ~ {e}")
            chunks.append(_export_report(page, report, s, e, download_dir))
        target = download_dir / (
            f"meituan_{report}_{start_date}_{end_date}_{int(time.time())}.csv"
        )
        _merge_csv(chunks, target)
        for p in chunks:
            Path(p).unlink(missing_ok=True)
        log.info(f"分段合并完成: {target} ({target.stat().st_size} 字节)")
        return str(target)

    return _export_report(page, report, start_date, end_date, download_dir)


def _ka_click_exact(page, text: str):
    """按精确文案点击（营销平台按钮多为 div/a，不一定是 button 角色）。"""
    for frame in page.frames:
        try:
            frame.get_by_text(text, exact=True).filter(visible=True).first.click(timeout=4000)
            return
        except Exception:
            continue
    raise RuntimeError(f"未找到可点击元素: {text}")


def _ka_click_radio(page, text: str):
    label = page.locator("span.custom-radio-label", has_text=re.compile(rf"^{text}$"))
    label.filter(visible=True).first.click(timeout=8000)
    page.wait_for_timeout(600)


_CN_MONTHS = [
    "一月", "二月", "三月", "四月", "五月", "六月",
    "七月", "八月", "九月", "十月", "十一月", "十二月",
]


def _ka_pick_date(page, target_date: str):
    """在已展开的日历里翻到目标月份并点选日期。"""
    target = datetime.strptime(target_date, "%Y-%m-%d").date()
    for _ in range(48):
        panels = page.locator(".roo-datepicker-days").filter(visible=True)
        if panels.count() == 0:
            raise RuntimeError("日历未展开，无法选择日期")
        first_ym = None
        for i in range(panels.count()):
            panel = panels.nth(i)
            labels = panel.locator(".roo-datepicker-header .action-select a").all_inner_texts()
            if len(labels) < 2 or labels[1].strip() not in _CN_MONTHS:
                continue
            year, month = int(labels[0].strip()), _CN_MONTHS.index(labels[1].strip()) + 1
            first_ym = first_ym or (year, month)
            if (year, month) == (target.year, target.month):
                cell = panel.locator("td:not(.old):not(.new)").filter(
                    has_text=re.compile(rf"^{target.day}$")
                ).first
                cell.click(timeout=5000)
                page.wait_for_timeout(600)
                return
        if first_ym is None:
            raise RuntimeError("未能识别日历月份")
        forward = (target.year, target.month) > first_ym
        icon = "chevron-right" if forward else "chevron-left"
        arrow = panels.nth(0).locator(f".roo-datepicker-header .action-{'next' if forward else 'pre'} .roo-icon-{icon}")
        arrow.first.click()
        page.wait_for_timeout(500)
    raise RuntimeError(f"未能翻到目标日期: {target_date}")


def _ka_set_date(page, start_date: str, end_date: str):
    page.get_by_placeholder("开始时间").first.click()
    page.wait_for_timeout(800)
    _ka_pick_date(page, start_date)

    if page.locator(".roo-datepicker-days").filter(visible=True).count() == 0:
        page.get_by_placeholder("结束时间").first.click()
        page.wait_for_timeout(600)
    _ka_pick_date(page, end_date)
    page.wait_for_timeout(600)

    actual = [
        page.get_by_placeholder("开始时间").first.input_value(),
        page.get_by_placeholder("结束时间").first.input_value(),
    ]
    log.info(f"营销平台日期回读: {actual}")
    if actual != [start_date, end_date]:
        raise RuntimeError(f"日期回读不符: 期望 {start_date} ~ {end_date}，实际 {actual}")


def _ka_ensure_all_checked(page):
    """查询产品/投放系统/消耗资金三处「全选」保持勾选。"""
    states = page.evaluate(
        """() => [...document.querySelectorAll('span.custom-checkbox-label')]
            .filter(s => s.textContent.trim() === '全选')
            .map(s => {
              const lab = s.closest('label') || s.parentElement;
              const inp = lab && lab.querySelector('input[type=checkbox]');
              return inp ? inp.checked : null;
            })"""
    )
    labels = page.locator("span.custom-checkbox-label", has_text=re.compile(r"^全选$"))
    for i, checked in enumerate(states):
        if checked is False:
            labels.filter(visible=True).nth(i).click()
            page.wait_for_timeout(300)
            log.info(f"已补勾第 {i + 1} 个全选")


def _xlsx_to_csv(xlsx: Path, csv_path: Path):
    import openpyxl

    wb = openpyxl.load_workbook(xlsx, data_only=True)
    log.info(f"xlsx 工作表: {wb.sheetnames}")
    ws = wb.active
    with open(csv_path, "w", encoding="gb18030", newline="") as fh:
        writer = csv.writer(fh)
        for row in ws.iter_rows(values_only=True):
            writer.writerow([int(v) if isinstance(v, float) and v.is_integer() else ("" if v is None else v)
                             for v in row])
    wb.close()


def _ka_export_brand(page, report: str, start_date: str, end_date: str, download_dir: Path) -> str:
    """品牌数据为异步任务：导出复盘报告 → 轮询任务状态 → 下载。"""
    _ka_click_exact(page, "导出复盘报告")
    page.wait_for_timeout(2000)

    deadline = time.time() + 360
    while time.time() < deadline:
        table = page.locator("table").filter(has_text="任务状态")
        if table.count():
            first_row = table.first.locator("tbody tr").first
            if first_row.count():
                cells = first_row.locator("td")
                status = cells.nth(2).inner_text(timeout=5000)
                log.info(f"品牌数据导出任务状态: {status.strip()}")
                if "失败" in status:
                    raise RuntimeError(f"品牌数据导出任务失败: {status.strip()}")
                if "完成" in status or "成功" in status:
                    stamp = int(time.time())
                    xlsx_path = download_dir / f"meituan_{report}_{start_date}_{end_date}_{stamp}.xlsx"
                    link = cells.nth(3).locator("button").first
                    result = do_export_and_download(page, lambda: link.click(), xlsx_path)
                    if not result:
                        raise RuntimeError("品牌数据下载失败")
                    csv_path = Path(result).with_suffix(".csv")
                    _xlsx_to_csv(Path(result), csv_path)
                    Path(result).unlink(missing_ok=True)
                    log.info(f"已转换 CSV: {csv_path}")
                    return str(csv_path)
        page.wait_for_timeout(4000)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
    raise RuntimeError("品牌数据导出任务超时（6 分钟）")


def _export_ka(page, report: str, start_date: str, end_date: str, download_dir: Path) -> str:
    """营销平台效果/品牌数据：选推广模式 → 自定义日期 → 全选保持 → 查询 → 下载。"""
    page_key, mode = KA_CONFIG[report]
    url = KA_PAGES[page_key]
    log.info(f"打开营销平台报表页: {url}（{mode}）")
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)
    if "/logon" in page.url:
        raise RuntimeError(
            "营销平台登录态失效：需先在商家版保持登录，再执行 "
            "python login.py meituan --url https://ka.waimai.meituan.com/new#/subapp/datareport/history"
        )

    _ka_click_radio(page, mode)
    _ka_click_radio(page, "自定义")
    _ka_set_date(page, start_date, end_date)
    _ka_ensure_all_checked(page)

    if page_key == "brand":
        return _ka_export_brand(page, report, start_date, end_date, download_dir)

    _ka_click_exact(page, "查询")
    page.wait_for_timeout(3000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        log.info("等待查询加载结束超时，继续尝试下载")

    stamp = int(time.time())
    xlsx_path = download_dir / f"meituan_{report}_{start_date}_{end_date}_{stamp}.xlsx"
    result = do_export_and_download(page, lambda: _ka_click_exact(page, "下载"), xlsx_path)
    if not result:
        raise RuntimeError("营销平台下载失败")

    csv_path = Path(result).with_suffix(".csv")
    _xlsx_to_csv(Path(result), csv_path)
    Path(result).unlink(missing_ok=True)
    log.info(f"已转换 CSV: {csv_path}")
    return str(csv_path)
