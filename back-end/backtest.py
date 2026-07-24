"""
历史回测 · backtest.py

对 price_bars 覆盖的每个交易日跑 anomaly.scan → Tier1 归因 → 落 attributions。
产出「基线数字」的原料:全量归因结果供人工抽标(主因对不对 / 形态对不对)。

幂等:attribution.persist 用 INSERT OR REPLACE(symbol,trade_date,model),可重跑。
用法:python backtest.py            # 全量
      python backtest.py 2026-06-01 # 只回测该日期起
"""
import sys
import sqlite3

import anomaly
import attribution

import watchlist
WATCHLIST = watchlist.WATCHLIST


def all_trade_dates(since: str | None) -> list[str]:
    conn = anomaly.get_conn()
    q = "SELECT DISTINCT trade_date FROM price_bars"
    args = ()
    if since:
        q += " WHERE trade_date >= ?"
        args = (since,)
    q += " ORDER BY trade_date"
    dates = [r[0] for r in conn.execute(q, args).fetchall()]
    conn.close()
    return dates


def main():
    since = sys.argv[1] if len(sys.argv) > 1 else None
    dates = all_trade_dates(since)
    print(f"回测 {len(dates)} 个交易日 ({dates[0]} → {dates[-1]})", flush=True)

    total = 0
    insufficient = 0
    redline = 0
    for dt in dates:
        res = attribution.run(WATCHLIST, trade_date=dt, do_persist=True)
        if not res:
            continue
        for a in res:
            total += 1
            if a["insufficient_info"]:
                insufficient += 1
            if a["redline_advice"] or a["redline_forward"]:
                redline += 1
            tag = "INSUF" if a["insufficient_info"] else (a["pattern"] or "PARSE_ERR")
            zs = f"{a['z_score']:+.2f}" if a["z_score"] is not None else "  None"
            print(f"  {dt}  {a['symbol']:<5} z={zs}  "
                  f"{str(tag):<13} conf={a['confidence'] or '-'}", flush=True)

    print(f"\n完成:{total} 条归因 | 信息不足 {insufficient} | 红线 {redline}", flush=True)
    import llm
    r = llm.cost_report()
    print(f"💰 API 用量({llm.MODEL}): {r['calls']} 次调用 | "
          f"input {r['input']:,} + output {r['output']:,} tok | ≈ ${r['usd']}", flush=True)


if __name__ == "__main__":
    main()
