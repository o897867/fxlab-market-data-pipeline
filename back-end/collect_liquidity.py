"""
Fed 流动性 + 利率走廊采集 · collect_liquidity.py

一个 FRED key 覆盖 10 个 series + 纽约联储 keyless 端点拉 SRF 用量。落三张表:
  liquidity_weekly  周频对齐(每周三,WALCL 的日子),入库算好 net_liquidity
  rate_corridor     日频走廊,入库算好 sofr_vs_iorb_bp 与 effr_in_corridor
  srf_operations    NY Fed 回购/SRF 逐笔(任务书两表没它的位,单开一张,量趴地=平静)

三个必须处理的坑(全部在此归一,别在下游算错):
  坑一 单位不统一:WALCL/WTREGEN/WRBWFRBL 是**百万**,RRPONTSYD 是**十亿**。
       全部归一到**十亿美元**再入库。⚠️ 注意 WTREGEN(TGA)FRED 原单位是百万(非"十亿"),
       否则净流动性直接算成负几十万亿——量级($5-6T)是最好的对错判据。
  坑二 频率混合:WALCL/WTREGEN/WRBWFRBL 周频(周三),RRP 与走廊日频。净流动性主图
       对齐到 WALCL 的周三日;RRP(日频)取该周三当天值。走廊表保持日频。
  坑三 IORB 历史断层:2021-07 前是 IOER。这里只拉近年(backfill 2 年)故只用 IORB;
       要更长历史需拼 IOER+IORB(本模块不做)。

用法:
  python collect_liquidity.py backfill    # 拉 2 年
  python collect_liquidity.py             # incremental,最近 ~2 周(带修订,INSERT OR REPLACE 幂等)
"""
from __future__ import annotations

import os
import sys
import sqlite3
from datetime import date, timedelta, datetime, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"
NYFED_URL = "https://markets.newyorkfed.org/api/rp/repo/all/results/last/{n}.json"
DB_PATH = os.getenv("DATABASE_PATH", "/root/shopback/ShopBack_PP/back-end/shopback_data.db")
TIMEOUT = 30

# 归一到十亿美元:百万→十亿 ÷1000。
_M2B = 1 / 1000.0
# series → col。周频存量四把(RRP 虽日频,但净流动性要它,按周三取值)。
_WEEKLY_MILLIONS = {"WALCL": "walcl", "WTREGEN": "tga", "WRBWFRBL": "reserves"}  # 百万→十亿
_RRP_SERIES = "RRPONTSYD"                                                        # 已是十亿(日频)
# 走廊六把(全 %，日频)
_CORRIDOR = {
    "DFEDTARU": "target_upper", "DFEDTARL": "target_lower",
    "EFFR": "effr", "SOFR": "sofr", "IORB": "iorb", "RRPONTSYAWARD": "rrp_rate",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fred_key() -> str:
    k = os.getenv("FRED_API_KEY")
    if not k:
        raise RuntimeError("FRED_API_KEY 未设置(应在 back-end/.env)")
    return k


def fetch_series(series_id: str, start: str) -> dict[str, float]:
    """{ 'YYYY-MM-DD': value }，跳过缺测('.')。节假日缺值不报错。"""
    r = requests.get(FRED_BASE, params={
        "series_id": series_id, "api_key": _fred_key(), "file_type": "json",
        "observation_start": start, "sort_order": "asc"}, timeout=TIMEOUT)
    r.raise_for_status()
    out = {}
    for o in r.json().get("observations", []):
        v = o.get("value")
        if v in (None, ".", ""):
            continue
        out[o["date"]] = float(v)
    return out


def _nearest(dmap: dict, target: str, back_days: int = 6) -> float | None:
    """取 target 当天值;缺则取之前最近 back_days 天内的(周三对日频/周频错位的稳健兜底)。"""
    if target in dmap:
        return dmap[target]
    d = date.fromisoformat(target)
    for i in range(1, back_days + 1):
        k = (d - timedelta(days=i)).isoformat()
        if k in dmap:
            return dmap[k]
    return None


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS liquidity_weekly (
            week_date     TEXT PRIMARY KEY,   -- 对齐到周三(WALCL 的日子)
            walcl         REAL,               -- 十亿$
            rrp           REAL,               -- 十亿$
            tga           REAL,               -- 十亿$
            reserves      REAL,               -- 十亿$
            net_liquidity REAL,               -- walcl - tga - rrp,入库算好
            fetched_at    TEXT
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rate_corridor (
            obs_date         TEXT PRIMARY KEY,
            target_upper     REAL, target_lower REAL,
            effr REAL, sofr REAL, iorb REAL, rrp_rate REAL,
            sofr_vs_iorb_bp  REAL,             -- (SOFR-IORB)*100,回购缺钱早期信号
            effr_in_corridor REAL,             -- EFFR 在[下限,上限]内相对位置 0-1
            fetched_at       TEXT
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS srf_operations (
            operation_id   TEXT PRIMARY KEY,
            op_date        TEXT,
            op_type        TEXT,
            term           TEXT,
            total_accepted REAL,               -- 十亿$
            fetched_at     TEXT
        )""")
    conn.commit()


def collect_weekly(conn: sqlite3.Connection, start: str) -> int:
    walcl = fetch_series("WALCL", start)
    tga = fetch_series("WTREGEN", start)
    res = fetch_series("WRBWFRBL", start)
    rrp = fetch_series(_RRP_SERIES, start)      # 日频,十亿
    now = _now()
    n = 0
    for wd, wv in sorted(walcl.items()):
        walcl_b = wv * _M2B
        tga_v = _nearest(tga, wd)               # 周频,百万
        res_v = _nearest(res, wd)               # 周频,百万
        rrp_b = _nearest(rrp, wd)               # 日频,已十亿
        tga_b = tga_v * _M2B if tga_v is not None else None
        res_b = res_v * _M2B if res_v is not None else None
        # 净流动性只在 walcl+tga+rrp 齐时才算(缺一置 NULL,不硬凑)
        net = (walcl_b - tga_b - rrp_b) if (tga_b is not None and rrp_b is not None) else None
        conn.execute(
            "INSERT OR REPLACE INTO liquidity_weekly "
            "(week_date, walcl, rrp, tga, reserves, net_liquidity, fetched_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (wd, round(walcl_b, 3), round(rrp_b, 3) if rrp_b is not None else None,
             round(tga_b, 3) if tga_b is not None else None,
             round(res_b, 3) if res_b is not None else None,
             round(net, 3) if net is not None else None, now))
        n += 1
    conn.commit()
    return n


def collect_corridor(conn: sqlite3.Connection, start: str) -> int:
    data = {sid: fetch_series(sid, start) for sid in _CORRIDOR}
    dates = sorted(set().union(*[set(d) for d in data.values()])) if data else []
    now = _now()
    for dt in dates:
        row = {col: data[sid].get(dt) for sid, col in _CORRIDOR.items()}
        sofr, iorb = row["sofr"], row["iorb"]
        row["sofr_vs_iorb_bp"] = round((sofr - iorb) * 100, 1) if (sofr is not None and iorb is not None) else None
        up, lo, effr = row["target_upper"], row["target_lower"], row["effr"]
        row["effr_in_corridor"] = (round((effr - lo) / (up - lo), 3)
                                   if (None not in (effr, up, lo) and up != lo) else None)
        conn.execute(
            "INSERT OR REPLACE INTO rate_corridor "
            "(obs_date, target_upper, target_lower, effr, sofr, iorb, rrp_rate, "
            " sofr_vs_iorb_bp, effr_in_corridor, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (dt, row["target_upper"], row["target_lower"], row["effr"], row["sofr"],
             row["iorb"], row["rrp_rate"], row["sofr_vs_iorb_bp"], row["effr_in_corridor"], now))
    conn.commit()
    return len(dates)


def collect_srf(conn: sqlite3.Connection, n_ops: int) -> int:
    r = requests.get(NYFED_URL.format(n=n_ops), timeout=TIMEOUT)
    r.raise_for_status()
    ops = r.json().get("repo", {}).get("operations", [])
    now = _now()
    for o in ops:
        acc = o.get("totalAmtAccepted")
        conn.execute(
            "INSERT OR REPLACE INTO srf_operations "
            "(operation_id, op_date, op_type, term, total_accepted, fetched_at) VALUES (?,?,?,?,?,?)",
            (str(o.get("operationId")), o.get("operationDate"), o.get("operationType"),
             o.get("term"), (acc / 1e9) if isinstance(acc, (int, float)) else None, now))
    conn.commit()
    return len(ops)


def collect(mode: str = "incremental") -> dict:
    today = date.today()
    if mode == "backfill":
        start = (today - timedelta(days=730)).isoformat()
        n_ops = 500
    else:
        start = (today - timedelta(days=16)).isoformat()   # ~2 周,含修订
        n_ops = 20
    conn = sqlite3.connect(DB_PATH)
    try:
        init_db(conn)
        w = collect_weekly(conn, start)
        c = collect_corridor(conn, start)
        s = collect_srf(conn, n_ops)
    finally:
        conn.close()
    return {"mode": mode, "since": start, "weekly": w, "corridor": c, "srf": s}


def main():
    mode = "backfill" if (len(sys.argv) > 1 and sys.argv[1] == "backfill") else "incremental"
    r = collect(mode)
    print(f"[collect_liquidity] {r['mode']} since {r['since']}: "
          f"weekly {r['weekly']} · corridor {r['corridor']} · srf {r['srf']}")


if __name__ == "__main__":
    main()
