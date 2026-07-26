"""全球市场指数快报 —— 首页 LIVE 面板 / 顶栏 ticker 用。

复用 InsightSentry 同一把 token（option.config），拉一组固定指数的实时报价。
轻量内存缓存（60s），避免每次首页加载都打 API。代码均已 get_quotes 验过。
"""

import os
import time
import logging

import requests
from fastapi import APIRouter, HTTPException

from option import config

router = APIRouter(prefix="/api/market", tags=["Market"])
logger = logging.getLogger(__name__)

# (代码, 中文名, 短标) —— 顺序即展示顺序
INDICES = [
    ("SP:SPX", "标普500", "SPX"),
    ("NASDAQ:IXIC", "纳斯达克", "NDX"),
    ("BINANCE:BTCUSDT", "比特币", "BTC"),
    ("COMEX:GC1!", "黄金", "XAU"),
    ("ICEUS:DX1!", "美元指数", "DXY"),
]
# 板块 SPDR ETF（首页 fx-heat 热图用）—— (代码, 中文名, 短标)
SECTORS = [
    ("AMEX:XLK", "科技", "XLK"), ("AMEX:XLC", "通信", "XLC"), ("AMEX:XLY", "可选消费", "XLY"),
    ("AMEX:XLF", "金融", "XLF"), ("AMEX:XLI", "工业", "XLI"), ("AMEX:XLV", "医疗", "XLV"),
    ("AMEX:XLP", "必需消费", "XLP"), ("AMEX:XLE", "能源", "XLE"), ("AMEX:XLU", "公用", "XLU"),
    ("AMEX:XLRE", "地产", "XLRE"), ("AMEX:XLB", "材料", "XLB"),
]
_CACHE = {"at": 0.0, "data": None}
_SEC_CACHE = {"at": 0.0, "data": None}
# hero 面板指数报价不需要秒级新鲜；5 分钟缓存，封顶首页流量带来的 API 调用。
_TTL = int(os.getenv("MARKET_INDICES_TTL", "300"))


def _fetch() -> list[dict]:
    codes = ",".join(c for c, _, _ in INDICES)
    r = requests.get(f"{config.IS_BASE_URL}/symbols/quotes", params={"codes": codes},
                     headers={"Authorization": f"Bearer {config.IS_TOKEN}"},
                     timeout=config.REQUEST_TIMEOUT)
    r.raise_for_status()
    rows = r.json().get("data", [])
    by_code = {row.get("code"): row for row in rows}
    out = []
    for code, cn, short in INDICES:
        row = by_code.get(code) or {}
        last = row.get("last_price")
        out.append({
            "code": code, "name": cn, "short": short,
            "last": last,
            "change_pct": row.get("change_percent"),
        })
    return out


@router.get("/indices")
async def indices():
    """一组全球指数实时报价（60s 缓存）。"""
    now = time.time()
    if _CACHE["data"] and now - _CACHE["at"] < _TTL:
        return {"indices": _CACHE["data"], "cached": True}
    try:
        data = _fetch()
    except Exception as e:  # noqa: BLE001
        logger.warning("indices 拉取失败: %r", e)
        if _CACHE["data"]:
            return {"indices": _CACHE["data"], "stale": True}
        raise HTTPException(503, "指数报价暂不可用")
    _CACHE["at"], _CACHE["data"] = now, data
    return {"indices": data, "cached": False}


def _fetch_sectors() -> list[dict]:
    # InsightSentry get_quotes 单次上限 10 个代码，11 个板块须分批。
    by_code = {}
    all_codes = [c for c, _, _ in SECTORS]
    for i in range(0, len(all_codes), 10):
        chunk = ",".join(all_codes[i:i + 10])
        r = requests.get(f"{config.IS_BASE_URL}/symbols/quotes", params={"codes": chunk},
                         headers={"Authorization": f"Bearer {config.IS_TOKEN}"},
                         timeout=config.REQUEST_TIMEOUT)
        r.raise_for_status()
        for row in r.json().get("data", []):
            by_code[row.get("code")] = row
    out = []
    for code, cn, short in SECTORS:
        row = by_code.get(code) or {}
        out.append({"code": code, "name": cn, "short": short,
                    "last": row.get("last_price"), "change_pct": row.get("change_percent")})
    # 按涨跌幅降序（热图从最强到最弱）
    out.sort(key=lambda x: (x["change_pct"] is None, -(x["change_pct"] or 0)))
    return out


@router.get("/sectors")
async def sectors():
    """11 个 SPDR 板块 ETF 当日涨跌（5 分钟缓存），按涨跌幅降序。"""
    now = time.time()
    if _SEC_CACHE["data"] and now - _SEC_CACHE["at"] < _TTL:
        return {"sectors": _SEC_CACHE["data"], "cached": True}
    try:
        data = _fetch_sectors()
    except Exception as e:  # noqa: BLE001
        logger.warning("sectors 拉取失败: %r", e)
        if _SEC_CACHE["data"]:
            return {"sectors": _SEC_CACHE["data"], "stale": True}
        raise HTTPException(503, "板块报价暂不可用")
    _SEC_CACHE["at"], _SEC_CACHE["data"] = now, data
    return {"sectors": data, "cached": False}
