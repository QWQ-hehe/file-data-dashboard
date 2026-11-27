# -*- coding: utf-8 -*-
"""职责：商品维度的查询与过滤。

边界：不互相 import 维度模块、不做聚合、不直接读文件。
依赖：依赖 extractor。
"""
import sqlite3

from services.shared.paths import DB_PATH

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
