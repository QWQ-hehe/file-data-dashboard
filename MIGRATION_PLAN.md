# 重构迁移计划

本文件是「按 `services/` 包结构重构」的执行清单。规则依据见 `.trae/rules/migration.md`（冲突时以其为准）。

**执行方式**：一次只做一步，做完勾选验收项，再进入下一步。任一步验收不通过就停在原地，不回退到下一步。

---

## 0. 前置约定

| 项目 | 约定 |
|---|---|
| 当前结构 | `dashboard/`（前端+查询+关系维护）、`exporter/`（采集）、`import_to_db.py`、`data/`、`导出数据/` |
| 目标结构 | `services/{web,collector,query,maintenance,shared}`、`web/`、`data/`、`runtime/`、`downloads/` |
| 每步改动范围 | 只允许出现本步列出的文件变化；超出范围必须先在文档里补写理由 |
| 备份要求 | 每步开始前对 `dashboard/`、`exporter/`、`启动看板.bat` 做一次整目录复制备份 |
| 规则即时生效 | `migration.md` 的 5 条约束在本步新增/修改的代码上立即生效，不允许「先留兼容分支后面再改」 |

---

## 步骤 1 · 采集层归位

**目标**：把采集相关代码与入库脚本收拢为 `services/collector/` 一个包，其余不动。

**改动范围**

```
exporter/                     → services/collector/
  export.py, login.py, probe.py
  config/platforms.py
  lib/{env,browser,lock,download,human,logger,accounts}.py
  platforms/{meituan,eleme,jd,qimai}.py
import_to_db.py               → services/collector/importer.py        （统一编码修正常量的来源同步改为 paths.py）
新增 services/__init__.py
新增 services/collector/__init__.py
新增 services/shared/__init__.py
新增 services/shared/paths.py                                          （最小版：ROOT / DATA_DIR / DB_PATH / DOWNLOADS_DIR / LOG_DIR / PW_BROWSERS_DIR / PROFILES_DIR）
```

**执行要点**

1. 目录整体搬迁，**不改采集业务逻辑**。
2. 入口改为模块方式：`python -m services.collector.export --platform ... --report ...`；同步修改 `probe.py`、`login.py` 的 `sys.path.insert`。
3. `lib/env.py` 的浏览器路径改为 `from services.shared.paths import PW_BROWSERS_DIR`，并保持 `import lib.env` 早于 `import playwright`。
4. `importer.py` 的 `ROOT` 改为 `from services.shared.paths import ROOT`（不再 `os.path.dirname(__file__)`）。
5. 数据目录不动：`exporter/downloads`、`exporter/storage`、`exporter/logs`、`.pw-browsers` 先原地保留，只调整常量指向。

**验收标准**

- [x] `python -m services.collector.export --platform meituan --report orders --start <d1> --end <d2>` 成功产出一个 CSV
- [x] CSV 落在原有下载目录，文件名与改造前规则一致
- [x] `python -m services.collector.importer` 成功入库，`data/unified.db` 有新数据，日志无异常
- [x] 全局搜索 `sys.path`，`services/collector/` 下零命中
- [x] 全局搜索 `os.path.dirname(os.path.abspath(__file__))`，`importer.py` 零命中
- [x] 手工跑一次登录态校验（`login.py`）可正常拉起浏览器

**回滚点**：删除 `services/`，把备份的 `exporter/` 与 `import_to_db.py` 还原。

---

## 步骤 2 · 服务层拆分（web 只留路由）

**目标**：`dashboard/server.py`（1030 行）拆为「HTTP 路由」与「采集编排/调度」两块，`sys.path.insert` 全部清零。

**改动范围**

```
dashboard/server.py
  ├─ 任务编排（_run_task / start_collect / _update_task / open_login / compute_gaps / fill_gaps）
  │     → services/collector/pipeline.py
  ├─ 定时调度（schedule_worker / load_schedule / save_schedule / _next_run / schedule_progress）
  │     → services/collector/scheduler.py
  ├─ 状态与任务持久化（load_tasks / save_tasks / load_state / save_state / status）
  │     → services/collector/state_store.py
  └─ 路由与静态托管（Handler / do_GET / do_POST / _json / 参数校验）
        → services/web/app.py + services/web/router.py
新增 services/web/__init__.py
修改 启动看板.bat（入口改 `-m services.web.app`）
```

**执行要点**

1. 先抽 `state_store`（无业务依赖，最安全），再抽 `pipeline`，最后抽 `scheduler`。
2. 路由层只做：解析参数 → 调业务函数 → 序列化响应；**不得**在路由里读 `tasks.json` 或直接起子进程。
3. `runtime`、`cache` 等目录常量统一从 `services/shared/paths.py` 取；若本步引入 `runtime/` 之外的新常量，只允许新增不改旧值。
4. 全部改完后删除 `dashboard/server.py`，`启动看板.bat` 指向新入口并保留 `cd /d "%~dp0"`。
5. 本步不搬前端，`web` 层静态目录仍指向 `dashboard/`。

**验收标准**

- [x] `GET /api/status` 返回结构、字段、平台顺序与改造前完全一致（对比保存的基线 JSON）
- [x] `GET /api/tasks` 返回最近 30 条任务，字段一致
- [x] `POST /api/collect` 能建任务并跑完一次真实采集，任务状态正确回写
- [x] `GET /api/schedule`、`POST /api/pause`、`/api/auth`、`/api/gaps` 行为不变
- [x] 双击 `启动看板.bat` 能打开 `http://127.0.0.1:8788/`
- [x] 全局搜索 `sys.path`，全项目零命中
- [x] `dashboard/server.py` 已删除，无残留引用

**回滚点**：还原 `dashboard/server.py` 与 `启动看板.bat` 备份，删除 `services/web/`、`services/collector/{pipeline,scheduler,state_store}.py`。

---

## 步骤 3 · 查询层拆分（保持 `query_dashboard` 签名）

**目标**：`dashboard/build_data.py`（1847 行）拆为 `services/query/` 包，对外只暴露稳定接口。

**改动范围**

```
dashboard/build_data.py
  ├─ scan_files / read_table                    → services/query/scanner.py
  ├─ classify / 列识别 / num / parse_date       → services/query/extractor.py
  ├─ extract / store_identity / load_store_map  → services/query/stores.py + extractor.py
  ├─ resolve_product / classify_category        → services/query/products.py
  ├─ normalize_region                           → services/query/regions.py
  ├─ rebuild 聚合（KPI/序列/榜单/结构）          → services/query/aggregator.py
  ├─ pickle 缓存与签名                          → services/query/cache.py
  └─ data.js 写出                               → services/query/writer.py
新增 services/query/__init__.py（导出 query_dashboard / rebuild / fresh_extract）
删除 dashboard/.cache/extract.pkl
```

**执行要点**

1. 按「解析 → 抽取 → 聚合 → 输出」顺序逐个搬函数，**保留原函数名与签名**。
2. `services/query/__init__.py` 只 re-export `query_dashboard(filters)` 与 `rebuild(write, filters)`，其他模块不得直接从子模块 import 业务函数。
3. 所有数据与缓存路径改从 `services/shared/paths.py` 取（`EXTRACT_CACHE_FILE = CACHE_DIR / "extract.pkl"`）。
4. 搬迁完成后删除旧缓存文件，冷启动重建一次，确认新缓存生成位置正确。
5. 缓存签名所用的 `_CACHE_VERSION` 提升 1，避免旧结构被判为命中。

**验收标准**

- [ ] 迁移前保存一份 `data.js` 基线；迁移后重新生成，除文件头「生成时间」外内容完全一致（用 `tools/diff_data_js.py` 比对，忽略 `generatedAt`）
- [ ] `query_dashboard({})` 返回的 KPI 与基线一致：GMV 3,658,787.07 / 订单 231,646 / 门店 5,226
- [ ] 筛选查询耗时不超过基线 110%，或绝对增量 < 500ms（基线：`platform=meituan` + 日期区间，`query_dashboard` 热请求中位数 1.833s）
- [ ] `?platform=meituan` 与日期区间筛选返回记录数一致
- [ ] 旧 `dashboard/.cache/extract.pkl` 已删除，新 `data/cache/extract.pkl` 冷启动后生成
- [ ] `dashboard/build_data.py` 已删除，全项目无 `from build_data import` 残留
- [ ] `services/query/` 内无 `BASE.parent`、无 `sys.path`、无硬编码路径

**基线快照**：`docs/handoff/step3_baseline/data.before.js`（SHA256 `DD35E346…E5E1F`），详见 `docs/handoff/step3-baseline.md`。注意：快照为新生成版本（40 个源文件），与 git 里旧的 `data.js` 不同，**不能拿 HEAD 的 data.js 当基线**。

**提交粒度（5 个 commit，逐个跑基线比对）**

| # | 内容 | 比对 |
|---|---|---|
| 1 | 建 `services/query/` 骨架，`__init__.py` 只 re-export，各模块空文件 + 依赖方向注释 | 不跑（无逻辑搬移） |
| 2 | `scanner` + `extractor` 搬移，`build_data.py` 改为调用新模块 | 跑基线 |
| 3 | `stores / products / regions` 搬移 | 跑基线 |
| 4 | `aggregator + cache + writer` 搬移 | 跑基线 |
| 5 | 删 `build_data.py` 残留，确认无循环 import | 跑基线 + 筛选耗时 |

每个 commit 的 message 注明「步骤 3 第 N/5 步，行为等价，基线比对通过」，便于 `git bisect` 精确定位回归层。

**回滚点**：还原 `dashboard/build_data.py` 备份并删除 `services/query/`；缓存删除后冷启动会自动重建，无需额外恢复。

---

## 步骤 4 · 前端与数据目录分家

**目标**：代码目录与数据目录彻底分离，收口全部路径常量，完成规则 ⑤ 的终态。

**实际落位（与原计划的差异已标注）**

```
dashboard/index.html          → web/index.html
dashboard/data.js             → web/data.js            （与 index.html 同目录，<script src> 无需改）
dashboard/store_rel.py        → services/store/store_rel.py
dashboard/.runtime/*          → runtime/{tasks,state,schedule}.json
dashboard/.cache/*            → runtime/cache/extract.pkl
services/collector/downloads/* → data/downloads/
导出数据/*                     → data/export/
data/*.bak_*                  → data/backup/
services/collector/storage/*   → 原地保留（1.08GB 浏览器 profile，避免锁与登录态风险）
services/collector/{logs,.pw-browsers} → 原地保留（采集侧工具目录）
```

**执行要点**

1. 已跟踪文件一律 `git mv`（index.html、data.js、store_rel.py），Git 识别为 rename，`git blame` 历史连续。
2. 数据/运行时目录用 `Move-Item` 迁移（同分区秒级重命名），不进入版本控制，无历史问题。
3. `paths.py` 是唯一路径来源；`DASHBOARD_DIR` 已删除，不保留新旧两套常量。
4. 搬完后 `dashboard/` 目录整体消失，`__pycache__`、`.cache_test`、`debug.log`、`.screenshots` 已清理。

**验收标准**

- [x] 双击 `启动看板.bat`，`http://127.0.0.1:8788/` 首屏 KPI、图表正常渲染（index 200，206,791 字节）
- [x] 平台筛选、日期区间筛选正常（`platform=meituan` GMV 1,499,027.1；`platform+province=江苏` 930,411.84）
- [x] 执行一次采集：CSV 落 `data/downloads/meituan/`，任务落 `runtime/tasks.json`
- [x] 入库链路：`services.collector.importer` 读 `data/export/` 成功，8 张表行数与迁移前一致
- [x] `runtime/cache/extract.pkl` 位于新位置；删除后冷启动 33s 重建，二次 9.1s 命中
- [x] 全项目无 `BASE.parent`、无 `sys.path`、无硬编码绝对路径（`paths.py` 除外）
- [x] `dashboard/` 目录已不存在；全项目无 `dashboard.build_data` / `dashboard.store_rel` 引用
- [x] `ARCHITECTURE.md`、`MIGRATION_PLAN.md` 路径描述与实际一致
- [x] `data.js` 与步骤 3 基线比对 0 差异（两次 rebuild + 互比）

**回滚点**：还原第 4 步前的整项目备份（本步涉及数据搬迁，建议整目录快照）。

---

## 进度看板

| 步骤 | 状态 | 完成时间 | 备注 |
|---|---|---|---|
| 1 采集层归位 | ☑ 已完成 | 2026-11-27 | 采集 CSV 与入库行数逐表一致 |
| 2 服务层拆分 | ☑ 已完成 | 2026-11-27 | 4 个 GET 接口与基线一致，真实调度跑通 |
| 3 查询层拆分 | ☑ 已完成 | 2026-11-27 | 6 次 data.js 比对 0 差异，筛选耗时 1.44s |
| 4 前端与数据分家 | ☑ 已完成 | 2026-11-27 | web/data/runtime 落位，采集+入库全链路复测通过 |

## 变更记录

| 日期 | 步骤 | 变更摘要 | 验收结果 |
|---|---|---|---|
| 2026-11-27 | 1 | `exporter/` → `services/collector/`，`import_to_db.py` → `importer.py`，引入 `paths.py` | 8 张表行数与迁移前 0 差异 |
| 2026-11-27 | 2 | `server.py` 拆为 `services/web/{app,router}.py` + `collector/{pipeline,scheduler,state_store}.py` | 接口基线一致，定时任务真实下发成功 |
| 2026-11-27 | 3 | `build_data.py` 拆为 `services/query/` 七个模块，1525 行 → 删除 | 函数级指纹全等，data.js 0 差异 |
| 2026-11-27 | 4 | 前端迁 `web/`，数据迁 `data/`、`runtime/` | 首屏/筛选/导出/入库全部通过 |

## 冷启动演练记录（2026-11-27）

从远端全新 `git clone`（`bada451`）到无 `data/`、无 `runtime/`、无浏览器 profile 的目录验证：

| 检查项 | 结果 |
|---|---|
| 全模块导入（12 个包，含 export/login/importer） | 全部 OK，无隐式路径依赖 |
| 无数据启动服务（8788） | `/index.html` 200、`/api/status` 200、`/api/tasks`、`/api/schedule`、`/api/gaps`、`/api/dashboard`、`/api/store/list` 全部 200，无异常栈 |
| 空 `data/export/` 执行 importer | 友好提示并以 exit 1 退出，**数据库未改动**（mtime 不变、无新备份） |
| 双击 `启动看板.bat` | 正常拉起服务，浏览器可访问 |

演练发现并修复的上手障碍：

| 问题 | 修复 |
|---|---|
| 缺 `README.md` / `requirements.txt`，新机器无安装指引 | 补齐 README（安装/登录/采集/入库/启动/FAQ）与依赖清单（playwright、openpyxl） |
| `启动看板.bat` 硬编码本机 Conda 路径，换机即失败 | 改为 `.venv` → 本机 Conda → `PATH` 三级回退，并做可用性探测 |
| importer 在空目录先 DROP 全部表再报 `FileNotFoundError` | 导入前检查 CSV 是否存在，为空则直接返回；单文件缺失改为告警跳过 |
