"""
流动性推送层 · liquidity_push.py

变动驱动,不是频率驱动。三条独立消息线,流动性两条都**和个股异动日报分开**(不追加不合并):

  线1 流动性日频异动推(条件触发,平静日不推):
      · SOFR−IORB ≥ +5bp(预警),或单日跳变 ≥ 3bp
      · RRP 单日变动 ≥ 近20日波动的 2 倍,或穿越 $50B 缓冲线
      · SRF 用量 > 0
  线2 流动性周报(定时触发):WALCL 更新日(出现新周)无论平静与否推一条完整解读。
  线3 个股异动日报:维持现状,不动(不在本模块)。

阈值全部【待历史校准】——用 2026 年流动性环境定的;环境变化(尤其 RRP 高企年份)需回来校准。
可用 2025-10~11 回购挤压数据验证日频触发线(check_daily_triggers(as_of=...))。
"""
from __future__ import annotations

import os
import statistics
import sqlite3
from datetime import date, timedelta

import collect_liquidity
import liquidity_interpret
import liquidity_narrate
from liquidity_narrate import cny
import notify

DB_PATH = os.getenv("DATABASE_PATH", "/root/shopback/ShopBack_PP/back-end/shopback_data.db")

# ── 触发阈值【待历史校准】────────────────────────────────────────────
SOFR_IORB_WARN_BP = 5.0    # SOFR−IORB ≥ +5bp → 预警
SOFR_IORB_JUMP_BP = 3.0    # SOFR−IORB 单日跳变 ≥ 3bp
RRP_BUFFER_B = 50.0        # RRP 穿越 $50B 缓冲线
RRP_JUMP_MULT = 2.0        # RRP 单日变动 ≥ 近20日波动的 2 倍
# SRF 相对判据(实测:字面 >0 被 <$1B 的 routine micro-ops 刷屏 14/30 天)。
# 触发 = SRF > max($1B 绝对地板, 近60日中位数 + 2×MAD)。地板挡 micro-ops,相对项挡
# "常态水位上移后的伪尖峰"。地板值仍是绝对量——【待历史校准】:SRF 常态水位系统性
# 上移时,$1B 地板也要回来调(别成为下一个"RRP<$50B 在高企年份失效"的坑)。
SRF_FLOOR_B = 1.0          # 绝对地板
SRF_BASELINE_DAYS = 60     # 相对基线回看(操作日)
SRF_MAD_K = 2.0            # 中位数 + K×MAD


def _rrp_daily(as_of: str, lookback_days: int = 45) -> list[tuple[str, float]]:
    """RRPONTSYD 日频(十亿),截至 as_of。给日频触发算波动/穿线用。"""
    start = (date.fromisoformat(as_of) - timedelta(days=lookback_days)).isoformat()
    s = collect_liquidity.fetch_series("RRPONTSYD", start)
    return sorted((d, v) for d, v in s.items() if d <= as_of)


def check_daily_triggers(conn: sqlite3.Connection, as_of: str | None = None) -> list[dict]:
    """线1 触发检测。as_of 缺省=rate_corridor 最新日;传历史日期可回测触发线。"""
    if as_of is None:
        row = conn.execute("SELECT MAX(obs_date) FROM rate_corridor").fetchone()
        as_of = row[0]
    triggers: list[dict] = []

    # ① 走廊利差:预警阈值 + 单日跳变
    rows = conn.execute(
        "SELECT obs_date, sofr_vs_iorb_bp FROM rate_corridor "
        "WHERE sofr_vs_iorb_bp IS NOT NULL AND obs_date <= ? ORDER BY obs_date DESC LIMIT 2",
        (as_of,)).fetchall()
    if rows:
        cur = rows[0][1]
        if cur >= SOFR_IORB_WARN_BP:
            triggers.append({"type": "sofr_warn",
                             "detail": f"SOFR−IORB {cur:+.0f}bp 触及 +{SOFR_IORB_WARN_BP:.0f}bp 预警线"})
        if len(rows) >= 2:
            jump = cur - rows[1][1]
            if abs(jump) >= SOFR_IORB_JUMP_BP:
                triggers.append({"type": "sofr_jump",
                                 "detail": f"SOFR−IORB 单日跳变 {jump:+.0f}bp(≥{SOFR_IORB_JUMP_BP:.0f}bp)"})

    # ② RRP 日频:穿越缓冲线 + 波动突变
    rrp = _rrp_daily(as_of)
    if len(rrp) >= 21:
        vals = [v for _, v in rrp]
        cur, prev = vals[-1], vals[-2]
        changes = [vals[i] - vals[i - 1] for i in range(len(vals) - 20, len(vals))]  # 近20日变动
        vol = statistics.pstdev(changes[:-1]) if len(changes) > 1 else 0.0
        if (prev >= RRP_BUFFER_B) != (cur >= RRP_BUFFER_B):
            triggers.append({"type": "rrp_cross",
                             "detail": f"RRP {cny(prev)}→{cny(cur)},穿越 {cny(RRP_BUFFER_B)} 缓冲线"})
        if vol > 0 and abs(cur - prev) >= RRP_JUMP_MULT * vol:
            triggers.append({"type": "rrp_jump",
                             "detail": f"RRP 单日变动 {cny(cur - prev, signed=True)}(≥近20日波动 {cny(vol)} 的 {RRP_JUMP_MULT:.0f}倍)"})

    # ③ SRF:相对判据(> max(地板, 近60日中位数+2×MAD)),挡 micro-ops 与常态水位漂移
    srf = conn.execute(
        "SELECT COALESCE(SUM(total_accepted),0) FROM srf_operations WHERE op_date = ?",
        (as_of,)).fetchone()[0]
    if srf and srf > 0:
        thr = _srf_threshold(conn, as_of)
        if srf > thr:
            triggers.append({"type": "srf",
                             "detail": f"SRF 当日接受 {cny(srf)}(> 触发线 {cny(thr)}=max(10亿地板, 近60日中位+2MAD))"})

    return triggers


def _srf_threshold(conn: sqlite3.Connection, as_of: str) -> float:
    """SRF 触发线 = max($1B 地板, 近60操作日每日接受量的 中位数+2×MAD)。"""
    rows = conn.execute(
        "SELECT SUM(total_accepted) s FROM srf_operations WHERE op_date <= ? "
        "GROUP BY op_date ORDER BY op_date DESC LIMIT ?", (as_of, SRF_BASELINE_DAYS)).fetchall()
    daily = [r[0] or 0.0 for r in rows]
    if not daily:
        return SRF_FLOOR_B
    med = statistics.median(daily)
    mad = statistics.median([abs(x - med) for x in daily])
    return max(SRF_FLOOR_B, med + SRF_MAD_K * mad)


# ── 周报去重状态 ──────────────────────────────────────────────────────
def _init_state(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS liquidity_push_state (key TEXT PRIMARY KEY, value TEXT)")


def _get_state(conn, k):
    r = conn.execute("SELECT value FROM liquidity_push_state WHERE key=?", (k,)).fetchone()
    return r[0] if r else None


def _set_state(conn, k, v):
    conn.execute("INSERT OR REPLACE INTO liquidity_push_state (key, value) VALUES (?,?)", (k, v))
    conn.commit()


def _latest_week(conn) -> str | None:
    r = conn.execute("SELECT MAX(week_date) FROM liquidity_weekly WHERE net_liquidity IS NOT NULL").fetchone()
    return r[0] if r else None


# ── 对外:两条线 ─────────────────────────────────────────────────────
def run_daily(conn, as_of=None, send=True) -> dict:
    """线1:有触发才推,平静日不推。返回 {triggered, source, text?}。"""
    triggers = check_daily_triggers(conn, as_of)
    if not triggers:
        return {"triggered": False}
    concl = liquidity_interpret.interpret()
    text, source = liquidity_narrate.narrate_daily(concl, triggers)
    msg = "🌊 *流动性异动*\n" + text
    sent = notify.send_brief(msg) if send else None
    return {"triggered": True, "source": source, "text": text, "sent": sent,
            "types": [t["type"] for t in triggers]}


def run_weekly(conn, send=True, force=False) -> dict:
    """线2:出现新周才推(state 去重);force=True 忽略去重。"""
    _init_state(conn)
    wk = _latest_week(conn)
    if not wk:
        return {"pushed": False, "reason": "no_weekly_data"}
    last = _get_state(conn, "last_weekly_week")
    if wk == last and not force:
        return {"pushed": False, "reason": "already_pushed", "week": wk}
    concl = liquidity_interpret.interpret()
    text, source = liquidity_narrate.narrate_weekly(concl)
    headline = liquidity_narrate.headline_weekly(concl["weekly"])
    msg = f"🌊 *流动性周报 · {wk}*\n_{headline}_\n\n{text}"
    sent = notify.send_brief(msg) if send else None
    if send:
        _set_state(conn, "last_weekly_week", wk)
    return {"pushed": True, "week": wk, "source": source, "text": text, "sent": sent}


def run(send=True) -> dict:
    """每日入口(daily_brief 里调):先日频触发,再周报去重。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        return {"daily": run_daily(conn, send=send), "weekly": run_weekly(conn, send=send)}
    finally:
        conn.close()


if __name__ == "__main__":
    import json
    print(json.dumps(run(send=False), ensure_ascii=False, indent=2))
