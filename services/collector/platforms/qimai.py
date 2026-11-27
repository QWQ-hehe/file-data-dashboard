# -*- coding: utf-8 -*-
"""企迈（console.qmai.cn）自助取数导出。

报表映射：
    business   自助营业取数
    goods      自助商品取数

流程（均在 BI iframe 内）：
    选机构根节点 → 指标全选 → 查询 → 导出 → 确认
    → 打开下载中心抽屉 → 等待「自助下载」任务出现 → 下载
"""
import re
import time
from pathlib import Path
from typing import Optional

from services.collector.lib import human
from services.collector.lib.download import do_export_and_download
from services.collector.lib.logger import get_logger

log = get_logger("qimai")

PAGES = {
    "business": (
        "自助营业取数",
        "https://console.qmai.cn/biCenter/bivue/qmbiPage/qmbiCenter/report/"
        "3532d85b5e3a48baa887a3035bb7ad8b?dashboardId=3532d85b5e3a48baa887a3035bb7ad8b",
        "Tamkoko 泰柯茶园",   # 机构根节点（选中即覆盖全部 26 个机构）
        ("营业取数", "自助下载"),
    ),
    "goods": (
        "自助商品取数",
        "https://console.qmai.cn/biCenter/bivue/qmbiPage/qmbiCenter/report/"
        "367d1a52d0a8407a93d6c753430d9024?dashboardId=367d1a52d0a8407a93d6c753430d9024",
        "Tamkoko 泰柯茶园",
        ("商品自助取数", "商品取数"),
    ),
}


def _set_date_range(fr, page, start_date: str, end_date: str):
    """营业区间：antd RangePicker，先键盘录入，失败则点日历单元格。"""
    inputs = fr.locator("input.ant-calendar-range-picker-input")
    if inputs.count() < 2:
        raise RuntimeError("未找到「营业区间」输入框")

    def got():
        try:
            return [inputs.nth(0).input_value(timeout=3000),
                    inputs.nth(1).input_value(timeout=3000)]
        except Exception:
            return ["", ""]

    # 方式 1：首框输入起始 → Tab → 输入结束 → Enter
    try:
        inputs.nth(0).click(force=True)
        page.wait_for_timeout(700)
        page.keyboard.press("Control+A")
        page.keyboard.type(start_date)
        page.keyboard.press("Tab")
        page.keyboard.press("Control+A")
        page.keyboard.type(end_date)
        page.keyboard.press("Enter")
        page.wait_for_timeout(700)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        if got() == [start_date, end_date]:
            log.info(f"营业区间: {got()[0]} ~ {got()[1]}")
            return True
    except Exception as e:
        log.debug(f"键盘设置营业区间失败: {e}")

    # 方式 2：点日历单元格
    try:
        inputs.nth(0).click(force=True)
        page.wait_for_timeout(900)
        cell = fr.locator(f'td[title="{start_date}"]')
        if not cell.count():
            raise RuntimeError(f"日历中找不到 {start_date}")
        cell.first.click(force=True)
        page.wait_for_timeout(500)
        cell2 = fr.locator(f'td[title="{end_date}"]')
        if cell2.count():
            cell2.last.click(force=True)
        page.wait_for_timeout(500)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        if got() == [start_date, end_date]:
            log.info(f"营业区间: {got()[0]} ~ {got()[1]}")
            return True
    except Exception as e:
        log.warning(f"日历设置营业区间失败: {e}")

    log.error(f"营业区间未生效：{got()[0]} ~ {got()[1]}（期望 {start_date} ~ {end_date}）")
    raise RuntimeError("营业区间设置失败")


def _ensure_daily(fr, page):
    """统计日期切到「日」（radio 已选中时重复点击无副作用）。"""
    radio = fr.locator("input.ant-radio-button-input[value='day']")
    if not radio.count():
        log.warning("未找到「统计日期」单选组")
        return
    try:
        if radio.first.is_checked(timeout=2000):
            log.info("统计日期: 日（已选中）")
            return
    except Exception:
        pass
    try:
        radio.first.locator("xpath=..").click(timeout=8000, force=True)
        human.pause_page(page, 0.4, 0.8)
        log.info("统计日期: 已切到日")
    except Exception as e:
        log.warning(f"切换统计日期失败: {' '.join(str(e).splitlines()[:2])[:100]}")


def _wait_bi_frame(page, timeout: int = 60):
    """等待 BI 报表 iframe 出现并可交互（含导出按钮）。"""
    end = time.time() + timeout
    while time.time() < end:
        for fr in page.frames:
            if "/qmbiCenter/report/" in fr.url:
                try:
                    if fr.get_by_role("button", name="导 出").count():
                        return fr
                except Exception:
                    pass
        page.wait_for_timeout(2000)
    raise RuntimeError("BI 报表 iframe 未就绪（超时）")


def _select_all_stores(frame, root_org_text: str):
    """门店下拉 → 切机构页签 → 选根节点（全部门店）。"""
    frame.locator(".ant-select").first.click(timeout=15000)
    frame.page.wait_for_timeout(1800)
    panel = frame.locator(".select-content-component")
    # 切到机构页签
    panel.locator(".tab-name", has_text="机构").first.click(timeout=8000)
    frame.page.wait_for_timeout(1500)
    # 点击根节点
    panel.locator(f"text={root_org_text}").first.click(timeout=8000)
    frame.page.wait_for_timeout(1500)
    # 再次点击下拉收回面板
    frame.locator(".ant-select").first.click(timeout=15000)
    frame.page.wait_for_timeout(800)
    frame.page.keyboard.press("Escape")
    frame.page.wait_for_timeout(500)
    log.info("已选全部门店（机构根节点）")


def _check_all_indicators(fr, page):
    """把所有「全选」组勾上（统计维度/营业指标/店内指标/堂食指标/外卖指标…）。

    注意：不能盲点。已勾选的组再点一次会全部取消，所以先读 checkbox 状态。
    """
    labels = fr.locator("label:visible").filter(has_text=re.compile(r"^全选$"))
    total = labels.count()
    newly = 0
    for i in range(total):
        lab = labels.nth(i)
        try:
            cb = lab.locator("input[type='checkbox']").first
            if cb.count() and cb.is_checked():
                continue
            lab.scroll_into_view_if_needed(timeout=2000)
            lab.click(timeout=3000, force=True)
            human.pause_page(page, 0.2, 0.5)
            if cb.count() and cb.is_checked():
                newly += 1
        except Exception as e:
            log.debug(f"勾选第 {i + 1} 个全选失败: {e}")
    unchecked = 0
    for i in range(labels.count()):
        try:
            cb = labels.nth(i).locator("input[type='checkbox']").first
            if not cb.count() or not cb.is_checked():
                unchecked += 1
        except Exception:
            pass
    log.info(f"全选组 {total} 个，本次新勾 {newly} 个，仍未勾 {unchecked} 个")


def _submit_export(frame):
    """导出 → 弹窗内确定。"""
    frame.get_by_role("button", name="导 出", exact=True).first.click(timeout=15000)
    frame.page.wait_for_timeout(2500)
    # 导出确认按钮关键词匹配（"确" 避免匹配到其他含「确定」的按钮）
    frame.locator("button:visible").filter(has_text="确").last.click(timeout=10000)
    log.info("已提交企迈自助下载导出")
    frame.page.wait_for_timeout(4000)


SEARCH_BOX = "input[placeholder='输入文件名称搜索']:visible"


def _drawer_visible(page):
    return page.locator(SEARCH_BOX).count() > 0


def _open_drawer(page):
    if _drawer_visible(page):
        return True
    try:
        page.locator(".download-center .head-btn-button").first.click(timeout=20000, force=True)
    except Exception as e:
        log.warning(f"点击下载中心失败: {' '.join(str(e).splitlines()[:2])[:100]}")
    page.wait_for_timeout(3000)
    return _drawer_visible(page)


def _task_titles(page):
    titles = page.locator(".table-column-right-title")
    return [titles.nth(i).inner_text().strip() for i in range(titles.count())]


def _grab_self_download(page, download_dir: Path, out_name: str, keywords,
                        old_titles=()):
    """打开下载中心 → 等待「新出现」且标题匹配的任务 → 下载。

    企迈下载中心会保留历史任务，按关键词可能匹配到旧任务，因此先记录已有标题，
    只认提交导出后新增的任务。
    """
    keywords = tuple(keywords) if isinstance(keywords, (list, tuple)) else (keywords,)
    old_titles = set(old_titles or ())
    if not _open_drawer(page):
        raise RuntimeError("点击下载中心后抽屉未打开")

    end = time.time() + 240
    idx = -1
    titles = []
    while time.time() < end:
        titles = _task_titles(page)
        for i, txt in enumerate(titles):
            if txt in old_titles:
                continue
            if any(k in txt for k in keywords):
                idx = i
                log.info(f"匹配到新任务: {txt}")
                break
        if idx >= 0:
            break
        page.wait_for_timeout(8000)
        log.info(f"等待新任务 {keywords} 出现（当前 {len(titles)} 条）...")
    if idx < 0:
        raise RuntimeError(f"企迈下载任务超时（4 分钟）：未出现 {keywords}")

    icons = page.locator(".table-column-right-download-icon")
    if icons.count() <= idx:
        raise RuntimeError("下载图标数异常")

    target = download_dir / out_name
    result = do_export_and_download(page, lambda: icons.nth(idx).click(force=True), target)
    if not result:
        raise RuntimeError("企迈下载失败")
    return str(result)


# 各报表必须出现的表头关键词（每组命中其一即可）
HEADER_RULES = {
    "business": [("营业额", "营业收入")],
    "goods": [("商品名称",), ("商品销量", "销量")],
}


def _verify_header(path: Path, report: str) -> bool:
    """校验下载文件的表头，避免把旧任务/其它报表的文件当成本次结果。"""
    rules = HEADER_RULES.get(report)
    if not rules:
        return True
    head = []
    try:
        if path.suffix.lower() in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True)
            ws = wb[wb.sheetnames[0]]
            for row in ws.iter_rows(min_row=1, max_row=2, values_only=True):
                head += [str(c) for c in row if c is not None]
            wb.close()
        else:
            import csv
            with path.open("r", encoding="utf-8-sig", errors="ignore") as f:
                head = next(csv.reader(f), [])
    except Exception as e:
        log.warning(f"表头校验读取失败（跳过）: {e}")
        return True
    missing = [g for g in rules if not any(any(k in h for h in head) for k in g)]
    if missing:
        log.error(f"表头校验失败，缺少 {missing}；实际表头前 12 列: {head[:12]}")
        return False
    return True


def run(page, report: str, start_date: str, end_date: str, download_dir: Path) -> Optional[str]:
    if report not in PAGES:
        log.warning(f"企迈暂未支持的报表: {report}")
        return None

    label, url, root_org, task_kw = PAGES[report]
    stamp = int(time.time())
    out = f"qimai_{report}_{start_date}_{end_date}_{stamp}.xlsx"

    try:
        log.info(f"打开企迈 {label}: {url}")
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        human.pause_page(page, 3.5, 6.0, "企迈页面加载后")
        fr = _wait_bi_frame(page)
        log.info("BI iframe 就绪")

        _set_date_range(fr, page, start_date, end_date)
        _ensure_daily(fr, page)
        _select_all_stores(fr, root_org)
        _check_all_indicators(fr, page)

        # 查询
        fr.get_by_role("button", name="查 询", exact=True).first.click(timeout=20000, force=True)
        human.pause_page(page, 9.0, 11.0, "等待查询结果")

        rows = fr.locator("tbody tr")
        log.info(f"查询后结果行数: {rows.count()}")
        if rows.count() == 0:
            log.warning("企迈查询结果为空，仍尝试导出（导出将只有表头）")

        # 记录下载中心已有任务，避免下载到历史文件
        old_titles = []
        if _open_drawer(page):
            old_titles = _task_titles(page)
            log.info(f"下载中心已有任务 {len(old_titles)} 条")
            try:
                page.locator(".download-center .head-btn-button").first.click(timeout=8000, force=True)
                page.wait_for_timeout(1200)
            except Exception:
                pass

        _submit_export(fr)
        result = _grab_self_download(page, download_dir, out, task_kw, old_titles)
        if not _verify_header(Path(result), report):
            Path(result).unlink(missing_ok=True)
            raise RuntimeError("下载文件表头与报表不符，已删除")
        log.info(f"已下载: {result}")
        return result
    except Exception as e:
        log.error(f"企迈 {report} 导出失败: {e}")
        return None
