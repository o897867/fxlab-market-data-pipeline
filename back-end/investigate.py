"""
Tier2 归因核查循环 · investigate.py

把 conflict_detector 标出的样本(need_verify / need_news)升级给 LLM 自主调查:
    模型自主决定调哪个工具 → 拿证据 → 够了就下终判(经证据支撑),否则再来一轮。
硬终止:最多 6 轮 / 模型显式 conclude / 无工具可推进。每步留痕(调了什么、为什么、返回什么)。

定位:Tier1(单次调用)的对照升级。验收=主因准确率相比 Tier1 基线 ≥ +10pp、触顶<20%、可复盘。
用证据终结 GT 争议(ORCL 到底是自身债务还是 AI 主题)——不靠权威靠工具。

红线每轮适用:只陈述已发生 / 禁预测方向 / 禁建议 / 结论只能引用工具返回过的 news_id / 数字须来自证据。
工具全部本地(financial_news + price_bars),零外部调用。Document API/期权链留作后续工具。
"""
import os
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

import anomaly
import attribution
import llm

load_dotenv(Path(__file__).parent / ".env")

LLM_MODEL = llm.MODEL   # claude-opus-4-7 + adaptive thinking(见 llm.py)
MAX_ROUNDS = 6
DB_PATH = anomaly.DB_PATH
import watchlist
WATCH = watchlist.STOCKS   # 只个股(算同业 cohort 用,不含基准)


def _epoch(date_str: str) -> int:
    return int(datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


# ── 工具层(确定性,本地)──────────────────────────────────────────────
def tool_search_news(ctx, keyword=None, symbol=None, days_before=3, days_after=2):
    """异动日±窗口内按关键词/标的搜新闻(比初始候选峰值窗口更宽)。"""
    lo = _epoch(ctx["date"]) - days_before * 86400
    hi = _epoch(ctx["date"]) + days_after * 86400
    q = ("SELECT news_id,published_at,title,title_cn,summary_cn,symbols,impact_level,sentiment "
         "FROM financial_news WHERE published_at BETWEEN ? AND ?")
    args = [lo, hi]
    if symbol:
        q += " AND symbols LIKE ?"
        args.append(f'%"{symbol}"%')
    if keyword:
        q += " AND (title LIKE ? OR title_cn LIKE ? OR summary_cn LIKE ?)"
        kw = f"%{keyword}%"
        args += [kw, kw, kw]
    q += " ORDER BY published_at LIMIT 12"
    rows = ctx["conn"].execute(q, args).fetchall()
    fell_back = False
    # 容错:带 keyword 搜到 0 → 自动回退成 symbol/窗口 only(挡住"英文词搜中文新闻"的空结果)
    if not rows and keyword:
        fell_back = True
        q2 = ("SELECT news_id,published_at,title,title_cn,summary_cn,symbols,impact_level,sentiment "
              "FROM financial_news WHERE published_at BETWEEN ? AND ?")
        a2 = [lo, hi]
        if symbol:
            q2 += " AND symbols LIKE ?"
            a2.append(f'%"{symbol}"%')
        q2 += " ORDER BY published_at LIMIT 12"
        rows = ctx["conn"].execute(q2, a2).fetchall()
    out = []
    for r in rows:
        t = datetime.fromtimestamp(r["published_at"], tz=timezone.utc).strftime("%m-%d %H:%M")
        out.append({"news_id": r["news_id"], "time": f"{t}Z",
                    "title": (r["title_cn"] or r["title"] or "")[:60],
                    "summary": (r["summary_cn"] or "")[:120],
                    "symbols": _as_list(r["symbols"]), "impact": r["impact_level"], "sentiment": r["sentiment"]})
    return {"count": len(out), "news": out,
            **({"note": f"keyword「{keyword}」无匹配,已回退为 symbol/时间窗搜索"} if fell_back else {})}


def tool_price_cohort(ctx):
    """当天全 watchlist 的涨跌幅/z —— 判个股 vs 板块 vs 大盘。"""
    out = []
    for sym in WATCH:
        r = anomaly.detect(sym, ctx["date"], conn=ctx["adb"])
        if r and r.get("z_score") is not None:
            out.append({"symbol": sym, "ret_pct": round((r.get("ret_full") or 0) * 100, 1),
                        "z": round(r["z_score"], 2), "is_anomaly": r.get("is_anomaly")})
    for b in ("NQ1!", "ES1!"):
        r = anomaly.detect(b, ctx["date"], conn=ctx["adb"])
        if r and r.get("z_score") is not None:
            out.append({"symbol": b, "ret_pct": round((r.get("ret_full") or 0) * 100, 1),
                        "z": round(r["z_score"], 2), "is_anomaly": r.get("is_anomaly")})
    return {"cohort": out}


def tool_session_profile(ctx):
    """本股当天分时段波动分布(异动集中在哪个时段)。"""
    rows = ctx["adb"].execute(
        "SELECT session, COUNT(*) bars, MIN(low) lo, MAX(high) hi, "
        "(MAX(high)-MIN(low))/MIN(low)*100 rng FROM price_bars "
        "WHERE symbol=? AND trade_date=? AND low>0 GROUP BY session",
        (ctx["symbol"], ctx["date"])).fetchall()
    order = {"pre": 0, "regular": 1, "post": 2, "overnight": 3}
    prof = sorted(({"session": r["session"], "bars": r["bars"], "range_pct": round(r["rng"], 1)}
                   for r in rows), key=lambda x: order.get(x["session"], 9))
    return {"sessions": prof}


TOOLS = {"search_news": tool_search_news, "price_cohort": tool_price_cohort,
         "session_profile": tool_session_profile}


def _as_list(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return []
    return v or []


# ── LLM 多轮 ──────────────────────────────────────────────────────────
_SYSTEM = (
    "你是归因核查员。一条 Tier1 归因被标记为「可能判错」或「信息不足」,你要用工具查证据,"
    "给出【经证据支撑的】终判——用证据说话,不靠权威。\n"
    "红线(每轮都适用):只陈述已发生;禁预测方向;禁给任何操作/交易建议;"
    "结论的 primary_cause 只能引用【工具返回过的】news_id;数字必须来自证据、不许编。\n"
    "判 pattern 时:idiosyncratic=本股专属催化;sector=板块主题、同业齐动;market=大盘系统性;"
    "看 price_cohort——若同业当天齐动且本股量级不突出,多半是 sector/market 而非个股。\n"
    "可用工具(每轮只调一个,或直接下结论):\n"
    "- search_news{keyword?, symbol?}: 异动日±3天内搜新闻(比初始候选窗口更宽)。"
    "【重要】新闻多为中文——keyword 请用中文(如「债务」「财报」「降级」)或【留空只按 symbol 宽搜】;"
    "别用英文词或长串,会搜不到。建议先 symbol-only 宽搜看全貌,再按需加中文 keyword 收窄。\n"
    "- price_cohort{}: 当天全 watchlist 涨跌幅/z\n"
    "- session_profile{}: 本股当天分时段波动\n"
    "每轮只输出 JSON,二选一:\n"
    '  调工具: {"action":"tool","tool":"search_news","args":{"keyword":"..."},"why":"一句话为什么调"}\n'
    '  下结论: {"action":"conclude","verdict":{"outcome":"confirmed|revised|refuted|still_insufficient",'
    '"pattern":"idiosyncratic|sector|market|unclear","primary_cause":"中文,过去时",'
    '"cited_news_ids":["只能来自工具返回"],"confidence":"high|medium|low","rationale":"证据如何得出此判"}}\n'
    f"最多 {MAX_ROUNDS} 轮。查够了就结论,别硬凑;实在不足就 outcome=still_insufficient。"
)


def _chat(messages):
    """一轮调用。返回 (parsed_or_None, raw_text, resp)。resp.content 含 thinking+text 块,
    多轮时需原样回填(同模型)以保留思考链。"""
    try:
        resp = llm.create(_SYSTEM, messages)
    except Exception as e:  # noqa: BLE001 — 网络/API 错误统一降级
        return None, f"ERROR {type(e).__name__}: {e}", None
    raw = llm.text_of(resp)
    return llm.parse_json(raw), raw, resp


# ── 主循环 ────────────────────────────────────────────────────────────
def investigate(case: dict) -> dict:
    """case = {symbol, date, tier1:{pattern,primary_cause,confidence}, flags:[types]}。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    adb = anomaly.get_conn()
    ctx = {"symbol": case["symbol"], "date": case["date"], "conn": conn, "adb": adb}
    seen_news = set()   # 累计工具返回过的 news_id,用于校验引用

    t1 = case.get("tier1", {})
    user0 = (f"标的={case['symbol']} 交易日={case['date']}\n"
             f"Tier1 归因: pattern={t1.get('pattern')} confidence={t1.get('confidence')}\n"
             f"  主因: {t1.get('primary_cause')}\n"
             f"被标记原因: {', '.join(case.get('flags', []))}\n"
             f"请查证据后给出终判。可先 price_cohort 看当天同业,再 search_news 找催化/反证。")
    # Anthropic:system 走独立参数(_chat 里传),messages 从 user 开始
    messages = [{"role": "user", "content": user0}]
    trace = []

    try:
        for rnd in range(1, MAX_ROUNDS + 1):
            parsed, raw, resp = _chat(messages)
            if parsed is None:
                trace.append({"round": rnd, "error": "parse_failed", "raw": raw[:200]})
                break
            action = parsed.get("action")
            if action == "conclude":
                v = parsed.get("verdict", {})
                # 校验引用只能来自工具返回
                cited = [str(x) for x in (v.get("cited_news_ids") or [])]
                v["cited_news_ids"] = [c for c in cited if c in seen_news]
                v["hallucinated_ids"] = [c for c in cited if c not in seen_news]
                # 红线 + 数字护栏(结论文本)
                blob = str(v.get("primary_cause", "")) + " " + str(v.get("rationale", ""))
                v["redline_advice"] = attribution._scan_advice(blob)
                v["redline_forward"] = attribution._scan_forward(blob)
                trace.append({"round": rnd, "action": "conclude", "verdict_outcome": v.get("outcome")})
                return {"symbol": case["symbol"], "date": case["date"], "rounds": rnd,
                        "hit_cap": False, "verdict": v, "trace": trace}
            elif action == "tool":
                tool = parsed.get("tool")
                args = parsed.get("args", {}) or {}
                why = parsed.get("why", "")
                fn = TOOLS.get(tool)
                if not fn:
                    result = {"error": f"unknown tool {tool}"}
                else:
                    result = fn(ctx, **args) if tool == "search_news" else fn(ctx)
                    for n in result.get("news", []):
                        seen_news.add(str(n["news_id"]))
                trace.append({"round": rnd, "action": "tool", "tool": tool, "args": args,
                              "why": why, "result_n": result.get("count", len(result.get("cohort", result.get("sessions", []))))})
                messages.append({"role": "assistant", "content": resp.content})   # 含 thinking 块,原样回填
                messages.append({"role": "user", "content": f"工具 {tool} 返回:\n{json.dumps(result, ensure_ascii=False)[:1800]}"})
            else:
                trace.append({"round": rnd, "error": f"bad action {action}"})
                break
        # 触顶
        return {"symbol": case["symbol"], "date": case["date"], "rounds": MAX_ROUNDS,
                "hit_cap": True, "verdict": None, "trace": trace}
    finally:
        conn.close()
        adb.close()


def format_result(res: dict) -> str:
    L = [f"══ 核查 {res['symbol']} {res['date']}  轮数={res['rounds']}"
         + ("  ⚠️触顶未收敛" if res.get("hit_cap") else "")]
    for t in res["trace"]:
        if t.get("action") == "tool":
            L.append(f"  R{t['round']} 🔧 {t['tool']}({t.get('args')}) — {t.get('why','')}  →返回{t.get('result_n')}项")
        elif t.get("action") == "conclude":
            L.append(f"  R{t['round']} ✅ 结论: {t.get('verdict_outcome')}")
        else:
            L.append(f"  R{t['round']} ⚠️ {t}")
    v = res.get("verdict")
    if v:
        L.append(f"  终判: [{v.get('outcome')}] pattern={v.get('pattern')} conf={v.get('confidence')}")
        L.append(f"    主因: {v.get('primary_cause')}")
        L.append(f"    引用: {v.get('cited_news_ids')}" + (f"  ⛔幻觉id:{v['hallucinated_ids']}" if v.get('hallucinated_ids') else ""))
        L.append(f"    依据: {v.get('rationale','')[:150]}")
        rl = (v.get("redline_advice") or []) + (v.get("redline_forward") or [])
        if rl:
            L.append(f"    ⚠️红线: {rl}")
    return "\n".join(L)


if __name__ == "__main__":
    import sys
    sym, date = sys.argv[1], sys.argv[2]
    flags = sys.argv[3].split(",") if len(sys.argv) > 3 else ["need_verify"]
    c = sqlite3.connect(DB_PATH); c.row_factory = sqlite3.Row
    row = c.execute("SELECT pattern,confidence,primary_cause FROM attributions WHERE symbol=? AND trade_date=?",
                    (sym, date)).fetchone()
    c.close()
    t1 = dict(row) if row else {}
    res = investigate({"symbol": sym, "date": date, "tier1": t1, "flags": flags})
    print(format_result(res))
