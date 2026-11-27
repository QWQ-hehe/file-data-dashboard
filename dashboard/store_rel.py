# -*- coding: utf-8 -*-
"""门店关系维护：门店信息表 / 门店活动配置表（SQLite unified.db）。"""
import datetime
import difflib
import io
import math
import re
import shutil
import sqlite3
import time
from services.shared.paths import DB_PATH

INFO_TABLE = "dim_store_relation"
ACT_TABLE = "fact_store_activity"

# 门店信息表字段（顺序即表格列顺序）
INFO_FIELDS = [
    ("品牌编码", "TEXT"), ("品牌名称", "TEXT"), ("省份", "TEXT"), ("城市", "TEXT"),
    ("统一编码", "TEXT"), ("统一名称", "TEXT"), ("操盘手", "TEXT"), ("标签", "TEXT"),
    ("M门店id", "TEXT"), ("M门店名称", "TEXT"), ("M门店类型", "TEXT"),
    ("M配送方式", "TEXT"), ("M基础配送费", "TEXT"), ("M扣点方式", "TEXT"), ("M开业日期", "TEXT"),
    ("E门店id", "TEXT"), ("E门店名称", "TEXT"), ("E门店类型", "TEXT"),
    ("E配送方式", "TEXT"), ("E基础配送费", "TEXT"), ("E扣点方式", "TEXT"), ("E开业日期", "TEXT"),
    ("J门店id", "TEXT"), ("J门店名称", "TEXT"), ("J门店类型", "TEXT"),
    ("J配送方式", "TEXT"), ("J基础配送费", "TEXT"), ("J扣点方式", "TEXT"), ("J开业日期", "TEXT"),
    ("状态", "TEXT"), ("备注", "TEXT"),
]

# 门店活动配置表字段
ACT_FIELDS = [
    ("唯一编码", "TEXT"), ("统一名称", "TEXT"), ("城市", "TEXT"),
    ("M门店id", "TEXT"), ("M门店名称", "TEXT"), ("配置", "TEXT"), ("配送", "TEXT"),
    ("基础配送", "TEXT"), ("扣点方式", "TEXT"), ("门店前基础配送", "TEXT"),
    ("配送费", "TEXT"), ("商品", "TEXT"),
    ("门店分类", "TEXT"), ("是否报名", "TEXT"), ("门店活动", "TEXT"),
    ("门店活动2", "TEXT"), ("新品活动", "TEXT"), ("门店活动1", "TEXT"),
]

TABLES = {"info": (INFO_TABLE, INFO_FIELDS), "activity": (ACT_TABLE, ACT_FIELDS)}

# ---------------- 产品信息表 / 商品映射表 ----------------
PRODUCT_TABLE = "dim_product"
MAPPING_TABLE = "fact_product_mapping"

# 产品信息（顺序即表格列顺序）
PRODUCT_FIELDS = [
    ("产品编号", "TEXT"), ("标准名称", "TEXT"), ("规格", "TEXT"), ("标签", "TEXT"),
    ("销售渠道", "TEXT"), ("状态", "TEXT"), ("分类", "TEXT"),
    ("团餐价", "TEXT"), ("外送A报价", "TEXT"), ("包装费", "TEXT"),
    ("上线日期", "TEXT"), ("更新时间", "TEXT"),
]

# 商品映射：平台商品名称 ←→ 标准产品
MAPPING_FIELDS = [
    ("平台", "TEXT"), ("平台商品名称", "TEXT"), ("累计销量", "TEXT"),
    ("关联状态", "TEXT"), ("标准产品编号", "TEXT"), ("标准产品名称", "TEXT"),
    ("标准规格", "TEXT"), ("关联方式", "TEXT"),
]

TABLES["product"] = (PRODUCT_TABLE, PRODUCT_FIELDS)
TABLES["mapping"] = (MAPPING_TABLE, MAPPING_FIELDS)

# 各表导入时的唯一键
KEY_FIELD = {"info": "统一编码", "activity": "唯一编码", "product": "产品编号",
             "mapping": "平台商品名称"}

COLUMN_TYPES = ("TEXT", "INTEGER", "REAL", "DATE")
# 被统一编码、看板汇总或商品绑定逻辑引用的字段仅允许调整顺序。
PROTECTED_FIELDS = {
    "info": {"统一编码", "统一名称", "省份", "城市", "M门店id", "E门店id", "J门店id"},
    "activity": {"唯一编码"},
    "product": {"产品编号", "标准名称", "规格", "标签"},
    "mapping": {name for name, _ in MAPPING_FIELDS},
}

# 产品 / 映射表默认下拉选项（可在页面「配置选项」里改）
PRODUCT_OPTIONS = {
    "标签": ["新品", "招牌", "常规"],
    "状态": ["在售", "下架", "售罄"],
    "分类": ["团餐茶饮", "养成红茶", "秦式果茶", "奶茶", "果茶", "其他"],
    "销售渠道": ["主站", "美团", "饿了么", "京东", "企迈"],
}
MAPPING_OPTIONS = {
    "平台": ["美团外卖", "饿了么", "京东秒送", "企迈"],
    "关联状态": ["已关联", "未关联", "已排除"],
    "关联方式": ["自动", "自动（模糊）", "手动", "解绑"],
}
OPTS_BY_TAB = {"product": PRODUCT_OPTIONS, "mapping": MAPPING_OPTIONS}
# 活动配置总览统计维度
ACT_OVERVIEW = ["门店分类", "是否报名", "门店活动", "门店活动2", "新品活动", "门店活动1"]

# 常用选项（编辑弹窗右侧「常用选项」下拉的候选值）
COMMON_OPTIONS = {
    "省份": ["上海", "北京", "江苏", "浙江", "广东", "四川", "湖北"],
    "标签": ["核心", "普通", "新店", "重点", "测试"],    "城市": ["上海", "北京", "南京", "杭州", "广州", "成都", "武汉"],
    "M门店类型": ["堂食", "外卖", "堂食+外卖"],
    "E门店类型": ["堂食", "外卖", "堂食+外卖"],
    "J门店类型": ["堂食", "外卖", "堂食+外卖"],
    "M配送方式": ["快送", "自送", "到店自取"],
    "E配送方式": ["快送", "自送", "到店自取"],
    "J配送方式": ["快送", "自送", "到店自取"],
    "M扣点方式": ["固定扣点", "阶梯扣点", "不扣点"],
    "E扣点方式": ["固定扣点", "阶梯扣点", "不扣点"],
    "J扣点方式": ["固定扣点", "阶梯扣点", "不扣点"],
    "状态": ["开业", "闭店", "筹备中"],
    "配置": ["已配置", "未配置"],
    "配送": ["快送", "自送"],
    "门店分类": ["直营", "加盟", "托管"],
    "是否报名": ["是", "否"],
    "门店活动": ["参加", "不参加"],
    "门店活动2": ["参加", "不参加"],
    "新品活动": ["参加", "不参加"],
    "门店活动1": ["参加", "不参加"],
}


def _conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _conn() as c:
        for _, (table, fields) in TABLES.items():
            c.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ('
                      f'id INTEGER PRIMARY KEY AUTOINCREMENT, '
                      + ", ".join(f'"{n}" {t}' for n, t in fields) + ")")
        c.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS idx_{INFO_TABLE}_code '
                  f'ON "{INFO_TABLE}"("统一编码") WHERE "统一编码" IS NOT NULL AND "统一编码" <> \'\'')
        c.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS idx_{ACT_TABLE}_code '
                  f'ON "{ACT_TABLE}"("唯一编码") WHERE "唯一编码" IS NOT NULL AND "唯一编码" <> \'\'')
        c.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS idx_{PRODUCT_TABLE}_code '
                  f'ON "{PRODUCT_TABLE}"("产品编号") WHERE "产品编号" IS NOT NULL AND "产品编号" <> \'\'')
        c.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS idx_{MAPPING_TABLE}_key '
                  f'ON "{MAPPING_TABLE}"("平台", "平台商品名称")')
        c.execute('CREATE TABLE IF NOT EXISTS "meta_field_option" ('
                  'id INTEGER PRIMARY KEY AUTOINCREMENT, '
                  'tab TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL, '
                  'sort INTEGER DEFAULT 0)')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_meta_opt '
                  'ON "meta_field_option"(tab, field, value)')
        for tab, (table, fields) in TABLES.items():
            # 仅给当前仍存在的字段补默认选项，避免改名/删除后旧表头被重新生成。
            names = {r["name"] for r in c.execute(f'PRAGMA table_info("{table}")')}
            for field, values in OPTS_BY_TAB.get(tab, COMMON_OPTIONS).items():
                if field not in names:
                    continue
                has = c.execute('SELECT 1 FROM "meta_field_option" WHERE tab=? AND field=? LIMIT 1',
                                (tab, field)).fetchone()
                if not has:
                    c.executemany('INSERT INTO "meta_field_option"(tab, field, value, sort) '
                                  'VALUES (?, ?, ?, ?)',
                                  [(tab, field, v, i) for i, v in enumerate(values)])


def _table(tab):
    if tab not in TABLES:
        raise ValueError("未知的数据表")
    return TABLES[tab]


def options_map(tab):
    """字段 -> 可选值列表（来自 meta_field_option，用户可自行配置）。"""
    init_db()
    with _conn() as c:
        rows = c.execute('SELECT field, value FROM "meta_field_option" WHERE tab=? '
                         'ORDER BY field, sort, id', (tab,)).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["field"], []).append(r["value"])
    return out


def set_options(tab, field, values):
    _table(tab)
    field = (field or "").strip()
    if not field:
        raise ValueError("字段名不能为空")
    vals = [str(v).strip() for v in (values or []) if str(v).strip()]
    with _conn() as c:
        c.execute('DELETE FROM "meta_field_option" WHERE tab=? AND field=?', (tab, field))
        c.executemany('INSERT INTO "meta_field_option"(tab, field, value, sort) VALUES (?, ?, ?, ?)',
                      [(tab, field, v, i) for i, v in enumerate(vals)])
    return {"field": field, "values": vals}


def _control(name, options, col_type="TEXT"):
    col_type = (col_type or "TEXT").upper()
    if col_type == "DATE" or "日期" in name or name.endswith("时间"):
        return "date"
    if col_type in ("INTEGER", "REAL"):
        return "number"
    # 标签可多值（如「核心,普通」），保留输入框 + 候选建议，不做单选下拉
    if name == "标签":
        return "text"
    if options:
        return "select"
    return "text"


def schema(tab):
    init_db()
    table, defaults = _table(tab)
    with _conn() as c:
        cols = c.execute(f'PRAGMA table_info("{table}")').fetchall()
    declared = dict(defaults)
    protected = PROTECTED_FIELDS.get(tab, set())
    opts = options_map(tab)
    out = []
    for r in cols:
        name = r["name"]
        vals = opts.get(name, [])
        col_type = (r["type"] or declared.get(name, "TEXT")).upper()
        out.append({"name": name, "type": col_type,
                    "pk": bool(r["pk"]),
                    "builtin": name in declared or name == "id",
                    "locked": name in protected,
                    "control": _control(name, vals, col_type),
                    "options": vals})
    return {"table": table, "columns": out,
            "options": {c["name"]: c["options"] for c in out if c["options"]}}


def list_rows(tab, keyword="", filters=None, limit=2000):
    init_db()
    table, _ = _table(tab)
    where, params = [], []
    if keyword:
        kw = f"%{keyword.strip()}%"
        with _conn() as c:
            cols = [r["name"] for r in c.execute(f'PRAGMA table_info("{table}")') if r["type"] != "INTEGER"]
        where.append("(" + " OR ".join(f'"{n}" LIKE ?' for n in cols) + ")")
        params += [kw] * len(cols)
    for k, v in (filters or {}).items():
        if v in (None, "", "全部"):
            continue
        where.append(f'"{k}" = ?')
        params.append(v)
    sql = f'SELECT * FROM "{table}"'
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY 平台, 平台商品名称" if tab == "mapping" else " ORDER BY id DESC"
    sql += " LIMIT ?"
    with _conn() as c:
        rows = [dict(r) for r in c.execute(sql, params + [limit])]
        total = c.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        overview = {}
        stats = {}
        if tab == "activity":
            for f in ACT_OVERVIEW:
                try:
                    pairs = c.execute(
                        f'SELECT "{f}" AS k, COUNT(*) AS n FROM "{table}" '
                        f'WHERE "{f}" IS NOT NULL AND "{f}" <> \'\' GROUP BY "{f}"'
                    ).fetchall()
                    overview[f] = [{"value": p["k"], "count": p["n"]} for p in pairs]
                except sqlite3.OperationalError:
                    overview[f] = []
        elif tab == "product":
            stats = {"total": total, "new": 0, "signature": 0, "pendingMap": 0}
            for r in c.execute(f'SELECT "标签" FROM "{table}"'):
                t = r["标签"] or ""
                if "新品" in t:
                    stats["new"] += 1
                if "招牌" in t:
                    stats["signature"] += 1
            stats["pendingMap"] = c.execute(
                f'SELECT COUNT(*) FROM "{MAPPING_TABLE}" WHERE "关联状态" = \'未关联\''
            ).fetchone()[0]
        elif tab == "mapping":
            stats["linked"] = c.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE "关联状态" = \'已关联\'').fetchone()[0]
            stats["unlinked"] = c.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE "关联状态" <> \'已关联\'').fetchone()[0]
    return {"rows": rows, "total": total, "overview": overview, "stats": stats}


def _column_defs(tab):
    table, _ = _table(tab)
    with _conn() as c:
        return [(r["name"], (r["type"] or "TEXT").upper())
                for r in c.execute(f'PRAGMA table_info("{table}")') if r["name"] != "id"]


def _payload_to_fields(tab, payload):
    names = [n for n, _ in _column_defs(tab)]
    return {k: ("" if payload.get(k) is None else str(payload.get(k)).strip())
            for k in names if k in payload}


def _validate_fields(tab, data, require_key=False):
    """新增/编辑/批量修改校验：关键编号必填、数字字段、日期字段。"""
    fields = _column_defs(tab)
    key = KEY_FIELD.get(tab, "")
    problems = []
    if require_key and key:
        v = data.get(key, "")
        if not v:
            problems.append(f"{key} 不能为空")
        elif len(v) > 64:
            problems.append(f"{key} 超过 64 个字符")
    for name, col_type in fields:
        v = data.get(name, "")
        if not v:
            continue
        if col_type in ("INTEGER", "REAL"):
            try:
                number = float(str(v).replace(",", "").strip())
                if not math.isfinite(number) or (col_type == "INTEGER" and not number.is_integer()):
                    raise ValueError
                data[name] = int(number) if col_type == "INTEGER" else number
            except ValueError:
                problems.append(f"{name} 须为{'整数' if col_type == 'INTEGER' else '数字'}（当前「{v}」）")
        elif col_type == "DATE" or _is_date_field(name):
            d = _check_date(v)
            if d is None:
                problems.append(f"{name} 日期格式应为 YYYY-MM-DD（当前「{v}」）")
            else:
                data[name] = d
        elif _is_num_field(name):
            ok, val = _check_num(v)
            if not ok:
                problems.append(f"{name} 须为非负数字（当前「{v}」）")
            else:
                data[name] = val
    if problems:
        raise ValueError("；".join(problems))


def create_row(tab, payload):
    init_db()
    table, defaults = _table(tab)
    data = _payload_to_fields(tab, payload)
    if not data:
        raise ValueError("没有可保存的字段")
    _validate_fields(tab, data, True)
    cols = ", ".join(f'"{k}"' for k in data)
    marks = ", ".join("?" for _ in data)
    with _conn() as c:
        try:
            cur = c.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({marks})', list(data.values()))
        except sqlite3.IntegrityError:
            key = KEY_FIELD.get(tab, "编号")
            raise ValueError(f"{key}「{data.get(key, '')}」已存在")
        return {"id": cur.lastrowid}


def update_row(tab, row_id, payload):
    init_db()
    table, _ = _table(tab)
    data = _payload_to_fields(tab, payload)
    if not data:
        raise ValueError("没有可更新的字段")
    _validate_fields(tab, data, True)
    sets = ", ".join(f'"{k}" = ?' for k in data)
    with _conn() as c:
        try:
            c.execute(f'UPDATE "{table}" SET {sets} WHERE id = ?', list(data.values()) + [row_id])
        except sqlite3.IntegrityError:
            key = KEY_FIELD.get(tab, "编号")
            raise ValueError(f"{key}「{data.get(key, '')}」已存在")
    return {"id": row_id}


def delete_rows(tab, ids):
    init_db()
    table, _ = _table(tab)
    ids = [int(i) for i in (ids or [])]
    if not ids:
        raise ValueError("未选择记录")
    with _conn() as c:
        c.executemany(f'DELETE FROM "{table}" WHERE id = ?', [(i,) for i in ids])
    return {"deleted": len(ids)}


def bulk_update(tab, ids, payload):
    init_db()
    table, _ = _table(tab)
    payload = dict(payload or {})
    tag_mode = payload.pop("_tagMode", "")
    data = _payload_to_fields(tab, payload)
    ids = [int(i) for i in (ids or [])]
    if not ids:
        raise ValueError("未选择记录")
    if not data:
        raise ValueError("没有可更新的字段")
    _validate_fields(tab, data, False)
    # 标签「追加到已有」：按行读取原值后合并
    if tag_mode == "append" and data.get("标签"):
        incoming = [p.strip() for p in str(data["标签"]).replace("，", ",").split(",") if p.strip()]
        with _conn() as c:
            for i in ids:
                cur = c.execute(f'SELECT "标签" FROM "{table}" WHERE id=?', (i,)).fetchone()
                old = (cur["标签"] if cur and cur["标签"] else "").strip()
                parts = [p.strip() for p in old.replace("，", ",").split(",") if p.strip()]
                for v in incoming:
                    if v not in parts:
                        parts.append(v)
                row = dict(data)
                row["标签"] = ",".join(parts)
                sets = ", ".join(f'"{k}" = ?' for k in row)
                c.execute(f'UPDATE "{table}" SET {sets} WHERE id = ?',
                          list(row.values()) + [i])
        return {"updated": len(ids)}
    sets = ", ".join(f'"{k}" = ?' for k in data)
    with _conn() as c:
        c.executemany(f'UPDATE "{table}" SET {sets} WHERE id = ?',
                      [list(data.values()) + [i] for i in ids])
    return {"updated": len(ids)}


def _backup(table):
    init_db()
    stamp = time.strftime("%Y%m%d%H%M%S")
    src = DB_PATH
    dst = DB_PATH.with_name(f"{table}_bak_{stamp}.db")
    shutil.copyfile(src, dst)
    return dst.name


def add_column(tab, name, col_type="TEXT"):
    table, defaults = _table(tab)
    name = (name or "").strip()
    if not name:
        raise ValueError("字段名不能为空")
    if len(name) > 64 or '"' in name or "\x00" in name:
        raise ValueError("字段名长度须为 1-64 个字符，且不能包含双引号")
    with _conn() as c:
        existing = {r["name"] for r in c.execute(f'PRAGMA table_info("{table}")')}
    if name in existing or name == "id":
        raise ValueError("字段已存在")
    col_type = (col_type or "TEXT").upper()
    if col_type not in COLUMN_TYPES:
        raise ValueError("只支持 TEXT / INTEGER / REAL / DATE")
    bak = _backup(table)
    with _conn() as c:
        c.execute(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {col_type}')
    return {"added": name, "backup": bak}


def drop_column(tab, name):
    table, defaults = _table(tab)
    builtin = {n for n, _ in defaults}
    with _conn() as c:
        existing = {r["name"] for r in c.execute(f'PRAGMA table_info("{table}")')}
    if name not in existing:
        raise ValueError("字段不存在")
    if name in builtin:
        raise ValueError("只能删除自定义字段")
    bak = _backup(table)
    with _conn() as c:
        c.execute(f'ALTER TABLE "{table}" DROP COLUMN "{name}"')
    return {"dropped": name, "backup": bak}


def _convert_schema_value(value, col_type, field, row_id):
    if value is None or str(value).strip() == "":
        return None if col_type != "TEXT" else value
    if col_type == "TEXT":
        return value
    try:
        if col_type in ("INTEGER", "REAL"):
            number = float(str(value).replace(",", "").replace("¥", "").replace("￥", "").strip())
            if not math.isfinite(number) or (col_type == "INTEGER" and not number.is_integer()):
                raise ValueError
            return int(number) if col_type == "INTEGER" else number
        if col_type == "DATE":
            parsed = _check_date(value)
            if parsed is None:
                raise ValueError
            return parsed
    except (TypeError, ValueError):
        pass
    raise ValueError(f"第 {row_id} 行字段「{field}」的值「{value}」无法转换为 {col_type}")


def _convert_schema_rows(rows, specs):
    """转换全部行并汇总错误，避免用户每修一行才看到下一个错误。"""
    converted, issue_map = [], {}
    for row in rows:
        values = [row["id"]]
        for spec in specs:
            value = row.get(spec["old"]) if spec["old"] else None
            try:
                values.append(_convert_schema_value(value, spec["type"], spec["name"], row["id"]))
            except ValueError:
                values.append(None)
                key = (spec["old"], spec["name"], spec["type"])
                issue = issue_map.setdefault(key, {
                    "old": spec["old"], "field": spec["name"], "type": spec["type"],
                    "count": 0, "examples": []})
                issue["count"] += 1
                if len(issue["examples"]) < 5:
                    issue["examples"].append({"id": row["id"], "value": str(value)[:60]})
        converted.append(values)
    return converted, list(issue_map.values())


def update_schema(tab, columns, validate_only=False):
    """整表保存表头顺序、名称、类型与删除项，保留原数据及下拉选项。"""
    init_db()
    table, _ = _table(tab)
    protected = PROTECTED_FIELDS.get(tab, set())
    with _conn() as c:
        current = [dict(r) for r in c.execute(f'PRAGMA table_info("{table}")') if r["name"] != "id"]
    by_name = {r["name"]: r for r in current}
    if not isinstance(columns, list) or not columns:
        raise ValueError("表头配置不能为空")

    specs, seen_old, seen_new = [], set(), set()
    renames, dropped = {}, set()
    for item in columns:
        item = item or {}
        old = str(item.get("old") or "").strip()
        name = str(item.get("name") or "").strip()
        deleted = bool(item.get("deleted"))
        if old:
            if old not in by_name or old in seen_old:
                raise ValueError(f"原字段「{old}」不存在或重复，请刷新后重试")
            seen_old.add(old)
            original = by_name[old]
            col_type = str(item.get("type") or original["type"] or "TEXT").upper()
        else:
            original = None
            col_type = str(item.get("type") or "TEXT").upper()
        if deleted:
            if not old or old in protected:
                raise ValueError(f"系统关联字段「{old}」不能删除")
            dropped.add(old)
            continue
        if not name:
            raise ValueError("未删除的字段名称不能为空")
        if name == "id" or len(name) > 64 or '"' in name or "\x00" in name:
            raise ValueError(f"字段名「{name}」不合法")
        if col_type not in COLUMN_TYPES:
            raise ValueError(f"字段「{name}」类型仅支持 TEXT / INTEGER / REAL / DATE")
        folded = name.casefold()
        if folded in seen_new:
            raise ValueError(f"字段名「{name}」重复")
        seen_new.add(folded)
        if old in protected and (name != old or col_type != (original["type"] or "TEXT").upper()):
            raise ValueError(f"系统关联字段「{old}」仅支持调整顺序")
        specs.append({"old": old, "name": name, "type": col_type})
        if old:
            renames[old] = name

    missing = [r["name"] for r in current if r["name"] not in seen_old]
    if missing:
        raise ValueError("提交缺少字段：" + "、".join(missing))
    if not specs:
        raise ValueError("至少需要保留一个字段")

    # 先读取并转换全部数据，任何值不合法都会在备份和改表之前终止。
    with _conn() as c:
        rows = [dict(r) for r in c.execute(f'SELECT * FROM "{table}"')]
        option_rows = [dict(r) for r in c.execute(
            'SELECT field, value, sort FROM "meta_field_option" WHERE tab=? ORDER BY id', (tab,))]
    converted, issues = _convert_schema_rows(rows, specs)
    if validate_only:
        return {"ok": not issues, "rows": len(rows), "issues": issues,
                "invalidValues": sum(i["count"] for i in issues)}
    if issues:
        raise ValueError("字段类型校验未通过：" + "；".join(
            f"{i['field']} → {i['type']} 有 {i['count']} 行不合法" for i in issues))

    bak = _backup(table)
    tmp = f"__schema_tmp_{table}"
    q = lambda s: '"' + s.replace('"', '""') + '"'  # noqa: E731
    with _conn() as c:
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute("BEGIN IMMEDIATE")
        c.execute(f'DROP TABLE IF EXISTS {q(tmp)}')
        definitions = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
        definitions += [f"{q(s['name'])} {s['type']}" for s in specs]
        c.execute(f'CREATE TABLE {q(tmp)} ({", ".join(definitions)})')
        names = ["id"] + [s["name"] for s in specs]
        sql = (f'INSERT INTO {q(tmp)} ({", ".join(q(n) for n in names)}) '
               f'VALUES ({", ".join("?" for _ in names)})')
        c.executemany(sql, converted)
        c.execute(f'DROP TABLE {q(table)}')
        c.execute(f'ALTER TABLE {q(tmp)} RENAME TO {q(table)}')
        if table == INFO_TABLE:
            c.execute(f'CREATE UNIQUE INDEX idx_{INFO_TABLE}_code ON {q(table)}("统一编码") '
                      'WHERE "统一编码" IS NOT NULL AND "统一编码" <> \'\'')
        elif table == ACT_TABLE:
            c.execute(f'CREATE UNIQUE INDEX idx_{ACT_TABLE}_code ON {q(table)}("唯一编码") '
                      'WHERE "唯一编码" IS NOT NULL AND "唯一编码" <> \'\'')
        elif table == PRODUCT_TABLE:
            c.execute(f'CREATE UNIQUE INDEX idx_{PRODUCT_TABLE}_code ON {q(table)}("产品编号") '
                      'WHERE "产品编号" IS NOT NULL AND "产品编号" <> \'\'')
        elif table == MAPPING_TABLE:
            c.execute(f'CREATE UNIQUE INDEX idx_{MAPPING_TABLE}_key ON {q(table)}("平台", "平台商品名称")')
        c.execute('DELETE FROM "meta_field_option" WHERE tab=?', (tab,))
        kept = {s["name"] for s in specs}
        for opt in option_rows:
            field = renames.get(opt["field"], opt["field"])
            if opt["field"] in dropped or field not in kept:
                continue
            c.execute('INSERT OR IGNORE INTO "meta_field_option"(tab, field, value, sort) '
                      'VALUES (?, ?, ?, ?)', (tab, field, opt["value"], opt["sort"]))
    return {"ok": True, "backup": bak, "columns": len(specs),
            "renamed": sum(old != new for old, new in renames.items()), "dropped": len(dropped)}


def template_xlsx(tab):
    from openpyxl import Workbook
    table, _ = _table(tab)
    with _conn() as c:
        cols = [r["name"] for r in c.execute(f'PRAGMA table_info("{table}")') if r["name"] != "id"]
    wb = Workbook()
    ws = wb.active
    ws.title = table
    ws.append(cols)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _is_num_field(name):
    return name in ("门店前基础配送", "基础配送") or "价" in name or name.endswith("费")


def _is_date_field(name):
    return "日期" in name or name.endswith("时间")


def _norm_cell(v):
    """单元格转字符串；Excel 日期型统一成 YYYY-MM-DD。"""
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, datetime.date):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


def _check_num(s):
    """返回 (是否合法, 规范化后的值)。"""
    t = str(s).replace(",", "").replace("¥", "").replace("￥", "").strip()
    try:
        x = float(t)
    except ValueError:
        return False, s
    if not math.isfinite(x) or x < 0:
        return False, s
    return True, t


def _check_date(s):
    m = re.match(r"^(20\d{2})[-/.]?(\d{1,2})[-/.]?(\d{1,2})", str(s).strip())
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)),
                             int(m.group(3))).strftime("%Y-%m-%d")
    except ValueError:
        return None


def import_xlsx(tab, content: bytes):
    from openpyxl import load_workbook
    table, _ = _table(tab)
    fields = _column_defs(tab)
    wb = load_workbook(io.BytesIO(content), data_only=True)
    ws = wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    head = [str(h).strip() if h is not None else "" for h in next(it, [])]
    known = {n for n, _ in fields}
    types = dict(fields)
    key = KEY_FIELD.get(tab, "")
    if not key or key not in known:
        raise ValueError("当前表不支持导入")
    cols = [h for h in head if h in known]
    if not cols:
        raise ValueError("表头与当前表字段不匹配，请下载模板后填写")
    if key not in cols:
        raise ValueError(f"缺少关键字段「{key}」，请使用下载的模板")
    inserted = updated = 0
    errors = []
    seen = set()
    with _conn() as c:
        for idx, row in enumerate(it, start=2):
            rec = {}
            for h, v in zip(head, row):
                if h in known:
                    rec[h] = _norm_cell(v)
            if not any(rec.values()):
                continue
            problems = []
            k = rec.get(key, "")
            if not k:
                problems.append(f"{key} 不能为空")
            elif len(k) > 64:
                problems.append(f"{key} 超过 64 个字符")
            elif k in seen:
                problems.append(f"{key}「{k}」在文件中重复")
            for h in cols:
                v = rec.get(h, "")
                if not v:
                    continue
                col_type = types.get(h, "TEXT")
                if col_type in ("INTEGER", "REAL"):
                    try:
                        number = float(str(v).replace(",", "").strip())
                        if not math.isfinite(number) or (col_type == "INTEGER" and not number.is_integer()):
                            raise ValueError
                        rec[h] = int(number) if col_type == "INTEGER" else number
                    except ValueError:
                        problems.append(f"{h} 须为{'整数' if col_type == 'INTEGER' else '数字'}（当前「{v}」）")
                elif col_type == "DATE" or _is_date_field(h):
                    d = _check_date(v)
                    if d is None:
                        problems.append(f"{h} 日期格式应为 YYYY-MM-DD（当前「{v}」）")
                    else:
                        rec[h] = d
                elif _is_num_field(h):
                    ok, val = _check_num(v)
                    if not ok:
                        problems.append(f"{h} 须为非负数字（当前「{v}」）")
                    else:
                        rec[h] = val
            if problems:
                errors.append({"row": idx, key: k, "message": "；".join(problems)})
                continue
            seen.add(k)
            exists = c.execute(f'SELECT id FROM "{table}" WHERE "{key}" = ?', (k,)).fetchone()
            if exists:
                sets = ", ".join(f'"{h}" = ?' for h in cols)
                c.execute(f'UPDATE "{table}" SET {sets} WHERE id = ?',
                          [rec.get(h, "") for h in cols] + [exists["id"]])
                updated += 1
            else:
                c.execute(f'INSERT INTO "{table}" ({", ".join(chr(34) + h + chr(34) for h in cols)}) '
                          f'VALUES ({", ".join("?" for _ in cols)})', [rec.get(h, "") for h in cols])
                inserted += 1
    return {"inserted": inserted, "updated": updated, "columns": cols,
            "errorCount": len(errors), "errors": errors[:200]}


def seed_if_empty():
    """仅确保表结构存在；不自动写入示例数据（避免清空数据后再次生成）。"""
    init_db()


# ---------------------------------------------------------------- 商品映射
def _norm_name(s):
    """商品名归一化：去括号内容、空白与常见标点，便于模糊匹配。"""
    s = str(s or "").lower()
    s = re.sub(r"[（(][^)）]*[)）]", "", s)
    s = re.sub(r"[\s\-_/、,，。.+*·#&（）()\[\]【】]", "", s)
    return s


def sync_mapping():
    """扫描已导出的商品表，把平台商品名称去重写入映射表，并刷新累计销量。"""
    from services.query.aggregator import PN
    from services.query.extractor import classify, num, read_table
    from services.shared.paths import DOWNLOAD_DIR, RAW_DIR
    files = []
    for folder in (DOWNLOAD_DIR, RAW_DIR):
        if folder.exists():
            for f in folder.rglob("*"):
                if f.suffix.lower() in (".csv", ".xls", ".xlsx"):
                    files.append(f)
    names, sales = set(), {}
    for path in files:
        try:
            table = read_table(path)
        except Exception:
            table = None
        if not table:
            continue
        head, rows = table
        if classify(head) != "goods":
            continue
        platform = PN.get(path.parent.name, path.parent.name)
        for row in rows:
            item = str(row.get("商品名") or row.get("商品名称") or "").strip()
            if not item:
                continue
            key = (platform, item)
            names.add(key)
            v = num(row.get("商品销量")) if "商品销量" in row else num(row.get("销量"))
            sales[key] = (sales.get(key) or 0) + (v or 0)
    init_db()
    added = 0
    with _conn() as c:
        existing = {(r["平台"], r["平台商品名称"])
                    for r in c.execute(f'SELECT "平台", "平台商品名称" FROM "{MAPPING_TABLE}"')}
        for platform, item in sorted(names):
            qty = f"{round(sales.get((platform, item)) or 0, 2):g}"
            if (platform, item) in existing:
                c.execute(f'UPDATE "{MAPPING_TABLE}" SET "累计销量"=? '
                          f'WHERE "平台"=? AND "平台商品名称"=?', (qty, platform, item))
            else:
                c.execute(f'INSERT INTO "{MAPPING_TABLE}"("平台", "平台商品名称", "累计销量", '
                          f'"关联状态", "关联方式") VALUES (?, ?, ?, ?, ?)',
                          (platform, item, qty, "未关联", ""))
                added += 1
    return {"scanned": len(names), "added": added}


def auto_link():
    """按商品名称对未关联记录做模糊匹配（精确 → 包含 → 相似度），自动关联标准产品。"""
    init_db()
    with _conn() as c:
        prods = [dict(r) for r in c.execute(f'SELECT * FROM "{PRODUCT_TABLE}"')]
        rows = [dict(r) for r in c.execute(
            f'SELECT * FROM "{MAPPING_TABLE}" WHERE "关联状态" <> \'已关联\'')]
        normed = [(_norm_name(p.get("标准名称")), p) for p in prods
                  if str(p.get("标准名称") or "").strip()]
        linked = 0
        for row in rows:
            name = _norm_name(row["平台商品名称"])
            if not name:
                continue
            pick, how = None, ""
            for pn, p in normed:
                if pn and pn == name:
                    pick, how = p, "自动"
                    break
            if not pick:
                cands = [(len(pn), p) for pn, p in normed if len(pn) >= 2 and pn in name]
                if cands:
                    pick, how = max(cands, key=lambda x: x[0])[1], "自动"
            if not pick and len(name) >= 2:
                best = 0.0
                for pn, p in normed:
                    if len(pn) < 2:
                        continue
                    r = difflib.SequenceMatcher(None, name, pn).ratio()
                    if r >= 0.7 and r > best:
                        best, pick, how = r, p, "自动（模糊）"
            if not pick:
                continue
            c.execute(f'UPDATE "{MAPPING_TABLE}" SET "关联状态"=\'已关联\', "标准产品编号"=?, '
                      f'"标准产品名称"=?, "标准规格"=?, "关联方式"=? WHERE id=?',
                      (pick.get("产品编号") or "", pick.get("标准名称") or "",
                       pick.get("规格") or "", how, row["id"]))
            linked += 1
    return {"linked": linked, "unmatched": len(rows) - linked}


def bind_mapping(mapping_id, code):
    """换绑：把映射记录指向指定的标准产品。"""
    init_db()
    code = str(code or "").strip()
    mmid = int(mapping_id)
    with _conn() as c:
        p = c.execute(f'SELECT * FROM "{PRODUCT_TABLE}" WHERE "产品编号"=?', (code,)).fetchone()
        if not p:
            raise ValueError("标准产品不存在")
        c.execute(f'UPDATE "{MAPPING_TABLE}" SET "关联状态"=\'已关联\', "标准产品编号"=?, '
                  f'"标准产品名称"=?, "标准规格"=?, "关联方式"=\'手动\' WHERE id=?',
                  (p["产品编号"], p["标准名称"] or "", p["规格"] or "", mmid))
    return {"id": mmid, "code": code}


def unbind_mapping(mapping_id):
    """解绑：清除标准产品关联，回到未关联状态。"""
    init_db()
    mmid = int(mapping_id)
    with _conn() as c:
        c.execute(f'UPDATE "{MAPPING_TABLE}" SET "关联状态"=\'未关联\', "标准产品编号"=\'\', '
                  f'"标准产品名称"=\'\', "标准规格"=\'\', "关联方式"=\'解绑\' WHERE id=?', (mmid,))
    return {"id": mmid}
