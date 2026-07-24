"""
异动检测 · anomaly.py

五件套:日聚合 → 涨跌幅 → 20日波动率基准 → 异动判定 → 时段下钻

四个关键设计决策(别改,改了会漏检):

1. 涨跌幅用「含盘后的当日最后一根 close」,不是 regular 收盘。
   理由:SMCI 2026-07-21 盘后 range 30.21%,regular 仅 4.42%。
   只算 regular 会把这次异动推迟一天检测到,且时段归因会误判成"盘前"。

2. 个股(有稀薄盘后时段)的 σ 基准用「regular-only 日收益率」的标准差。
   理由:盘后成交稀薄、波动天然大,含盘后算 σ 会抬高基准,
   反而让真异动检测不出来。判定口径宽、基准口径窄,这个不对称是有意的。

3. 连续交易品种(期货 / FX / 加密)的 σ 用 close_full 口径。
   判定:regular 段缺失 > 5% 的交易日 → is_continuous=True(见 detect())。
   理由:决策 2 的「σ 用 regular-only」是针对「有稀薄盘后时段」这个特征的
   处理,不是普适规则。NQ1! 23h 连续交易、隔夜有真实成交量和价格发现,
   不存在稀薄失真,套用 regular-only 反而因 14/78 天无 regular 段导致样本
   不足、σ 恒为 None。
   注意:ret_full 不受影响,期货与个股的收益率仍是同口径相减,
   excess_return 的 beta 剥离逻辑不变。

4. σ 窗口不含当日:[i-VOL_WINDOW : i]。
   理由:含当日会让大涨自己抬高自己的基准、压低 z,是漏检方向的错误
   (比误报危险)。实测 SMCI 2026-07-21:含当日 σ=4.20% z=6.83,
   剔除后 σ=3.78% z=7.57。

阈值(已校准,45 天真实分布,见 calibrate.py):
   个股 SIGMA_MULTIPLIER=1.5(日均触发 ~1.02 只);大盘 BENCHMARK_SIGMA=1.75
   (卡 |z| p90)。detect() 按 is_continuous 分流选阈值。
TODO(大盘阈值精调):NQ1! z 分布呈下行不对称 [−4.82, +1.98](波动率与收益率
   负相关是股指普遍特征),且 2026-06-05 的 z=−4.82 单点对 σ 贡献过大、基准尚不稳。
   等 backfill 到 ~250 天,重跑 calibrate.py,考虑给大盘上下不对称阈值(跌方向更宽)。

红线:本模块只做「是否异常 + 异常在何时」的客观判定,
      不产生方向判断、不产生任何操作建议。
"""
import os
import sqlite3
import statistics
from pathlib import Path
from datetime import datetime, timezone

# 与 collect_price.py / 全站一致:小时线灌进 shopback_data.db 的 price_bars 表。
DB_PATH = os.getenv("DATABASE_PATH", str(Path(__file__).parent / "shopback_data.db"))

# 异动判定:|涨跌幅| > N × 20日波动率。阈值校准自 45 天真实 z 分布(见 calibrate.py)。
SIGMA_MULTIPLIER = 1.5    # 个股:日均触发 ~1.02 只(满足 1~2 只/日的验收目标)
BENCHMARK_SIGMA = 1.75    # 连续品种/大盘:卡 |z| p90,~每 10 交易日一次系统性行情
VOL_WINDOW = 20          # 波动率回看窗口(交易日)
MIN_VOL_SAMPLES = 15     # 少于这个样本数不判定,避免数据不足时误报
VOL_FLOOR = 0.005        # σ 下限 0.5%,防止低波动期除数过小导致虚假异动

# 大盘基准:用于剥离 beta,区分个股 alpha 和大盘整体movement
BENCHMARK = "NQ1!"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------- 1. 日聚合
def daily_bars(conn, symbol, limit_days=90):
    """
    小时线 → 日级 OHLC。同时给出两个口径的收盘价:
      close_full    : 当日最后一根 bar 的 close(含 post/overnight)← 判定用
      close_regular : regular 段最后一根 bar 的 close              ← 基准用
    """
    rows = conn.execute("""
        WITH ranked AS (
            SELECT
                symbol, trade_date, session, ts, open, high, low, close, volume,
                ROW_NUMBER() OVER (PARTITION BY symbol, trade_date ORDER BY ts)      AS rn_first,
                ROW_NUMBER() OVER (PARTITION BY symbol, trade_date ORDER BY ts DESC) AS rn_last,
                ROW_NUMBER() OVER (
                    PARTITION BY symbol, trade_date,
                                 CASE WHEN session='regular' THEN 1 ELSE 0 END
                    ORDER BY ts DESC
                ) AS rn_last_in_grp
            FROM price_bars
            WHERE symbol = ?
        )
        SELECT
            trade_date,
            MAX(CASE WHEN rn_first = 1 THEN open END)  AS open_full,
            MAX(high)                                  AS high,
            MIN(low)                                   AS low,
            MAX(CASE WHEN rn_last  = 1 THEN close END) AS close_full,
            MAX(CASE WHEN session='regular' AND rn_last_in_grp = 1
                     THEN close END)                   AS close_regular,
            SUM(volume)                                AS volume,
            COUNT(*)                                   AS bars
        FROM ranked
        GROUP BY trade_date
        ORDER BY trade_date DESC
        LIMIT ?
    """, (symbol, limit_days)).fetchall()

    # 转成时间正序,方便算收益率
    return [dict(r) for r in rows][::-1]


# ------------------------------------------------- 2. 涨跌幅 + 3. 波动率基准
def _returns(series):
    """相邻收盘价 → 简单收益率序列。None 值跳过。"""
    out = []
    for prev, cur in zip(series, series[1:]):
        if prev and cur and prev > 0:
            out.append((cur - prev) / prev)
    return out


def enrich(days, use_full_for_sigma=False):
    """给每个交易日补上:两种口径涨跌幅 + 滚动 20 日 σ。

    σ 的收益率基准:
      - 个股(有稀薄盘后时段)→ regular-only,避免盘后失真抬高基准。
      - 连续交易品种(期货/外汇等,无稀薄盘后)→ close_full,与其 ret_full
        同口径,分子分母一致;由 use_full_for_sigma 控制(见 detect())。
    窗口用 [i-VOL_WINDOW : i],**不含当日**,避免当日自身波动污染基准。
    """
    closes_full = [d["close_full"] for d in days]
    closes_reg = [d["close_regular"] for d in days]
    basis = closes_full if use_full_for_sigma else closes_reg

    for i, d in enumerate(days):
        # 涨跌幅:含盘后口径(判定用)——期货/个股都用这个,保证 excess_return 同口径相减
        d["ret_full"] = None
        if i > 0 and closes_full[i - 1] and closes_full[i]:
            d["ret_full"] = (closes_full[i] - closes_full[i - 1]) / closes_full[i - 1]

        # 涨跌幅:regular 口径(对照用,给 agent 看差异)
        d["ret_regular"] = None
        if i > 0 and closes_reg[i - 1] and closes_reg[i]:
            d["ret_regular"] = (closes_reg[i] - closes_reg[i - 1]) / closes_reg[i - 1]

        # 20日波动率基准:窗口不含当日(切片到 i,取 ≤20 个 close → ≤19 个当日之前的收益率)
        window = basis[max(0, i - VOL_WINDOW):i]
        rets = _returns(window)
        d["sigma20"] = statistics.stdev(rets) if len(rets) >= MIN_VOL_SAMPLES else None

    return days


# ------------------------------------------------------------- 4. 异动判定
def detect(symbol, target_date=None, conn=None):
    """
    判定某只票某个交易日是否异动。
    返回 dict;若数据不足或无该日,返回 None。
    """
    own = conn is None
    conn = conn or get_conn()
    try:
        data_days = daily_bars(conn, symbol)
        if not data_days:
            return None
        # 连续交易品种判定:regular 段缺失比例 > 5%(期货 ~18%,个股 0%,中间空白很大)。
        # 用数据特征而非硬编码符号列表,以后加外汇/加密等连续品种自动适配。
        is_continuous = sum(1 for d in data_days if d["close_regular"] is None) > len(data_days) * 0.05
        days = enrich(data_days, use_full_for_sigma=is_continuous)

        row = (next((d for d in days if d["trade_date"] == target_date), None)
               if target_date else days[-1])
        if not row or row["ret_full"] is None:
            return None

        sigma = row["sigma20"]
        if sigma is None:
            return {**row, "symbol": symbol, "is_anomaly": None,
                    "reason": "insufficient_history"}

        sigma_eff = max(sigma, VOL_FLOOR)
        z = row["ret_full"] / sigma_eff

        # 连续品种(大盘/期货)用单独阈值:它们 z 分布更钝,共用个股阈值会漏系统性行情
        thr = BENCHMARK_SIGMA if is_continuous else SIGMA_MULTIPLIER

        return {
            **row,
            "symbol": symbol,
            "sigma_effective": sigma_eff,
            "z_score": z,
            "is_anomaly": abs(z) >= thr,
            "threshold": thr,
        }
    finally:
        if own:
            conn.close()


# --------------------------------------------------------- 5. 时段下钻
def session_breakdown(conn, symbol, trade_date):
    """
    异动日的时段分布——这是归因的核心线索。
    SMCI 2026-07-21: post 段 range 30.21% vs regular 4.42%
    → 直接把归因锁定到盘后那个时点发生的事。
    """
    rows = conn.execute("""
        SELECT session,
               COUNT(*) AS bars,
               MIN(low) AS low, MAX(high) AS high,
               (MAX(high) - MIN(low)) / MIN(low) AS range_pct,
               SUM(volume) AS volume
        FROM price_bars
        WHERE symbol = ? AND trade_date = ? AND low > 0
        GROUP BY session
    """, (symbol, trade_date)).fetchall()

    order = {"pre": 0, "regular": 1, "post": 2, "overnight": 3}
    out = sorted([dict(r) for r in rows], key=lambda r: order.get(r["session"], 9))

    if out:
        peak = max(out, key=lambda r: r["range_pct"] or 0)
        for r in out:
            r["is_peak"] = (r["session"] == peak["session"])
    return out


# ------------------------------------------------- 大盘 beta 剥离
def excess_return(conn, symbol_ret, trade_date):
    """
    个股涨跌幅 - 大盘同期涨跌幅 = 超额收益。
    这是加 NQ1!/ES1! 的真正价值:区分「这只票的事」和「大盘的事」。
    新闻源里大量"Nasdaq涨了""芯片股涨了"的噪声,靠这个量化剔除。
    """
    bench = detect(BENCHMARK, target_date=trade_date, conn=conn)
    if not bench or bench.get("ret_full") is None or symbol_ret is None:
        return None, None, None
    return symbol_ret - bench["ret_full"], bench["ret_full"], bench.get("z_score")


# ------------------------------------------------------------- 汇总入口
def scan(watchlist, trade_date=None):
    """扫描 watchlist,返回异动清单(按 |z| 排序)——这就是归因 agent 的输入。"""
    conn = get_conn()
    results = []
    try:
        for sym in watchlist:
            r = detect(sym, target_date=trade_date, conn=conn)
            if not r or r.get("ret_full") is None:
                continue

            r["sessions"] = session_breakdown(conn, sym, r["trade_date"])
            if sym != BENCHMARK:
                excess, bench_ret, bench_z = excess_return(conn, r["ret_full"], r["trade_date"])
                r["excess_return"] = excess
                r["benchmark_return"] = bench_ret
                r["benchmark_z"] = bench_z
            results.append(r)

        results.sort(key=lambda r: abs(r.get("z_score") or 0), reverse=True)
        return results
    finally:
        conn.close()


def format_report(results):
    """人读格式。归因 agent 拿到的是上面的结构化 dict,这个只给你看。"""
    lines = []
    for r in results:
        flag = "🔴 异动" if r.get("is_anomaly") else "  正常"
        z = r.get("z_score")
        lines.append(
            f"{flag}  {r['symbol']:<6} {r['trade_date']}  "
            f"{r['ret_full']*100:+6.2f}%  (z={z:+.2f})" if z is not None
            else f"{flag}  {r['symbol']:<6} {r['trade_date']}  数据不足"
        )
        if r.get("excess_return") is not None:
            lines.append(
                f"         大盘 {r['benchmark_return']*100:+.2f}%  "
                f"超额 {r['excess_return']*100:+.2f}%"
            )
        if r.get("ret_regular") is not None:
            gap = r["ret_full"] - r["ret_regular"]
            if abs(gap) > 0.02:
                lines.append(
                    f"         ⚠️ 盘中 {r['ret_regular']*100:+.2f}% vs "
                    f"含盘后 {r['ret_full']*100:+.2f}% — 主要变动在常规时段之外"
                )
        for s in r.get("sessions", []):
            mark = " ←峰值" if s.get("is_peak") else ""
            lines.append(
                f"           {s['session']:<9} {s['bars']:>2}根  "
                f"range {s['range_pct']*100:>6.2f}%{mark}"
            )
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    WATCHLIST = ["MU", "ORCL", "SMCI", "GOOGL", "META", "AMD", "NVDA", "NQ1!", "ES1!"]
    date = sys.argv[1] if len(sys.argv) > 1 else None
    res = scan(WATCHLIST, trade_date=date)
    print(format_report(res))
    anomalies = [r for r in res if r.get("is_anomaly")]
    print(f"— {len(anomalies)}/{len(res)} 只触发异动阈值 (|z| ≥ {SIGMA_MULTIPLIER}) —")
