"""
异动 × 新闻 时间对齐关联 · news_link.py

把 anomaly.py 的异动结果和 financial_news 连起来:用异动**峰值时段**的时间窗
去反查同窗口内(可前推 N 分钟)发布、且提及该标的的新闻,按时间距离排序,
输出「异动 + 时间对齐的候选线索」——这就是归因 agent 的输入形态。

为什么按小时时段对齐(而非当日):把搜索空间从「当天几十条新闻」压缩到
「异动那一小时内提及该票的两三条」,且带时间因果顺序。这是价格从日线改成
小时线换来的最大红利。

同一条 UTC 绝对时间轴:
  price_bars.ts        = bar 起始 UTC 秒
  financial_news.published_at = 发布 UTC 秒
两者可直接比较,无需转时区(时段的 ET 语义已在建 price_bars 时算进 session)。

红线:只做「异动时点 × 时间对齐的新闻」的客观配对,不判方向、不给建议。
排序距离越近≠因果越强,仅是候选线索的排序,因果判断留给下游 agent。
"""
import json
import sqlite3
from pathlib import Path
import os

import anomaly

BAR_SECONDS = 3600          # 小时线:一根 bar 覆盖 1 小时
DEFAULT_LOOKBACK_MIN = 30   # 时段起点前推的分钟数(catch 略早于价格反应的新闻)


def _peak_session(anomaly_row: dict) -> dict | None:
    """从异动结果的 sessions 里取标了 is_peak 的那段。"""
    for s in anomaly_row.get("sessions", []):
        if s.get("is_peak"):
            return s
    return None


def _session_window(conn, symbol: str, trade_date: str, session: str) -> tuple[int, int] | None:
    """取某标的某日某时段的实际 bar 时间边界 → (窗口起, 窗口止) UTC 秒。

    直接读 price_bars 的真实 ts,DST 自动正确(边界就是当时的实际 bar)。
    窗口止 = 最后一根 bar 起始 + BAR_SECONDS(该 bar 覆盖的整段时间)。
    """
    row = conn.execute(
        "SELECT MIN(ts) AS lo, MAX(ts) AS hi FROM price_bars "
        "WHERE symbol = ? AND trade_date = ? AND session = ?",
        (symbol, trade_date, session),
    ).fetchone()
    if not row or row["lo"] is None:
        return None
    return int(row["lo"]), int(row["hi"]) + BAR_SECONDS


def _news_in_window(conn, symbol: str, win_start: int, win_end: int, lookback_min: int) -> list[dict]:
    """反查 [win_start - lookback, win_end] 内、symbols 提及该标的的新闻。

    symbols 列是 JSON 数组文本(如 ["NVDA","SMCI"]),用 LIKE '%"SYM"%' 精确到
    整个 ticker,避免子串误匹配(SMCI 不会命中 SMCIX 之类)。
    """
    lo = win_start - lookback_min * 60
    rows = conn.execute(
        """
        SELECT news_id, published_at, title, title_cn, summary_cn, source,
               symbols, sentiment, impact_level, category
        FROM financial_news
        WHERE published_at BETWEEN ? AND ?
          AND symbols LIKE ?
        ORDER BY published_at
        """,
        (lo, win_end, f'%"{symbol}"%'),
    ).fetchall()

    out = []
    for r in rows:
        pub = int(r["published_at"])
        try:
            syms = json.loads(r["symbols"]) if r["symbols"] else []
        except (json.JSONDecodeError, TypeError):
            syms = []
        # 相对时段起点的分钟偏移:负=时段开始前发布,正=时段内发布
        offset_min = round((pub - win_start) / 60, 1)
        out.append({
            "news_id": r["news_id"],
            "published_at": pub,
            "offset_min": offset_min,
            "in_window": pub >= win_start,          # False = 落在前推的 lookback 段
            "title": r["title"],
            "title_cn": r["title_cn"],
            "summary_cn": r["summary_cn"],
            "source": r["source"],
            "symbols": syms,
            "sentiment": r["sentiment"],
            "impact_level": r["impact_level"],
            "category": r["category"],
        })
    # 按「距时段起点的绝对时间距离」排序:最贴近异动起点的线索排最前
    out.sort(key=lambda n: abs(n["offset_min"]))
    return out


def link_anomaly(conn, anomaly_row: dict, lookback_min: int = DEFAULT_LOOKBACK_MIN) -> dict:
    """给单条异动结果挂上 peak_window + candidate_news。就地返回同一 dict。"""
    peak = _peak_session(anomaly_row)
    anomaly_row["candidate_news"] = []
    anomaly_row["peak_window"] = None
    if not peak:
        return anomaly_row

    win = _session_window(conn, anomaly_row["symbol"], anomaly_row["trade_date"], peak["session"])
    if not win:
        return anomaly_row

    win_start, win_end = win
    anomaly_row["peak_window"] = {
        "session": peak["session"],
        "start_ts": win_start,
        "end_ts": win_end,
        "lookback_min": lookback_min,
    }
    anomaly_row["candidate_news"] = _news_in_window(
        conn, anomaly_row["symbol"], win_start, win_end, lookback_min)
    return anomaly_row


def link_scan(watchlist, trade_date=None, lookback_min: int = DEFAULT_LOOKBACK_MIN,
              anomalies_only: bool = True) -> list[dict]:
    """跑异动扫描 → 给每条(默认仅异动)挂时间对齐的候选新闻。归因 agent 的输入。"""
    results = anomaly.scan(watchlist, trade_date=trade_date)
    conn = anomaly.get_conn()
    try:
        out = []
        for r in results:
            if anomalies_only and not r.get("is_anomaly"):
                continue
            out.append(link_anomaly(conn, r, lookback_min=lookback_min))
        return out
    finally:
        conn.close()


def _fmt_ts(ts: int) -> str:
    """UTC 秒 → 可读 UTC 串(展示用;时段语义看 session,不在这里转 ET)。"""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def format_report(linked: list[dict]) -> str:
    lines = []
    for r in linked:
        z = r.get("z_score")
        lines.append(f"🔴 {r['symbol']:<6} {r['trade_date']}  "
                     f"{r['ret_full']*100:+.2f}%  z={z:+.2f}" if z is not None
                     else f"🔴 {r['symbol']:<6} {r['trade_date']}")
        pw = r.get("peak_window")
        if pw:
            lines.append(f"   峰值时段 {pw['session']}  窗口 {_fmt_ts(pw['start_ts'])} → "
                         f"{_fmt_ts(pw['end_ts'])}  (前推 {pw['lookback_min']}min)")
        news = r.get("candidate_news", [])
        if not news:
            lines.append("   ⟨窗口内无提及该标的的新闻⟩")
        for n in news:
            where = "窗口内" if n["in_window"] else "时段前"
            tag = f"{n['impact_level'] or '-'}/{n['sentiment'] or '-'}"
            title = n["title_cn"] or n["title"]
            lines.append(f"   {n['offset_min']:+6.0f}min [{where}] [{tag}] "
                         f"{_fmt_ts(n['published_at'])}  {title[:56]}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    import watchlist as _wl
    WATCHLIST = _wl.WATCHLIST      # 单一来源(别再抄一份,抄了就会漏新加的票)
    date = sys.argv[1] if len(sys.argv) > 1 else None
    linked = link_scan(WATCHLIST, trade_date=date)
    print(format_report(linked))
    print(f"— {len(linked)} 条异动挂上时间对齐候选线索 —")
