# 外卖运营看板

本地运行的运营数据看板：采集美团/饿了么/京东秒送/企迈的导出表，入库到 SQLite，前端只读展示。
无后端服务依赖，双击 bat 即可在本机启动。

## 目录结构

```
web/                      前端静态页（index.html + 生成的 data.js）
services/
  collector/              链路 A：采集（浏览器自动化、下载、入库 importer）
  query/                  链路 C：扫描/抽取/维度/聚合/缓存/写出
  store/                  链路 D：门店与商品关系维护
  web/                    路由与服务入口（app.py / router.py）
  shared/paths.py         全项目唯一路径来源
data/                     业务数据（不入库）：unified.db、raw/、export/、downloads/
runtime/                  运行时状态（不入库）：任务/计划/状态 JSON、cache/extract.pkl
```

## 环境要求

- Python 3.9+
- 依赖：`pip install -r requirements.txt`
- 浏览器内核（首次）：
  ```bat
  set PLAYWRIGHT_BROWSERS_PATH=%~dp0services\collector\.pw-browsers
  python -m playwright install chromium
  ```

`启动看板.bat` 会依次尝试 `.venv\Scripts\python.exe` → 本机 Conda 环境 → `PATH` 中的 `python`。

## 首次使用

1. **登录各平台**（弹出浏览器，扫码/账密登录，登录态写入 `services/collector/storage/`）
   ```bat
   python -m services.collector.login
   ```
2. **采集**（示例：美团订单）
   ```bat
   python -m services.collector.export --platform meituan --report orders --start 2026-11-20 --end 2026-11-20
   ```
   CSV 落在 `data/downloads/<平台>/`。
3. **归集并入库**：把 CSV 复制到 `data/export/`，然后
   ```bat
   python -m services.collector.importer
   ```
   会重建 8 张表并写入 `data/unified.db`；若目录内没有 CSV，会提示并跳过，**不会改动数据库**。
4. **启动看板**：双击 `启动看板.bat`，浏览器打开 `http://127.0.0.1:8788/`。

## 常用命令

| 用途 | 命令 |
|---|---|
| 只重算看板数据 | `python -c "from services.query import rebuild; rebuild()"` |
| 启动服务（指定端口） | `python -m services.web.app --port 8788` |
| 查看采集日志 | `services/collector/logs/export.log` |

## 数据与安全

`data/`、`runtime/`、`services/collector/storage/`、`.pw-browsers/` 均被 `.gitignore` 排除，
不会进入版本库；仓库内不含业务数据、账号信息与浏览器登录态。

## 常见问题

- **首屏空白/全 0**：正常现象，说明 `data/export/` 还没有数据，按上面第 3 步入库即可。
- **导出报浏览器缺失**：按“浏览器内核（首次）”步骤安装，注意先设置 `PLAYWRIGHT_BROWSERS_PATH`。
- **端口被占用**：bat 会自动复用已启动的实例；如需换端口，用 `python -m services.web.app --port 8790`。
