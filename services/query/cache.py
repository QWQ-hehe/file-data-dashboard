# -*- coding: utf-8 -*-
"""职责：缓存读写与失效判断。

边界：不含业务口径逻辑，不理解指标含义。
依赖：无内部依赖（旁路）。
"""
import hashlib
import pickle

from services.shared.paths import DB_PATH, DASHBOARD_DIR

CACHE_DIR = DASHBOARD_DIR / ".cache"
EXTRACT_CACHE_FILE = CACHE_DIR / "extract.pkl"
CACHE_VERSION = 1


def extract_signature(files):
    """原始文件与门店映射库都参与签名，任一变化都会让缓存失效。"""
    parts = [CACHE_VERSION]
    for f, _, _ in files:
        st = f.stat()
        parts.append((str(f), st.st_size, int(st.st_mtime)))
    if DB_PATH.exists():
        st = DB_PATH.stat()
        parts.append(("db", st.st_size, int(st.st_mtime)))
    return hashlib.md5(repr(parts).encode("utf-8")).hexdigest()


def load_extract_cache(sig):
    try:
        with open(EXTRACT_CACHE_FILE, "rb") as fh:
            payload = pickle.load(fh)
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("sig") != sig:
        return None
    return payload.get("extracted"), payload.get("options")


def save_extract_cache(sig, extracted, options):
    try:
        CACHE_DIR.mkdir(exist_ok=True)
        tmp = EXTRACT_CACHE_FILE.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            pickle.dump({"sig": sig, "extracted": extracted, "options": options},
                        fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(EXTRACT_CACHE_FILE)
    except Exception:
        pass
