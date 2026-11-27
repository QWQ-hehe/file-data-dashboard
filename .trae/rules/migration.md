# 项目规则 · 重构迁移约束

本文件约束「按 services/ 包结构重构」过程中的所有代码改动。与 `.trae/rules/constraints.md` 同时生效，冲突时以本文件为准。

适用范围：`services/`、`web/`、`启动看板.bat` 及项目内所有脚本的目录结构调整。

生效要求：后续**任何**代码修改、新增文件、搬迁文件，都必须先对照本文件的 5 条约束自检，不满足即视为未完成。

---

## 1. 全面废除 `sys.path.insert`，改为正常包导入

**必须**

- 项目内所有模块一律通过包路径导入，例如：

```python
from services.query import query_dashboard
from services.collector.config.platforms import DOWNLOAD_DIR, PLATFORMS
from services.collector.lib import env as pw_env
from services.shared.paths import ROOT, DB_PATH, DOWNLOAD_DIR
```

- 包目录必须有 `__init__.py`；对外只暴露稳定接口（如 `services/query/__init__.py` 暴露 `query_dashboard` / `rebuild`）。
- 脚本入口统一用模块方式运行：`python -m services.web.app`，不再依赖「脚本所在目录恰好能被 sys.path 命中」。

**禁止**

- 任何形式的 `sys.path.insert(...)` / `sys.path.append(...)`。
- 通过修改 `PYTHONPATH` 或 `cwd` 来「让 import 成功」.
- 保留「先 sys.path.insert 再 import」的兼容分支。

**原因**：当前 `server.py` 有三处 `sys.path.insert`（插 exporter 与 dashboard），是跨包隐式依赖的根源。迁入包结构后再保留，等于把旧耦合带进新目录。

**自检**：全局搜索 `sys.path`，命中即违规（仅 `lib/env.py` 内部若确有必要需单独说明并获得确认）。

---

## 2. 废止 `ROOT = BASE.parent`，所有路径统一从 `services/shared/paths.py` 推导

**必须**

- 新建 `services/shared/paths.py`，作为唯一的路径来源，集中定义：

```python
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]      # services/shared/paths.py → 项目根
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "unified.db"
RAW_DIR = DATA_DIR / "raw"
CACHE_DIR = DATA_DIR / "cache"
EXTRACT_CACHE_FILE = CACHE_DIR / "extract.pkl"
DOWNLOADS_DIR = ROOT / "downloads"
RUNTIME_DIR = ROOT / "runtime"
WEB_DIR = ROOT / "web"
PW_BROWSERS_DIR = ROOT / "assets" / "pw-browsers"
LOG_DIR = ROOT / "logs"
```

- 其他模块只能 `from services.shared.paths import ...`，不得自行推算项目根。

**禁止**

- `ROOT = BASE.parent`、`BASE.parent.parent`、`Path(__file__).parents[n]` 这类层级推算（`paths.py` 自身除外）。
- 在业务模块内写 `Path(__file__).resolve().parent / "..."` 来定位数据、缓存、日志、下载目录。
- 出现硬编码绝对路径（如 `C:\Users\...`）。

**原因**：`build_data.py` 现在靠 `BASE.parent` 找项目根，迁到 `services/query/` 后层级已变，推算必然指错；路径只有一处来源才能保证搬迁安全。

**自检**：全局搜索 `BASE.parent`、`parents[`、`__file__`，除 `services/shared/paths.py` 外命中即违规。

---

## 3. 迁移后必须清理旧的 `extract.pkl` 缓存

**必须**

- 目录结构变更（文件位置、抽取结构、字段增删）合并前，删除旧缓存 `dashboard/.cache/extract.pkl`（迁移后对应 `data/cache/extract.pkl`）。
- 若缓存签名机制升级，同步提升 `_CACHE_VERSION`，确保旧文件自动失效。
- 迁移验证时以「删除缓存后冷启动重建成功」为准，不以「缓存命中」为准。

**禁止**

- 直接搬运旧 `extract.pkl` 到新目录继续使用。
- 通过改动缓存文件名来「绕过」旧结构问题。

**原因**：缓存是 Python 对象序列化结果（约 255MB）。目录或拆分改变后旧对象结构与新代码不匹配，命中旧缓存会得到错位数据甚至静默报错。

**自检**：迁移完成后确认新缓存目录下无遗留文件，冷启动一次通过并生成新缓存。

---

## 4. `.pw-browsers` 路径随目录同步更新，且 `import lib.env` 必须早于 `import playwright`

**必须**

- `lib/env.py` 中的浏览器路径改为从 `services/shared/paths.py` 取 `PW_BROWSERS_DIR`，不再用自身相对层级推算。
- 任何使用 Playwright 的模块，导入顺序固定为：

```python
from services.collector.lib import env as pw_env   # 固定 PLAYWRIGHT_BROWSERS_PATH
from playwright.sync_api import sync_playwright
```

- 新增采集脚本同样遵守此顺序。

**禁止**

- 先 `from playwright... import ...` 再导入 `lib.env`。
- 手工设置 `PLAYWRIGHT_BROWSERS_PATH` 环境变量来绕过。

**原因**：顺序颠倒会让 Playwright 回落到用户目录，表现为「装了浏览器却报未安装」；路径不同步会导致浏览器目录找不到。换机必挂。

**自检**：检查每个 Python 文件前 40 行的 import 顺序；确认 `PW_BROWSERS_DIR` 指向的目录实际存在且有 `chromium-*`。

---

## 5. `启动看板.bat` 的 `cd` 路径与 `export.py` 的 `cwd` 必须同步改为新路径

**必须**

- `启动看板.bat` 保持 `cd /d "%~dp0"`，启动入口改为新路径（如 `python -m services.web.app` 或指向 `services\web\app.py`）。
- `pipeline.py` 中调用 `export.py` 的子进程 `cwd` 必须指向采集模块新目录（如 `str(COLLECTOR_DIR)`），且仍使用 `sys.executable`。
- `export.py`、`login.py`、`probe.py` 内部的相对目录引用（profile、downloads、logs）全部改为从 `services/shared/paths.py` 取。

**禁止**

- 保留指向旧 `dashboard\server.py`、`exporter\` 的路径。
- 用「先 cd 到旧目录再执行」的临时兼容方案。

**原因**：bat 与子进程 cwd 是两条独立的路径来源，只改其中一处会出现「服务起来了但采集写到了错误目录」的隐性故障。

**自检**：迁移后双击 bat，确认 8788 可访问；执行一次采集，确认文件落在新 `downloads/`、日志落在新 `logs/`、任务落在新 `runtime/`。

---

## 迁移交付前的统一自检清单

1. 全局无 `sys.path.insert`。
2. 全局无 `BASE.parent` / `parents[n]` 推算（`paths.py` 除外）。
3. 无硬编码绝对路径。
4. 旧 `extract.pkl` 已删除，冷启动重建成功。
5. `lib/env.py` 的浏览器路径取自 `paths.py`，且所有 Playwright 相关文件导入顺序正确。
6. `启动看板.bat` 与 `export.py` 子进程 `cwd` 均指向新路径。
7. 双击 `启动看板.bat` 能访问 `http://127.0.0.1:8788/`，首屏与筛选正常。
8. `ARCHITECTURE.md` 中的链路描述与实际目录一致。
