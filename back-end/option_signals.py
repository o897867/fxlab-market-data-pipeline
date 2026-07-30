"""期权维度信号 · option_signals.py

给「异动归因」补一个期权视角,回答三件**已经发生**的事(绝不预测未来):

  1. 意外 vs 已预期  —— 异动日 ATM-IV 在自身历史里的分位(X),以及**事前**一日的
     分位(Y)。Y 低 = 期权市场事前没绷紧 → 这次异动是「意外」;Y 高 = 事前 IV 已抬 →
     「已预期」。这是对归因判断的真信息:意外的异动更可能是新催化,已预期的更可能是
     兑现/靴子落地。
  2. IV crush 指纹  —— 异动日 → 次日 ATM-IV 的回落幅度(vol pt)。事件解决后 IV 塌缩
     是「不确定性出清」的指纹。次日快照还没有 → 待观察。
  3. OI 墙是否突破  —— 事前一日的看涨墙(现价上方 call OI 最大处)/看跌墙(下方 put OI
     最大处),异动日现价是否越过。

红线(与 attribution 同源):**只描述异动当时及之前**。这里全部是确定性统计,不经 LLM,
措辞由模板生成,再用 forward 扫描器兜底——任何前瞻词(下周/预计/定价成…)命中即弃句。
数据源:option/data/snapshots/{quotes,contracts}/{SYM}_{YYYYMMDD}.parquet(按日 keyed)。
口径限制:每日取「滚动近月(DTE≥MIN_DTE)」的 ATM-IV,近月随时间滚动,分位在 ~13-19 天
的短窗上偏粗——n_history 一并给出,brief 里照实标。
"""
from __future__ import annotations

import os
import glob
import re
from datetime import date

import pandas as pd

from option import config

MIN_DTE = config.MIN_DTE
SNAPSHOT_DIR = config.SNAPSHOT_DIR

# 期权维度专属的前瞻词(在 attribution._scan_forward 之外再补):把 IV/预期波动
# 说成「对未来区间的预测」就是越线(那是 FXLab 的活,不是归因的活)。
_OPT_FORWARD = [
    "下周", "下个月", "定价成", "定价为", "预期波动", "预计波动",
    r"未来\s*\d", r"接下来\s*\d", "隐含.*区间", "押注.*区间", "赌.*±",
]
_OPT_FORWARD_RE = re.compile("|".join(_OPT_FORWARD))

# 事前分位判「意外/已预期」的门槛(短窗下取宽,避免过度自信)
_SURPRISE_MAX = 40.0     # Y < 40 → 意外
_ANTICIP_MIN = 65.0      # Y > 65 → 已预期


# ── 快照读取 ──────────────────────────────────────────────────────────
def _dates_for(sym: str) -> list[str]:
    """该标的所有 quotes 快照日期(YYYY-MM-DD,升序)。"""
    out = []
    for p in glob.glob(os.path.join(SNAPSHOT_DIR, "quotes", f"{sym}_*.parquet")):
        m = re.search(rf"{re.escape(sym)}_(\d{{8}})\.parquet$", os.path.basename(p))
        if m:
            d = m.group(1)
            out.append(f"{d[:4]}-{d[4:6]}-{d[6:]}")
    return sorted(set(out))


def _load(sym: str, trade_date: str, table: str) -> pd.DataFrame | None:
    day = trade_date.replace("-", "")
    p = os.path.join(SNAPSHOT_DIR, table, f"{sym}_{day}.parquet")
    if not os.path.exists(p):
        return None
    return pd.read_parquet(p)


def _to_date(v) -> date | None:
    """quotes.expiration 是 int 20260821;contracts.expiration 是 '2026-07-24'。统一成 date。"""
    s = str(v).strip()
    try:
        if "-" in s:
            return date.fromisoformat(s[:10])
        s = s.replace(".0", "")
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except (ValueError, IndexError):
        return None


def _front_expiry(exps: list[date], snap: date) -> date | None:
    """滚动近月:剩余 DTE≥MIN_DTE 里最近的;没有则取最近的未来到期;再没有取任意最近。"""
    exps = sorted(set(e for e in exps if e))
    if not exps:
        return None
    future = [e for e in exps if (e - snap).days >= MIN_DTE]
    if future:
        return future[0]
    later = [e for e in exps if e >= snap]
    return (later or exps)[0]


# ATM-IV 稳健口径:近月里取 |delta|∈[0.35,0.65] 的近钱合约,IV 取**中位数**。
# 两个设计:
#  ① 中位数(非均值)——抗单腿失真:数据里某档 call/put 报价常 stale,该合约 implied_volatility
#     掉一个量级(SMCI 07-21:30 档 call 报 0.19,同档 put 隐含 ~2.3,违反 put-call parity)。
#     一窗中位数把少数坏值挤掉,落在真实 IV 簇上。
#  ② delta 窗(非固定 strike %)——尺度/skew 不变:固定 ±10% strike 对低 IV 指数(SPY)过宽,
#     纳入深 OTM put 的 skew 把 IV 抬高(vs dbt 纯 ATM 偏高 30-60%);delta 窗对低 IV 自动收窄、
#     对高 IV 自动放宽,只圈近钱合约。缺 delta → 退回 ±10% strike 窗 → 再退回最近单档。
_DELTA_LO, _DELTA_HI = 0.35, 0.65     # 近钱 delta 窗(ATM≈0.5)
ATM_BAND = 0.10                       # delta 缺失时的 strike 窗兜底(现价 ±10%)
_IV_FLOOR = 0.02                      # 低于此的 IV 视为坏值(求解失败/stale),不参与中位数


def _atm_iv(sym: str, trade_date: str) -> tuple[float, date, float] | None:
    """该日 ATM-IV:滚动近月里近钱合约的 IV 中位数(delta 窗优先,抗单腿失真+抗 skew)。
    返回 (atm_iv, expiry, spot) 或 None。"""
    q = _load(sym, trade_date, "quotes")
    if q is None or q.empty:
        return None
    q = q.copy()
    q["strike_price"] = pd.to_numeric(q["strike_price"], errors="coerce")
    q["implied_volatility"] = pd.to_numeric(q["implied_volatility"], errors="coerce")
    q["delta"] = pd.to_numeric(q["delta"], errors="coerce")
    q["_exp"] = q["expiration"].map(_to_date)
    spot = pd.to_numeric(q["spot"], errors="coerce").dropna()
    spot = float(spot.iloc[0]) if not spot.empty else None
    q = q.dropna(subset=["strike_price", "implied_volatility", "_exp"])
    if q.empty or spot is None:
        return None
    snap = _to_date(trade_date)
    exp = _front_expiry(list(q["_exp"]), snap)
    if exp is None:
        return None
    chain = q[(q["_exp"] == exp) & (q["implied_volatility"] > _IV_FLOOR)]
    if chain.empty:
        return None

    # ① delta 窗(尺度/skew 不变);② 缺 delta 退回 ±10% strike 窗;③ 再退回最近单档
    ad = chain["delta"].abs()
    band = chain[(ad >= _DELTA_LO) & (ad <= _DELTA_HI)]
    if len(band) < 2:
        band = chain[(chain["strike_price"] - spot).abs() <= spot * ATM_BAND]
    if band.empty:
        band = chain.iloc[(chain["strike_price"] - spot).abs().argsort()].head(2)
    iv = float(band["implied_volatility"].median())
    if not (iv > 0):
        return None
    return iv, exp, spot


def _iv_series(sym: str, upto: str) -> dict[str, float]:
    """{date: atm_iv} 覆盖 ≤ upto 的所有快照(含 upto)。"""
    out = {}
    for d in _dates_for(sym):
        if d > upto:
            continue
        r = _atm_iv(sym, d)
        if r:
            out[d] = r[0]
    return out


def _pctile(vals: list[float], x: float) -> float:
    """百分位秩:100*(严格小于 + 0.5*相等)/n。x 须已含在 vals 里。"""
    n = len(vals)
    if n == 0:
        return 50.0
    lo = sum(1 for v in vals if v < x)
    eq = sum(1 for v in vals if v == x)
    return round(100.0 * (lo + 0.5 * eq) / n, 0)


def _walls(sym: str, trade_date: str, spot: float, expiry: date) -> dict:
    """事前一日的墙:近月里 现价上方 call OI 最大处 / 下方 put OI 最大处。"""
    c = _load(sym, trade_date, "contracts")
    if c is None or c.empty:
        return {"call": None, "put": None}
    c = c.copy()
    c["strike_price"] = pd.to_numeric(c["strike_price"], errors="coerce")
    c["open_interest"] = pd.to_numeric(c["open_interest"], errors="coerce")
    c["_exp"] = c["expiration"].map(_to_date)
    c = c.dropna(subset=["strike_price", "open_interest", "_exp"])
    c = c[c["_exp"] == expiry]
    if c.empty:
        return {"call": None, "put": None}
    typ = c["type"].astype(str).str.upper()
    calls = c[(typ == "CALL") & (c["strike_price"] > spot)]
    puts = c[(typ == "PUT") & (c["strike_price"] < spot)]

    def _top(df):
        if df.empty or df["open_interest"].max() <= 0:
            return None
        row = df.loc[df["open_interest"].idxmax()]
        return {"strike": float(row["strike_price"]), "oi": int(row["open_interest"])}

    return {"call": _top(calls), "put": _top(puts)}


# ── 主入口 ────────────────────────────────────────────────────────────
SPOT_TOL = 0.15      # 期权快照现价 vs 正股真实收盘偏离超过此 → 判快照不可信,弃期权行


# 期权快照 keyed 的股票代码 ≠ 异动 watchlist 代码时的别名(同公司不同 share class,
# 期权行为近乎一致,用作代理并在此登记)。GOOGL(A 类,异动盯)↔ GOOG(C 类,有快照)。
_ALIAS = {"GOOGL": "GOOG"}


def compute(symbol: str, trade_date: str, ref_price: float | None = None) -> dict:
    """给 (symbol, trade_date) 出三个期权信号 + 一句诚实措辞。
    无快照/期货标的 → {available: False}(brief 直接跳过,非致命)。
    ref_price:正股当日真实收盘(来自 price_bars)。给了就交叉核对——期权快照的
    underlying 偶有错标(如某 MU 快照 spot=$975),与真实价背离即弃句,防脏数据进日报。"""
    sym = _ALIAS.get(symbol.split(":")[-1], symbol.split(":")[-1])
    out = {"available": False, "symbol": sym, "trade_date": trade_date}

    ev = _atm_iv(sym, trade_date)
    if ev is None:
        return out
    ev_iv, expiry, ev_spot = ev

    if ref_price and ref_price > 0 and abs(ev_spot / ref_price - 1) > SPOT_TOL:
        out["spot_mismatch"] = {"option_spot": round(ev_spot, 2), "ref_price": round(ref_price, 2)}
        return out                          # 快照 underlying 与真实价背离 → 不可信,跳过

    dates = _dates_for(sym)
    series = _iv_series(sym, trade_date)
    if trade_date not in series:
        return out

    # ── 信号 1:意外 vs 已预期 ──
    hist = [series[d] for d in sorted(series)]           # ≤ 异动日
    iv_pctile = _pctile(hist, ev_iv)
    pre_dates = [d for d in dates if d < trade_date]
    pre_iv = pre_pctile = expectation = None
    if pre_dates:
        pd0 = pre_dates[-1]
        pre = _atm_iv(sym, pd0)
        if pre:
            pre_iv = pre[0]
            pre_hist = [series[d] for d in sorted(series) if d <= pd0]
            if pd0 not in series:               # 保险:pre 未落在 series 里就补上
                pre_hist = sorted(pre_hist + [pre_iv])
            pre_pctile = _pctile(pre_hist, pre_iv)
            expectation = ("surprise" if pre_pctile < _SURPRISE_MAX
                           else "anticipated" if pre_pctile > _ANTICIP_MIN else "neutral")

    # ── 信号 2:IV crush(异动日 → 次日回落) ──
    post_dates = [d for d in dates if d > trade_date]
    crush = None
    crush_pending = True
    if post_dates:
        nxt = _atm_iv(sym, post_dates[0])
        if nxt:
            crush = ev_iv - nxt[0]              # >0 = IV 回落 = crush
            crush_pending = False

    # ── 信号 3:OI 墙是否突破(事前一日的墙,异动日现价越过?) ──
    wall_src_date = pre_dates[-1] if pre_dates else trade_date
    pre_spot = ev_spot
    if pre_dates:
        pre = _atm_iv(sym, wall_src_date)
        if pre:
            pre_spot = pre[2]
    walls = _walls(sym, wall_src_date, pre_spot, expiry)
    breach = None
    if walls["call"] and ev_spot >= walls["call"]["strike"]:
        breach = "up"
    elif walls["put"] and ev_spot <= walls["put"]["strike"]:
        breach = "down"

    out.update({
        "available": True, "expiry": str(expiry),
        "atm_iv": round(ev_iv, 4), "iv_pctile": iv_pctile,
        "pre_iv": round(pre_iv, 4) if pre_iv is not None else None,
        "pre_pctile": pre_pctile, "expectation": expectation,
        "iv_crush": round(crush, 4) if crush is not None else None,
        "iv_crush_pending": crush_pending,
        "call_wall": walls["call"], "put_wall": walls["put"], "wall_breach": breach,
        "n_history": len(series), "spot": round(ev_spot, 2),
    })
    out["phrase"], out["phrase_flagged"], out["forward_hits"] = _phrase(out)
    return out


_EXPECT_CN = {"surprise": "意外", "anticipated": "已预期", "neutral": "中性"}
# 「紧张度」= 隐含波动率(IV)的大白话:期权市场对这票有多紧张。分位数换算成 0–100
# 的直觉分,并落成「有没有防备」的判断句——避免「第X分位」这种读者看不懂的行话。
_BRACED = {
    "anticipated": "异动前市场已有防备",
    "surprise": "异动前市场没设防·属意外",
    "neutral": "异动前市场半信半疑",
}


def _phrase(s: dict) -> tuple[str | None, bool, list[str]]:
    """把信号拼成一句大白话(纯描述已发生的事)。再用 forward 扫描器兜底。"""
    parts = []

    # ① 意外/已预期(主判断):事前一日的「紧张度」在近期高还是低
    y = s.get("pre_pctile")
    braced = _BRACED.get(s.get("expectation"))
    if braced and y is not None:
        parts.append(f"{braced}(紧张度 {y:.0f}/100)")
    elif y is not None:
        parts.append(f"异动前紧张度 {y:.0f}/100")

    # ② 事件后紧张度是否回落(不确定性出清的指纹)
    if s["iv_crush_pending"]:
        parts.append("事件后能否松口气·待次日")
    elif s["iv_crush"] is not None:
        base = s.get("atm_iv") or 0
        rel = (s["iv_crush"] / base * 100) if base else 0
        if s["iv_crush"] >= 0:
            parts.append(f"事件后紧张度回落约{rel:.0f}%(不确定性出清)")
        else:
            parts.append("事件后紧张度不降反升")

    # ③ 有没有跌穿/突破关键押注位(买保护支撑 / 赌涨阻力)
    cw, pw = s.get("call_wall"), s.get("put_wall")
    if s["wall_breach"] == "up" and cw:
        parts.append(f"向上突破 ${cw['strike']:.0f} 赌涨阻力")
    elif s["wall_breach"] == "down" and pw:
        parts.append(f"向下跌穿 ${pw['strike']:.0f} 买保护支撑")
    elif cw or pw:
        segs = []
        if cw:
            segs.append(f"赌涨阻力 ${cw['strike']:.0f}")
        if pw:
            segs.append(f"买保护支撑 ${pw['strike']:.0f}")
        parts.append("未破关键位(" + " / ".join(segs) + ")")

    phrase = " · ".join(parts) + f"  〔样本{s['n_history']}天〕"

    hits = scan_forward(phrase)
    return (None if hits else phrase), bool(hits), hits


def scan_forward(phrase: str) -> list[str]:
    """期权措辞的前瞻扫描 = attribution 通用词表 ∪ 期权专属词表。

    抽成独立函数供 eval harness(Layer 1 红线回归)直接调,避免 harness 复制词表。
    """
    try:
        import attribution
        hits = attribution._scan_forward(phrase)
    except Exception:  # noqa: BLE001 — 兜底不该因 import 失败而炸
        hits = []
    return sorted(set(hits) | {m.group(0) for m in _OPT_FORWARD_RE.finditer(phrase)})


if __name__ == "__main__":
    import sys
    sym = sys.argv[1] if len(sys.argv) > 1 else "SMCI"
    dt = sys.argv[2] if len(sys.argv) > 2 else "2026-07-21"
    r = compute(sym, dt)
    print(f"── {sym} {dt} ──")
    for k, v in r.items():
        print(f"  {k}: {v}")
