#!/usr/bin/env python3
"""collect_price.py — 从 InsightSentry 拉小时线 OHLCV 入库 price_bars。

数据源：InsightSentry REST 系列端点（仓库既用的 v3，非需求里写的 v2；v2 已废弃）：
    GET https://api.insightsentry.com/v3/symbols/{EXCHANGE%3ASYMBOL}/series
    参数：bar_type=hour, bar_interval=1, extended=true（含盘前盘后）, dp=<最近N根>

用法：
    python collect_price.py backfill       # 回填最近 90 天
    python collect_price.py incremental    # 只拉最近 2 天（跑 cron 用）
    python collect_price.py incremental --symbols NASDAQ:MU,NASDAQ:NVDA   # 覆盖 watchlist

幂等：price_bars 上 UNIQUE(symbol, ts, bar_type, bar_interval) + INSERT OR IGNORE，
      同一根 bar 重复拉取只写一次。
"""

from __future__ import annotations

import os
import sys
import time
import sqlite3
import argparse
import logging
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()  # 从 back-end/.env 读 INSIGHTSENTRY_TOKEN（token 不写回源码）

# ── 配置 ──────────────────────────────────────────────────────────────
IS_BASE_URL = "https://api.insightsentry.com/v3"
# 与仓库其它模块共用的 ultra key；只从环境变量读，不内联。
IS_TOKEN = os.getenv("INSIGHTSENTRY_TOKEN", "")

DB_PATH = os.getenv("DATABASE_PATH", "/root/shopback/ShopBack_PP/back-end/shopback_data.db")

# watchlist 集中在 watchlist.py（带前缀的全量代码，含 2 只基准期货）。加票改那里。
import watchlist as _wl
WATCHLIST = _wl.COLLECT

# 模式 → (回看天数, 请求 datapoints)。dp 取足量覆盖窗口，多余的用时间戳裁掉。
# 小时线含盘前盘后：股票 ~16 根/日，期货 ~23 根/日。
MODES = {
    "backfill":    {"days": 90, "dp": 3000},
    "incremental": {"days": 2,  "dp": 64},
}

RATE_LIMIT_SEC = 0.8  # Mega 档 80 rpm，保守 0.8s/请求
REQUEST_TIMEOUT = 30

ET = ZoneInfo("America/New_York")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("collect_price")


# ── DB schema ─────────────────────────────────────────────────────────
def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS price_bars (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol        TEXT    NOT NULL,   -- 剥交易所前缀、大写，如 MU / NQ1!
            ts            INTEGER NOT NULL,   -- bar 起始时间，UTC 秒
            trade_date    TEXT    NOT NULL,   -- 美东交易日 YYYY-MM-DD（DST 感知）
            session       TEXT    NOT NULL,   -- pre / regular / post / overnight
            open          REAL    NOT NULL,
            high          REAL    NOT NULL,
            low           REAL    NOT NULL,
            close         REAL    NOT NULL,
            volume        REAL    NOT NULL,
            bar_type      TEXT    NOT NULL DEFAULT 'hour',
            bar_interval  INTEGER NOT NULL DEFAULT 1,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(symbol, ts, bar_type, bar_interval)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_price_bars_sym_date ON price_bars(symbol, trade_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_price_bars_sym_ts   ON price_bars(symbol, ts)")
    conn.commit()


# ── 时间/会话推算 ─────────────────────────────────────────────────────
def et_trade_date_and_session(ts_utc: int) -> tuple[str, str]:
    """把 UTC 秒的 bar 起始时间换算成 (美东交易日, 会话)。

    用 zoneinfo 的 America/New_York 自动处理夏令时（EDT/EST 切换）。
    会话按美东挂钟时间划分（以 bar 起始时刻归类）：
        04:00–09:30 → pre        (盘前)
        09:30–16:00 → regular    (盘中)
        16:00–20:00 → post       (盘后)
        其余         → overnight  (期货隔夜时段)
    trade_date = 该 bar 的美东日历日。注意：期货隔夜（20:00 后）这里按
    日历日归属，未采用 CME 17:00 结算滚动；如需 CME 交易日口径，在此处对
    hour>=18 的 overnight bar +1 天即可。
    """
    dt_et = datetime.fromtimestamp(ts_utc, tz=timezone.utc).astimezone(ET)
    minutes = dt_et.hour * 60 + dt_et.minute
    if 4 * 60 <= minutes < 9 * 60 + 30:
        session = "pre"
    elif 9 * 60 + 30 <= minutes < 16 * 60:
        session = "regular"
    elif 16 * 60 <= minutes < 20 * 60:
        session = "post"
    else:
        session = "overnight"
    return dt_et.strftime("%Y-%m-%d"), session


def bare_symbol(code: str) -> str:
    """剥掉交易所前缀并大写：NASDAQ:MU → MU，CME_MINI:NQ1! → NQ1!"""
    return code.split(":")[-1].upper()


# ── 抓取 ──────────────────────────────────────────────────────────────
def fetch_series(code: str, dp: int) -> list[dict]:
    """拉一只票的小时线。返回原始 bar 列表（可能为空）。"""
    encoded = code.replace(":", "%3A")  # 只编码冒号，与仓库既有写法一致
    url = f"{IS_BASE_URL}/symbols/{encoded}/series"
    params = {
        "bar_type": "hour",
        "bar_interval": "1",
        "extended": "true",   # 含盘前盘后
        "dadj": "false",
        "badj": "true",       # 连续期货回接调整
        "dp": str(dp),
        "long_poll": "false",
    }
    headers = {"Authorization": f"Bearer {IS_TOKEN}", "Content-Type": "application/json"}
    resp = requests.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT)
    if resp.status_code != 200:
        logger.error(f"❌ {code} HTTP {resp.status_code}: {resp.text[:200]}")
        return []
    data = resp.json()
    if isinstance(data, list):
        return data
    return data.get("series", data.get("bars", [])) or []


def normalize_bar(bar: dict) -> tuple | None:
    """把原始 bar 归一化为待入库行；字段缺失/异常返回 None。"""
    t = bar.get("time", bar.get("timestamp", bar.get("t")))
    if t is None:
        return None
    ts = int(t) // 1000 if int(t) >= 10_000_000_000 else int(t)  # ms → s
    try:
        o = float(bar.get("open", bar.get("o")))
        h = float(bar.get("high", bar.get("h")))
        low = float(bar.get("low", bar.get("l")))
        c = float(bar.get("close", bar.get("c")))
        v = float(bar.get("volume", bar.get("v", 0)) or 0)
    except (TypeError, ValueError):
        return None
    trade_date, session = et_trade_date_and_session(ts)
    return (ts, trade_date, session, o, h, low, c, v)


# ── 主流程 ────────────────────────────────────────────────────────────
def collect(mode: str, symbols: list[str]) -> None:
    cfg = MODES[mode]
    dp = cfg["dp"]
    cutoff_ts = int(time.time()) - cfg["days"] * 86400

    conn = sqlite3.connect(DB_PATH)
    init_db(conn)

    logger.info(f"模式={mode} 回看={cfg['days']}天 dp={dp} 标的数={len(symbols)} → {DB_PATH}")
    grand_fetched = grand_new = 0

    for i, code in enumerate(symbols):
        sym = bare_symbol(code)
        try:
            bars = fetch_series(code, dp)
        except requests.RequestException as e:
            logger.error(f"❌ {sym} 请求异常: {e}")
            bars = []

        rows = []
        for bar in bars:
            norm = normalize_bar(bar)
            if norm is None:
                continue
            ts = norm[0]
            if ts < cutoff_ts:          # 裁掉超出回看窗口的旧 bar
                continue
            rows.append((sym, *norm, "hour", 1))

        before = conn.total_changes
        conn.executemany(
            """INSERT OR IGNORE INTO price_bars
               (symbol, ts, trade_date, session, open, high, low, close, volume, bar_type, bar_interval)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        conn.commit()
        new = conn.total_changes - before
        grand_fetched += len(rows)
        grand_new += new
        logger.info(f"📊 {sym:<6} 窗口内拉到 {len(rows):>4} 根，新入库 {new:>4} 根")

        if i < len(symbols) - 1:
            time.sleep(RATE_LIMIT_SEC)  # 限速

    conn.close()
    logger.info(f"✅ 完成：合计拉到 {grand_fetched} 根，新入库 {grand_new} 根")


def main():
    ap = argparse.ArgumentParser(description="拉 InsightSentry 小时线 OHLCV 入库 price_bars")
    ap.add_argument("mode", choices=list(MODES.keys()), help="backfill=回填90天 / incremental=最近2天")
    ap.add_argument("--symbols", help="逗号分隔覆盖 watchlist，如 NASDAQ:MU,NASDAQ:NVDA")
    args = ap.parse_args()

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else WATCHLIST
    if not symbols:
        logger.error("watchlist 为空"); sys.exit(1)
    collect(args.mode, symbols)


if __name__ == "__main__":
    main()
