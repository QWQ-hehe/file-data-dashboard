# 项目规则 · 关键设计约束

本文件是 AI 在本项目内改代码时必须遵守的硬性约束。违反任意一条都视为实现错误，必须修正后再交付。

适用范围：`dashboard/`、`exporter/`、`import_to_db.py` 及项目内所有脚本。

---

## 1. 子进程一律使用 `sys.executable`

**必须**

- 任何以子进程方式启动 Python 脚本的地方，解释器路径必须写成 `sys.executable`。

```python
subprocess.run([sys.executable, str(EXPORTER / "export.py"), "--platform", key,
                "--report", report, "--start", start, "--end", end],
               cwd=str(EXPORTER), capture_output=True, text=True)
```

**禁止**

- 硬编码解释器路径，例如 `D:\software\miniconda3\envs\exporter\python.exe`。
- 在代码里假设某个特定 conda 环境名。

**原因**：保证 `server.py` 与其派生的 `export.py`、`login.py` 始终运行在同一 Python 环境，不会出现「服务能跑、采集缺包」的半死状态。

**自检**：全局搜索 `python.exe`、`miniconda`、`conda`，命中即视为违规（`启动看板.bat` 中的解释器配置除外，它是唯一允许写死解释器的入口）。

---

## 2. 所有路径必须由 `BASE` / `ROOT` 推导

**必须**

```python
BASE = Path(__file__).resolve().parent      # 当前脚本所在目录
ROOT = BASE.parent                          # 项目根目录
```

其余路径一律基于这两个变量拼接，例如 `ROOT / "data" / "unified.db"`、`BASE / ".runtime"`。

**禁止**

- 出现 `C:\Users\...`、`C:\Users\沈健\Documents\Trae-CN\...` 之类的绝对路径。
- 使用 `os.getcwd()` 推导项目内路径（cwd 不可靠）。
- 用相对字符串 `"../data"` 直接拼路径。

**原因**：项目会被整体搬迁（历史上已从 `Documents\Trae-CN\` 迁到桌面），路径必须跟着脚本走。启动脚本也要用 `cd /d "%~dp0"` 切到自身目录。

**自检**：搜索 `C:\\`、`C:/`、`Trae-CN`，除注释与文档外命中即视为违规。

---

## 3. 统一编码口径：ID 精确匹配，未匹配不丢数据

**必须**

- 门店跨平台合并只使用 `dim_store_relation` 的「统一编码」以及 `M门店id` / `E门店id` / `J门店id` 做精确匹配。
- 平台门店 ID 统一先规范化（去空白、去掉 Excel 数值尾部的 `.0`）再比对。
- 未匹配上门店的数据必须保留，使用平台内独立键（如 `{platform}:{sid}`）落库/出数。

**禁止**

- 用门店名称模糊匹配、前缀匹配、相似度匹配去「猜」统一编码。
- 同一个平台门店 ID 命中多个统一编码时，擅自选一个；必须按「重复即不匹配」处理。
- 为了报表好看而丢弃未匹配记录。

**原因**：门店归属是全部经营指标的地基，猜测匹配会污染跨平台汇总，且错误难以回溯。

**自检**：新增任何门店关联逻辑时，确认三段语义都存在——精确命中、重复冲突、未匹配保留。

---

## 4. `lib/env.py` 必须在 `import playwright` 之前执行

**必须**

```python
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib.env  # 固定 PLAYWRIGHT_BROWSERS_PATH，必须早于 playwright

from playwright.sync_api import sync_playwright
```

- 所有直接或间接使用 Playwright 的脚本（`export.py`、`login.py`、`probe.py`、`platforms/*.py`）都要满足此顺序。
- 新增采集脚本时，同样先 `import lib.env`，再导入 Playwright。

**禁止**

- 先 `from playwright... import ...` 再导入 `lib.env`。
- 通过环境变量手工指定浏览器路径来「绕过」这条约束。

**原因**：`lib/env.py` 把 `PLAYWRIGHT_BROWSERS_PATH` 指向项目内的 `exporter/.pw-browsers`。导入顺序反了，Playwright 会回落到用户目录，表现为「本机明明装过浏览器却提示未安装」，且换机必挂。

**自检**：看脚本前 30 行的 import 顺序；`lib.env` 必须排在所有 Playwright 导入之前。

---

## 5. 生成物不得手工编辑，修改逻辑要去源头

**必须**

- 数据口径、指标计算、筛选逻辑的修改，一律改 `services/query/aggregator.py`，由它重新生成 `dashboard/data.js`。
- 采集范围、报表类型的修改，一律改 `exporter/config/platforms.py`。

**禁止**

- 直接编辑 `dashboard/data.js`（文件头已标注「自动生成，请勿手工编辑」）。
- 直接改 `dashboard/.cache/extract.pkl` 或 `dashboard/.runtime/*.json` 当作配置使用。

**原因**：这些是运行时产物，下次重建/调度会被覆盖，改动会静默丢失并制造「代码与数据不一致」的假象。

---

## 交付前自检清单

1. 无硬编码解释器路径（`sys.executable` 除外场景见规则 1）。
2. 无硬编码绝对路径，全部经 `BASE` / `ROOT` 推导。
3. 门店关联仍保持「精确匹配 + 冲突不猜 + 未匹配保留」。
4. 使用 Playwright 的脚本中 `import lib.env` 先于 `import playwright`。
5. 未直接编辑任何生成物（`data.js`、`extract.pkl`、`.runtime/*.json`）。
6. 改动后能从项目根目录直接启动：双击 `启动看板.bat` 能正常拉起服务并访问 `http://127.0.0.1:8788/`。
