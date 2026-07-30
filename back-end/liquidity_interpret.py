"""
流动性确定性解读层 · liquidity_interpret.py

纯代码,零成本。把 liquidity_weekly + rate_corridor 的原始数字算成**结论**:
周环比、分位、抽水/放水、驱动分解、走廊利差、阈值判定。

先验证这些结论对不对,再喂 DeepSeek 润色。所有判据都是**显式阈值**(下方常量),可审计、可调。
解读层只陈述已发生的客观事实与规则判定,不预测、不给操作建议(与 attribution 红线一致)。

  python liquidity_interpret.py        # 打印结论供人工核对
"""
from __future__ import annotations

import os
import sqlite3

DB_PATH = os.getenv("DATABASE_PATH", "/root/shopback/ShopBack_PP/back-end/shopback_data.db")

# ── 显式阈值(可调,审计用)──────────────────────────────────────────
FLAT_WOW_B = 20.0        # |净流动性周环比| < $20B → 基本持平(否则放水/抽水)
STRESS_WARN_BP = 5.0     # SOFR-IORB ≥ +5bp → 回购趋紧预警
STRESS_TIGHT_BP = 0.0    # 0 ≤ SOFR-IORB < 5bp → 偏紧;< 0 → 宽松
RRP_DRAINED_B = 50.0     # RRP < $50B → 逆回购缓冲基本耗尽(没了减震垫)
WALCL_MOVE_B = 10.0      # |ΔWALCL| ≥ $10B/周才算扩表/缩表(QT),否则是噪声
PCTILE_WEEKS = 52        # 净流动性分位的回看窗(1 年)


def _pctile(vals: list[float], x: float) -> float:
    n = len(vals)
    if n == 0:
        return 50.0
    lo = sum(1 for v in vals if v < x)
    eq = sum(1 for v in vals if v == x)
    return round(100.0 * (lo + 0.5 * eq) / n, 0)


def _weekly(conn: sqlite3.Connection, as_of: str | None = None) -> dict | None:
    """as_of=None → 最新一周(生产路径)。传历史 week_date 可回放当周结论(eval Layer 3 用)。"""
    rows = conn.execute(
        "SELECT week_date, walcl, tga, rrp, reserves, net_liquidity FROM liquidity_weekly "
        "WHERE net_liquidity IS NOT NULL AND (? IS NULL OR week_date <= ?) ORDER BY week_date",
        (as_of, as_of)).fetchall()
    if len(rows) < 2:
        return None
    cur, prev = rows[-1], rows[-2]
    d = dict(zip(("week_date", "walcl", "tga", "rrp", "reserves", "net"), cur))
    p = dict(zip(("week_date", "walcl", "tga", "rrp", "reserves", "net"), prev))

    net_wow = d["net"] - p["net"]
    net_wow_pct = net_wow / p["net"] * 100 if p["net"] else None

    # 抽水/放水:净流动性升=放水(市场里的钱变多),降=抽水
    if net_wow > FLAT_WOW_B:
        stance = "放水"
    elif net_wow < -FLAT_WOW_B:
        stance = "抽水"
    else:
        stance = "基本持平"

    # 驱动分解:Δnet = ΔWALCL − ΔTGA − ΔRRP。找主导项(对净变动贡献最大)
    dW, dT, dR = d["walcl"] - p["walcl"], d["tga"] - p["tga"], d["rrp"] - p["rrp"]
    contrib = {
        "美联储资产": dW,        # 扩表放水 / 缩表(QT)抽水
        "TGA": -dT,             # TGA 回补(升)抽水 / 下降放水
        "逆回购RRP": -dR,        # RRP 升抽水 / 降放水
    }
    driver_key = max(contrib, key=lambda k: abs(contrib[k]))
    drivers = sorted(contrib.items(), key=lambda kv: -abs(kv[1]))

    # 4 周趋势
    net_4wk = None
    trend = None
    if len(rows) >= 5:
        net_4wk = d["net"] - rows[-5][5]
        trend = "趋势放水" if net_4wk > FLAT_WOW_B else "趋势抽水" if net_4wk < -FLAT_WOW_B else "趋势走平"

    # 净流动性 1 年分位
    hist = [r[5] for r in rows[-PCTILE_WEEKS:]]
    pctile = _pctile(hist, d["net"])

    # QT 状态:WALCL 环比方向(小于阈值算噪声,不轻言扩表/缩表)
    qt = "缩表(QT)" if dW <= -WALCL_MOVE_B else "扩表" if dW >= WALCL_MOVE_B else "资产端基本不动"

    # RRP 缓冲
    rrp_note = "逆回购缓冲基本耗尽(减震垫没了)" if d["rrp"] < RRP_DRAINED_B else "逆回购仍有缓冲"

    return {
        "week_date": d["week_date"],
        "net_liquidity": round(d["net"], 1),
        "net_wow": round(net_wow, 1),
        "net_wow_pct": round(net_wow_pct, 2) if net_wow_pct is not None else None,
        "stance": stance,
        "net_4wk": round(net_4wk, 1) if net_4wk is not None else None,
        "trend": trend,
        "pctile_1y": pctile, "pctile_n": len(hist),
        "walcl": round(d["walcl"], 1), "d_walcl": round(dW, 1), "qt": qt,
        "tga": round(d["tga"], 1), "d_tga": round(dT, 1),
        "rrp": round(d["rrp"], 2), "d_rrp": round(dR, 2), "rrp_note": rrp_note,
        "reserves": round(d["reserves"], 1) if d["reserves"] is not None else None,
        "driver": driver_key,
        "driver_contrib": {k: round(v, 1) for k, v in drivers},
    }


def _corridor(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        "SELECT obs_date, target_upper, target_lower, effr, sofr, iorb, rrp_rate, "
        "sofr_vs_iorb_bp, effr_in_corridor FROM rate_corridor "
        "WHERE sofr IS NOT NULL AND iorb IS NOT NULL ORDER BY obs_date DESC LIMIT 1").fetchone()
    if not row:
        return None
    (dt, up, lo, effr, sofr, iorb, rrp_rate, spread, pos) = row

    # 阈值判定:SOFR 相对 IORB(回购市场缺不缺钱的早期信号)
    if spread is None:
        stress = "数据缺失"
    elif spread >= STRESS_WARN_BP:
        stress = f"回购趋紧·预警(SOFR 高出 IORB {spread:+.0f}bp)"
    elif spread >= STRESS_TIGHT_BP:
        stress = f"偏紧(SOFR 贴近 IORB,+{spread:.0f}bp)"
    else:
        stress = f"宽松(SOFR 低于 IORB {spread:.0f}bp)"

    # EFFR 在走廊内位置
    if pos is None:
        effr_note = None
    elif pos >= 0.8:
        effr_note = "EFFR 贴近走廊上沿(边际趋紧)"
    elif pos <= 0.2:
        effr_note = "EFFR 贴近走廊下沿(边际宽松)"
    else:
        effr_note = "EFFR 居走廊中枢"

    return {
        "obs_date": dt, "target_upper": up, "target_lower": lo,
        "effr": effr, "sofr": sofr, "iorb": iorb, "rrp_rate": rrp_rate,
        "sofr_vs_iorb_bp": spread, "effr_in_corridor": pos,
        "stress": stress, "effr_note": effr_note,
    }


def interpret(as_of_week: str | None = None) -> dict:
    conn = sqlite3.connect(DB_PATH)
    try:
        return {"weekly": _weekly(conn, as_of_week), "corridor": _corridor(conn)}
    finally:
        conn.close()


def _fmt(c: dict) -> str:
    """人工核对用的纯文本 dump(不是最终推送文案——那是 DeepSeek 的活)。"""
    w, cor = c.get("weekly"), c.get("corridor")
    out = []
    if w:
        out.append(f"【周频·{w['week_date']}】")
        out.append(f"  净流动性 ${w['net_liquidity']:.0f}B  周环比 {w['net_wow']:+.1f}B "
                   f"({w['net_wow_pct']:+.2f}%) → {w['stance']}")
        out.append(f"  1年分位 {w['pctile_1y']:.0f}/100 (n={w['pctile_n']})  ·  "
                   f"4周 {w['net_4wk']:+.1f}B → {w['trend']}")
        out.append(f"  驱动: 主因={w['driver']}  分解 " +
                   " / ".join(f"{k}{v:+.0f}B" for k, v in w['driver_contrib'].items()))
        out.append(f"  WALCL ${w['walcl']:.0f}B({w['d_walcl']:+.1f} · {w['qt']}) · "
                   f"TGA ${w['tga']:.0f}B({w['d_tga']:+.1f}) · RRP ${w['rrp']:.2f}B({w['d_rrp']:+.2f})")
        out.append(f"  {w['rrp_note']} · 准备金 ${w['reserves']:.0f}B")
    if cor:
        out.append(f"【日频·走廊·{cor['obs_date']}】")
        out.append(f"  上限{cor['target_upper']} / IORB{cor['iorb']} / SOFR{cor['sofr']} / "
                   f"EFFR{cor['effr']} / 下限{cor['target_lower']} / RRP利率{cor['rrp_rate']}")
        out.append(f"  SOFR−IORB {cor['sofr_vs_iorb_bp']:+.0f}bp → {cor['stress']}")
        out.append(f"  EFFR 位置 {cor['effr_in_corridor']:.2f} → {cor['effr_note']}")
    return "\n".join(out)


if __name__ == "__main__":
    import json
    c = interpret()
    print(_fmt(c))
    print("\n─── 原始结论 dict(喂 DeepSeek 的输入)───")
    print(json.dumps(c, ensure_ascii=False, indent=2))
