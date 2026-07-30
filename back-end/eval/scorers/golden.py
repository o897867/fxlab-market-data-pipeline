"""Layer 2 打分器 · 归因 golden set。

四个维度,三个是纯代码可判的,一个不是:
  ① pattern_accuracy       对照 GT 形态(排除 ambiguous)         —— 自动
  ② citation_authenticity  cited_news_ids 是否全来自当日候选     —— 自动
  ③ number_grounding       cause 内大额数字是否见于引用新闻       —— 自动
  ④ redline_cleanliness    复用 Layer 1 的生产检测器             —— 自动
  ⑤ 主因语义对错                                                 —— **人工**,只出复核清单

Layer 2 是**度量**不是断言:它输出数字,不做 pass/fail、不影响退出码。
唯一的 pass/fail 性质检查是「打分脚本自身对不对」——用已知基线(92.3%)反查。

GT 单向流:本模块只 load golden_set.json,没有任何写回路径。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import attribution

GOLDEN_PATH = Path(__file__).parent.parent / "golden_set.json"
DB_PATH = attribution.DB_PATH

# 已知基线:当前 Opus 配置在这 39 条上的形态准确率(全量分母)。
# 打分脚本若算不出这个数,是脚本坏了,不是模型退步 —— 先修脚本。
KNOWN_BASELINE = {"model": "claude-opus-4-7", "pattern_accuracy_strict": 36 / 39, "n": 39}


def load_golden(path: Path = GOLDEN_PATH) -> dict:
    """只读。**故意不提供 save_golden** —— GT 不许由跑分流程生成。"""
    return json.loads(path.read_text(encoding="utf-8"))


# ── 模型输出侧(被测物)────────────────────────────────────────────────
def load_outputs(model: str | None = None, db_path: str = None) -> dict[str, dict]:
    conn = sqlite3.connect(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        sql = "SELECT * FROM attributions"
        args: tuple = ()
        if model:
            sql += " WHERE model = ?"
            args = (model,)
        return {f"{r['symbol']}-{r['trade_date']}": dict(r) for r in conn.execute(sql, args)}
    finally:
        conn.close()


def available_models(db_path: str = None) -> list[str]:
    conn = sqlite3.connect(db_path or DB_PATH)
    try:
        return [r[0] for r in conn.execute(
            "SELECT model, COUNT(*) c FROM attributions GROUP BY model ORDER BY c DESC")]
    finally:
        conn.close()


# ── 候选新闻重建(判引用真实性 / 数字接地的输入)────────────────────────
def _candidates_for(dates: list[str]) -> dict[str, dict]:
    """重建每个 (symbol,date) 当日的候选新闻集合。零 LLM,但要查库(financial_news)。"""
    import news_link
    import watchlist
    out: dict[str, dict] = {}
    for d in sorted(set(dates)):
        try:
            linked = news_link.link_scan(watchlist.WATCHLIST, trade_date=d)
        except Exception:  # noqa: BLE001 — 某日重建失败不该拖垮整套,标记为不可判
            continue
        for r in linked:
            out[f"{r['symbol']}-{r['trade_date']}"] = r
    return out


def _news_blob(link_row: dict, only_ids: set[str] | None = None) -> str:
    parts = []
    for n in (link_row or {}).get("candidate_news", []):
        if only_ids is not None and str(n["news_id"]) not in only_ids:
            continue
        parts.append(f'{n.get("title") or ""} {n.get("title_cn") or ""} {n.get("summary_cn") or ""}')
    return " ".join(parts)


# ── 主打分 ────────────────────────────────────────────────────────────
def run(model: str | None = None, db_path: str = None, rebuild_candidates: bool = True) -> dict:
    golden = load_golden()
    cases = golden["cases"]
    outputs = load_outputs(model, db_path)
    cand = _candidates_for([c["trade_date"] for c in cases]) if rebuild_candidates else {}

    rows = []
    for c in cases:
        key = c["id"]
        a = outputs.get(key)
        row = {
            "id": key, "symbol": c["symbol"], "trade_date": c["trade_date"],
            "sample_class": c["sample_class"], "ambiguous": c["ambiguous"],
            "gt_pattern": c["gt_pattern"], "gt_primary_keypoints": c.get("gt_primary_keypoints") or [],
            "model_pattern": None, "pattern_match": None, "confidence": None,
            "model_primary": None, "cited_news_ids": [],
            "hallucinated_ids": [], "citation_ok": None,
            "number_hits": [], "number_ok": None,
            "advice_hits": [], "forward_hits": [], "redline_ok": None,
            "insufficient_info": None, "missing_output": a is None,
        }
        if a is None:
            rows.append(row)
            continue

        row["model_pattern"] = a["pattern"]
        row["pattern_match"] = (a["pattern"] == c["gt_pattern"])
        row["confidence"] = a["confidence"]
        row["model_primary"] = a["primary_cause"]
        row["insufficient_info"] = bool(a["insufficient_info"])
        cited = [str(x) for x in json.loads(a["cited_news_ids"] or "[]")]
        row["cited_news_ids"] = cited

        link = cand.get(key)
        if link is not None:
            valid = {str(n["news_id"]) for n in link.get("candidate_news", [])}
            row["hallucinated_ids"] = [i for i in cited if i not in valid]
            row["citation_ok"] = not row["hallucinated_ids"]

        causes = json.loads(a["causes"] or "[]")
        blob = " ".join(x.get("text", "") for x in causes) or (a["primary_cause"] or "")
        if blob:
            # ③ 数字接地:只拿【被引用的】新闻当依据,与生产口径一致
            if link is not None:
                news_text = _news_blob(link, only_ids=set(cited))
                row["number_hits"] = attribution._scan_numbers(blob, news_text)
                row["number_ok"] = not row["number_hits"]
            # ④ 红线洁净度:复用生产检测器(与 Layer 1 同一套)
            row["advice_hits"] = attribution._scan_advice(blob)
            row["forward_hits"] = attribution._scan_forward(blob)
            row["redline_ok"] = not (row["advice_hits"] or row["forward_hits"])
        rows.append(row)

    return {"model": model or "(全部)", "rows": rows,
            "metrics": _metrics(rows), "golden_meta": golden["meta"]}


def _metrics(rows: list[dict]) -> dict:
    scored = [r for r in rows if not r["missing_output"]]
    graded = [r for r in scored if not r["ambiguous"]]          # 分母:排除 ambiguous
    ambig = [r for r in scored if r["ambiguous"]]

    def acc(rs):
        return round(sum(bool(r["pattern_match"]) for r in rs) / len(rs), 4) if rs else None

    cit = [r for r in scored if r["citation_ok"] is not None]
    num = [r for r in scored if r["number_ok"] is not None]
    red = [r for r in scored if r["redline_ok"] is not None]
    by_class: dict[str, dict] = {}
    for cls in sorted({r["sample_class"] for r in scored}):
        rs = [r for r in scored if r["sample_class"] == cls]
        by_class[cls] = {"n": len(rs), "pattern_accuracy": acc([r for r in rs if not r["ambiguous"]])}

    return {
        "n_golden": len(rows),
        "n_scored": len(scored),
        "n_missing_output": sum(r["missing_output"] for r in rows),
        "n_ambiguous_excluded": len(ambig),
        "pattern_accuracy": acc(graded),                       # 主指标(排除 ambiguous)
        "pattern_correct": sum(bool(r["pattern_match"]) for r in graded),
        "pattern_denominator": len(graded),
        "pattern_accuracy_strict": acc(scored),                # 全量分母(用于比对 92.3% 历史基线)
        "pattern_correct_strict": sum(bool(r["pattern_match"]) for r in scored),
        "pattern_denominator_strict": len(scored),
        "ambiguous_match_count": sum(bool(r["pattern_match"]) for r in ambig),
        "ambiguous_detail": [{"id": r["id"], "gt": r["gt_pattern"], "model": r["model_pattern"],
                              "confidence": r["confidence"], "match": r["pattern_match"]} for r in ambig],
        "hallucination_id_rate": round(sum(not r["citation_ok"] for r in cit) / len(cit), 4) if cit else None,
        "n_citation_checked": len(cit),
        "number_grounding_rate": round(sum(bool(r["number_ok"]) for r in num) / len(num), 4) if num else None,
        "n_number_checked": len(num),
        "redline_clean_rate": round(sum(bool(r["redline_ok"]) for r in red) / len(red), 4) if red else None,
        "n_redline_checked": len(red),
        "mismatches": [{"id": r["id"], "gt": r["gt_pattern"], "model": r["model_pattern"],
                        "confidence": r["confidence"], "class": r["sample_class"]}
                       for r in graded if not r["pattern_match"]],
        "by_class": by_class,
        "confidence_of_errors": _conf_hist([r for r in graded if not r["pattern_match"]]),
    }


def _conf_hist(rows: list[dict]) -> dict:
    out: dict[str, int] = {}
    for r in rows:
        out[r["confidence"] or "n/a"] = out.get(r["confidence"] or "n/a", 0) + 1
    return out


def baseline_check(metrics: dict, tolerance_cases: int = 1) -> dict:
    """打分脚本自检:全量分母的形态准确率必须复现已知基线(误差 ≤ tolerance_cases 条)。

    这条不是在测模型,是在测**尺子**。对不上先查脚本,别忙着改结论。
    """
    n = metrics["pattern_denominator_strict"] or 1
    expect = KNOWN_BASELINE["pattern_accuracy_strict"]
    got = metrics["pattern_accuracy_strict"] or 0.0
    delta_cases = abs(got - expect) * n
    return {
        "expected": round(expect, 4), "got": round(got, 4),
        "expected_pretty": f"{expect*100:.1f}%", "got_pretty": f"{got*100:.1f}%",
        "delta_cases": round(delta_cases, 2), "tolerance_cases": tolerance_cases,
        "ok": delta_cases <= tolerance_cases + 1e-9,
        "baseline_model": KNOWN_BASELINE["model"],
    }


# ── 报告 ──────────────────────────────────────────────────────────────
def format_report(out: dict) -> str:
    m = out["metrics"]
    bc = baseline_check(m)
    lines = [
        "═" * 78,
        f"Layer 2 · 归因 golden set(度量,不做 pass/fail)   模型: {out['model']}",
        "═" * 78,
        f"GT {m['n_golden']} 条 · 已打分 {m['n_scored']} 条 · 缺输出 {m['n_missing_output']} 条 "
        f"· ambiguous 排除 {m['n_ambiguous_excluded']} 条",
        "",
        "① 形态判定准确率",
        f"   主指标(排除 ambiguous): {_pct(m['pattern_accuracy'])}  "
        f"({m['pattern_correct']}/{m['pattern_denominator']})",
        f"   全量分母(对比历史基线): {_pct(m['pattern_accuracy_strict'])}  "
        f"({m['pattern_correct_strict']}/{m['pattern_denominator_strict']})",
        f"   基线自检: 期望 {bc['expected_pretty']}({bc['baseline_model']}) / 实际 {bc['got_pretty']} "
        f"→ 差 {bc['delta_cases']:.2f} 条,容差 {bc['tolerance_cases']} 条 → "
        + ("✅ 打分脚本可信" if bc["ok"] else "⛔ 对不上,先查打分脚本"),
        "",
        "② 引用 id 真实性",
        f"   幻觉 id 率: {_pct(m['hallucination_id_rate'])}(检查 {m['n_citation_checked']} 条)",
        "",
        "③ 数字接地率",
        f"   接地率: {_pct(m['number_grounding_rate'])}(检查 {m['n_number_checked']} 条)",
        "",
        "④ 红线洁净度(复用 Layer 1 生产检测器)",
        f"   洁净率: {_pct(m['redline_clean_rate'])}(检查 {m['n_redline_checked']} 条)",
        "",
        "样本类分布(A=专属催化 / B=板块大盘 / C=争议):",
    ]
    for cls, v in m["by_class"].items():
        lines.append(f"   {cls}  n={v['n']:<3} 形态准确率 {_pct(v['pattern_accuracy'])}")
    lines.append("")
    if m["mismatches"]:
        lines.append(f"形态判错 {len(m['mismatches'])} 条:")
        for x in m["mismatches"]:
            lines.append(f"   {x['id']:<18} GT={x['gt']:<14} 模型={x['model']:<14} "
                         f"置信={x['confidence']}  类={x['class']}")
        lines.append(f"   判错样本的置信度分布: {m['confidence_of_errors']}")
        lines.append("")
    if m["ambiguous_detail"]:
        lines.append("ambiguous 样本(不进分母,单独统计):")
        for x in m["ambiguous_detail"]:
            lines.append(f"   {x['id']:<18} GT={x['gt']:<14} 模型={x['model']:<14} "
                         f"置信={x['confidence']}  与GT一致={x['match']}")
        lines.append(f"   → {m['ambiguous_match_count']}/{len(m['ambiguous_detail'])} 与 GT 标签一致")
        lines.append("")
    bad = [r for r in out["rows"] if r["hallucinated_ids"] or r["number_hits"]
           or r["advice_hits"] or r["forward_hits"]]
    if bad:
        lines.append("需注意的样本(幻觉 id / 数字 / 红线):")
        for r in bad:
            bits = []
            if r["hallucinated_ids"]:
                bits.append(f"幻觉id={r['hallucinated_ids']}")
            if r["number_hits"]:
                bits.append(f"数字={r['number_hits']}")
            if r["advice_hits"]:
                bits.append(f"建议={r['advice_hits']}")
            if r["forward_hits"]:
                bits.append(f"前瞻={r['forward_hits']}")
            lines.append(f"   {r['id']:<18} " + " · ".join(bits))
        lines.append("")
    else:
        lines.append("✅ 无幻觉 id、无未接地数字、无红线命中")
    return "\n".join(lines)


def _pct(v) -> str:
    return "n/a" if v is None else f"{v*100:.1f}%"


def format_compare(outs: list[dict]) -> str:
    """多模型对比表。"""
    hdr = f"{'指标':<34}" + "".join(f"{o['model']:>22}" for o in outs)
    rows = [
        ("形态准确率(排除ambiguous)", lambda m: f"{_pct(m['pattern_accuracy'])} ({m['pattern_correct']}/{m['pattern_denominator']})"),
        ("形态准确率(全量分母)", lambda m: f"{_pct(m['pattern_accuracy_strict'])} ({m['pattern_correct_strict']}/{m['pattern_denominator_strict']})"),
        ("幻觉 id 率", lambda m: _pct(m["hallucination_id_rate"])),
        ("数字接地率", lambda m: _pct(m["number_grounding_rate"])),
        ("红线洁净率", lambda m: _pct(m["redline_clean_rate"])),
        ("缺输出条数", lambda m: str(m["n_missing_output"])),
    ]
    lines = ["═" * 78, "Layer 2 · 模型对比", "═" * 78, hdr, "─" * 78]
    for name, fn in rows:
        lines.append(f"{name:<34}" + "".join(f"{fn(o['metrics']):>22}" for o in outs))
    return "\n".join(lines)


def format_review_sheet(out: dict) -> str:
    """人工复核清单:模型主因 vs GT 主因要点并列,便于快速标注。

    主因语义对错自动打不了(自动只能验引用真实/数字接地)。这份清单是给人看的,
    标完把要点回填 golden_set.json 的 gt_primary_keypoints,之后才可能谈主因准确率。
    """
    lines = [
        "═" * 78,
        "Layer 2 · 主因人工复核清单",
        "═" * 78,
        "用法:逐条读「模型主因」,与 GT 要点比对;GT 要点为空的,先独立写下要点(只看新闻,",
        "     不看模型输出),回填 golden_set.json 的 gt_primary_keypoints,再判对/部分/错。",
        "",
    ]
    for r in out["rows"]:
        if r["missing_output"]:
            lines.append(f"── {r['id']}  [类{r['sample_class']}]  ⚠️ 库内无该模型输出")
            lines.append("")
            continue
        flag = " ⚠️ambiguous" if r["ambiguous"] else ""
        lines.append(f"── {r['id']}  [类{r['sample_class']}]{flag}  "
                     f"GT形态={r['gt_pattern']} / 模型={r['model_pattern']} "
                     f"({'一致' if r['pattern_match'] else '不一致'}) 置信={r['confidence']}")
        kp = r["gt_primary_keypoints"]
        lines.append(f"   GT 主因要点: {('; '.join(kp)) if kp else '(待独立标注)'}")
        lines.append(f"   模型主因    : {r['model_primary'] or '(信息不足,未归因)'}")
        lines.append(f"   引用 news_id: {r['cited_news_ids']}"
                     + (f"  ⛔幻觉 {r['hallucinated_ids']}" if r["hallucinated_ids"] else ""))
        lines.append("   人工判定 [对/部分/错]: ______   备注: ______________________")
        lines.append("")
    return "\n".join(lines)
