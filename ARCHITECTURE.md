# 外卖运营看板 · 架构与主流程链路

本文件描述项目的四条主流程链路，按数据流向记录：每一步的发起方、处理方、落盘位置与产出物。

> 运行形态：单页看板（`web/index.html`）+ 本地 Python 标准库 HTTP 服务（`services/web/`，`127.0.0.1:8788`）+ SQLite 数据中枢（`data/unified.db`）+ Playwright 采集（`services/collector/`）。无前端框架、无打包步骤。

## 分层速览

| 层 | 文件 | 职责 |
|---|---|---|
| 展示层 | `web/index.html` | 视图切换、筛选控件、图表渲染、任务状态轮询 |
| 服务层 | `services/web/`（router / app） | 静态托管 + `/api/*` 路由、任务队列、定时调度、缺口检测、调用采集子进程 |
| 数据层 | `services/query/`（aggregator / cache / writer） | 扫描 CSV → 抽取明细 → 聚合 → 写 `data.js` 或返回 JSON |
| 数据层 | `services/store/store_rel.py` | 门店关系表 / 门店活动配置表读写 |
| 采集层 | `exporter/export.py`、`login.py`、`probe.py` | 导出入口、登录态保存、页面探测 |
| 采集层 | `exporter/lib/*` | `env` / `browser` / `lock` / `download` / `human` / `logger` / `accounts` |
| 采集层 | `exporter/platforms/*` | 美团、饿了么、京东、企迈四个平台的页面操作实现 |
| 导入层 | `services/collector/importer.py` | 把 `data/export/` 下 CSV 导入 `unified.db` |

依赖方向（单向，避免回环）：

```
启动看板.bat → services/web/app.py
                 ├─→ services/store/store_rel.py → data/unified.db
                 ├─→ services/query → data/export/*.csv → web/data.js
                 └─→ 子进程 exporter/export.py、login.py
                              ├─→ config/platforms.py
                              ├─→ lib/env.py（须先于 playwright 导入）
                              ├─→ lib/{browser,human,lock,download,logger,accounts}.py
                              └─→ platforms/{meituan,eleme,jd,qimai}.py → playwright
services/collector/importer.py → data/export/*.csv → data/unified.db
```

---

## A. 取数采集链路（最长链路）

从一次页面点击，到看板数据刷新，跨越「前端 → 服务端 → 子进程 → 浏览器 → CSV → 数据库 → data.js → 前端」七个环节。

**数据流向**

```
浏览器点击采集
  → POST /api/collect
  → server.start_collect(payload)          建任务，写入 runtime/tasks.json
  → server._run_task(task_id)              取平台锁、组装参数
  → subprocess[sys.executable] export.py    cwd = exporter/，参数 --platform/--report/--start/--end
  → platforms/<平台>.py                    Playwright 持久化上下文打开商家后台
  → 逐报表导出 CSV                         落盘 data/downloads/<平台>/
  → services/collector/importer.py        读 data/export/ 与下载的 CSV，写入 data/unified.db
  → server.rebuild_dashboard()
  → query.rebuild(write=True)         重算并覆盖 dashboard/data.js
  → 前端 toast「看板已更新」（刷新页面查看）
```

**各环节要点**

| 环节 | 输入 | 输出 | 说明 |
|---|---|---|---|
| `POST /api/collect` | 平台、报表类型、起止日期 | 任务对象（`id`/`status`/`createdAt`） | 任务记录持久化在 `dashboard/.runtime/tasks.json` |
| `_run_task` | 任务参数 | 子进程退出码 + 日志摘要 | 用 `sys.executable` 起子进程，`cwd=exporter/`；平台级互斥锁避免并发开浏览器 |
| `export.py` | 命令行参数 | CSV | 先校验登录态，命中登录页直接失败并回写原因 |
| `platforms/*.py` | 已登录的浏览器上下文 | 报表文件 | 单平台失败不影响其他平台，结果按报表汇总为 success/partial/failed |
| `import_to_db.py` | CSV | `unified.db` 六张主表 | 导入前会备份 `unified.db` |
| `rebuild_dashboard()` | 数据库 + 下载目录 | `data.js` | 失败不影响采集主流程，仅回写提示 |

**失败语义**：任务状态区分 `success` / `partial` / `failed`；「导出未完成」「未检测到登录态」会作为 `message` 回写到任务里，前端在「取数日志」展示。

---

## B. 首屏渲染链路

**数据流向**

```
index.html
  → <script> 读 dashboard/data.js
  → window.DASHBOARD
  → 直接渲染首页 KPI / 图表
```

- **不经过任何接口**，所以首屏秒开。
- `data.js` 由 `services.query.rebuild(write=True)` 生成，文件头带自动生成声明与生成时间，禁止手工编辑。
- 首屏数据的新鲜度取决于最近一次采集/上传后是否触发过重建。

---

## C. 筛选查询链路

**数据流向**

```
前端 fetch('api/dashboard?platform=…&start=…&end=…')
  → server.Handler.do_GET          参数校验（日期格式、起止顺序）
  → query.query_dashboard(filters)
  → get_extract_cache()            进程内缓存；为空时走 fresh_extract()
      → scan_files()              扫描 exporter/downloads/ 与 data/raw/
      → read_table()              逐文件解析 CSV/XLSX 为「表头 + 行字典」
      → extract()                 按表头分类，抽成 store_days / orders / goods / reviews / scores / ads
      → build_filter_options()    生成门店、省市、操盘手等筛选项
      → 结果 pickle 到 dashboard/.cache/extract.pkl（签名 = 文件 size+mtime + unified.db size+mtime）
  → rebuild(write=False, filters) 按筛选条件聚合，不落盘
  → 返回 JSON
```

**要点**

- 缓存命中时只做「加载 + 聚合」；原始文件或门店映射表一变更，签名不匹配会自动重建。
- 缓存文件 255MB 左右，可随时删除，删除只影响下一次启动的重建耗时。
- 请求参数：`platform`、`store`、`start`、`end`、`province`、`city`、`operator`；多值用逗号连接。
- 前端对同一视图的并发请求做序号比对，只采纳最后一次响应。

---

## D. 关系维护链路

**数据流向**

```
前端维护页 → /api/store/* → dashboard/store_rel.py → data/unified.db
                                  ├─ dim_store_relation   门店信息表（统一编码 + M/E/J 门店 id）
                                  └─ fact_store_activity  门店活动配置表
商品映射 → products.load_product_mapping() → fact_product_mapping / dim_product
```

**要点**

- 门店关系表是「跨平台合并」的唯一依据：统一编码 + `M门店id` / `E门店id` / `J门店id`。
- 商品映射用于把平台商品名解析为标准产品名与栏目，解析结果在进程内按商品名缓存，映射表刷新时缓存随之失效。
- 该链路直接写库，不经过 `data.js`；但会影响下一次 `extract()` 的门店归属与商品归类结果。

---

## 数据资产清单

| 路径 | 内容 |
|---|---|
| `data/unified.db` | 六张主表 + 门店关系、门店活动、商品映射等维表 |
| `exporter/downloads/<平台>/` | 采集得到的原始 CSV |
| `导出数据/` | 人工整理/汇总后的 CSV，供 `import_to_db.py` 入库 |
| `dashboard/data.js` | 首屏静态数据（生成物） |
| `dashboard/.cache/extract.pkl` | 明细抽取缓存（生成物，可删） |
| `dashboard/.runtime/` | 任务、状态、调度计划 |
| `exporter/storage/` | 各平台登录态 profile |
| `exporter/.pw-browsers/` | 项目内置 Playwright 浏览器 |
