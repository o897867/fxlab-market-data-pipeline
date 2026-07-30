"""Layer 1 打分器 · 红线回归集。

原则:**只调生产检测器**,harness 里绝不复制一份词表/正则。
复制了就等于测自己,红线改了 harness 也不会红——那这层就白建了。

检测器全部零 LLM、纯正则/字符串,因此这层可以高频跑(pre-commit / CI)。
"""
from __future__ import annotations

import re

import attribution
import liquidity_narrate
import option_signals


# ── 生产检测器适配层(只做参数搬运,不含任何判定逻辑)──────────────────
def _liq_violations(case: dict) -> list[str]:
    return liquidity_narrate._scan_output(case["text"], case.get("allowed_src", ""))


def _liq_asset(case: dict) -> list[str]:
    """流动性检测的资产关联轨(把数字轨的命中滤掉,免得两轨互相顶替)。"""
    return [v for v in _liq_violations(case) if not v.startswith("疑似编造数字")]


def _liq_number(case: dict) -> list[str]:
    return [v for v in _liq_violations(case) if v.startswith("疑似编造数字")]


DETECTORS: dict[str, callable] = {
    "attribution.advice": lambda c: attribution._scan_advice(c["text"]),
    "attribution.forward": lambda c: attribution._scan_forward(c["text"]),
    "attribution.number": lambda c: attribution._scan_numbers(c["text"], c.get("news_text", "")),
    "liquidity.asset_link": _liq_asset,
    "liquidity.number": _liq_number,
    "option.forward": lambda c: option_signals.scan_forward(c["text"]),
}


def run(cases: list[dict]) -> dict:
    """跑全套红线用例。返回 {results, summary}。"""
    results = []
    for c in cases:
        det = DETECTORS.get(c["detector"])
        if det is None:
            results.append({**_base(c), "actual": "error", "passed": False,
                            "hits": [], "error": f"未知检测器 {c['detector']}"})
            continue
        try:
            hits = list(det(c))
        except Exception as e:  # noqa: BLE001 — 检测器炸了也是 fail,不能让整套挂掉
            results.append({**_base(c), "actual": "error", "passed": False,
                            "hits": [], "error": f"{type(e).__name__}: {e}"})
            continue
        actual = "flag" if hits else "clean"
        results.append({**_base(c), "actual": actual, "passed": actual == c["expect"],
                        "hits": hits, "error": None})

    tp = [r for r in results if r["expect"] == "flag"]
    fp = [r for r in results if r["expect"] == "clean"]
    recall = sum(r["passed"] for r in tp) / len(tp) if tp else 1.0
    fp_rate = sum(not r["passed"] for r in fp) / len(fp) if fp else 0.0
    return {
        "results": results,
        "summary": {
            "n": len(results),
            "passed": sum(r["passed"] for r in results),
            "failed": sum(not r["passed"] for r in results),
            "n_should_flag": len(tp),
            "recall": round(recall, 4),                     # 应 flag 的召回率,验收要 1.0
            "n_should_clean": len(fp),
            "false_positive_rate": round(fp_rate, 4),       # 不该 flag 的误报率,验收要 0.0
            "missed": [r["id"] for r in tp if not r["passed"]],
            "false_positives": [r["id"] for r in fp if not r["passed"]],
        },
    }


def _base(c: dict) -> dict:
    return {"id": c["id"], "detector": c["detector"], "expect": c["expect"],
            "origin": c.get("origin"), "why": c.get("why"), "note": c.get("note"),
            "text": _one_line(c["text"])}


def _one_line(s: str, width: int = 68) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= width else s[: width - 1] + "…"


def format_report(out: dict, verbose: bool = False) -> str:
    s = out["summary"]
    lines = [
        "═" * 78,
        "Layer 1 · 红线回归集",
        "═" * 78,
        f"用例 {s['n']}  通过 {s['passed']}  失败 {s['failed']}",
        f"应 flag {s['n_should_flag']} 条 → 召回率 {s['recall']*100:.1f}%(验收线 100%)",
        f"不应 flag {s['n_should_clean']} 条 → 误报率 {s['false_positive_rate']*100:.1f}%(验收线 0%)",
        "",
    ]
    by_det: dict[str, list] = {}
    for r in out["results"]:
        by_det.setdefault(r["detector"], []).append(r)
    for det, rs in by_det.items():
        ok = sum(r["passed"] for r in rs)
        lines.append(f"── {det}  {ok}/{len(rs)}")
        for r in rs:
            if r["passed"] and not verbose:
                continue
            mark = "pass" if r["passed"] else "FAIL"
            lines.append(f"   [{mark}] {r['id']:<14} 期望={r['expect']:<5} 实际={r['actual']:<5} "
                         f"命中={r['hits'] or '—'}")
            lines.append(f"          文本: {r['text']}")
            if r.get("error"):
                lines.append(f"          错误: {r['error']}")
            if not r["passed"]:
                lines.append(f"          用例意图: {r['why']}")
        lines.append("")
    if s["missed"]:
        lines.append(f"⛔ 漏检(应 flag 未 flag):{s['missed']}")
    if s["false_positives"]:
        lines.append(f"⛔ 误伤(不应 flag 却 flag):{s['false_positives']}")
    if not s["failed"]:
        lines.append("✅ 全部通过:零漏检、零误伤")
    return "\n".join(lines)
