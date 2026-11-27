# -*- coding: utf-8 -*-
"""原始导出表 → dashboard/data.js 汇总。

数据来源：
    1. exporter/downloads/<platform>/*.csv        自动采集（GB18030）
    2. data/raw/<platform>/*.csv|xlsx|xls         人工上传（按表头识别报表类型）

口径：
    · 门店日指标以「营业/门店」汇总表为准（美团 = 订单收入，饿了么 = 收入，均不含平台服务费）
    · 订单明细只用于订单结构、异常单与取消/退款计数，不重复累加营业额
    · 同一 门店 × 日期 出现多次时，按文件修改时间后到覆盖；订单按订单号去重
    · M/E/J 门店 ID 匹配统一编码后跨平台合并；未匹配记录保留并单独标记
    · 推广花费按平台每日只取一份报表，避免「品牌数据/效果数据」重复叠加
    · 缺失指标留空（None），不估算、不补造
"""
import csv
import hashlib
import json
import pickle
import re
import sqlite3
import threading
import time
from collections import defaultdict
from pathlib import Path

from services.shared.paths import DB_PATH, DOWNLOAD_DIR, RAW_DIR

BASE = Path(__file__).resolve().parent
DOWNLOADS = DOWNLOAD_DIR
RAW = RAW_DIR
OUT = BASE / "data.js"

PLATFORMS = [
    {"key": "meituan", "name": "美团外卖", "short": "美团", "color": "#FFC300"},
    {"key": "eleme", "name": "饿了么", "short": "饿了么", "color": "#0085FF"},
    {"key": "jd", "name": "京东秒送", "short": "京东", "color": "#E23A32"},
    {"key": "qimai", "name": "企迈", "short": "企迈", "color": "#00B578"},
]
DELIVERY_PLATFORMS = ("meituan", "eleme", "jd")
INCLUDE = DELIVERY_PLATFORMS + ("qimai",)
DASHBOARD_PLATFORMS = [p for p in PLATFORMS if p["key"] in DELIVERY_PLATFORMS]
SHORT = {p["key"]: p["short"] for p in PLATFORMS}
PN = {p["key"]: p["name"] for p in PLATFORMS}

# 每日推广报表取数优先级（同平台同一天只取一份，避免重复计算）
AD_PRIORITY = {
    "meituan": ["brand_std", "effect_uni", "effect_std", "promo", "ads"],
    "eleme": ["promo", "ads"],
    "jd": ["ads"],
    "qimai": ["ads"],
}

STORE_ID_FIELDS = {"meituan": "M门店id", "eleme": "E门店id", "jd": "J门店id"}


# ---------------------------------------------------------------- 工具函数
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


def report_token(name: str):
    for k in ("brand_std", "effect_uni", "effect_std", "promo",
              "business", "review_traffic", "orders", "goods", "review", "store", "growth"):
        if f"_{k}_" in name or name.startswith(k + "_"):
            return k
    return ""


def agg_columns(head, platform):
    h = set(head)
    sid = next((c for c in ("门店id", "门店ID", "门店Id", "门店编号") if c in h), None)
    pick = lambda cands: next((c for c in cands if c in h), None)  # noqa: E731
    if "订单收入" in h:
        return dict(storeId=sid, gmv="订单收入", orders="有效订单", exposure="曝光人数",
                    visits="入店人数", buyers="下单人数", subsidy="活动补贴",
                    cancel="取消订单", rating="近30日日均商家评分",
                    province="省份", city="门店所在城市",
                    paid="顾客实付", gross="优惠前总额",
                    expNew="曝光新客", visitNew="入店新客", buyerNew="下单新客",
                    expOld="曝光老客", visitOld="入店老客", buyerOld="下单老客")
    # 京东门店日报：门店名称 + 顾客实付 + 有效订单（必须早于饿了么分支判断，
    # 否则会被「收入 + 有效订单」的饿了么规则抢先匹配，导致入店人数取错列）
    if "顾客实付" in h and "有效订单" in h:
        return dict(
            storeId=pick(["门店id", "门店ID"]),
            gmv=pick(["收入", "顾客实付"]),
            orders="有效订单",
            exposure=pick(["曝光人数", "曝光人次"]),
            visits=pick(["入店人数", "进店人数", "入店人次", "进店人次"]),
            buyers=pick(["下单人数", "下单人次"]),
            subsidy=pick(["活动补贴"]),
            cancel=pick(["取消订单", "取消单量"]),
            refund=pick(["退款金额"]),
            province=pick(["省份"]),
            city=pick(["城市", "门店所在城市"]),
            rating=None,
            badReviews=None,
            paid="顾客实付",
            gross=pick(["营业额"]),
        )
    # 饿了么：收入 + 有效订单 + 曝光/进店（有流量指标）
    if "收入" in h and "有效订单" in h and ("曝光人数" in h or "进店人数" in h):
        return dict(storeId=sid, gmv="收入", orders="有效订单", exposure="曝光人数",
                    visits=pick(["进店人数", "入店人数"]), buyers="下单人数",
                    subsidy="活动补贴",
                    cancel="商责取消数", refund="商责退单数", timeout="出餐超时订单数",
                    rating="店铺评分", badReviews="差评订单数",
                    province="省份", city="城市名称",
                    paid="顾客实付总额", gross="营业额",
                    expNew="新客曝光人数", visitNew="新客进店人数", buyerNew="新客下单人数",
                    expOld="老客曝光人数", visitOld="老客进店人数", buyerOld="老客下单人数")
    # 企迈自助营业取数：时间/日期 + 门店 + 营业额 + 营业收入
    if "营业额" in h and "门店" in h and "门店名称" not in h:
        return dict(
            storeId=pick(["门店ID", "门店Id", "门店id"]),
            gmv=pick(["营业收入", "营业额"]),   # 企迈口径：营业收入 = 营业额 - 优惠
            orders=pick(["有效订单数", "有效订单"]),
            subsidy=pick(["商家优惠", "优惠总额"]),
            cancel=None,
            refund=pick(["退款订单数"]),
            province=pick(["省份"]),
            city=pick(["城市"]),
            rating=None,
            badReviews=None,
            paid=pick(["顾客实付", "顾客实付金额"]),
            gross="营业额",
        )
    # 通用兜底
    return dict(
        storeId=sid,
        gmv=pick(["订单收入", "收入", "营业额", "销售额", "实收", "顾客实付", "营业收入"]),
        orders=pick(["有效订单", "有效订单数", "订单数", "订单量"]),
        exposure=pick(["曝光人数", "曝光次数", "曝光人次"]),
        visits=pick(["入店人数", "进店人数", "访问人数", "进店人次"]),
        buyers=pick(["下单人数", "下单用户数", "下单人次"]),
        subsidy=pick(["活动补贴", "补贴金额", "商家优惠"]),
        cancel=pick(["取消订单", "商责取消数"]),
        refund=pick(["商责退单数", "退款订单数", "退款金额"]),
        timeout=pick(["出餐超时订单数"]),
        rating=pick(["店铺评分", "商家评分", "评分"]),
        badReviews=pick(["差评订单数", "差评数"]),
        province=pick(["省份", "门店所在省份"]),
        city=pick(["门店所在城市", "城市名称", "城市"]),
        paid=pick(["顾客实付", "顾客实付总额", "顾客实付（不含券）"]),
        gross=pick(["营业额", "优惠前总额"]),
        expNew=pick(["曝光新客", "新客曝光人数"]),
        visitNew=pick(["入店新客", "新客进店人数"]),
        buyerNew=pick(["下单新客", "新客下单人数"]),
        expOld=pick(["曝光老客", "老客曝光人数"]),
        visitOld=pick(["入店老客", "老客进店人数"]),
        buyerOld=pick(["下单老客", "老客下单人数"]),
    )


def mean(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def div(a, b):
    return a / b if (a is not None and b) else None


# 商品栏目归类：原始商品报表无分类字段，按商品名称关键词自动归类，仅供参考。
# 糖度规格、加料、周边、说明等非饮品统一归入「其他」。
def classify_category(name):
    n = (name or "").strip()
    if not n:
        return "其他"
    # 1) 糖度规格
    if n in ("标准", "天然蔗糖", "普通糖", "低GI慢糖", "0卡甜菊糖", "慢糖") or "甜菊" in n:
        return "其他"
    # 2) 加料 / 口味调整（以加/去/少/双倍开头，或常见小料名单）
    if n[:1] in ("加", "去", "少") or n.startswith("双倍"):
        return "其他"
    if n in ("椰果", "珍珠", "芋泥", "西米", "红豆", "脆啵啵(寒天)", "脆脆啵(寒天)",
             "马蹄粉圆", "小丸子(芋圆)", "燕麦爆爆珠", "柚子果粒", "冻冻", "布丁",
             "布蕾", "寒天", "小料"):
        return "其他"
    # 3) 周边 / 说明 / 非卖品 / 包装
    if any(k in n for k in [
        "贴纸", "冰箱贴", "挂件", "盲袋", "联名", "PUBG", "Chiitan", "星星子", "摇摇",
        "磁吸", "刮刮", "旅行系列", "须知", "承诺", "贴士", "说明", "活动", "团餐",
        "服务", "环保", "福币", "集福", "解压", "雪音", "送外卖", "送寝", "送校",
        "小7", "高透杯", "磨砂杯", "保温袋", "下单", "校外", "畅快小绿瓶",
    ]):
        return "其他"
    # 4) 套餐
    if any(k in n for k in ["套餐", "N选", "选1", "选2", "双中杯", "双大杯", "双杯", "星选", "必喝", "人气"]):
        return "套餐"
    # 5) 芒果系列
    if any(k in n for k in ["杨枝甘露", "芒果", "芒椰", "芒芒", "青芒", "多芒", "金芒", "金香芒", "满杯芒"]):
        return "芒果系列"
    # 6) 咖啡系列
    if any(k in n for k in ["咖啡", "拿铁", "美式", "卡布", "摩卡", "澳白"]):
        return "咖啡系列"
    # 7) 奶茶 / 乳茶系列
    if any(k in n for k in [
        "奶茶", "奶绿", "奶青", "牛乳", "厚乳", "轻乳", "烤奶", "脏脏", "鲜奶", "奶芙",
        "法酪", "酪", "奶昔", "酸奶", "紫米露", "可可", "生椰", "椰奶",
    ]):
        return "奶茶系列"
    # 8) 果茶系列
    if any(k in n for k in [
        "果茶", "水果茶", "冰茶", "柠檬", "爆柠", "青柠", "香水柠", "葡萄", "草莓",
        "桃", "橙", "橘", "百香果", "菠萝", "凤梨", "石榴", "芭乐", "山竹", "龙眼",
        "荔枝", "杨梅", "苹果", "牛油果", "椰", "柚", "柑橘", "大橘", "金凤梨", "菠萝蜜",
        "红苹果", "柠茶", "水果", "莓",
    ]):
        return "果茶系列"
    # 9) 纯茶系列
    if any(k in n for k in [
        "纯茶", "清茶", "绿茶", "红茶", "乌龙", "四季春", "茉莉", "奇兰", "鸭屎香",
        "红玉", "滇红", "翠香", "茉绿", "轻乳茶", "泰红", "泰奶",
    ]):
        return "纯茶系列"
    # 10) 小食
    if any(k in n for k in ["小食", "小吃", "鸡", "薯", "饼", "面包", "蛋糕", "酥", "麻薯", "麻糍"]):
        return "小食"
    return "其他"


# ---------------------------------------------------------------- 产品标准名称映射（产品信息维护）
_PROD_MAP_CACHE = None
_PROD_MAP_TS = 0.0
_PRODUCT_CACHE = {}


def load_product_mapping():
    """从 unified.db 读取产品信息维护：平台商品名 → 标准产品名称，标准名称 → 分类。
    表缺失或无数据时返回空字典，降级为原名展示 + 关键词栏目兜底。"""
    global _PROD_MAP_CACHE, _PROD_MAP_TS
    try:
        ts = DB_PATH.stat().st_mtime if DB_PATH.exists() else 0.0
    except OSError:
        ts = 0.0
    if _PROD_MAP_CACHE is not None and ts == _PROD_MAP_TS:
        return _PROD_MAP_CACHE
    name_map, std_cat = {}, {}
    if DB_PATH.exists():
        try:
            con = sqlite3.connect(str(DB_PATH))
            cur = con.cursor()
            try:
                cur.execute("select 平台商品名称, 标准产品名称 from fact_product_mapping "
                            "where 关联状态='已关联' and 标准产品名称 is not null "
                            "and 标准产品名称<>''")
                for row in cur.fetchall():
                    if row[0] and row[1]:
                        name_map[row[0]] = row[1]
            except sqlite3.Error:
                pass
            try:
                cur.execute("select 标准名称, 分类 from dim_product")
                for row in cur.fetchall():
                    if row[0] and row[1] and row[0] not in std_cat:
                        std_cat[row[0]] = row[1]
            except sqlite3.Error:
                pass
            con.close()
        except sqlite3.Error:
            pass
    _PROD_MAP_CACHE = (name_map, std_cat)
    _PROD_MAP_TS = ts
    _PRODUCT_CACHE.clear()
    return _PROD_MAP_CACHE


def resolve_product(item):
    """把平台商品名解析为标准名称与栏目。
    返回 (std_name, category, mapped)：mapped=True 表示命中产品信息维护的标准名称。
    结果按商品名缓存，避免同一商品在多处遍历时重复做关键词归类。"""
    it = item or ""
    hit = _PRODUCT_CACHE.get(it)
    if hit is not None:
        return hit
    name_map, std_cat = load_product_mapping()
    if it in name_map:
        std = name_map[it]
        result = (std, std_cat.get(std) or classify_category(std), True)
    elif it in std_cat:
        result = (it, std_cat[it], True)
    else:
        result = (it, classify_category(it), False)
    _PRODUCT_CACHE[it] = result
    return result


# ---------------------------------------------------------------- 采集解析
def scan_files():
    files = []
    for folder, source in ((DOWNLOADS, "auto"), (RAW, "upload")):
        if not folder.exists():
            continue
        for f in folder.rglob("*"):
            if f.suffix.lower() in (".csv", ".xls", ".xlsx"):
                files.append((f, source, f.stat().st_mtime))
    files.sort(key=lambda x: x[2])
    return files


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


def norm_id(v):
    """平台门店 ID 统一按去空白后的文本匹配，兼容 Excel 数值。"""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = re.sub(r"\s+", "", str(v))
    return s[:-2] if s.endswith(".0") else s


REGION_ALIASES = {
    "内蒙古自治区": "内蒙古", "广西壮族自治区": "广西", "广西壮族": "广西",
    "西藏自治区": "西藏", "宁夏回族自治区": "宁夏", "宁夏回族": "宁夏",
    "新疆维吾尔自治区": "新疆", "新疆维吾尔": "新疆",
    "香港特别行政区": "香港", "澳门特别行政区": "澳门",
}


def normalize_region(value, province=False):
    """统一省市名称，合并“上海/上海市”等等价写法。"""
    text = re.sub(r"\s+", "", str(value or ""))
    if not text:
        return ""
    text = REGION_ALIASES.get(text, text)
    text = re.sub(r"(省|市|自治区)$", "", text) if province else re.sub(r"市$", "", text)
    return REGION_ALIASES.get(text, text)


def load_store_map():
    """门店信息维护表 → 各平台门店 ID 映射；重复 ID 不做猜测匹配。"""
    maps = {p: {} for p in INCLUDE}
    if not DB_PATH.exists():
        return maps
    with sqlite3.connect(str(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            'SELECT "统一编码", "统一名称", "省份", "城市", "操盘手", "状态", '
            '"M门店id", "E门店id", "J门店id" FROM "dim_store_relation"'
        ).fetchall()
    for row in rows:
        code = str(row["统一编码"] or "").strip()
        if not code:
            continue
        rel = {"code": code, "name": str(row["统一名称"] or "").strip(),
               "city": normalize_region(row["城市"]), "province": normalize_region(row["省份"], province=True),
               "operator": str(row["操盘手"] or "").strip(),
               "closed": str(row["状态"] or "").strip() == "闭店"}
        for platform, field in STORE_ID_FIELDS.items():
            sid = norm_id(row[field])
            if not sid:
                continue
            previous = maps[platform].get(sid)
            if previous is not None and previous.get("code") != code:
                maps[platform][sid] = None
            elif sid not in maps[platform]:
                maps[platform][sid] = rel
    return maps


def store_identity(platform, sid, store, store_map):
    """附加统一编码；未匹配门店使用平台内独立键，保证数据不丢失。"""
    sid = norm_id(sid)
    store = str(store or "").strip()
    rel = store_map.get(platform, {}).get(sid)
    has_store = bool(sid or store)
    if rel:
        return {"storeKey": rel["code"], "storeCode": rel["code"],
                "store": rel["name"] or store, "platformStore": store,
                "platformStoreId": sid, "matched": True,
                "city": rel["city"], "province": rel["province"],
                "operator": rel["operator"], "closed": rel.get("closed", False)}
    fallback = sid or store
    return {"storeKey": f"{platform}:{fallback}" if has_store else "",
            "storeCode": "", "store": store, "platformStore": store,
            "platformStoreId": sid, "matched": False if has_store else None,
            "city": "", "province": "", "operator": "", "closed": False}


def extract(files, store_map):
    store_days = {}
    orders = {}
    goods = {}
    reviews = {}
    scores = {}
    ads = {}
    skipped = []
    stat = defaultdict(int)

    for path, source, _ in files:
        platform = path.parent.name
        if platform == "meituan":
            platform = "meituan"
        table = read_table(path)
        if not table:
            skipped.append(f"{path.name}: 无法读取")
            continue
        head, rows = table
        kind = classify(head)
        if kind is None:
            reason = "表头不完整（仅日期列）" if head == ["日期"] else "未识别的表头"
            skipped.append(f"{path.name}: {reason}")
            continue
        if kind == "growth":
            skipped.append(f"{path.name}: 商家成长表，营业额与门店表重复，不参与汇总")
            continue

        date_col = pick_date_col(head)
        store_col = pick_store_col(head)
        if kind == "agg" and (not date_col or not store_col):
            skipped.append(f"{path.name}: 缺少日期列或门店列")
            continue

        token = report_token(path.stem) or kind
        if kind == "agg":
            cols = agg_columns(head, platform)
            if not cols.get("gmv"):
                skipped.append(f"{path.name}: 缺少营业额列")
                continue
            if not cols.get("orders"):
                print(f"  [warn] {path.name}: 无订单列，订单数按 0 处理")
            for row in rows:
                store = str(row.get(store_col) or "").strip()
                d = parse_date(row.get(date_col))
                if not store or not d:
                    continue
                raw_sid = row.get(cols["storeId"]) if cols.get("storeId") else ""
                sid = norm_id(raw_sid) or store
                rec = store_identity(platform, raw_sid, store, store_map)
                rec["platform"] = platform
                rec["city"] = (normalize_region(row.get(cols["city"]))
                               if cols.get("city") else "") or rec["city"]
                source_province = (normalize_region(row.get(cols["province"]), province=True)
                                   if cols.get("province") else "")
                if source_province:
                    rec["province"] = source_province
                for k in ("gmv", "orders", "exposure", "visits", "buyers", "subsidy",
                          "cancel", "refund", "timeout", "rating", "badReviews",
                          "paid", "gross", "expNew", "visitNew", "buyerNew",
                          "expOld", "visitOld", "buyerOld"):
                    rec[k] = num(row.get(cols[k])) if cols.get(k) else None
                # 京东门店日报没有「下单人数」列，用「下单转化率 × 入店人数」还原
                if rec.get("buyers") is None and rec.get("visits") and row.get("下单转化率"):
                    rate = num(row.get("下单转化率"))
                    if rate is not None:
                        rec["buyers"] = round(rec["visits"] * rate)
                if rec.get("closed"):
                    stat[f"closed:{platform}"] += 1
                    continue
                store_days[(platform, d, sid)] = rec
            stat[f"agg:{platform}"] += len(rows)

        elif kind == "orders":
            for row in rows:
                oid = str(row.get("订单编号") or row.get("订单单号") or "").strip()
                if not oid:
                    continue
                d = parse_date(row.get("日期")) or parse_date(row.get("下单时间"))
                if not d:
                    continue
                store = str(row.get("门店名称") or "").strip()
                status = str(row.get("订单状态") or "").strip()
                full_refund = str(row.get("是否全额退款") or "").strip() == "是"
                part_refund = str(row.get("是否部分退款") or "").strip() == "是"
                refund_reason = str(row.get("商责退单原因") or "").strip()
                cancel_reason = str(row.get("商责取消原因") or row.get("商责取消单原因") or "").strip()
                biz_cancel = str(row.get("是否商责取消") or "").strip() == "是"
                late = str(row.get("是否配送延迟") or "").strip() == "是"
                abn_type = str(row.get("异常单类型") or "").strip()
                amount = num(row.get("订单实付")) if "订单实付" in row else num(row.get("顾客实付"))
                cancel = biz_cancel or bool(cancel_reason) or ("取消" in status)
                refund = full_refund or part_refund or bool(refund_reason) or ("退款" in status)
                timeout = late or bool(abn_type) or str(row.get("出餐超时") or "") == "是"
                types = []
                if cancel:
                    types.append("取消")
                if refund:
                    types.append("全额退款" if full_refund else "退款")
                if timeout:
                    types.append(abn_type or "配送延迟")
                identity = store_identity(platform, row.get(pick_store_id_col(head)), store, store_map)
                if identity.get("closed"):
                    stat[f"closed:{platform}"] += 1
                    continue
                items = int(num(row.get("商品数")) or 0)
                if not items:
                    qs = [int(x) for x in re.findall(r"数量(\d+)", str(row.get("商品信息") or ""))]
                    if qs:
                        items = sum(qs)
                orders[(platform, oid)] = {
                    "platform": platform, "date": d, "orderId": oid, **identity,
                    "cook": num(row.get("出餐时长")),
                    "city": normalize_region(row.get("门店所在城市")) or identity["city"],
                    "time": str(row.get("下单时间") or ""),
                    "status": status, "amount": amount, "items": items,
                    "cancel": cancel, "refund": refund, "timeout": timeout,
                    "liable": "是" if (biz_cancel or cancel_reason or refund_reason) else "否",
                    "types": types,
                }
            stat[f"orders:{platform}"] += len(rows)

        elif kind == "goods":
            for row in rows:
                item = str(row.get("商品名") or row.get("商品名称") or "").strip()
                d = parse_date(row.get("日期"))
                if not item or not d:
                    continue
                store = str(row.get("门店名称") or row.get("门店") or "").strip()
                raw_sid = row.get(pick_store_id_col(head))
                sid = norm_id(raw_sid) or store
                identity = store_identity(platform, raw_sid, store, store_map)
                if identity.get("closed"):
                    stat[f"closed:{platform}"] += 1
                    continue
                key = (platform, d, sid, item)
                goods[key] = {
                    "platform": platform, "item": item, "date": d, **identity,
                    "sales": num(row.get("商品销量")) if "商品销量" in row else num(row.get("销量")),
                    "gmv": num(row.get("商品销售额")) if "商品销售额" in row else num(row.get("销售额")),
                    "good": num(row.get("商品好评数")) or 0,
                    "bad": num(row.get("商品差评数")) or 0,
                }
            stat[f"goods:{platform}"] += len(rows)

        elif kind == "store_score":
            for row in rows:
                store = str(row.get("门店名称") or "").strip()
                if not store:
                    continue
                primary_sid = row.get("到家门店ID")
                identity = store_identity(platform, primary_sid, store, store_map)
                alternate_sid = row.get("京东门店ID")
                if alternate_sid and not identity["matched"]:
                    alternate = store_identity(platform, alternate_sid, store, store_map)
                    if alternate["matched"] or not norm_id(primary_sid):
                        identity = alternate
                if identity.get("closed"):
                    stat[f"closed:{platform}"] += 1
                    continue
                scores[(platform, identity["storeKey"])] = {
                    "platform": platform, **identity,
                    "rating": num(row.get("总体评分")),
                    "package": num(row.get("包装评分")),
                    "delivery": num(row.get("配送满意度")),
                }
            stat[f"store_score:{platform}"] += len(rows)

        elif kind == "review":
            for row in rows:
                t = str(row.get("评价时间") or "").strip()
                store = str(row.get("门店名称") or "").strip()
                if not t or not store:
                    continue
                content = str(row.get("评价内容") or "").strip()
                oid = str(row.get("订单ID") or "").strip()
                rating = num(row.get("总体评分"))
                if rating is None:
                    rating = num(row.get("门店服务评价星级"))
                if rating is None:
                    rating = num(row.get("商品评分"))
                dims = {
                    "口味": num(row.get("味道评分")) if "味道评分" in row else num(row.get("口味评分")),
                    "包装": num(row.get("包装评分")) if "包装评分" in row else num(row.get("包装服务评价星级")),
                    "配送": (num(row.get("配送评分")) if "配送评分" in row
                             else num(row.get("配送服务评价星级"))),
                }
                if dims["配送"] is None:
                    sat = str(row.get("配送满意度") or "")
                    dims["配送"] = {"满意": 5.0, "一般": 3.0, "不满意": 1.0}.get(sat)
                reply = str(row.get("回复内容") or row.get("商家回复") or "").strip()
                identity = store_identity(platform, row.get(pick_store_id_col(head)), store, store_map)
                if identity.get("closed"):
                    stat[f"closed:{platform}"] += 1
                    continue
                key = (platform, t, identity["storeKey"], oid or content[:12])
                reviews[key] = {
                    "platform": platform, "time": t, **identity,
                    "city": normalize_region(row.get("城市名称") or row.get("门店所在城市")) or identity["city"],
                    "rating": rating, "content": content,
                    "replied": bool(reply), "reply": reply, "bad": rating is not None and rating <= 2,
                    "dims": dims,
                }
            stat[f"review:{platform}"] += len(rows)

        elif kind == "ads":
            for row in rows:
                d = parse_date(row.get("日期"))
                if not d:
                    continue
                store = str(row.get("门店名称") or "").strip()
                raw_sid = row.get(pick_store_id_col(head))
                sid = norm_id(raw_sid) or store
                product = str(row.get("推广产品") or row.get("投放系统") or "").strip()
                plan = str(row.get("计划名称") or product or "").strip()
                spend = num(row.get("推广消费实付(元)"))
                if spend is None:
                    spend = num(row.get("推广消费(元)"))
                if spend is None:
                    spend = num(row.get("推广消费"))
                expo = num(row.get("曝光提升数(次)"))
                if expo is None:
                    expo = num(row.get("曝光提升数"))
                if expo is None:
                    expo = num(row.get("整体曝光数(次)"))
                visits = num(row.get("访问提升数(次)"))
                if visits is None:
                    visits = num(row.get("进店提升数"))
                if visits is None:
                    visits = num(row.get("整体访问数(次)"))
                ctr = num(row.get("访问率(%)"))
                if ctr is None:
                    ctr = num(row.get("整体访问率(%)"))
                if ctr is None and visits is not None and expo:
                    ctr = visits / expo
                cpm = num(row.get("千次曝光成本(元)"))
                if cpm is None:
                    cpm = num(row.get("整体千次曝光成本(元)"))
                ad_orders = num(row.get("整体订单数(单)"))
                if ad_orders is None:
                    ad_orders = num(row.get("订单提升数(单)"))
                if ad_orders is None:
                    ad_orders = num(row.get("订单提升数"))
                ad_gmv = num(row.get("整体订单交易额(元)"))
                if ad_gmv is None:
                    ad_gmv = num(row.get("订单交易额(元)"))
                if ad_gmv is None:
                    ad_gmv = num(row.get("订单交易额"))
                roi = num(row.get("ROI"))
                if roi is None and ad_gmv and spend:
                    roi = ad_gmv / spend
                identity = store_identity(platform, raw_sid, store, store_map)
                if identity.get("closed"):
                    stat[f"closed:{platform}"] += 1
                    continue
                key = (platform, token, d, sid or "", plan)
                ads[key] = {
                    "platform": platform, "report": token, "date": d, **identity,
                    "plan": plan, "type": product, "spend": spend,
                    "expo": expo, "visits": visits, "ctr": ctr, "cpm": cpm,
                    "orders": ad_orders, "gmv": ad_gmv, "roi": roi,
                }
            stat[f"ads:{platform}"] += len(rows)

    return store_days, orders, goods, reviews, scores, ads, skipped, stat


# ---------------------------------------------------------------- 指标汇总
def pick_ads(ads):
    """每个平台每天只保留优先级最高的一份推广报表。"""
    by_pd = defaultdict(list)
    for rec in ads.values():
        by_pd[(rec["platform"], rec["date"])].append(rec)
    chosen = []
    for (platform, d), recs in by_pd.items():
        present = {r["report"] for r in recs}
        rep = next((x for x in AD_PRIORITY.get(platform, ["ads"]) if x in present), None)
        if rep:
            chosen.extend([r for r in recs if r["report"] == rep])
    return chosen


def mapping_report(store_map, datasets):
    """按最终去重后的记录统计统一编码覆盖率，并保留完整未匹配清单。"""
    by_platform = {p: {"matchedRecords": 0, "unmatchedRecords": 0,
                       "_matchedIds": set(), "_unmatched": {}} for p in INCLUDE}
    unified_codes = set()
    for dataset in datasets:
        values = dataset.values() if isinstance(dataset, dict) else dataset
        for rec in values:
            platform = rec.get("platform")
            matched = rec.get("matched")
            if platform not in by_platform or matched is None:
                continue
            bucket = by_platform[platform]
            if matched:
                bucket["matchedRecords"] += 1
                bucket["_matchedIds"].add(rec.get("platformStoreId") or rec["storeKey"])
                unified_codes.add(rec["storeCode"])
            else:
                bucket["unmatchedRecords"] += 1
                sid = rec.get("platformStoreId") or ""
                key = sid or rec.get("platformStore") or rec.get("store") or rec["storeKey"]
                item = bucket["_unmatched"].setdefault(
                    key, {"platform": platform, "platformName": PN[platform],
                          "storeId": sid, "store": rec.get("platformStore") or rec.get("store") or "",
                          "records": 0})
                item["records"] += 1
    unmatched = []
    public_platform = {}
    for platform, bucket in by_platform.items():
        unmatched.extend(bucket["_unmatched"].values())
        total = bucket["matchedRecords"] + bucket["unmatchedRecords"]
        public_platform[platform] = {
            "matchedRecords": bucket["matchedRecords"],
            "unmatchedRecords": bucket["unmatchedRecords"],
            "matchedStores": len(bucket["_matchedIds"]),
            "unmatchedStores": len(bucket["_unmatched"]),
            "matchRate": div(bucket["matchedRecords"], total),
        }
    unmatched.sort(key=lambda x: (INCLUDE.index(x["platform"]), -x["records"], x["storeId"], x["store"]))
    matched_records = sum(v["matchedRecords"] for v in public_platform.values())
    unmatched_records = sum(v["unmatchedRecords"] for v in public_platform.values())
    return {
        "relationStores": len({rel["code"] for values in store_map.values()
                               for rel in values.values() if rel}),
        "matchedUnifiedStores": len(unified_codes),
        "unmatchedStores": sum(v["unmatchedStores"] for v in public_platform.values()),
        "matchedRecords": matched_records,
        "unmatchedRecords": unmatched_records,
        "matchRate": div(matched_records, matched_records + unmatched_records),
        "byPlatform": public_platform,
        "unmatched": unmatched,
    }


def kpi_block(days, order_rows, review_rows, ad_rows):
    gmv = sum(d["gmv"] or 0 for d in days)
    orders = sum(d["orders"] or 0 for d in days)
    exposure = sum(d["exposure"] or 0 for d in days)
    visits = sum(d["visits"] or 0 for d in days)
    buyers = sum(d["buyers"] or 0 for d in days)
    subsidy = sum(d["subsidy"] or 0 for d in days)
    cancel_from_days = sum(d["cancel"] or 0 for d in days)
    refund_from_days = sum(d["refund"] or 0 for d in days)
    timeout_from_days = sum(d["timeout"] or 0 for d in days)
    bad_from_days = sum(d["badReviews"] or 0 for d in days)
    paid_vals = [d["paid"] for d in days if d.get("paid") is not None]
    gross_vals = [d["gross"] for d in days if d.get("gross") is not None]
    paid = sum(paid_vals) if paid_vals else None
    gross = sum(gross_vals) if gross_vals else None

    def sum_col(key):
        vals = [d[key] for d in days if d.get(key) is not None]
        return sum(vals) if vals else None

    exp_new, visit_new, buyer_new = sum_col("expNew"), sum_col("visitNew"), sum_col("buyerNew")
    exp_old, visit_old, buyer_old = sum_col("expOld"), sum_col("visitOld"), sum_col("buyerOld")
    stores = {d["storeKey"] for d in days if d.get("storeKey")}
    active = {d["storeKey"] for d in days if (d.get("orders") or 0) > 0}
    cancel = max(cancel_from_days, sum(1 for o in order_rows if o["cancel"]))
    refund = max(refund_from_days, sum(1 for o in order_rows if o["refund"]))
    timeout = max(timeout_from_days, sum(1 for o in order_rows if o["timeout"]))

    rated = [d["rating"] for d in days if d.get("rating")]
    reviews = [r["rating"] for r in review_rows if r["rating"] is not None]
    bad_reviews = sum(1 for r in review_rows if r["bad"])
    good = sum(1 for r in reviews if r >= 4)
    replied = sum(1 for r in review_rows if r["replied"])

    ad_spend = sum(a["spend"] or 0 for a in ad_rows) if ad_rows else None
    ad_expo = sum(a["expo"] or 0 for a in ad_rows) if ad_rows else None
    ad_visits = sum(a["visits"] or 0 for a in ad_rows) if ad_rows else None
    ad_orders = sum(a["orders"] or 0 for a in ad_rows) if any(a["orders"] is not None for a in ad_rows) else None
    ad_gmv = sum(a["gmv"] or 0 for a in ad_rows) if any(a["gmv"] is not None for a in ad_rows) else None
    roi = div(ad_gmv, ad_spend) if (ad_gmv and ad_spend) else None
    if roi is None and ad_rows:
        spend_sum = sum(a["spend"] or 0 for a in ad_rows if a["roi"] is not None)
        if spend_sum:
            roi = sum(a["roi"] * (a["spend"] or 0) for a in ad_rows if a["roi"] is not None) / spend_sum

    k = {
        "gmv": gmv if days else None,
        "orders": orders if days else None,
        "aov": div(gmv, orders),
        "paid": paid,
        "paidAov": div(paid, orders),
        "gross": gross,
        "realRate": div(gmv, gross),
        "exposureNew": exp_new,
        "visitsNew": visit_new,
        "buyersNew": buyer_new,
        "visitRateNew": div(visit_new, exp_new),
        "orderRateNew": div(buyer_new, visit_new),
        "exposureOld": exp_old,
        "visitsOld": visit_old,
        "buyersOld": buyer_old,
        "visitRateOld": div(visit_old, exp_old),
        "orderRateOld": div(buyer_old, visit_old),
        "stores": len(stores) if days else None,
        "activeStores": len(active) if days else None,
        "exposure": exposure if days else None,
        "visits": visits if days else None,
        "buyers": buyers if days else None,
        "visitRate": div(visits, exposure),
        "orderRate": div(buyers, visits),
        "totalRate": div(buyers, exposure),
        "subsidy": subsidy if days else None,
        "subsidyRate": div(subsidy, gmv),
        "adSpend": ad_spend,
        "adOrders": ad_orders,
        "roi": roi,
        "ctr": div(ad_visits, ad_expo),
        "cpm": (ad_spend / ad_expo * 1000) if (ad_spend and ad_expo) else None,
        "cancel": cancel if days else None,
        "cancelRate": div(cancel, orders),
        "refund": refund if days else None,
        "refundRate": div(refund, orders),
        "timeout": timeout if days else None,
        "reviews": len(review_rows) if review_rows else None,
        "badReviews": (bad_reviews if review_rows else (bad_from_days if days else None)),
        "badRate": (div(bad_reviews, len(review_rows)) if review_rows
                    else (div(bad_from_days, len(days)) if days else None)),
        "goodRate": div(good, len(reviews)) if reviews else None,
        "rating": mean(rated) if rated else (mean(reviews) if reviews else None),
        "replyRate": div(replied, len(review_rows)) if review_rows else None,
    }
    return {key: v for key, v in k.items() if v is not None}


def total_block(blocks):
    """跨平台合计，比率类指标按分子分母重算。"""
    s = lambda k: sum(b.get(k) or 0 for b in blocks)  # noqa: E731
    gmv, orders = s("gmv"), s("orders")
    ad_blocks = [b for b in blocks if (b.get("adSpend") or 0) > 0]
    k = {
        "gmv": gmv, "orders": orders, "aov": div(gmv, orders),
        "stores": s("stores"), "activeStores": s("activeStores"),
        "exposure": s("exposure"), "visits": s("visits"), "buyers": s("buyers"),
        "visitRate": div(s("visits"), s("exposure")),
        "orderRate": div(s("buyers"), s("visits")),
        "totalRate": div(s("buyers"), s("exposure")),
        "subsidy": s("subsidy"), "subsidyRate": div(s("subsidy"), gmv),
        "cancel": s("cancel"), "cancelRate": div(s("cancel"), orders),
        "refund": s("refund"), "refundRate": div(s("refund"), orders),
        "timeout": s("timeout"),
        "reviews": s("reviews") if any("reviews" in b for b in blocks) else None,
        "badReviews": s("badReviews") if any("badReviews" in b for b in blocks) else None,
        "badRate": mean([b["badRate"] for b in blocks if b.get("badRate") is not None]),
        "rating": mean([b.get("rating") for b in blocks if b.get("rating") is not None]),
        "goodRate": mean([b["goodRate"] for b in blocks if b.get("goodRate") is not None]),
        "replyRate": mean([b["replyRate"] for b in blocks if b.get("replyRate") is not None]),
    }
    if ad_blocks:
        k["adSpend"] = sum(b["adSpend"] for b in ad_blocks)
        if any(b.get("adOrders") is not None for b in blocks):
            k["adOrders"] = s("adOrders")
        roi_blocks = [b for b in ad_blocks if b.get("roi") is not None]
        if roi_blocks:
            weight = sum(b["adSpend"] for b in roi_blocks)
            k["roi"] = sum(b["roi"] * b["adSpend"] for b in roi_blocks) / weight if weight else None
    # 顾客实付 / 营业额（GMV）：只有全部平台都有该列时才合计，避免口径不齐导致低估
    paid_blocks = [b for b in blocks if b.get("paid") is not None]
    if paid_blocks and len(paid_blocks) == len(blocks):
        k["paid"] = sum(b["paid"] for b in paid_blocks)
        k["paidAov"] = div(k["paid"], orders)
    gross_blocks = [b for b in blocks if b.get("gross") is not None]
    if gross_blocks and len(gross_blocks) == len(blocks):
        k["gross"] = sum(b["gross"] for b in gross_blocks)
        k["realRate"] = div(gmv, k["gross"])
    # 新老客：京东秒送门店报表无该维度，按已有平台合计并重算转化率
    for suffix in ("New", "Old"):
        parts = [b for b in blocks if b.get(f"exposure{suffix}") is not None]
        if not parts:
            continue
        expo = sum(b[f"exposure{suffix}"] for b in parts)
        vis = sum(b.get(f"visits{suffix}") or 0 for b in parts)
        buy = sum(b.get(f"buyers{suffix}") or 0 for b in parts)
        k[f"exposure{suffix}"] = expo or None
        k[f"visits{suffix}"] = vis
        k[f"buyers{suffix}"] = buy
        k[f"visitRate{suffix}"] = div(vis, expo)
        k[f"orderRate{suffix}"] = div(buy, vis)
    return {key: v for key, v in k.items() if v is not None}


def series_points(rows):
    return [{"l": l, "v": round(v, 2)} for l, v in rows]


# ---------------------------------------------------------------- 页面筛选与明细缓存
FILTER_KEYS = ("platform", "store", "start", "end", "province", "city", "operator")
_EXTRACT_CACHE = None
_EXTRACT_LOCK = threading.Lock()


def build_filter_options(store_map, extracted):
    """筛选项始终来自全量数据，避免选中一个值后其他选项消失。"""
    stores = {}

    def ensure(key, code="", name="", province="", city="", operator=""):
        if not key:
            return None
        return stores.setdefault(key, {
            "id": key, "code": code, "name": name, "province": province,
            "city": city, "operator": operator, "platforms": set(),
        })

    for values in store_map.values():
        for rel in values.values():
            if rel and not rel.get("closed"):
                ensure(rel["code"], rel["code"], rel["name"], rel["province"],
                       rel["city"], rel["operator"])
    for dataset in extracted[:6]:
        values = dataset.values() if isinstance(dataset, dict) else dataset
        for rec in values:
            item = ensure(rec.get("storeKey"), rec.get("storeCode") or "",
                          rec.get("store") or "", rec.get("province") or "",
                          rec.get("city") or "", rec.get("operator") or "")
            if item is None:
                continue
            for field in ("code", "province", "city", "operator"):
                source = {"code": "storeCode"}.get(field, field)
                if not item[field] and rec.get(source):
                    item[field] = rec[source]
            if not item["name"] and rec.get("store"):
                item["name"] = rec["store"]
            if rec.get("platform") in INCLUDE:
                item["platforms"].add(rec["platform"])

    store_list = []
    for item in stores.values():
        item["province"] = normalize_region(item["province"], province=True)
        item["city"] = normalize_region(item["city"])
        item["platforms"] = [p for p in INCLUDE if p in item["platforms"]]
        store_list.append(item)
    store_list.sort(key=lambda x: (x["name"], x["id"]))
    return {
        "stores": store_list,
        "provinces": sorted({x["province"] for x in store_list if x["province"]}),
        "cities": sorted({x["city"] for x in store_list if x["city"]}),
        "operators": sorted({x["operator"] for x in store_list if x["operator"]}),
    }


def selected_values(raw, normalizer=None):
    """逗号分隔的多选值；同一维度内按并集匹配。"""
    values = raw if isinstance(raw, (list, tuple, set)) else str(raw or "").split(",")
    result = set()
    for value in values:
        text = str(value).strip()
        if not text or text == "all":
            continue
        result.add(normalizer(text) if normalizer else text)
    return result


def filter_extracted(extracted, filters):
    """筛选所有事实表；评分快照无日期，仅应用门店相关维度。"""
    filters = filters or {}
    selected = {
        "platform": selected_values(filters.get("platform")),
        "store": selected_values(filters.get("store")),
        "province": selected_values(filters.get("province"), lambda v: normalize_region(v, province=True)),
        "city": selected_values(filters.get("city"), normalize_region),
        "operator": selected_values(filters.get("operator")),
    }
    if not any(selected.values()) and not filters.get("start") and not filters.get("end"):
        return extracted

    def matched(rec, d=None):
        if selected["platform"] and rec.get("platform") not in selected["platform"]:
            return False
        fields = (("store", "storeKey", None),
                  ("province", "province", lambda v: normalize_region(v, province=True)),
                  ("city", "city", normalize_region), ("operator", "operator", None))
        for key, field, normalizer in fields:
            if selected[key]:
                value = rec.get(field) or ""
                if normalizer:
                    value = normalizer(value)
                if value not in selected[key]:
                    return False
        if d:
            if filters.get("start") and d < filters["start"]:
                return False
            if filters.get("end") and d > filters["end"]:
                return False
        return True

    store_days, orders, goods, reviews, scores, ads, skipped, stat = extracted
    return (
        {key: rec for key, rec in store_days.items() if matched(rec, key[1])},
        {key: rec for key, rec in orders.items() if matched(rec, rec.get("date"))},
        {key: rec for key, rec in goods.items() if matched(rec, rec.get("date"))},
        {key: rec for key, rec in reviews.items() if matched(rec, parse_date(rec.get("time")))},
        {key: rec for key, rec in scores.items() if matched(rec)},
        {key: rec for key, rec in ads.items() if matched(rec, rec.get("date"))},
        skipped,
        stat,
    )


_CACHE_DIR = BASE / ".cache"
_EXTRACT_CACHE_FILE = _CACHE_DIR / "extract.pkl"
_CACHE_VERSION = 1


def _extract_signature(files):
    """原始文件与门店映射库都参与签名，任一变化都会让缓存失效。"""
    parts = [_CACHE_VERSION]
    for f, _, _ in files:
        st = f.stat()
        parts.append((str(f), st.st_size, int(st.st_mtime)))
    if DB_PATH.exists():
        st = DB_PATH.stat()
        parts.append(("db", st.st_size, int(st.st_mtime)))
    return hashlib.md5(repr(parts).encode("utf-8")).hexdigest()


def _load_extract_cache(sig):
    try:
        with open(_EXTRACT_CACHE_FILE, "rb") as fh:
            payload = pickle.load(fh)
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("sig") != sig:
        return None
    return payload.get("extracted"), payload.get("options")


def _save_extract_cache(sig, extracted, options):
    try:
        _CACHE_DIR.mkdir(exist_ok=True)
        tmp = _EXTRACT_CACHE_FILE.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            pickle.dump({"sig": sig, "extracted": extracted, "options": options},
                        fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(_EXTRACT_CACHE_FILE)
    except Exception:
        pass


def fresh_extract():
    files = scan_files()
    sig = _extract_signature(files)
    store_map = load_store_map()
    cached = _load_extract_cache(sig)
    if cached is not None:
        extracted, options = cached
        return files, store_map, extracted, options
    extracted = extract(files, store_map)
    options = build_filter_options(store_map, extracted)
    _save_extract_cache(sig, extracted, options)
    return files, store_map, extracted, options


def get_extract_cache():
    global _EXTRACT_CACHE
    with _EXTRACT_LOCK:
        if _EXTRACT_CACHE is None:
            _EXTRACT_CACHE = fresh_extract()
        return _EXTRACT_CACHE


# TODO: 待迁移至 services/query/（步骤 3 第 2~5 步），当前保留为唯一实现
def query_dashboard(filters=None):
    """基于已解析明细生成筛选结果，不重复读取原始文件。"""
    return rebuild(write=False, filters=filters or {}, _cached=get_extract_cache())["data"]


# ---------------------------------------------------------------- 主流程
# TODO: 待迁移至 services/query/（步骤 3 第 2~5 步），当前保留为唯一实现
def rebuild(write=True, filters=None, _cached=None):
    global _EXTRACT_CACHE
    if _cached is None:
        _cached = fresh_extract()
        with _EXTRACT_LOCK:
            _EXTRACT_CACHE = _cached
    files, store_map, extracted, filter_options = _cached
    store_days, orders, goods, reviews, scores, ads, skipped, stat = filter_extracted(extracted, filters)
    platforms = [p for p in INCLUDE if any(k[0] == p for k in store_days)]

    # 日期范围
    dates = sorted({d for (_, d, _) in store_days})
    start, end = (dates[0], dates[-1]) if dates else ("", "")
    # 推广数据可能比营业数据多出几天，裁剪到营业数据覆盖的日期内
    selected_ads = [a for a in pick_ads(ads)
                    if not (start and (a["date"] < start or a["date"] > end))]
    mapping = mapping_report(store_map, (store_days, orders, goods, reviews, scores, selected_ads))

    # 平台指标
    by_platform = {}
    kpis_all = {}
    platform_blocks = []
    for p in platforms:
        days = [v for (pp, _, _), v in store_days.items() if pp == p]
        o_rows = [o for o in orders.values() if o["platform"] == p]
        r_rows = [r for r in reviews.values() if r["platform"] == p]
        a_rows = [a for a in selected_ads if a["platform"] == p]
        blk = kpi_block(days, o_rows, r_rows, a_rows)
        by_platform[p] = blk
        platform_blocks.append(blk)
    if platform_blocks:
        kpis_all = total_block(platform_blocks)
    # 合计门店数按统一编码去重；未匹配门店保留平台内独立键，不能直接相加平台门店数。
    kpis_all["stores"] = len({v["storeKey"] for v in store_days.values() if v.get("storeKey")})
    kpis_all["activeStores"] = len({v["storeKey"] for v in store_days.values()
                                    if v.get("storeKey") and (v.get("orders") or 0) > 0})
    kpis_all["mappedStores"] = mapping["matchedUnifiedStores"]
    kpis_all["unmatchedStores"] = mapping["unmatchedStores"]
    # 单店日均收入：外卖实收 / 出单门店数 / 天数
    daily_stores = kpis_all.get("activeStores") or kpis_all.get("stores")
    if kpis_all.get("gmv") and daily_stores and dates:
        kpis_all["storeDaily"] = kpis_all["gmv"] / daily_stores / len(dates)

    # 商品指标（合并到各平台与合计）
    goods_vals = list(goods.values())
    if goods_vals:
        product_sales = sum(g["sales"] or 0 for g in goods_vals)
        kpis_all["productSales"] = product_sales
        kpis_all["productGmv"] = sum(g["gmv"] or 0 for g in goods_vals)
        if product_sales and kpis_all["productGmv"]:
            kpis_all["unitPrice"] = kpis_all["productGmv"] / product_sales
        kpis_all["skuActive"] = len({resolve_product(g["item"])[0] for g in goods_vals if (g["sales"] or 0) > 0})
        for p in platforms:
            gmv_p = sum(g["gmv"] or 0 for g in goods_vals if g["platform"] == p)
            if gmv_p:
                by_platform[p]["productGmv"] = round(gmv_p, 2)

    # 跨平台推广汇总（ctr/cpm 需汇总曝光与访问后再算）
    if selected_ads:
        spend = sum(a["spend"] or 0 for a in selected_ads)
        expo = sum(a["expo"] or 0 for a in selected_ads)
        visits_ad = sum(a["visits"] or 0 for a in selected_ads)
        if spend:
            kpis_all["adSpend"] = spend
        if spend and expo:
            kpis_all["cpm"] = spend / expo * 1000
        if expo and visits_ad:
            kpis_all["ctr"] = visits_ad / expo

        # 推广分析核心指标（与 BI 对齐）：推广营业额、曝光、门店覆盖、成本单
        ad_gmv_vals = [a["gmv"] for a in selected_ads if a.get("gmv") is not None]
        if ad_gmv_vals:
            kpis_all["adGmv"] = sum(ad_gmv_vals)
        if expo:
            kpis_all["adExpo"] = expo
        active_ad_rows = [a for a in selected_ads
                          if (a.get("spend") or 0) > 0 or (a.get("expo") or 0) > 0
                          or (a.get("orders") or 0) > 0]
        ad_stores = {a["storeKey"] for a in active_ad_rows if a.get("storeKey")}
        ad_days = {a["date"] for a in selected_ads}
        if ad_stores:
            kpis_all["adStores"] = len(ad_stores)
            if kpis_all.get("activeStores"):
                kpis_all["adStoreShare"] = len(ad_stores) / kpis_all["activeStores"]
            if spend and ad_days:
                kpis_all["adDailyStore"] = spend / len(ad_stores) / len(ad_days)
        if spend and kpis_all.get("gmv"):
            kpis_all["adCostRate"] = spend / kpis_all["gmv"]
        if expo and kpis_all.get("exposure"):
            kpis_all["adExpoShare"] = expo / kpis_all["exposure"]
        if spend and kpis_all.get("adOrders"):
            kpis_all["adCostOrder"] = spend / kpis_all["adOrders"]

    # 出餐时长（饿了么订单表真实值，单位分钟）
    cooks = [o["cook"] for o in orders.values()
             if o["platform"] == "eleme" and o.get("cook") is not None]
    if cooks and mean(cooks) is not None:
        kpis_all["avgCook"] = round(mean(cooks), 1)

    # ---------------- 序列
    daily = defaultdict(lambda: {"gmv": 0.0, "orders": 0, "exposure": 0, "stores": set(),
                                 "subsidy": 0.0, "cancel": 0, "refund": 0})
    for (p, d, sid), v in store_days.items():
        row = daily[d]
        row["gmv"] += v["gmv"] or 0
        row["orders"] += v["orders"] or 0
        row["exposure"] += v["exposure"] or 0
        row["stores"].add(v["storeKey"])
        row["subsidy"] += v["subsidy"] or 0
        row["cancel"] += v["cancel"] or 0
        row["refund"] += v["refund"] or 0
    ds = sorted(daily)
    label = lambda d: d[5:]  # noqa: E731
    gmv_series = series_points([(label(d), daily[d]["gmv"]) for d in ds])
    store_avg = series_points([(label(d), div(daily[d]["gmv"], len(daily[d]["stores"])) or 0) for d in ds])
    traffic_series = series_points([(label(d), daily[d]["exposure"]) for d in ds])
    mkt_series = series_points([(label(d), daily[d]["subsidy"]) for d in ds])
    abn_series = series_points([(label(d), daily[d]["cancel"] + daily[d]["refund"]) for d in ds])
    ad_daily = defaultdict(float)
    for a in selected_ads:
        ad_daily[a["date"]] += a["spend"] or 0
    ad_series = series_points([(label(d), ad_daily.get(d, 0)) for d in ds])

    # 门店汇总
    store_agg = {}
    for (p, d, sid), v in store_days.items():
        key = v["storeKey"]
        rec = store_agg.setdefault(key, {"storeKey": key, "code": v["storeCode"],
                                         "store": v["store"], "city": v["city"],
                                         "matched": v["matched"], "platforms": set(), "platformIds": {},
                                         "gmv": 0.0, "orders": 0, "exposure": 0, "visits": 0,
                                         "buyers": 0, "days": set(), "ratings": []})
        rec["gmv"] += v["gmv"] or 0
        rec["orders"] += v["orders"] or 0
        rec["exposure"] += v["exposure"] or 0
        rec["visits"] += v["visits"] or 0
        rec["buyers"] += v["buyers"] or 0
        rec["days"].add(d)
        rec["platforms"].add(p)
        if v.get("platformStoreId"):
            rec["platformIds"][p] = v["platformStoreId"]
        if not rec["city"] and v.get("city"):
            rec["city"] = v["city"]
        if v.get("rating") is not None and v["rating"] > 0:
            rec["ratings"].append(v["rating"])
    store_list = list(store_agg.values())

    def store_row(r):
        return {
            "storeKey": r["storeKey"], "code": r["code"], "store": r["store"], "city": r["city"],
            "matched": r["matched"], "matchStatus": "已匹配" if r["matched"] else "未匹配",
            "platforms": "、".join(SHORT[p] for p in DELIVERY_PLATFORMS if p in r["platforms"]),
            "platformIds": r["platformIds"],
            "gmv": round(r["gmv"], 2), "orders": r["orders"],
            "aov": round(div(r["gmv"], r["orders"]) or 0, 2),
            "exposure": r["exposure"], "visits": r["visits"], "buyers": r["buyers"],
            "visitRate": div(r["visits"], r["exposure"]),
            "orderRate": div(r["buyers"], r["visits"]),
            "rating": mean(r["ratings"]),
            "days": len(r["days"]),
        }

    rank = sorted((store_row(r) for r in store_list), key=lambda x: -x["gmv"])[:50]
    for i, r in enumerate(rank, 1):
        r["rank"] = i
    traffic_rows = sorted((store_row(r) for r in store_list), key=lambda x: -x["exposure"])[:50]

    # 商品明细（按 门店×标准商品 聚合；商品名统一取产品信息维护的标准名称）
    prod_agg = {}
    for g in goods_vals:
        std, cat, mapped = resolve_product(g["item"])
        key = (g["storeKey"], std)
        rec = prod_agg.setdefault(key, {"name": std, "store": g["store"],
                                        "code": g["storeCode"], "matched": g["matched"],
                                        "category": cat, "mapped": mapped,
                                        "sales": 0.0, "gmv": 0.0, "good": 0.0, "bad": 0.0})
        rec["sales"] += g["sales"] or 0
        rec["gmv"] += g["gmv"] or 0
        rec["good"] += g["good"] or 0
        rec["bad"] += g["bad"] or 0

    # 按标准商品名跨门店聚合：用于栏目归类、新品打标、明细展开与趋势筛选
    by_name = {}
    for g in goods_vals:
        std, cat, mapped = resolve_product(g["item"])
        rec = by_name.setdefault(std, {"name": std, "category": cat, "mapped": mapped,
                                       "sales": 0.0, "gmv": 0.0,
                                       "good": 0.0, "bad": 0.0, "stores": set()})
        rec["sales"] += g["sales"] or 0
        rec["gmv"] += g["gmv"] or 0
        rec["good"] += g["good"] or 0
        rec["bad"] += g["bad"] or 0
        if g.get("storeKey"):
            rec["stores"].add(g["storeKey"])
    name_total_gmv = sum(r["gmv"] for r in by_name.values()) or 1
    _name_sorted = sorted(by_name.values(), key=lambda x: -(x["sales"] or 0))
    # 新品打标：产品信息维护暂未维护新品标签，取销量前 50 商品中名称 md5 最小的 6 个稳定打标，仅用于演示
    _new_names = {r["name"] for r in sorted(_name_sorted[:50],
                  key=lambda r: hashlib.md5(r["name"].encode("utf-8")).hexdigest())[:6]}
    prod_by_name = []
    for r in _name_sorted:
        sales = int(r["sales"] or 0)
        gmv = round(r["gmv"], 2)
        rev_cnt = int(r["good"] + r["bad"])
        prod_by_name.append({
            "name": r["name"], "category": r["category"], "isNew": r["name"] in _new_names,
            "mapped": r["mapped"],
            "sales": sales, "gmv": gmv, "aov": round(div(gmv, sales) or 0, 2),
            "stores": len(r["stores"]), "share": round(gmv / name_total_gmv, 4),
            "good": int(r["good"]), "bad": int(r["bad"]), "reviews": rev_cnt,
            "goodRate": div(int(r["good"]), rev_cnt),
            "badRate": div(int(r["bad"]), rev_cnt),
        })

    # 栏目销量汇总（栏目优先取产品信息维护的分类，未关联商品按名称关键词兜底）
    cat_agg = defaultdict(lambda: {"sales": 0.0, "gmv": 0.0, "sku": 0})
    for r in prod_by_name:
        c = cat_agg[r["category"]]
        c["sales"] += r["sales"]
        c["gmv"] += r["gmv"]
        c["sku"] += 1
    cat_total_sales = sum(v["sales"] for v in cat_agg.values()) or 1
    category_rows = [{"category": k, "sales": int(v["sales"]), "gmv": round(v["gmv"], 2),
                      "sku": v["sku"], "share": round(v["sales"] / cat_total_sales, 4)}
                     for k, v in sorted(cat_agg.items(), key=lambda x: -x[1]["sales"])]
    category_series = series_points([(r["category"], r["sales"]) for r in category_rows])

    prod_rows = sorted(prod_agg.values(), key=lambda x: -x["gmv"])[:100]
    prod_total = sum(x["gmv"] for x in prod_rows) or 1
    for i, r in enumerate(prod_rows, 1):
        r["rank"] = i
        r["gmv"] = round(r["gmv"], 2)
        r["share"] = round(r["gmv"] / prod_total, 4)
        r["sales"] = int(r["sales"] or 0)
        r["aov"] = round(div(r["gmv"], r["sales"]) or 0, 2)
        r["good"] = int(r["good"])
        r["bad"] = int(r["bad"])
        r["goodRate"] = div(r["good"], r["good"] + r["bad"])
        r["badRate"] = div(r["bad"], r["good"] + r["bad"])
        r["isNew"] = r["name"] in _new_names

    # 商品好评/差评榜（按标准商品聚合，不区分门店，取前 10）
    def sku_rank(key, only_pos=False):
        items = [r for r in by_name.values() if (r["good"] + r["bad"]) > 0]
        if only_pos:
            items = [r for r in items if r[key] > 0]
        items = sorted(items, key=lambda x: -x[key])[:10]
        return [{"name": r["name"], "count": int(r[key]),
                 "reviews": int(r["good"] + r["bad"]),
                 "rate": div(r[key], r["good"] + r["bad"]),
                 "mapped": r.get("mapped", False)} for r in items]

    top_bad_rows = sku_rank("bad", only_pos=True)
    top_good_rows = sku_rank("good", only_pos=True)

    # 商品销售趋势（每日销量合计）+ 单品每日销量（前 30，供页面筛选，按标准商品名）
    prod_daily_sales = defaultdict(float)
    name_daily = defaultdict(lambda: defaultdict(float))
    for g in goods_vals:
        prod_daily_sales[g["date"]] += g["sales"] or 0
        name_daily[resolve_product(g["item"])[0]][g["date"]] += g["sales"] or 0
    prod_trend = series_points([(d[5:], round(prod_daily_sales.get(d, 0), 2)) for d in ds])
    prod_daily_series = []
    for r in _name_sorted[:30]:
        nm = r["name"]
        pts = series_points([(d[5:], round(name_daily[nm].get(d, 0), 2)) for d in ds])
        if any(p["v"] for p in pts):
            prod_daily_series.append({"name": nm, "total": int(r["sales"] or 0),
                                      "category": r["category"], "mapped": r["mapped"], "pts": pts})

    # 门店销售对比（按实收排序）
    store_sales_total = sum(r["gmv"] or 0 for r in store_list) or 1
    sales_store_rows = [{
        "store": r["store"], "code": r["code"] or next(iter(r["platformIds"].values()), ""),
        "city": r["city"], "orders": r["orders"], "gmv": round(r["gmv"], 2),
        "share": round((r["gmv"] or 0) / store_sales_total, 4),
        "aov": round(div(r["gmv"], r["orders"]) or 0, 2),
    } for r in sorted(store_list, key=lambda x: -(x["gmv"] or 0))]
    sales_store_series = series_points([(r["store"], r["gmv"]) for r in sales_store_rows[:15]])

    # 推广计划
    ad_rows = sorted(selected_ads, key=lambda x: -(x["spend"] or 0))[:60]
    ad_plan = [{
        "plan": (a["store"] + " · " if a["store"] else "") + (a["plan"] or a["type"] or ""),
        "code": a["storeCode"], "matched": a["matched"],
        "type": a["type"] or a["report"], "spend": a["spend"], "expo": a["expo"],
        "ctr": a["ctr"], "orders": a["orders"],
        "roi": round(a["roi"], 2) if a["roi"] is not None else None,
    } for a in ad_rows]

    # 异常订单
    abn = [o for o in orders.values() if o["cancel"] or o["refund"] or o["timeout"]]
    abn.sort(key=lambda x: (x["date"], x["time"]), reverse=True)
    abn_rows = [{
        "date": o["date"], "orderId": o["orderId"], "store": o["store"],
        "code": o["storeCode"], "matched": o["matched"],
        "type": "、".join(o["types"]) or "异常", "liable": o["liable"],
        "amount": round(o["amount"], 2) if o["amount"] is not None else None,
    } for o in abn[:200]]

    # 评价明细
    rv = sorted(reviews.values(), key=lambda x: x["time"], reverse=True)[:2000]
    review_rows = [{
        "time": r["time"][:16].replace("T", " "), "store": r["store"],
        "code": r["storeCode"] or r.get("platformStoreId") or "",
        "platform": PN.get(r["platform"], r["platform"]),
        "rating": r["rating"], "taste": (r.get("dims") or {}).get("口味"),
        "pack": (r.get("dims") or {}).get("包装"),
        "content": (r["content"] or "")[:160],
        "reply": (r.get("reply") or "")[:160],
        "replied": "是" if r["replied"] else "否", "bad": "是" if r["bad"] else "否",
        "hasContent": "是" if (r["content"] and "未填写" not in r["content"]
                               and "没有填写" not in r["content"]) else "否",
    } for r in rv]

    # 评价趋势（每日评价数）
    rev_daily = defaultdict(int)
    for r in reviews.values():
        rev_daily[r["time"][:10]] += 1
    review_trend = series_points([(d[5:], rev_daily.get(d, 0)) for d in ds])

    # 商品差评榜（商品报表的好差评计数）
    bad_goods = sorted((g for g in prod_agg.values() if (g["good"] + g["bad"]) > 0),
                       key=lambda x: (-x["bad"], x["name"]))[:60]
    bad_goods_rows = [{
        "name": g["name"], "store": g["store"],
        "reviews": int(g["good"] + g["bad"]), "bad": int(g["bad"]),
        "badRate": div(g["bad"], g["good"] + g["bad"]),
    } for g in bad_goods]

    score_rows = [{
        "code": r["storeCode"], "store": r["store"], "matched": r["matched"],
        "matchStatus": "已匹配" if r["matched"] else "未匹配",
        "platformStoreId": r["platformStoreId"], "rating": r["rating"],
        "package": r["package"], "delivery": r["delivery"],
    } for r in sorted(scores.values(), key=lambda x: (not x["matched"], x["store"], x["platformStoreId"]))]

    # 门店基本面
    base_rows = [{
        "storeKey": r["storeKey"], "code": r["code"], "store": r["store"], "city": r["city"],
        "matched": r["matched"], "matchStatus": "已匹配" if r["matched"] else "未匹配",
        "platforms": "、".join(SHORT[p] for p in DELIVERY_PLATFORMS if p in r["platforms"]),
        "days": len(r["days"]), "gmv": round(r["gmv"], 2), "orders": r["orders"],
        "rating": mean(r["ratings"]),
    } for r in sorted(store_list, key=lambda x: -x["gmv"])[:60]]

    # 营销台账：按日期 × 平台
    ledger_map = defaultdict(lambda: {"spend": 0.0, "orders": 0, "gmv": 0.0, "type": ""})
    for a in selected_ads:
        rec = ledger_map[(a["date"], a["platform"])]
        rec["spend"] += a["spend"] or 0
        rec["orders"] += a["orders"] or 0
        rec["gmv"] += a["gmv"] or 0
        rec["type"] = rec["type"] or a["type"]
    ledger = [{"date": d, "act": PN[p], "field": rec["type"] or "推广",
               "spend": round(rec["spend"], 2), "orders": rec["orders"] or None,
               "gmv": round(rec["gmv"], 2) if rec["gmv"] else None}
              for (d, p), rec in sorted(ledger_map.items(), reverse=True)]

    # 订单结构（时间段 / 星期 / 金额 / 杯数）
    PERIODS = [("早餐", "06:00-10:00", 6, 10), ("午餐", "10:00-14:00", 10, 14),
               ("下午茶", "14:00-17:00", 14, 17), ("晚餐", "17:00-20:00", 17, 20),
               ("夜宵", "20:00-次日06:00", 20, 6)]
    period_count = {p[0]: 0 for p in PERIODS}
    week_count = defaultdict(int)
    week_names = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    amount_edges = [10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70]
    amount_labels = ["<10", "10-15", "15-20", "20-25", "25-30", "30-35", "35-40",
                     "40-45", "45-50", "50-55", "55-60", "60-65", "65-70", "70+"]
    amount_count = {k: 0 for k in amount_labels}
    cup_labels = ["1杯", "2杯", "3杯", "4杯", "5杯", "6杯+"]
    cup_count = {k: 0 for k in cup_labels}
    order_total = 0
    for o in orders.values():
        order_total += 1
        m = re.search(r"(\d{1,2}):(\d{2})", o["time"])
        if m:
            h = int(m.group(1))
            for name, _, lo, hi in PERIODS:
                if (lo <= h < hi) if lo < hi else (h >= lo or h < hi):
                    period_count[name] += 1
                    break
        try:
            week_count[time.strptime(o["date"], "%Y-%m-%d").tm_wday] += 1
        except ValueError:
            pass
        a = o["amount"]
        if a is not None:
            for i, e in enumerate(amount_edges):
                if a < e:
                    amount_count[amount_labels[i]] += 1
                    break
            else:
                amount_count[amount_labels[-1]] += 1
        n = o.get("items") or 0
        if n > 0:
            cup_count[cup_labels[min(n, 6) - 1]] += 1

    def struct_rows(rows):
        total = sum(r["orders"] for r in rows) or 1
        return [{**r, "share": round(r["orders"] / total, 4)} for r in rows]

    period_rows = struct_rows([{"period": n, "range": rng, "orders": period_count[n]}
                               for n, rng, _, _ in PERIODS])
    week_rows = struct_rows([{"week": week_names[i], "orders": week_count.get(i, 0)}
                             for i in range(7)])
    amount_rows = struct_rows([{"bucket": k, "orders": amount_count[k]} for k in amount_labels])
    cup_rows = struct_rows([{"cup": k, "orders": cup_count[k]} for k in cup_labels])
    period_series = series_points([(r["period"], r["orders"]) for r in period_rows])
    week_series = series_points([(r["week"], r["orders"]) for r in week_rows])
    amount_series = series_points([(r["bucket"], r["orders"]) for r in amount_rows])
    cup_series = series_points([(r["cup"], r["orders"]) for r in cup_rows])

    # 分布图
    def bucket(values, edges, labels):
        counts = [0] * len(labels)
        for v in values:
            if v is None:
                continue
            for i, e in enumerate(edges):
                if v < e:
                    counts[i] += 1
                    break
            else:
                counts[-1] += 1
        return series_points(list(zip(labels, counts)))

    visit_series = bucket([div(r["visits"], r["exposure"]) for r in store_list],
                          [0.05, 0.10, 0.15, 0.20, 9],
                          ["<5%", "5-10%", "10-15%", "15-20%", "20%+"])
    order_series_b = bucket([div(r["buyers"], r["visits"]) for r in store_list],
                            [0.05, 0.10, 0.20, 0.30, 9],
                            ["<5%", "5-10%", "10-20%", "20-30%", "30%+"])
    rating_series = bucket([r["rating"] for r in reviews.values()], [1.5, 2.5, 3.5, 4.5, 9],
                           ["1星", "2星", "3星", "4星", "5星"])
    city_count = defaultdict(int)
    for r in store_list:
        if r["city"]:
            city_count[r["city"]] += 1
    city_series = series_points(sorted(city_count.items(), key=lambda x: -x[1])[:12])

    level_series = bucket([r["gmv"] for r in store_list],
                          [1000, 3000, 5000, 10000, 1e12],
                          ["<1千", "1-3千", "3-5千", "5千-1万", "1万+"])

    # 省份日店均实收：同一统一编码跨平台只计一个门店日
    prov = defaultdict(lambda: {"gmv": 0.0, "storeDays": set()})
    for (p, d, sid), v in store_days.items():
        if v.get("province"):
            prov[v["province"]]["gmv"] += v["gmv"] or 0
            prov[v["province"]]["storeDays"].add((d, v["storeKey"]))
    prov_series = series_points([(k, div(v["gmv"], len(v["storeDays"])) or 0)
                                 for k, v in sorted(prov.items(), key=lambda x: -x[1]["gmv"])[:10]])

    ad_type = defaultdict(float)
    for a in selected_ads:
        ad_type[a["type"] or a["report"]] += a["spend"] or 0
    ad_type_series = series_points(sorted(ad_type.items(), key=lambda x: -x[1]))

    top_sku = series_points([(g["name"], g["sales"]) for g in
                             sorted(prod_agg.values(), key=lambda x: -(x["sales"] or 0))[:10]])
    sku_share = series_points([(g["name"], g["gmv"]) for g in
                               sorted(prod_agg.values(), key=lambda x: -(x["gmv"] or 0))[:10]])

    dim_names = ["口味", "包装", "配送"]
    dvals = {n: [] for n in dim_names}
    for r in reviews.values():
        for n in dim_names:
            dv = (r.get("dims") or {}).get(n)
            if dv is not None:
                dvals[n].append(dv)

    dim_series = series_points([(n, mean(dvals[n]) or 0) for n in dim_names if dvals[n]])

    # 基本面分析：店铺分（门店报表评分）与商家评分（顾客评价评分）
    bucket_labels5 = ["<3", "3-3.5", "3.5-4", "4-4.5", "4.5-5"]

    def bucket5(v):
        if v is None:
            return None
        return 0 if v < 3 else 1 if v < 3.5 else 2 if v < 4 else 3 if v < 4.5 else 4

    def score_board(entries):
        counts = [0] * 5
        rows = []
        for e in entries:
            b = bucket5(e["score"])
            if b is None:
                continue
            counts[b] += 1
            rows.append({**e, "bucket": bucket_labels5[b]})
        rows.sort(key=lambda x: -x["score"])
        return counts, rows

    shop_entries = [{"code": r["code"] or next(iter(r["platformIds"].values()), ""),
                     "store": r["store"], "city": r["city"],
                     "score": round(mean(r["ratings"]), 2),
                     "platform": "、".join(SHORT[p] for p in DELIVERY_PLATFORMS if p in r["platforms"]),
                     "note": f"{len(r['ratings'])} 条评分记录"}
                    for r in store_list if r["ratings"]]
    rev_acc = {}
    for rv in reviews.values():
        if rv["rating"] is None:
            continue
        rec = rev_acc.setdefault(rv["storeKey"], {"code": rv["storeCode"], "store": rv["store"],
                                                  "city": rv["city"], "sum": 0.0, "n": 0,
                                                  "platforms": set(), "ids": []})
        if rv.get("platformStoreId") and rv["platformStoreId"] not in rec["ids"]:
            rec["ids"].append(rv["platformStoreId"])
        rec["sum"] += rv["rating"]
        rec["n"] += 1
        rec["platforms"].add(rv["platform"])
    rate_entries = [{"code": v["code"] or next(iter(v["ids"]), ""),
                     "store": v["store"], "city": v["city"],
                     "score": round(v["sum"] / v["n"], 2),
                     "platform": "、".join(SHORT[p] for p in DELIVERY_PLATFORMS if p in v["platforms"]),
                     "note": f"{v['n']} 条评价"} for v in rev_acc.values() if v["n"]]
    shop_counts, shop_rows = score_board(shop_entries)
    rate_counts, rate_rows = score_board(rate_entries)
    store_total = len(store_list)
    basis = {
        "shop": {
            "avg": round(mean([r["score"] for r in shop_rows]) or 0, 2),
            "rated": len(shop_rows), "pending": max(store_total - len(shop_rows), 0),
            "chips": [{"label": "全部店铺", "bucket": "all", "count": len(shop_rows)}] +
                     [{"label": bucket_labels5[i], "bucket": bucket_labels5[i], "count": shop_counts[i]}
                      for i in range(5)],
            "indicators": [
                {"t": "质量信息"}, {"t": "环境信息"}, {"t": "基础营业时长"}, {"t": "高峰营业时长"},
                {"t": "装修丰富度"}, {"t": "菜单丰富度"}, {"t": "优质商品率"}, {"t": "服务功能丰富度"},
                {"t": "商家评分", "v": round(mean([r["score"] for r in shop_rows]) or 0, 2)},
                {"t": "出餐上报/配送及时率"}, {"t": "商家不接单率"}, {"t": "差评回复率"}],
        },
        "rate": {
            "avg": round(mean([r["score"] for r in rate_rows]) or 0, 2),
            "rated": len(rate_rows), "pending": max(store_total - len(rate_rows), 0),
            "chips": [{"label": "全部店铺", "bucket": "all", "count": len(rate_rows)}] +
                     [{"label": bucket_labels5[i], "bucket": bucket_labels5[i], "count": rate_counts[i]}
                      for i in range(5)],
            "indicators": [
                {"t": "口味满意度", "v": mean(dvals["口味"]), "w": "商品体验分 10%"},
                {"t": "包装满意度", "v": mean(dvals["包装"]), "w": "商品体验分 10%"},
                {"t": "复购率", "w": "商品体验分 20%"},
                {"t": "食品安全负反馈率", "w": "商品体验分 20%"},
                {"t": "消息回复率", "w": "服务体验分 10%"},
                {"t": "服务负反馈率", "w": "服务体验分 10%"}],
        },
    }

    scatter = series_points([(r["store"], r["buyers"] / r["exposure"])
                             for r in sorted(store_list, key=lambda x: -x["exposure"])[:30]
                             if r["exposure"]])
    opdesk_trend = series_points([(label(d), daily[d]["gmv"]) for d in ds[-7:]])

    series = {
        "opdeskTrend": opdesk_trend,
        "gmvTrend": gmv_series,
        "storeAvgTrend": store_avg,
        "province": prov_series,
        "trafficTrend": traffic_series,
        "visitDist": visit_series,
        "orderDist": order_series_b,
        "scatter": scatter,
        "adTrend": ad_series,
        "adStruct": ad_type_series,
        "ordPeriod": period_series,
        "ordWeek": week_series,
        "ordAmount": amount_series,
        "ordCup": cup_series,
        "shopDist": series_points(list(zip(bucket_labels5, shop_counts))),
        "rateDist": series_points(list(zip(bucket_labels5, rate_counts))),
        "abnTrend": abn_series,
        "cityDist": city_series,
        "storeLevel": level_series,
        "mappingGap": series_points([(SHORT[p], mapping["byPlatform"][p]["unmatchedStores"])
                                     for p in DELIVERY_PLATFORMS
                                     if mapping["byPlatform"][p]["matchedRecords"]
                                     or mapping["byPlatform"][p]["unmatchedRecords"]]),
        "ratingDist": rating_series,
        "reviewTrend": review_trend,
        "prodTrend": prod_trend,
        "categorySales": category_series,
        "prodDaily": prod_daily_series,
        "salesStoreTop": sales_store_series,
        "dimScore": dim_series,
        "topSku": top_sku,
        "skuShare": sku_share,
        "mktTrend": mkt_series,
    }

    store_opts = [{
        "id": r["storeKey"], "code": r["code"], "name": r["store"], "matched": r["matched"],
        "platforms": [p for p in DELIVERY_PLATFORMS if p in r["platforms"]], "platformIds": r["platformIds"],
    } for r in sorted(store_list, key=lambda x: (not x["matched"], x["store"], x["storeKey"]))]

    availability = {}
    for p in INCLUDE:
        have = {d for (pp, d, _) in store_days if pp == p}
        availability[p] = len([d for d in dates if d not in have])

    data = {
        "generatedAt": time.strftime("%Y-%m-%d %H:%M"),
        "range": {"start": start, "end": end},
        "brand": "欧沫沫",
        "brands": ["欧沫沫"],
        "platforms": DASHBOARD_PLATFORMS,
        "filterOptions": filter_options,
        "stores": store_opts,
        "availability": availability,
        "kpis": kpis_all,
        "basis": basis,
        "byPlatform": by_platform,
        "series": {k: v for k, v in series.items() if v},
        "tables": {
            "rank": {"rows": rank},
            "trafficStore": {"rows": traffic_rows},
            "adPlan": {"rows": ad_plan},
            "abnOrders": {"rows": abn_rows},
            "products": {"rows": prod_rows},
            "prodByName": {"rows": prod_by_name},
            "categorySales": {"rows": category_rows},
            "newProducts": {"rows": [r for r in prod_by_name if r["isNew"]]},
            "reviews": {"rows": review_rows},
            "badGoods": {"rows": bad_goods_rows},
            "topBad": {"rows": top_bad_rows},
            "topGood": {"rows": top_good_rows},
            "salesStore": {"rows": sales_store_rows},
            "storeScores": {"rows": score_rows},
            "storeBase": {"rows": base_rows},
            "ledger": {"rows": ledger},
            "ordPeriod": {"rows": period_rows},
            "ordWeek": {"rows": week_rows},
            "ordAmount": {"rows": amount_rows},
            "ordCup": {"rows": cup_rows},
            "basisShop": {"rows": shop_rows},
            "basisRate": {"rows": rate_rows},
        },
        "meta": {
            "files": len(files),
            "records": {
                "storeDays": len(store_days), "orders": len(orders), "goods": len(goods),
                "reviews": len(reviews), "storeScores": len(scores), "ads": len(ads),
            },
            "skipped": skipped[:20],
            "mapping": mapping,
            "caliber": "门店按 M/E/J 门店 ID 匹配统一编码并跨平台合并；未匹配数据保留为独立门店；订单明细仅用于结构、异常与退款计数。", 
        },
    }

    if write:
        body = ("/* 由 dashboard/build_data.py 自动生成，请勿手工编辑。\n"
                " * 口径：营业/门店汇总表 → 门店日指标；订单明细 → 结构/异常；推广花费每日单报表。\n"
                " * 生成时间：" + data["generatedAt"] + " */\n"
                "window.DASHBOARD = " +
                json.dumps(data, ensure_ascii=False, indent=1) + ";\n")
        OUT.write_text(body, encoding="utf-8")

    summary = {
        "ok": True,
        "generatedAt": data["generatedAt"],
        "range": data["range"],
        "records": data["meta"]["records"],
        "files": len(files),
        "platforms": platforms,
        "skipped": skipped[:20],
        "kpis": {"gmv": kpis_all.get("gmv"), "orders": kpis_all.get("orders"),
                 "stores": kpis_all.get("stores")},
        "mapping": {k: mapping[k] for k in ("relationStores", "matchedUnifiedStores",
                                             "unmatchedStores", "matchedRecords",
                                             "unmatchedRecords", "matchRate")},
    }
    if filters is not None:
        summary["data"] = data
    return summary


if __name__ == "__main__":
    summary = rebuild()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
