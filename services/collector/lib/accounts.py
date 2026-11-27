# -*- coding: utf-8 -*-
"""读取各平台当前登录的账号/商户名称（只读名称，不保存密码与凭证）。

结果缓存在 storage/accounts.json，供看板「商家账号授权」卡片展示。
"""
import json
import re
import threading
import time

from services.collector.lib.logger import get_logger
from services.shared.paths import STORAGE_DIR

log = get_logger("accounts")

CACHE = STORAGE_DIR / "accounts.json"
_lock = threading.Lock()
_fetching = set()

# 明显不是账号的文案
SKIP = {"全部门店", "全部门店▾", "消息", "帮助", "设置", "商家首页", "首页", "退出",
        "账号", "子账号", "切换门店", "搜索", "品牌版", "新版指南"}


def load():
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(platform: str, name: str):
    name = (name or "").strip()
    if not name:
        return
    data = load()
    data[platform] = {"name": name, "at": time.strftime("%Y-%m-%d %H:%M")}
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def get(platform: str) -> str:
    item = load().get(platform) or {}
    return item.get("name", "")


def clear(platform: str):
    """断开授权时清除缓存的账号名，避免卡片仍显示旧账号。"""
    data = load()
    if data.pop(platform, None) is not None:
        CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


MEITUAN_JS = """() => {
  const out = [];
  document.querySelectorAll('body *').forEach(el => {
    if (el.children.length) return;
    const r = el.getBoundingClientRect();
    if (r.top < 0 || r.top > 45 || r.left < window.innerWidth * 0.68) return;
    const t = (el.innerText || '').trim();
    if (t && t.length <= 40) out.push(t);
  });
  return out;
}"""


def _pick_meituan(page):
    try:
        texts = page.evaluate(MEITUAN_JS)
    except Exception:
        return ""
    for t in texts:
        if t in SKIP:
            continue
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.\-]{2,39}", t):
            return t
    for t in texts:
        if t not in SKIP and 2 <= len(t) <= 20:
            return t
    return ""


def _pick_eleme(page):
    try:
        block = page.locator('[class*="accountWrap"]').first
        if block.count():
            lines = [x.strip() for x in block.inner_text().splitlines() if x.strip()]
            for x in reversed(lines):
                if x not in SKIP and x != "子账号":
                    return x
    except Exception:
        pass
    try:
        texts = page.evaluate(MEITUAN_JS)
        for t in texts:
            if t in SKIP:
                continue
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.\-]{2,39}", t) or 2 <= len(t) <= 20:
                return t
    except Exception:
        pass
    return ""


def _pick_jd(page):
    for sel in (".header-user-info", '[class*="user-info"]', '[class*="userInfo"]'):
        try:
            loc = page.locator(sel).first
            if loc.count():
                t = loc.inner_text().strip().splitlines()[0].strip()
                if t and t not in SKIP:
                    return t
        except Exception:
            continue
    return ""


PICKERS = {"meituan": _pick_meituan, "eleme": _pick_eleme, "jd": _pick_jd}


def fetch(platform: str, timeout: int = 120):
    """用已保存登录态打开后台首页，读取当前登录账号名；失败返回空字符串。"""
    from services.collector.config.platforms import PLATFORMS
    from services.collector.lib.browser import launch_persistent, safe_close
    from playwright.sync_api import sync_playwright

    picker = PICKERS.get(platform)
    pf = PLATFORMS.get(platform)
    if not picker or not pf:
        return ""
    name = ""
    with sync_playwright() as pw:
        ctx = launch_persistent(pw, pf["profile_dir"], True)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(pf["home_url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(7000)
            name = picker(page)
            log.info(f"{platform} 当前账号: {name or '未读取到'}")
        except Exception as e:
            log.warning(f"{platform} 读取账号失败: {str(e).splitlines()[0][:120]}")
        finally:
            safe_close(ctx)
    if name:
        save(platform, name)
    return name


def _worker(platform: str):
    try:
        fetch(platform)
    finally:
        with _lock:
            _fetching.discard(platform)


def ensure_async(platform: str):
    """缓存缺失时后台读取，避免阻塞看板接口。"""
    if get(platform):
        return
    with _lock:
        if platform in _fetching:
            return
        _fetching.add(platform)
    threading.Thread(target=_worker, args=(platform,), daemon=True,
                     name=f"acct-{platform}").start()
