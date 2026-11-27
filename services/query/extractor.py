# -*- coding: utf-8 -*-
"""职责：从原始文件抽取结构化记录。

边界：不做聚合、不写缓存、不涉及具体维度逻辑。
依赖：仅依赖 scanner。
"""
import csv
import re
from pathlib import Path


def num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("¥", "").replace("￥", "")
    if s in ("", "-", "--", "—", "/", "N/A", "nan", "None", "null"):
        return None
    pct = s.endswith("%")
    s = s.rstrip("%").strip()
    try:
        x = float(s)
    except ValueError:
        return None
    return x / 100 if pct else x


def parse_date(v):
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    m = re.match(r"^(20\d{2})[-/.]?(\d{1,2})[-/.]?(\d{1,2})", s)
    if not m:
        return None
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def read_table(path: Path):
    ext = path.suffix.lower()
    try:
        if ext == ".csv":
            grid = None
            for enc in ("gb18030", "utf-8-sig", "utf-8"):
                try:
                    with open(path, "r", encoding=enc, newline="") as fh:
                        grid = list(csv.reader(fh))
                    break
                except UnicodeDecodeError:
                    continue
            if grid is None:
                return None
        else:
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            ws = wb[wb.sheetnames[0]]
            grid = [list(r) for r in ws.iter_rows(values_only=True)]
            wb.close()
    except Exception:
        return None
    if not grid:
        return None
    head = [str(c).strip() if c is not None else "" for c in grid[0]]
    # 京东评价/店铺评分首行可能为全空说明行，提升实际表头。
    if not any(head):
        for i, line in enumerate(grid[1:11], 1):
            candidate = [str(c).strip() if c is not None else "" for c in line]
            if "门店名称" in candidate and ("评价时间" in candidate or "总体评分" in candidate):
                grid = grid[i:]
                head = candidate
                break
    rows = []
    for line in grid[1:]:
        if not any(str(x).strip() for x in line if x is not None):
            continue
        rows.append({head[i]: line[i] for i in range(min(len(head), len(line)))})
    return head, rows


def classify(head):
    h = set(head)
    if "L等级分布" in h:
        return "growth"
    if "订单收入" in h and "有效订单" in h:
        return "agg"
    if "收入" in h and "有效订单" in h and ("曝光人数" in h or "进店人数" in h):
        return "agg"
    if "订单编号" in h or "订单单号" in h:
        return "orders"
    if ("商品名" in h or "商品名称" in h) and ("商品销量" in h or "销量" in h):
        return "goods"
    if "总体评分" in h and "到家门店ID" in h:
        return "store_score"
    if "评价时间" in h:
        return "review"
    if any("推广消费" in x for x in h):
        return "ads"
    # 京东门店日报：门店名称 + 收入/营业额 + 有效订单
    if "门店名称" in h and any(x in h for x in ("营业额", "收入", "销售额", "实收")) and any(
        x in h for x in ("有效订单", "订单数", "订单量")
    ):
        return "agg"
    # 企迈自助营业取数：时间/日期 + 门店 + 营业额（门店×日 明细）
    if ("时间" in h or "日期" in h) and "门店" in h and "营业额" in h:
        return "agg"
    return None


def pick_date_col(head):
    """从表头中识别日期列名。"""
    for cand in ("日期", "时间", "date", "Date", "交易日期"):
        if cand in head:
            return cand
    return None


def pick_store_col(head):
    """从表头中识别门店名称列名。"""
    for cand in ("门店名称", "门店", "门店名"):
        if cand in head:
            return cand
    return None


def pick_store_id_col(head):
    """从表头中识别平台门店 ID 列名。"""
    for cand in ("门店id", "门店ID", "门店Id", "门店编号"):
        if cand in head:
            return cand
    return None
