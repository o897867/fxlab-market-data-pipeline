"""冻结 Layer 3 的输入(一次性,极少重跑)。

Layer 3 的用例是 `(固定输入, 期望触发状态)`。输入必须**冻住**,否则跑的是"今天的数据",
阈值没动结论也会飘(例:anomaly.daily_bars 只回看最近 90 个交易日,live 库再灌数据
2026-07-21 就滑出窗口,SMCI 用例会凭空变成"数据不足")。

冻两样:
  eval_fixture.db —— 从生产库切出 price_bars / rate_corridor / srf_operations /
                     liquidity_weekly 四张表(全量,合计 ~1.4 万行,几 MB)
  rrp_daily.json  —— RRPONTSYD 日频(FRED)。liquidity_push._rrp_daily 是唯一的
                     网络依赖,冻成 JSON 后 Layer 3 彻底离线。

    python -m eval.fixtures.build_fixtures            # 重建(会覆盖)
    python -m eval.fixtures.build_fixtures --check    # 只体检现有 fixture

⚠️ 重建 = 更换 Layer 3 的输入基准。断言里的数值(z、range_pct、bp、$B)也要一并复核。
"""
from __future__ import annotations

import os
import json
import shutil
import sqlite3
import argparse
from pathlib import Path

HERE = Path(__file__).parent
FIXTURE_DB = HERE / "eval_fixture.db"
RRP_JSON = HERE / "rrp_daily.json"

SRC_DB = os.getenv("DATABASE_PATH", str(HERE.parent.parent / "shopback_data.db"))

# 只切 Layer 3 断言真正读到的表。financial_news 不切(冲突检测用例走冻结输入,不查库)。
TABLES = ["price_bars", "rate_corridor", "srf_operations", "liquidity_weekly"]

# RRP 日频要覆盖到最早用例(2025-10-31)的 45 天回看之前
RRP_START = "2025-06-01"


def build_db() -> dict:
    if FIXTURE_DB.exists():
        FIXTURE_DB.unlink()
    src = sqlite3.connect(f"file:{SRC_DB}?mode=ro", uri=True)
    dst = sqlite3.connect(FIXTURE_DB)
    counts = {}
    try:
        for t in TABLES:
            ddl = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
            if not ddl:
                raise SystemExit(f"生产库缺表 {t}")
            dst.execute(ddl[0])
            rows = src.execute(f"SELECT * FROM {t}").fetchall()
            if rows:
                ph = ",".join("?" * len(rows[0]))
                dst.executemany(f"INSERT INTO {t} VALUES ({ph})", rows)
            counts[t] = len(rows)
        dst.commit()
        dst.execute("VACUUM")
    finally:
        src.close()
        dst.close()
    return counts


def build_rrp() -> int:
    """拉一次 FRED,冻成 JSON。之后 Layer 3 永不联网。"""
    import sys
    sys.path.insert(0, str(HERE.parent.parent))
    from dotenv import load_dotenv
    load_dotenv(HERE.parent.parent / ".env")
    import collect_liquidity

    series = collect_liquidity.fetch_series("RRPONTSYD", RRP_START)
    if not series:
        raise SystemExit("FRED 拉 RRPONTSYD 失败(检查 FRED_API_KEY)")
    payload = {
        "series_id": "RRPONTSYD",
        "unit": "十亿美元",
        "start": RRP_START,
        "source": "FRED(冻结快照,Layer 3 不联网)",
        "observations": dict(sorted(series.items())),
    }
    RRP_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(series)


def check() -> None:
    if not FIXTURE_DB.exists():
        raise SystemExit(f"缺 {FIXTURE_DB} —— 先跑 python -m eval.fixtures.build_fixtures")
    conn = sqlite3.connect(FIXTURE_DB)
    for t in TABLES:
        n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        print(f"  {t:<20} {n:>8} 行")
    conn.close()
    if not RRP_JSON.exists():
        raise SystemExit(f"缺 {RRP_JSON}")
    obs = json.loads(RRP_JSON.read_text(encoding="utf-8"))["observations"]
    print(f"  rrp_daily.json       {len(obs):>8} 个观测  {min(obs)} → {max(obs)}")
    print(f"  fixture 体积         {FIXTURE_DB.stat().st_size/1e6:.1f} MB")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只体检,不重建")
    ap.add_argument("--skip-rrp", action="store_true", help="不重拉 FRED(保留现有 rrp_daily.json)")
    a = ap.parse_args()
    if a.check:
        check()
    else:
        print(f"源库: {SRC_DB}")
        print("表:", build_db())
        if not a.skip_rrp:
            print("RRP 观测:", build_rrp())
        check()
        print("\n⚠️ 输入基准已更换 —— 复核 threshold_cases.json 里的数值断言")
