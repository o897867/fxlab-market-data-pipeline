"""
阈值校准 · calibrate.py

对现有 price_bars 逐日跑 z-score,统计不同 SIGMA_MULTIPLIER 下的日均触发数,
用真实分布定阈值(而非拍脑袋)。个股与大盘基准分开统计——两者 z 分布不同,
不该共用阈值。

用法:python calibrate.py            # 默认 watchlist
验收目标:选个股阈值使「日均触发 1~2 只」;大盘阈值卡在 |z| 的 p90 附近。
数据够长后(~250 交易日)重跑,精调不对称阈值。
"""
import statistics
from collections import defaultdict

import anomaly

import watchlist
STOCKS = watchlist.STOCKS
BENCH = watchlist.BENCH
THRESHOLDS = [1.5, 1.75, 2.0, 2.25, 2.5]


def z_series(conn, sym: str) -> dict:
    """{trade_date: z}。口径与 anomaly.detect() 完全一致(含 is_continuous 分流)。"""
    dd = anomaly.daily_bars(conn, sym)
    is_cont = sum(1 for d in dd if d["close_regular"] is None) > len(dd) * 0.05
    days = anomaly.enrich(dd, use_full_for_sigma=is_cont)
    out = {}
    for d in days:
        if d["ret_full"] is not None and d["sigma20"] is not None:
            se = max(d["sigma20"], anomaly.VOL_FLOOR)
            out[d["trade_date"]] = d["ret_full"] / se
    return out


def calibrate_stocks(conn):
    by_date = defaultdict(dict)
    for s in STOCKS:
        for dt, z in z_series(conn, s).items():
            by_date[dt][s] = z
    dates = sorted(by_date)
    n = len(dates)
    print(f"个股可算 z 的交易日: {n}  ({dates[0]} → {dates[-1]})  样本股票 {len(STOCKS)} 只\n")
    print("阈值   日均触发  触发日占比  触发日数/总  最忙一天")
    print("-" * 56)
    rows = []
    for thr in THRESHOLDS:
        counts = [sum(1 for z in by_date[dt].values() if abs(z) >= thr) for dt in dates]
        avg = statistics.mean(counts)
        trig_days = sum(1 for c in counts if c >= 1)
        rows.append((thr, avg))
        print(f"{thr:<6} {avg:>7.2f}   {trig_days/n*100:>6.1f}%   {trig_days:>3}/{n}      {max(counts)}")
    ok = [thr for thr, avg in rows if 1.0 <= avg <= 2.0]
    print(f"\n满足「日均 1~2 只」的阈值: {ok or '无(数据窗太短?)'}")


def calibrate_bench(conn):
    print("\n大盘基准 |z| 分布(单独定阈值):")
    for b in BENCH:
        zs = list(z_series(conn, b).values())
        if not zs:
            print(f"  {b}: 无样本"); continue
        absz = sorted(abs(z) for z in zs)
        pct = lambda q: absz[min(len(absz) - 1, int(len(absz) * q))]
        print(f"  {b}: n={len(zs)}  中位={statistics.median(absz):.2f}  "
              f"p90={pct(0.90):.2f}  p95={pct(0.95):.2f}  max={max(absz):.2f}")
        for thr in [1.5, 1.75, 2.0, 2.5]:
            hit = sum(1 for z in zs if abs(z) >= thr)
            print(f"       阈值 {thr}: {hit}/{len(zs)} 天 (日均 {hit/len(zs):.2f})")


if __name__ == "__main__":
    conn = anomaly.get_conn()
    try:
        calibrate_stocks(conn)
        calibrate_bench(conn)
    finally:
        conn.close()
