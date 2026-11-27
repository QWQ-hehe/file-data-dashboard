# -*- coding: utf-8 -*-
"""
将采集下载的数据（已汇总到 data/export/ 目录）导入 unified.db。
按用户提供的 6 张主表 + 附加表结构入库，标黄字段按口径计算/判断。
运行: python -m services.collector.importer
"""
import os, csv, sqlite3, shutil, re, datetime, sys

from services.shared.paths import DB_PATH, EXPORT_DIR

CSV_DIR = str(EXPORT_DIR)
DB = str(DB_PATH)
LOG = os.path.join(CSV_DIR, "导入日志.txt")

BATCH = 5000
BATCH_TS = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

# ---------------- 工具函数 ----------------
def norm_date(s):
    if s is None: return None
    s = str(s).strip()
    if not s: return None
    if re.match(r"^\d{8}$", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s  # 原样

def num(s):
    if s is None: return None
    s = str(s).strip()
    if not s or s in ("-", "—", "无", "暂无"): return None
    s = s.replace(",", "").replace("，", "").replace("%", "").replace(" ", "")
    try:
        if "." in s: return float(s)
        return float(int(s))
    except ValueError:
        try: return float(s)
        except: return None

def txt(s):
    if s is None: return None
    s = str(s).strip()
    return s if s else None

def read_dict(path):
    """读取CSV为 list[dict]，跳过全空行；文件缺失时告警并返回空列表"""
    if not os.path.exists(path):
        print(f"[跳过] 缺少文件：{os.path.basename(path)}")
        return []
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        for r in rd:
            if any((v or "").strip() for v in r.values()):
                rows.append(r)
    return rows

# ---------------- 加载维表映射 ----------------
def load_mappings(con):
    cur = con.cursor()
    m_map, e_map, j_map = {}, {}, {}
    cur.execute("SELECT M门店id,统一编码 FROM dim_store_relation")
    for sid, code in cur.fetchall():
        if sid: m_map[str(sid).strip()] = code
    cur.execute("SELECT E门店id,统一编码 FROM dim_store_relation")
    for sid, code in cur.fetchall():
        if sid: e_map[str(sid).strip()] = code
    cur.execute("SELECT J门店id,统一编码 FROM dim_store_relation")
    for sid, code in cur.fetchall():
        if sid: j_map[str(sid).strip()] = code
    # 商品映射 (平台, 平台商品名称) -> 标准产品名称
    prod_map = {}
    cur.execute("SELECT 平台,平台商品名称,标准产品名称 FROM fact_product_mapping WHERE 关联状态='已关联'")
    for plat, name, std in cur.fetchall():
        if name and std:
            prod_map[(plat, name.strip())] = std.strip()
    return m_map, e_map, j_map, prod_map

def lookup_code(m, e, j, platform, sid):
    sid = str(sid).strip() if sid is not None else ""
    if not sid: return None
    if platform == "美团": return m.get(sid)
    if platform == "饿了么": return e.get(sid)
    if platform == "京东": return j.get(sid)
    return None

# ---------------- DDL ----------------
SCHEMA = {
"fact_score_daily": """
CREATE TABLE "fact_score_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 源门店id TEXT, 源门店名称 TEXT, 导入批次 TEXT,
  日期 TEXT, 门店名称 TEXT, 门店id TEXT, 店铺分 REAL, 资质信息得分 REAL,
  环境信息得分 REAL, 优质商品率得分 REAL, 商家不接单率得分 REAL, 差评回复率得分 REAL,
  商家评分得分 REAL, 高峰营业时长得分 REAL, 近30日均高峰营业时长 REAL, 优质商品率 REAL,
  近30日商家不接单率 REAL, 近30日差评回复率 REAL, 近30日均商家评分 REAL,
  装修丰富度得分 REAL, 服务功能丰富度得分 REAL, 装修丰富度 REAL, 服务功能丰富度 REAL,
  "出餐完成上报率/配送准时率" REAL, 基础营业时长得分 REAL, 基础营业时长 REAL,
  "出餐完成上报率得分/配送准时率得分" REAL, 资质信息达成项 TEXT, 环境信息达成项 TEXT,
  综合体验分 REAL, 商品质量分 REAL, 服务体验分 REAL, 商品满意度 REAL, 包装满意度 REAL,
  复购率指标得分 REAL, 复购率 REAL, 消息回复率指标得分 REAL, 消息回复率 REAL,
  服务负反馈率指标得分 REAL, 食品安全负反馈率指标得分 REAL, 食品安全负反馈率 REAL
)""",
"fact_review_daily": """
CREATE TABLE "fact_review_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 源门店id TEXT, 源门店名称 TEXT, 导入批次 TEXT,
  日期 TEXT, 门店名称 TEXT, 门店id TEXT, 评价时间 TEXT, 总体评分 REAL, 口味评分 REAL,
  包装评分 REAL, 配送评分 REAL, 评价内容 TEXT, 订单详情 TEXT, 商品评分 REAL,
  商家回复 TEXT, 评价申诉 TEXT
)""",
"fact_goods_daily": """
CREATE TABLE "fact_goods_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 源门店id TEXT, 源门店名称 TEXT, 导入批次 TEXT,
  日期 TEXT, 门店名称 TEXT, 门店id TEXT, 商品名称 TEXT, 商品销量 REAL, 商品销售额 REAL,
  订单交易额 REAL, 带来订单量 REAL, 下单人数 REAL, 标准产品名称 TEXT
)""",
"fact_order_daily": """
CREATE TABLE "fact_order_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 源门店id TEXT, 源门店名称 TEXT, 导入批次 TEXT,
  日期 TEXT, 门店名称 TEXT, 门店id TEXT, 订单编号 TEXT, 下单时间 TEXT, 完成时间 TEXT,
  商品信息 TEXT, 活动信息 TEXT, 商品原价 REAL, 配送费 REAL, 包装费 REAL, 活动补贴 REAL,
  商家活动 REAL, 订单状态 TEXT, 是否预订单 TEXT, 是否到店 TEXT, 订单实付 REAL,
  是否商责 TEXT, 是否神抢手订单 TEXT, 是否拼好饭订单 TEXT, 商责取消原因 TEXT, 配送方式 TEXT
)""",
"fact_store_daily": """
CREATE TABLE "fact_store_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 源门店id TEXT, 源门店名称 TEXT, 导入批次 TEXT,
  门店名称 TEXT, 门店id TEXT, 日期 TEXT, 门店实收 REAL, 门店应收 REAL, 门店支出 REAL,
  活动补贴 REAL, 商家活动支出 REAL, 顾客实付 REAL, 有效订单 REAL, "佣金+配送服务费" REAL,
  曝光人数 REAL, 入店人数 REAL, 下单人数 REAL, 曝光新客 REAL, 入店新客 REAL,
  曝光老客 REAL, 入店老客 REAL, 下单新客 REAL, 下单老客 REAL, 取消订单 REAL,
  商责取消订单 REAL, 无效订单 REAL
)""",
"fact_traffic_daily": """
CREATE TABLE "fact_traffic_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 源门店id TEXT, 源门店名称 TEXT, 导入批次 TEXT,
  日期 TEXT, 门店id TEXT, 门店名称 TEXT, 资金类型 TEXT, 推广产品 TEXT, 推广消费 REAL,
  整体曝光数 REAL, 整体访问数 REAL, 整体订单数 REAL, 整体订单交易额 REAL,
  整体千次曝光成本 REAL, 整体单次访问成本 REAL, 推广子类型 TEXT
)""",
"fact_traffic_effect_daily": """
CREATE TABLE "fact_traffic_effect_daily" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 导入批次 TEXT, 日期 TEXT, 投放系统 TEXT, 推广子类型 TEXT,
  推广消费 REAL, 整体曝光数 REAL, 整体访问数 REAL, 整体订单数 REAL,
  整体订单交易额 REAL, 整体千次曝光成本 REAL, 整体单次访问成本 REAL,
  整体访问率 REAL, 整体推广费比 REAL, 整体转化率 REAL
)""",
"fact_jd_store_score": """
CREATE TABLE "fact_jd_store_score" (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT, 统一编码 TEXT, 导入批次 TEXT, 到家商家ID TEXT, 到家门店ID TEXT,
  京东门店ID TEXT, 门店名称 TEXT, 总体评分 REAL, 包装评分 REAL, 配送满意度 REAL
)""",
}

INDEXES = [
 "CREATE INDEX IF NOT EXISTS idx_score ON fact_score_daily(统一编码,日期,platform)",
 "CREATE INDEX IF NOT EXISTS idx_store ON fact_store_daily(统一编码,日期,platform)",
 "CREATE INDEX IF NOT EXISTS idx_goods ON fact_goods_daily(统一编码,日期,platform)",
 "CREATE INDEX IF NOT EXISTS idx_goods_std ON fact_goods_daily(标准产品名称)",
 "CREATE INDEX IF NOT EXISTS idx_order ON fact_order_daily(统一编码,日期,platform)",
 "CREATE INDEX IF NOT EXISTS idx_review ON fact_review_daily(统一编码,日期,platform)",
 "CREATE INDEX IF NOT EXISTS idx_traffic ON fact_traffic_daily(统一编码,日期,platform)",
]

# 每张表的列顺序（与DDL一致，去掉 id）
COLS = {
"fact_score_daily": ["platform","统一编码","源门店id","源门店名称","导入批次","日期","门店名称","门店id","店铺分","资质信息得分","环境信息得分","优质商品率得分","商家不接单率得分","差评回复率得分","商家评分得分","高峰营业时长得分","近30日均高峰营业时长","优质商品率","近30日商家不接单率","近30日差评回复率","近30日均商家评分","装修丰富度得分","服务功能丰富度得分","装修丰富度","服务功能丰富度","出餐完成上报率/配送准时率","基础营业时长得分","基础营业时长","出餐完成上报率得分/配送准时率得分","资质信息达成项","环境信息达成项","综合体验分","商品质量分","服务体验分","商品满意度","包装满意度","复购率指标得分","复购率","消息回复率指标得分","消息回复率","服务负反馈率指标得分","食品安全负反馈率指标得分","食品安全负反馈率"],
"fact_review_daily": ["platform","统一编码","源门店id","源门店名称","导入批次","日期","门店名称","门店id","评价时间","总体评分","口味评分","包装评分","配送评分","评价内容","订单详情","商品评分","商家回复","评价申诉"],
"fact_goods_daily": ["platform","统一编码","源门店id","源门店名称","导入批次","日期","门店名称","门店id","商品名称","商品销量","商品销售额","订单交易额","带来订单量","下单人数","标准产品名称"],
"fact_order_daily": ["platform","统一编码","源门店id","源门店名称","导入批次","日期","门店名称","门店id","订单编号","下单时间","完成时间","商品信息","活动信息","商品原价","配送费","包装费","活动补贴","商家活动","订单状态","是否预订单","是否到店","订单实付","是否商责","是否神抢手订单","是否拼好饭订单","商责取消原因","配送方式"],
"fact_store_daily": ["platform","统一编码","源门店id","源门店名称","导入批次","门店名称","门店id","日期","门店实收","门店应收","门店支出","活动补贴","商家活动支出","顾客实付","有效订单","佣金+配送服务费","曝光人数","入店人数","下单人数","曝光新客","入店新客","曝光老客","入店老客","下单新客","下单老客","取消订单","商责取消订单","无效订单"],
"fact_traffic_daily": ["platform","统一编码","源门店id","源门店名称","导入批次","日期","门店id","门店名称","资金类型","推广产品","推广消费","整体曝光数","整体访问数","整体订单数","整体订单交易额","整体千次曝光成本","整体单次访问成本","推广子类型"],
"fact_traffic_effect_daily": ["platform","导入批次","日期","投放系统","推广子类型","推广消费","整体曝光数","整体访问数","整体订单数","整体订单交易额","整体千次曝光成本","整体单次访问成本","整体访问率","整体推广费比","整体转化率"],
"fact_jd_store_score": ["platform","统一编码","导入批次","到家商家ID","到家门店ID","京东门店ID","门店名称","总体评分","包装评分","配送满意度"],
}

def insert_batch(con, table, rows):
    cols = COLS[table]
    ph = ",".join(["?"] * len(cols))
    sql = f'INSERT INTO "{table}" ({",".join("\""+c+"\"" for c in cols)}) VALUES ({ph})'
    cur = con.cursor()
    for i in range(0, len(rows), BATCH):
        cur.executemany(sql, rows[i:i+BATCH])
    con.commit()
    return len(rows)

def base_row(platform, code, sid, sname):
    return [platform, code, sid, sname, BATCH_TS]

# ---------------- 表① 商家评分日报 ----------------
def import_score(con, m, e, j, prod):
    total, miss = 0, 0
    # 美团：门店日报_美团外卖
    path = os.path.join(CSV_DIR, "门店日报_美团外卖.csv")
    rows_out = []
    for r in read_dict(path):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss += 1
        row = base_row("美团", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid,
            num(r.get("店铺分")), num(r.get("资质信息得分")), num(r.get("环境信息得分")),
            num(r.get("优质商品率得分")), num(r.get("商家不接单率得分")), num(r.get("差评回复率得分")),
            num(r.get("商家评分得分")), num(r.get("高峰营业时长得分")), num(r.get("近30日日均高峰营业时长")),
            num(r.get("优质商品率")), num(r.get("近30日商家不接单率")), num(r.get("近30日差评回复率")),
            num(r.get("近30日日均商家评分")), num(r.get("装修丰富度得分")), num(r.get("服务功能丰富度得分")),
            num(r.get("装修丰富度")), num(r.get("服务功能丰富度")),
            num(r.get("出餐完成上报率/配送准时率")), num(r.get("基础营业时长得分")), num(r.get("基础营业时长")),
            num(r.get("出餐完成上报率得分/配送准时率得分")), txt(r.get("资质信息达成项")), txt(r.get("环境信息达成项")),
            num(r.get("综合体验分")), num(r.get("商品质量分")), num(r.get("服务体验分")),
            num(r.get("商品满意度")), num(r.get("包装满意度")),
            num(r.get("复购率指标得分")), num(r.get("复购率")),
            num(r.get("消息回复率指标得分")), num(r.get("消息回复率")),
            num(r.get("服务负反馈率指标得分")), num(r.get("食品安全负反馈率指标得分")), num(r.get("食品安全负反馈率"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_score_daily", rows_out)

    # 饿了么：商家成长_饿了么 左联 门店日报_饿了么(按 门店id+日期)
    growth = read_dict(os.path.join(CSV_DIR, "商家成长_饿了么.csv"))
    store = read_dict(os.path.join(CSV_DIR, "门店日报_饿了么.csv"))
    store_idx = {}
    for r in store:
        k = (str(txt(r.get("门店编号")) or ""), norm_date(r.get("日期")))
        store_idx[k] = r
    rows_out = []
    for r in growth:
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"饿了么", sid)
        if not code: miss += 1
        d = norm_date(r.get("日期"))
        sup = store_idx.get((str(sid or ""), d), {})
        row = base_row("饿了么", code, sid, sname)
        row += [d, sname, sid,
            num(r.get("店铺分")), txt(r.get("是否资质合规")), num(r.get("环境信息得分")),
            num(r.get("昨日优质商品率指标得分")), num(r.get("商责取消率指标得分")),
            num(r.get("近7日差评回复率指标得分")), num(r.get("昨日商家评分指标得分")),
            num(r.get("近7日高峰营业时长指标得分")), num(r.get("近7日高峰营业时长当前值")),
            num(r.get("昨日优质商品率当前值")), num(r.get("商责取消率当前值")),
            num(r.get("近7日差评回复率当前值")), num(r.get("昨日商家评分当前值")),
            num(r.get("昨日店装丰富度指标得分")), num(r.get("昨日服务功能丰富度指标得分")),
            num(r.get("昨日店装丰富度当前值")), num(r.get("昨日服务功能丰富度当前值")),
            num(r.get("近7日出餐完成上报率指标得分")), num(r.get("近7日营业时长指标得分")),
            num(r.get("近7日营业时长当前值")), num(r.get("近7日出餐完成上报率当前值")),
            txt(r.get("是否资质合规")), txt(r.get("是否验真通过")),
            num(sup.get("满意度得分")), None, num(sup.get("味道得分")), num(sup.get("包装得分")), None,
            num(sup.get("近30日复购率")), num(sup.get("近30日复购率")),
            num(r.get("近7日在线联系回复率指标得分")), num(r.get("近7日在线联系回复率当前值")),
            None, None, None]
        rows_out.append(row)
    total += insert_batch(con, "fact_score_daily", rows_out)
    return total, miss

# ---------------- 表② 评价日报 ----------------
def import_review(con, m, e, j, prod):
    total, miss = 0, 0
    # 京东
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "评价明细_京东秒送.csv")):
        et = txt(r.get("评价时间"))
        d = (et[:10] if et else None)
        sid = txt(r.get("门店ID")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"京东", sid)
        if not code: miss += 1
        row = base_row("京东", code, sid, sname)
        row += [d, sname, sid, et,
            num(r.get("门店服务评价星级")), None,
            num(r.get("包装服务评价星级")), num(r.get("配送服务评价星级")),
            txt(r.get("评价内容")), None, None, None, None]
        rows_out.append(row)
    total += insert_batch(con, "fact_review_daily", rows_out)
    # 美团
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "评价明细_美团外卖.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss += 1
        row = base_row("美团", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, txt(r.get("评价时间")),
            num(r.get("总体评分")), num(r.get("口味评分")), num(r.get("包装评分")),
            num(r.get("配送满意度")), txt(r.get("评价内容")), txt(r.get("订单详情")),
            num(r.get("商品评分")), txt(r.get("商家回复")), txt(r.get("评价申诉"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_review_daily", rows_out)
    # 饿了么
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "评价明细_饿了么.csv")):
        sid = txt(r.get("门店ID")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"饿了么", sid)
        if not code: miss += 1
        row = base_row("饿了么", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, txt(r.get("评价时间")),
            num(r.get("总体评分")), num(r.get("味道评分")), num(r.get("包装评分")),
            num(r.get("配送评分")), txt(r.get("评价内容")), txt(r.get("订单详情")),
            num(r.get("味道评分")), txt(r.get("回复内容")), txt(r.get("是否申诉成功"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_review_daily", rows_out)
    return total, miss

# ---------------- 表③ 商品日报 ----------------
def import_goods(con, m, e, j, prod):
    total, miss_code, miss_prod = 0, 0, 0
    # 京东
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "商品明细_京东秒送.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称")); gname = txt(r.get("商品名称"))
        code = lookup_code(m,e,j,"京东", sid)
        if not code: miss_code += 1
        std = prod.get(("京东秒送", gname)) if gname else None
        if gname and not std: miss_prod += 1
        row = base_row("京东", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, gname,
            num(r.get("商品销量")), num(r.get("商品销售额")), num(r.get("订单交易额")),
            num(r.get("带来订单量")), num(r.get("下单人数")), std]
        rows_out.append(row)
    total += insert_batch(con, "fact_goods_daily", rows_out)
    # 美团
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "商品明细_美团外卖.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称")); gname = txt(r.get("商品名"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss_code += 1
        std = prod.get(("美团外卖", gname)) if gname else None
        if gname and not std: miss_prod += 1
        row = base_row("美团", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, gname,
            num(r.get("商品销量")), num(r.get("商品销售额")), num(r.get("订单交易额")),
            num(r.get("带来订单量")), num(r.get("下单人数")), std]
        rows_out.append(row)
    total += insert_batch(con, "fact_goods_daily", rows_out)
    # 饿了么
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "商品明细_饿了么.csv")):
        sid = txt(r.get("门店编号")); sname = txt(r.get("门店名称")); gname = txt(r.get("商品名称"))
        code = lookup_code(m,e,j,"饿了么", sid)
        if not code: miss_code += 1
        std = prod.get(("饿了么", gname)) if gname else None
        if gname and not std: miss_prod += 1
        row = base_row("饿了么", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, gname,
            num(r.get("销量")), num(r.get("销售额")), num(r.get("订单交易额")),
            num(r.get("带来订单数")), num(r.get("下单人数")), std]
        rows_out.append(row)
    total += insert_batch(con, "fact_goods_daily", rows_out)
    return total, miss_code, miss_prod

# ---------------- 表④ 订单日报 ----------------
def yesses(s):
    """判断是否为'是'"""
    return "是" if (str(s or "").strip() in ("是","1","true","True","YES","yes")) else None

def import_order(con, m, e, j, prod):
    total, miss = 0, 0
    # 京东
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "订单明细_京东秒送.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"京东", sid)
        if not code: miss += 1
        ptype = str(r.get("配送类型") or "")
        daodian = "是" if ("自取" in ptype) else None
        row = base_row("京东", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, txt(r.get("订单编号")),
            txt(r.get("下单时间")), txt(r.get("完成时间")), txt(r.get("商品信息")), None,
            num(r.get("商品原价")), num(r.get("配送费")), num(r.get("包装费")),
            num(r.get("活动补贴")), num(r.get("商家活动支出")), None, None, daodian,
            num(r.get("顾客实付")), txt(r.get("是否商责取消")), None, None,
            txt(r.get("商责取消原因")), txt(r.get("配送类型"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_order_daily", rows_out)
    # 美团
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "订单明细_美团外卖.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss += 1
        shen = None
        if str(r.get("神抢手用券核销订单") or "").strip() in ("是",) or str(r.get("神抢手一口价商品订单") or "").strip() in ("是",):
            shen = "是"
        row = base_row("美团", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, txt(r.get("订单编号")),
            txt(r.get("下单时间")), txt(r.get("完成时间")), txt(r.get("商品信息")),
            txt(r.get("活动信息")), num(r.get("商品原价")), num(r.get("配送费")),
            num(r.get("包装费")), num(r.get("活动补贴(平台+商家)")), num(r.get("商家活动支出")),
            txt(r.get("订单状态")), txt(r.get("是否预订单")), txt(r.get("是否到店自取")),
            num(r.get("订单实付")), txt(r.get("是否商责取消")), shen,
            txt(r.get("是否拼好饭订单")), txt(r.get("商责取消原因")), txt(r.get("配送类型"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_order_daily", rows_out)
    # 饿了么
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "订单明细_饿了么.csv")):
        sid = txt(r.get("门店编号")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"饿了么", sid)
        if not code: miss += 1
        ptype = str(r.get("配送方式") or "")
        daodian = "是" if ("自取" in ptype) else None
        shangze = "是" if str(r.get("商责取消单原因") or "").strip() else None
        shen = "是" if str(r.get("订单类型") or "").strip() == "爆品团" else None
        row = base_row("饿了么", code, sid, sname)
        row += [norm_date(r.get("日期")), sname, sid, txt(r.get("订单单号")),
            txt(r.get("下单时间")), txt(r.get("完成时间")), txt(r.get("商品信息")),
            txt(r.get("活动信息")), num(r.get("菜品原价")), num(r.get("配送费")),
            num(r.get("餐盒费")), num(r.get("活动总补贴")), num(r.get("商家成本")),
            txt(r.get("订单状态")), txt(r.get("是否预订单")), daodian,
            num(r.get("顾客实付")), shangze, shen, None,
            txt(r.get("商责退单原因")), txt(r.get("配送方式"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_order_daily", rows_out)
    return total, miss

# ---------------- 表⑤ 门店日报 ----------------
def import_store(con, m, e, j, prod):
    total, miss = 0, 0
    # 京东
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "门店日报_京东秒送.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"京东", sid)
        if not code: miss += 1
        # 入店人数优先实际列，空则计算
        ruren = num(r.get("入店人数"))
        if ruren is None:
            bao, lvl = num(r.get("曝光人数")), num(r.get("入店转化率"))
            if bao is not None and lvl is not None:
                ruren = bao * lvl
        # 下单人数：京东无该列，计算
        xiadan = None
        bao, lvl, xl = num(r.get("曝光人数")), num(r.get("入店转化率")), num(r.get("下单转化率"))
        if bao is not None and lvl is not None and xl is not None:
            xiadan = bao * lvl * xl
        commission = None
        yj, ps = num(r.get("佣金")), num(r.get("配送服务费"))
        if yj is not None or ps is not None:
            commission = (yj or 0) + (ps or 0)
        row = base_row("京东", code, sid, sname)
        row += [sname, sid, norm_date(r.get("日期")),
            num(r.get("收入")), num(r.get("营业额")), num(r.get("支出")),
            num(r.get("活动补贴")), num(r.get("商家活动成本")), num(r.get("顾客实付")),
            num(r.get("有效订单")), commission,
            num(r.get("曝光人数")), ruren, xiadan,
            None, None, None, None, None, None, None, None, None]
        rows_out.append(row)
    total += insert_batch(con, "fact_store_daily", rows_out)
    # 美团
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "门店日报_美团外卖.csv")):
        sid = txt(r.get("门店id")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss += 1
        yhq = num(r.get("优惠前总额")); ddsr = num(r.get("订单收入"))
        shouzhi = (yhq - ddsr) if (yhq is not None and ddsr is not None) else None
        row = base_row("美团", code, sid, sname)
        row += [sname, sid, norm_date(r.get("日期")),
            ddsr, yhq, shouzhi,
            num(r.get("活动补贴")), num(r.get("商家活动支出")), num(r.get("顾客实付（不含券）")),
            num(r.get("有效订单")), num(r.get("平台服务费(含佣金和配送服务费)")),
            num(r.get("曝光人数")), num(r.get("入店人数")), num(r.get("下单人数")),
            num(r.get("曝光新客")), num(r.get("入店新客")), num(r.get("曝光老客")), num(r.get("入店老客")),
            num(r.get("下单新客")), num(r.get("下单老客")), num(r.get("取消订单")),
            num(r.get("商责取消订单")), num(r.get("取消订单"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_store_daily", rows_out)
    # 饿了么
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "门店日报_饿了么.csv")):
        sid = txt(r.get("门店编号")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"饿了么", sid)
        if not code: miss += 1
        commission = None
        pt, ly = num(r.get("平台技术服务费")), num(r.get("履约技术服务费"))
        if pt is not None or ly is not None:
            commission = (pt or 0) + (ly or 0)
        row = base_row("饿了么", code, sid, sname)
        row += [sname, sid, norm_date(r.get("日期")),
            num(r.get("收入")), num(r.get("营业额")), num(r.get("支出")),
            num(r.get("活动补贴")), num(r.get("商家活动成本（含满减活动）")), num(r.get("顾客实付总额")),
            num(r.get("有效订单")), commission,
            num(r.get("曝光人数")), num(r.get("进店人数")), num(r.get("下单人数")),
            num(r.get("新客曝光人数")), num(r.get("新客进店人数")),
            num(r.get("老客曝光人数")), num(r.get("老客进店人数")),
            num(r.get("新客下单人数")), num(r.get("老客下单人数")),
            num(r.get("拒单数")), num(r.get("商责退单数")), num(r.get("取消失订单"))]
        rows_out.append(row)
    total += insert_batch(con, "fact_store_daily", rows_out)
    return total, miss

# ---------------- 表⑥ 流量/推广日报（门店级） ----------------
def _traffic_row(platform, code, sid, sname, d, mid, mname, fund, prod_, consume,
                 exp, acc, order, gmv, cpm, cpc, sub):
    return base_row(platform, code, sid, sname) + [d, mid, mname, fund, prod_, consume,
        exp, acc, order, gmv, cpm, cpc, sub]

def import_traffic(con, m, e, j, prod):
    total, miss = 0, 0
    # 美团标准推广（品牌优先）
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "品牌推广_标准推广_美团外卖.csv")):
        sid = txt(r.get("门店ID")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss += 1
        consume = None
        a, b = num(r.get("推广消费实付(元)")), num(r.get("推广优惠金额(元)"))
        if a is not None or b is not None: consume = (a or 0) + (b or 0)
        rows_out.append(_traffic_row("美团", code, sid, sname, norm_date(r.get("日期")),
            sid, sname, txt(r.get("资金类型")), txt(r.get("推广产品")), consume,
            num(r.get("曝光提升数(次)")), num(r.get("访问提升数(次)")),
            num(r.get("订单提升数(单)")), num(r.get("订单交易额(元)")),
            num(r.get("千次曝光成本(元)")), num(r.get("单次访问成本(元)")), "标准推广"))
    total += insert_batch(con, "fact_traffic_daily", rows_out)
    # 美团一站推广（品牌）
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "品牌推广_一站推广_美团外卖.csv")):
        sid = txt(r.get("门店ID")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"美团", sid)
        if not code: miss += 1
        consume = None
        a, b = num(r.get("推广消费实付(元)")), num(r.get("推广优惠金额(元)"))
        if a is not None or b is not None: consume = (a or 0) + (b or 0)
        rows_out.append(_traffic_row("美团", code, sid, sname, norm_date(r.get("日期")),
            sid, sname, txt(r.get("资金类型")), txt(r.get("推广产品")), consume,
            num(r.get("整体曝光数(次)")), num(r.get("整体访问数(次)")),
            num(r.get("整体订单数(单)")), num(r.get("整体订单交易额(元)")),
            num(r.get("整体千次曝光成本(元)")), num(r.get("整体单次访问成本(元)")), "一站推广"))
    total += insert_batch(con, "fact_traffic_daily", rows_out)
    # 饿了么
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "推广数据_饿了么.csv")):
        sid = txt(r.get("门店ID")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"饿了么", sid)
        if not code: miss += 1
        consume = num(r.get("推广消费(元)"))
        exp = num(r.get("曝光提升数")); acc = num(r.get("进店提升数"))
        cpm = num(r.get("单次进店成本"))  # 现成列（口径=单次访问成本）
        cpc = None  # 千次曝光成本：自行计算
        if consume is not None and exp:
            cpc = consume / exp * 1000.0
        rows_out.append(_traffic_row("饿了么", code, sid, sname, norm_date(r.get("日期")),
            sid, sname, txt(r.get("资金来源")), txt(r.get("推广产品")), consume,
            exp, acc, num(r.get("订单提升数")), num(r.get("订单交易额(元)")),
            cpc, cpm, "饿了么推广"))
    total += insert_batch(con, "fact_traffic_daily", rows_out)
    return total, miss

# ---------------- 附加：账号级推广效果 ----------------
def import_traffic_effect(con):
    total = 0
    for fn, sub in [("推广效果_标准推广_美团外卖.csv","标准推广"),
                    ("推广效果_一站推广_美团外卖.csv","一站推广")]:
        rows_out = []
        for r in read_dict(os.path.join(CSV_DIR, fn)):
            consume = None
            a, b = num(r.get("推广消费实付(元)")), num(r.get("推广优惠金额(元)"))
            if a is not None or b is not None: consume = (a or 0) + (b or 0)
            exp = num(r.get("曝光提升数(次)")) or num(r.get("整体曝光数(次)"))
            acc = num(r.get("访问提升数(次)")) or num(r.get("整体访问数(次)"))
            order = num(r.get("订单提升数(单)")) or num(r.get("整体订单数(单)"))
            gmv = num(r.get("订单交易额(元)")) or num(r.get("整体订单交易额(元)"))
            cpm = num(r.get("千次曝光成本(元)")) or num(r.get("整体千次曝光成本(元)"))
            cpc = num(r.get("单次访问成本(元)")) or num(r.get("整体单次访问成本(元)"))
            rate = num(r.get("访问率(%)")) or num(r.get("整体访问率(%)"))
            rows_out.append(["美团", BATCH_TS, norm_date(r.get("日期")),
                txt(r.get("投放系统")), sub, consume, exp, acc, order, gmv, cpm, cpc,
                rate, num(r.get("整体推广费比(%)")), num(r.get("整体转化率(%)"))])
        total += insert_batch(con, "fact_traffic_effect_daily", rows_out)
    return total

# ---------------- 附加：京东店铺评分快照 ----------------
def import_jd_score(con, m, e, j):
    total, miss = 0, 0
    rows_out = []
    for r in read_dict(os.path.join(CSV_DIR, "店铺评分_京东秒送.csv")):
        jid = txt(r.get("京东门店ID")); djid = txt(r.get("到家门店ID")); sname = txt(r.get("门店名称"))
        code = lookup_code(m,e,j,"京东", djid)  # 用到家门店ID(8位)匹配维表J门店id
        if not code: miss += 1
        rows_out.append(["京东", code, BATCH_TS, txt(r.get("到家商家ID")),
            djid, jid, sname,
            num(r.get("总体评分")), num(r.get("包装评分")), num(r.get("配送满意度"))])
    total += insert_batch(con, "fact_jd_store_score", rows_out)
    return total, miss

# ---------------- 主流程 ----------------
def main():
    if not os.path.isdir(CSV_DIR) or not any(f.lower().endswith(".csv") for f in os.listdir(CSV_DIR)):
        print(f"[ERROR] 未在 {CSV_DIR} 找到 CSV 文件，已跳过本次导入（数据库未改动）。")
        print("        请先把平台导出的 CSV 归集到该目录，再运行：python -m services.collector.importer")
        return 1
    log = []
    def L(s): log.append(s); print(s)
    # 备份
    bak = DB + f".bak_{BATCH_TS}"
    shutil.copy2(DB, bak)
    L(f"[备份] {bak}")
    con = sqlite3.connect(DB)
    cur = con.cursor()
    # 重建表
    for t in SCHEMA:
        cur.execute(f'DROP TABLE IF EXISTS "{t}"')
        cur.execute(SCHEMA[t])
    for ix in INDEXES:
        cur.execute(ix)
    con.commit()
    L("[建表] 完成 6 主表 + 2 附加表")
    m, e, j, prod = load_mappings(con)
    L(f"[维表] 门店映射 M={len(m)} E={len(e)} J={len(j)} 商品映射={len(prod)}")

    L("\n--- 导入 ---")
    n, miss = import_score(con, m, e, j, prod); L(f"fact_score_daily   导入 {n} 行 (未命中统一编码 {miss})")
    n, miss = import_review(con, m, e, j, prod); L(f"fact_review_daily  导入 {n} 行 (未命中统一编码 {miss})")
    n, mc, mp = import_goods(con, m, e, j, prod); L(f"fact_goods_daily   导入 {n} 行 (未命中编码 {mc}, 未匹配标准名 {mp})")
    n, miss = import_order(con, m, e, j, prod); L(f"fact_order_daily   导入 {n} 行 (未命中统一编码 {miss})")
    n, miss = import_store(con, m, e, j, prod); L(f"fact_store_daily   导入 {n} 行 (未命中统一编码 {miss})")
    n, miss = import_traffic(con, m, e, j, prod); L(f"fact_traffic_daily 导入 {n} 行 (未命中统一编码 {miss})")
    n = import_traffic_effect(con); L(f"fact_traffic_effect_daily 导入 {n} 行 (账号级)")
    n, miss = import_jd_score(con, m, e, j); L(f"fact_jd_store_score 导入 {n} 行 (未命中编码 {miss})")

    # 最终行数统计
    L("\n--- 最终行数 ---")
    for t in SCHEMA:
        cur.execute(f'SELECT COUNT(*) FROM "{t}"')
        L(f"  {t}: {cur.fetchone()[0]}")
    con.close()
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(log))
    L(f"\n[日志] {LOG}")

if __name__ == "__main__":
    raise SystemExit(main())
