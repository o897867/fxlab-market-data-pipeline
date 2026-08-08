"""
Tier1 归因冲突检测器 · conflict_detector.py

在**不调模型**的前提下,标出值得二次验证的归因。两条独立轨道(测的东西不同,不混):

  compliance_flags   —— 措辞是否越线(红线 advice/forward)。处置=改写,不调查。
  investigation_triggers —— 归因是否可能判错。处置=升级给 LLM 调查。

investigation 触发条件(含代码可检测、与模型自信度无关的矛盾——因为模型最危险的错
恰是它最自信的那些):
  A. insufficient_info   —— LLM 自认候选新闻不足以归因
  B. low_confidence      —— LLM 自评低置信
  C. thin_evidence       —— 单引用且非高影响,或有 cause 无证据
  D. temporal_gap        —— 主因催化落在异动时段窗口外
  E. number_flag         —— 数字护栏命中(事实性错误)
  F. pattern_dispersion_mismatch  —— 主因引用新闻本身弥散度与形态相悖
  G. pattern_confidence_mismatch  —— 判 idiosyncratic + 高置信,但主因新闻 peers≥4(高置信高弥散=危险)
  H. benchmark_pattern_conflict   —— 判 idiosyncratic 但当天同 watchlist ≥3 只票同向异动
       (纯价格判据,绕开新闻质量与 GT 争议:同业齐动 = 不是个股事件)
"""
import json

import attribution  # 复用红线扫描器,保证用"当前"词表(修完"将"立即生效)


def _as_list(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return []
    return v or []


def detect_conflicts(attribution_row: dict, link_result: dict | None, cohort: list | None = None) -> dict:
    a = attribution_row
    L = link_result or {}
    cand = L.get("candidate_news", []) or []
    compliance, investigation = [], []

    # ── 合规轨道:用当前词表重扫存活 cause 文本(修完"将"立即反映,无需重算 LLM)──
    causes = _as_list(a.get("causes"))
    blob = " ".join([str(c.get("text", "")) for c in causes]) if causes else str(a.get("primary_cause") or "")
    adv, fwd = attribution._scan_advice(blob), attribution._scan_forward(blob)
    if adv:
        compliance.append({"type": "redline_advice", "severity": "medium", "detail": f"建议类措辞:{adv}"})
    if fwd:
        compliance.append({"type": "redline_forward", "severity": "medium", "detail": f"前瞻类措辞:{fwd}"})

    # ── 调查轨道 ──
    # A0. web 档:证据来自联网补搜,不是库内新闻。库内口径的判据(单薄引用/时点窗口/
    #     弥散度)全部无从计算,硬套只会把每条 web 档都推去 Tier2——而 Tier2 的工具只搜
    #     本地库,搜不到任何新东西。这里只保留与证据源无关的判据。
    if a.get("evidence_tier") == "web":
        if a.get("number_flag"):
            investigation.append({"type": "number_flag", "severity": "high",
                                  "detail": f"数字疑似幻觉:{a.get('number_hits')}"})
        if a.get("confidence") == "low":
            investigation.append({"type": "low_confidence", "severity": "medium",
                                  "detail": "模型置信度=low(证据来自联网补搜)"})
        if not _as_list(a.get("web_sources")):
            investigation.append({"type": "thin_evidence", "severity": "high",
                                  "detail": "标为 web 档但无任何搜索来源"})
        return {"compliance": compliance, "investigation": investigation}

    # A. insufficient_info(LLM 自认新闻不足)——最强调查信号
    if a.get("insufficient_info"):
        investigation.append({"type": "insufficient_info", "severity": "high",
                              "detail": "LLM 判定候选新闻不足以归因"})
        return {"compliance": compliance, "investigation": investigation}  # 无 causes,后续信号无从算

    pat = a.get("pattern")
    conf = a.get("confidence")
    ret = a.get("ret_full") or 0
    cited = _as_list(a.get("cited_news_ids"))
    idx = {str(n["news_id"]): n for n in cand}
    primary = next((c for c in causes if c.get("role") == "primary"), causes[0] if causes else None)
    pids = [str(x) for x in (primary.get("news_ids") or [])] if primary else []
    prim_news = [idx[p] for p in pids if p in idx]
    prim_avg = (sum(len(n.get("symbols") or []) for n in prim_news) / len(prim_news)) if prim_news else None

    # B. low_confidence
    if conf == "low":
        investigation.append({"type": "low_confidence", "severity": "medium", "detail": "模型置信度=low"})

    # C. thin_evidence
    uncovered = any(not c.get("news_ids") for c in causes) if causes else True
    single_weak = False
    if len(cited) <= 1:
        n0 = prim_news[0] if prim_news else (idx.get(str(cited[0])) if cited else None)
        single_weak = str((n0 or {}).get("impact_level")).lower() != "high"
    if single_weak or uncovered:
        d = []
        if single_weak:
            d.append(f"仅{len(cited)}条引用且非高影响")
        if uncovered:
            d.append("有cause无证据支撑")
        investigation.append({"type": "thin_evidence", "severity": "high", "detail": ";".join(d)})

    # D. temporal_gap
    if prim_news and all(not n.get("in_window") for n in prim_news):
        offs = [n.get("offset_min") for n in prim_news if n.get("offset_min") is not None]
        near = min(offs, key=abs) if offs else None
        investigation.append({"type": "temporal_gap", "severity": "medium",
                              "detail": "主因催化落在异动时段窗口外" + (f"({near:+.0f}min)" if near is not None else "")})

    # E. number_flag
    if a.get("number_flag"):
        investigation.append({"type": "number_flag", "severity": "high",
                              "detail": f"数字疑似幻觉:{a.get('number_hits')}"})

    # F. pattern_dispersion_mismatch(主因新闻本身弥散度)
    if prim_avg is not None:
        if pat == "idiosyncratic" and prim_avg >= 5:
            investigation.append({"type": "pattern_dispersion_mismatch", "severity": "high",
                                  "detail": f"判idiosyncratic但主因新闻平均tag {prim_avg:.1f}只票(≥5)"})
        elif pat == "sector" and prim_avg <= 1.5:
            investigation.append({"type": "pattern_dispersion_mismatch", "severity": "high",
                                  "detail": f"判sector但主因新闻仅tag {prim_avg:.1f}只票(≤1.5)"})

    # G. pattern_confidence_mismatch(高置信 + 高弥散)
    if pat == "idiosyncratic" and conf == "high" and prim_avg is not None and prim_avg >= 4:
        investigation.append({"type": "pattern_confidence_mismatch", "severity": "high",
                              "detail": f"idiosyncratic+高置信,但主因新闻peers {prim_avg:.1f}(≥4)"})

    # H. benchmark_pattern_conflict(纯价格:同业齐动)
    #    量级门:本股 |z| 显著大于同侪(>2× 同向异动 |z| 中位)时不算齐动——它是自己的事
    #    (SMCI 07-21 z=7.57 vs 同侪~1.8,撞上反弹日但明显是个股催化,不该误标)。
    if pat == "idiosyncratic" and cohort:
        same_dir = [c for c in cohort if (c.get("ret_full") or 0) * ret > 0]
        if len(same_dir) >= 3:
            import statistics
            peer_z = sorted(abs(c.get("z_score") or 0) for c in same_dir if c["symbol"] != a["symbol"])
            med = statistics.median(peer_z) if peer_z else 0
            if med and abs(a.get("z_score") or 0) > 2 * med:
                pass  # 本股量级碾压同侪 → 判为个股事件,不触发
            else:
                syms = ",".join(sorted(c["symbol"] for c in same_dir))
                investigation.append({"type": "benchmark_pattern_conflict", "severity": "high",
                                      "detail": f"判idiosyncratic但当天{len(same_dir)}只票同向异动({syms})"})

    return {"compliance": compliance, "investigation": investigation}


# ── 全量报告 ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sqlite3
    from collections import Counter
    import anomaly
    import news_link

    import watchlist
    WATCH = watchlist.WATCHLIST
    BENCH = set(watchlist.BENCH)
    KNOWN = {("ORCL", "2026-05-29"), ("ORCL", "2026-07-13"),
             ("ORCL", "2026-07-16"), ("ORCL", "2026-07-21")}

    conn = sqlite3.connect(anomaly.DB_PATH)
    conn.row_factory = sqlite3.Row
    # 含 insufficient_info(它是最强调查信号),只排除大盘基准
    rows = conn.execute(
        "SELECT * FROM attributions WHERE symbol NOT IN ('NQ1!','ES1!') ORDER BY trade_date, symbol"
    ).fetchall()

    link_cache = {}

    def load_date(date):
        if date not in link_cache:
            link_cache[date] = {x["symbol"]: x for x in news_link.link_scan(WATCH, trade_date=date)}
        return link_cache[date]

    inv_hits, comp_hits, inv_types = [], [], Counter()
    for r in rows:
        a = dict(r)
        day = load_date(a["trade_date"])
        cohort = [v for k, v in day.items() if k not in BENCH]
        res = detect_conflicts(a, day.get(a["symbol"]), cohort)
        if res["investigation"]:
            inv_hits.append((a["symbol"], a["trade_date"], res["investigation"]))
            for c in res["investigation"]:
                inv_types[c["type"]] += 1
        if res["compliance"]:
            comp_hits.append((a["symbol"], a["trade_date"], res["compliance"]))

    n = len(rows)
    print(f"═══ 冲突检测(两轨道,n={n} 条个股含信息不足)═══\n")
    print(f"【调查轨道】触发 {len(inv_hits)}/{n} → {len(inv_hits)/n*100:.1f}%")
    for t, c in inv_types.most_common():
        print(f"    {t:<30} {c}")
    print(f"\n【合规轨道】触发 {len(comp_hits)}/{n} → {len(comp_hits)/n*100:.1f}%(改写措辞,不调查)")

    print("\n调查轨道触发清单:")
    for sym, dt, cs in inv_hits:
        types = ",".join(sorted({c["type"] for c in cs}))
        mark = "  ⟵ORCL已知争议" if (sym, dt) in KNOWN else ""
        print(f"  {sym:<5} {dt}  [{types}]{mark}")

    hit_known = sum(1 for sym, dt, _ in inv_hits if (sym, dt) in KNOWN)
    print(f"\n★ 数字:调查触发率 {len(inv_hits)/n*100:.1f}% | ORCL已知4条进调查 {hit_known}/4")
    conn.close()
