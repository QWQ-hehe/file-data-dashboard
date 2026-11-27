# 步骤 3 基线 · 查询层拆分

- 建立时间：2026-11-27 17:11
- 基线提交：`a8d45b6`（含 `fix(scheduler)`）
- 目标：`dashboard/build_data.py` 拆为 `services/query/`，验收标准是**行为等价**

## 一、快照

| 项 | 值 |
|---|---|
| 生成方式 | `python -c "from dashboard.build_data import rebuild; rebuild()"`（等价于 `POST /api/rebuild`） |
| 生成耗时 | 10.1 s（冷缓存已失效场景，含 pickle 重建） |
| 入库路径 | `docs/handoff/step3_baseline/data.before.js` |
| 本地副本 | `_backup/step3_baseline/data.before.js` |
| 大小 | 6,132,086 字节 |
| SHA256 | `DD35E346A4CDE1C3DA84442A62A4DA8680CA2FC5797FEC41D4250B9F280E5E1F` |

**为什么不能用 `dashboard/data.js` 本身当基线**：它是实时产物，调度自检或任何一次 `/api/rebuild` 都会覆盖；比对一律用上面的快照。

同时确认：本次新生成的 data.js 与仓库 HEAD 里的旧 `data.js` **并不相同**（旧快照 37 个源文件，新快照 40 个）。所以步骤 3 的“before”只能是本快照，不能是 git 里的 data.js。

## 二、KPI 基线（全量，默认筛选 `{}`）

| 指标 | 值 |
|---|---|
| GMV | 3,658,787.0700000003 |
| 订单数 | 231,646.0 |
| 门店数 `stores` | 5,226 |
| 活跃门店 `activeStores` | 845 |
| 客单价 `aov` | 15.794734508689984 |
| 数据区间 | 2026-11-10 ~ 2026-11-24 |
| 源文件数 | 40 |
| 统一编码 | 关联门店 73 / 命中 67 / 未匹配平台门店 5,159，matchRate 20.443% |

## 三、筛选基准（用于第 4、5 个 commit 的比对）

- 筛选条件：`{"platform": "meituan", "start": "2026-11-01", "end": "2026-11-27"}`（单平台 + 日期区间；门店/省/市/运营为空）
- 返回：GMV 1,499,027.1 / 订单 87,140 / 门店 2,219
- 说明：可用筛选键为 `platform / store / start / end / province / city / operator`，**没有 `date_type` 参数**；日/周切换由前端基于 `series` 完成
- 耗时（后端纯查询 `query_dashboard`，不含 HTTP 与前端渲染）：
  - 第 1 次 5.786 s（含缓存重建）→ 第 2 次 1.809 s → 第 3 次 1.833 s
  - **中位数 1.833 s**，以热请求为准
- 阈值（本次起执行）：拆分后中位数 **≤ 基线 × 110%，或绝对增量 < 500 ms**

## 四、11-26 数据核查（结论：不在基线里）

- 16:10 调度自检确实导出了 `services/collector/downloads/jd/jd_store_score_2026-11-26_2026-11-26_1795767045.csv`（48,256 字节）。
- 但 `build_data.py` 只扫描 `导出数据/`（人工归集目录），而导出文件先落在 `downloads/`，因此**该文件未进入看板口径**；快照中 `2026-11-26` 计数为 0，`range.end = 2026-11-24`。
- 判定：这是项目既有的「导出 → 人工归集 → 建库/看板」分工，不是本次重构造成的回归；基线保持生产口径不变。
- 若希望看板包含 11-26：把该 CSV 归集到 `导出数据/` 后重建，并作为**数据变更**单独提交，不要混进步骤 3 的等价性验收。

## 五、比对方法

```bash
python tools/diff_data_js.py docs/handoff/step3_baseline/data.before.js <after 快照>
```

- 忽略字段：文件头注释里的「生成时间」行、JSON 内 `generatedAt`
- 返回码：`0` 等价；`1` 有差异；`2` 无法解析
- 拆分后重新生成时，**先复制成 `_backup/step3_after/data.after.js` 再比**，不要直接比 `dashboard/data.js`

## 六、提交粒度（5 个 commit）

| # | 内容 | 比对 |
|---|---|---|
| 1 | 建 `services/query/` 骨架，`__init__.py` 只 re-export，各模块空文件 + 依赖方向注释 | 不跑（无逻辑搬移） |
| 2 | `scanner` + `extractor` 搬移，`build_data.py` 改为调用新模块 | 跑基线 |
| 3 | `stores / products / regions` 搬移 | 跑基线 |
| 4 | `aggregator + cache + writer` 搬移 | 跑基线 |
| 5 | 删 `build_data.py` 残留，确认无循环 import | 跑基线 + 筛选耗时 |

每个 commit 的 message 注明「步骤 3 第 N/5 步，行为等价，基线比对通过」，便于 `git bisect` 定位回归层。
