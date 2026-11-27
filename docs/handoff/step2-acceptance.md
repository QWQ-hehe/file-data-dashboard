# 步骤 2 验收记录 · Web 层收口

- 日期：2026-11-27
- 基线提交：`e9e525d`（步骤 1 完成后）
- 范围：`dashboard/server.py` 拆为 Web 路由 + 采集编排，`server.py` 删除

## 一、改动文件

| 文件 | 说明 |
|---|---|
| `services/web/app.py`（新增） | 入口：HTTP 服务 + 后台调度线程 |
| `services/web/router.py`（新增） | 路由：参数解析 → 调业务 → 序列化 |
| `services/web/__init__.py`（新增） | 包标记 |
| `services/collector/state_store.py`（新增） | 任务/状态/计划 JSON 持久化，共享 `LOCK` |
| `services/collector/pipeline.py`（新增） | 采集编排、授权、清空、缺口核对、平台状态、上传检查 |
| `services/collector/scheduler.py`（新增） | 计划读写、到点下发、进度汇总、`view()/update_plan()` |
| `services/shared/paths.py` | 新增 `DASHBOARD_DIR / STATIC_DIR / RUNTIME_DIR`（只增不改） |
| `启动看板.bat` | 入口改 `python -m services.web.app` |
| `dashboard/server.py` | **删除**（原 1030 行） |

拆分后行数：`app.py` 27、`router.py` 202、`pipeline.py` 536、`scheduler.py` 185、`state_store.py` 41。

## 二、接口基线对比

基线目录：`_backup/step2_baseline/`（本地，已被 `.gitignore` 排除，不入库）

| 接口 | 结果 |
|---|---|
| `GET /api/tasks` | 完全一致 |
| `GET /api/schedule` | 完全一致 |
| `GET /api/status` | 1 处差异：`platforms[2].lastCollect` 14:49 → 16:10 |
| `GET /api/gaps` | 1 处差异：缺文件 72 → 71 条 |

差异根因（已用集合比对确认）：16:10 真实调度自检新增了 `jd/store_score/2026-11-26` 导出文件，因此缺口正好少这一条、jd 最近采集时间变为 16:10。**与代码行为无关。**

## 三、真实调用自检

| 场景 | 结果 |
|---|---|
| `source=local` 采集任务 | 任务 `success`，`/api/status` 能读到该任务（跨模块状态共享正常） |
| 后台调度下发（jd 计划设为当前分钟） | 20s 内自动建任务并跑完真实导出，`status=success`，进度面板 `store_score=已完成`，`lastRunAt=2026-11-27 16:10:35`，`lastError` 为空 |
| `POST /api/schedule` | 置 true → 读到 true → 还原 false |
| `POST /api/upload` | 归档到 `data/raw/jd/`，`rows=1`、`days=2026-11-20`，测试文件已清理 |
| `POST /api/rebuild` | `ok=true`，营收 3,658,787.07 / 231,646 单，口径不变 |
| `POST /api/pause` | true → false 可逆 |
| `POST /api/auth` | 未重复打开窗口；`open_login` 在步骤 1 已实测可拉起浏览器，路由仅透传参数 |
| `/api/clear`、`/api/reset`、`/api/gaps/fill` | 会清数据/起真实采集，按边界未执行，仅比对代码搬移 |

## 四、启动与结构检查

- 执行 `启动看板.bat`：`8788` 起服务，`/api/status` 200、`/index.html` 200（206,761 字节）、`/api/dashboard` 200（3.7 MB）
- `dashboard/server.py` 不存在，无代码引用（仅迁移说明性 docstring 提到）
- 全项目（排除 `_backup`、`__pycache__`）`sys.path` 命中 0
- `dashboard/data.js` 已还原到 HEAD（本次提交不含数据文件 diff）

## 五、步骤 3 基线约定（下次开工必读）

1. 开工前先跑一次 `POST /api/rebuild`，把此时的 `dashboard/data.js` 另存为步骤 3 基线（**必须新生成**：16:10 自检新增了 jd 11-26 数据，当前 HEAD 里的 data.js 不含它）。
2. 比对规则：忽略文件头生成时间行，其余逐字节比对。
3. KPI 基线：营收 3,658,787.07 / 订单 231,646 / 统一编码 67 家 / 待匹配 5,159 个平台门店。
4. 筛选耗时：同一查询冷/热各测一次，浮动 ±30% 以内视为不变。

## 六、随本次一并处理的历史问题：schedule.json 损坏

- **现象**：`dashboard/.runtime/schedule.json` 末尾多一个 `}`（1147 字节），`json.load` 抛 `Extra data`，`load_schedule()` 捕获异常后静默回退默认计划 —— 此前保存的采集计划从未生效。
- **根因**：非程序写出，判断为历史上手工编辑/追加时残留的多余闭合括号。
- **修法**：用 `scheduler._default_schedule()` 重新生成合法 JSON（4 平台、全部 `enabled=false`）。
- **为何不单独提交 `fix(schedule)`**：该文件位于 `dashboard/.runtime/`，被 `.gitignore` 排除，属于运行时数据，无法入库；故仅在提交说明中记录。

## 七、回滚

```bash
git checkout e9e525d -- dashboard/server.py services/shared/paths.py 启动看板.bat
rm -rf services/web services/collector/pipeline.py services/collector/scheduler.py services/collector/state_store.py
```
