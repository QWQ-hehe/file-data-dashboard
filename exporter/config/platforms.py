# -*- coding: utf-8 -*-
"""三平台配置：登录地址、报表清单、持久化用户数据目录。
注意：login_url / 报表页 URL / 选择器 均为初始常见值，首次跑通后需按实际页面校正。
"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage"
DOWNLOAD_DIR = BASE_DIR / "downloads"
LOG_DIR = BASE_DIR / "logs"
SCREENSHOT_DIR = BASE_DIR / "logs" / "screenshots"

for _d in (STORAGE_DIR, DOWNLOAD_DIR, LOG_DIR, SCREENSHOT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# 每个平台的报表清单：key -> 展示名称。具体报表页 URL 和导出选择器在调试后补充。
REPORT_TYPES = {
    # 美团
    "orders": "订单明细",
    "business": "营业数据汇总",
    "goods": "商品数据",
    "review_traffic": "评价/流量数据",
    "effect_std": "效果数据-标准推广（营销平台）",
    "effect_uni": "效果数据-一站推广（营销平台）",
    "brand_std": "品牌数据-标准推广（营销平台）",
    "brand_uni": "品牌数据-一站推广（营销平台）",
    # 饿了么「数据中心 → 数据下载」
    "store": "门店下载",
    "review": "评价下载",
    "growth": "商家成长",
    "promo": "推广数据表",
    # 京东秒送
    "store_score": "店铺评分",
}

PLATFORMS = {
    "meituan": {
        "name": "美团外卖",
        "login_url": "https://e.waimai.meituan.com/",
        "home_url": "https://e.waimai.meituan.com/",
        # 登录成功判定：URL 不再停留在登录相关路径（命中任一即认为仍在登录页）
        "login_url_keywords": ["passport", "login", "signin"],
        "profile_dir": STORAGE_DIR / "meituan_profile",
        "reports": {k: {"name": v, "url": None} for k, v in REPORT_TYPES.items()},
    },
    "eleme": {
        "name": "饿了么",
        "login_url": "https://melody.shop.ele.me/",
        "home_url": "https://melody.shop.ele.me/",
        "login_url_keywords": ["passport", "login", "signin"],
        "profile_dir": STORAGE_DIR / "eleme_profile",
        "reports": {k: {"name": v, "url": None} for k, v in REPORT_TYPES.items()},
    },
    "jd": {
        "name": "京东秒送",
        "login_url": "https://store.jddj.com/login?view=cco",
        "home_url": "https://store.jddj.com/",
        "login_url_keywords": ["passport", "login", "signin"],
        "profile_dir": STORAGE_DIR / "jd_profile",
        # 实际支持的报表：business/orders/goods/review/store_score
        "reports": {
            "business": {"name": "门店日报", "url": None},
            "orders": {"name": "订单明细", "url": None},
            "goods": {"name": "商品数据", "url": None},
            "review": {"name": "评价明细", "url": None},
            "store_score": {"name": "店铺评分", "url": None},
        },
    },
    "qimai": {
        "name": "企迈",
        "login_url": "https://account.qmai.cn/login",
        "home_url": "https://console.qmai.cn/",
        "login_url_keywords": ["login", "passport", "signin"],
        "profile_dir": STORAGE_DIR / "qimai_profile",
        # 实际支持的报表：business(自助营业取数)/goods(自助商品取数)
        "reports": {
            "business": {"name": "自助营业取数", "url": None},
            "goods": {"name": "自助商品取数", "url": None},
        },
    },
}

# 仅用于登录/页面侦查的额外渠道：PLATFORMS 已包含所有可自动采集渠道。
ALL_CHANNELS = PLATFORMS.copy()
