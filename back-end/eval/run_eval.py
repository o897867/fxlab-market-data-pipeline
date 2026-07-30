"""eval harness 主入口。

    python -m eval.run_eval --layer 1          # 红线回归(零成本,毫秒级)
    python -m eval.run_eval --layer 3          # 阈值与触发断言(零成本,离线)
    python -m eval.run_eval --layer 2          # 归因 golden set 打分(读库内已存输出,零 LLM)
    python -m eval.run_eval --all              # 全套
    python -m eval.run_eval --layer 3 --diff   # 与上一次运行比,列出触发状态变化明细
    python -m eval.run_eval --layer 2 --review-sheet   # 额外打印主因人工复核清单
    python -m eval.run_eval --layer 2 --compare claude-opus-4-7,deepseek-v4  # 多模型对比表
    python -m eval.run_eval --layer 2 --rerun --model claude-opus-4-7 --yes   # 真调模型重跑(花钱)

退出码:Layer 1 / Layer 3 失败 → 非 0(可挂 pre-commit / CI)。
        Layer 2 是度量不是断言,永不影响退出码。

每次运行落 eval/results/<时间戳>_<layer>.json,带配置指纹(模型、prompt 版本、阈值、GT 哈希),
便于回溯"哪次改动导致了退步"。
"""
from __future__ import annotations

import os
import sys
import json
import time
import hashlib
import argparse
import platform
from pathlib import Path
from datetime import datetime

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))          # back-end/ 进 path,好 import 生产模块

RESULTS_DIR = HERE / "results"
REDLINE_CASES = HERE / "redline_cases.json"
THRESHOLD_CASES = HERE / "threshold_cases.json"
GOLDEN_SET = HERE / "golden_set.json"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.exists() else "missing"


def _text_sha(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8"))
    return h.hexdigest()[:16]


def config_fingerprint() -> dict:
    """把「这次跑的到底是什么配置」记下来:模型、prompt 版本、红线词表、各层阈值。"""
    import attribution
    import anomaly
    import liquidity_push
    import liquidity_interpret
    import option_signals

    return {
        "model": attribution.LLM_MODEL,
        "prompt_version": _text_sha(attribution._SYSTEM, attribution._SCHEMA_HINT),
        "redline_wordlist_version": _text_sha(
            attribution._ADVICE_TERMS, attribution._FORWARD_TERMS, attribution._WHITELIST,
            attribution._PT_REPORTED_TERMS, attribution._PT_TERMS, option_signals._OPT_FORWARD),
        "thresholds": {
            "anomaly.SIGMA_MULTIPLIER": anomaly.SIGMA_MULTIPLIER,
            "anomaly.BENCHMARK_SIGMA": anomaly.BENCHMARK_SIGMA,
            "anomaly.VOL_WINDOW": anomaly.VOL_WINDOW,
            "anomaly.VOL_FLOOR": anomaly.VOL_FLOOR,
            "liquidity_push.SOFR_IORB_WARN_BP": liquidity_push.SOFR_IORB_WARN_BP,
            "liquidity_push.SOFR_IORB_JUMP_BP": liquidity_push.SOFR_IORB_JUMP_BP,
            "liquidity_push.RRP_BUFFER_B": liquidity_push.RRP_BUFFER_B,
            "liquidity_push.RRP_JUMP_MULT": liquidity_push.RRP_JUMP_MULT,
            "liquidity_push.SRF_FLOOR_B": liquidity_push.SRF_FLOOR_B,
            "liquidity_push.SRF_MAD_K": liquidity_push.SRF_MAD_K,
            "liquidity_interpret.FLAT_WOW_B": liquidity_interpret.FLAT_WOW_B,
            "liquidity_interpret.STRESS_WARN_BP": liquidity_interpret.STRESS_WARN_BP,
            "liquidity_interpret.RRP_DRAINED_B": liquidity_interpret.RRP_DRAINED_B,
        },
        "case_files": {
            "redline_cases.json": _sha(REDLINE_CASES),
            "threshold_cases.json": _sha(THRESHOLD_CASES),
            "golden_set.json": _sha(GOLDEN_SET),
        },
        "gt_sha256": _sha(GOLDEN_SET),       # 单列一份:GT 是尺子,改了必须显眼
        "python": platform.python_version(),
    }


def _load_cases(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def _latest_result(layer: str) -> dict | None:
    files = sorted(RESULTS_DIR.glob(f"*_layer{layer}.json"))
    if not files:
        return None
    return json.loads(files[-1].read_text(encoding="utf-8"))


def _save(layer: str, payload: dict) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    p = RESULTS_DIR / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_layer{layer}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return p


def _gt_drift_banner(prev: dict | None, cfg: dict) -> str | None:
    """GT 哈希与上次运行不同 → 打横幅。防「尺子跟着被测物动」的结构性护栏之一。"""
    if not prev:
        return None
    old = (prev.get("config") or {}).get("gt_sha256")
    if old and old != cfg["gt_sha256"]:
        return ("⚠️  GT CHANGED —— golden_set.json 自上次运行后被修改了\n"
                f"    上次 {old} → 本次 {cfg['gt_sha256']}\n"
                "    准确率变化里可能混着「尺子被挪动」的成分,先看 git diff eval/golden_set.json")
    return None


# ── 各层 ──────────────────────────────────────────────────────────────
def run_layer1(args, cfg) -> tuple[bool, dict, str]:
    from eval.scorers import redline
    cases = _load_cases(REDLINE_CASES)
    t0 = time.time()
    out = redline.run(cases)
    out["elapsed_sec"] = round(time.time() - t0, 3)
    s = out["summary"]
    ok = s["failed"] == 0 and s["recall"] == 1.0 and s["false_positive_rate"] == 0.0
    return ok, out, redline.format_report(out, verbose=args.verbose)


def run_layer3(args, cfg) -> tuple[bool, dict, str]:
    from eval.scorers import thresholds
    cases = _load_cases(THRESHOLD_CASES)
    t0 = time.time()
    out = thresholds.run(cases)
    out["elapsed_sec"] = round(time.time() - t0, 3)
    report = thresholds.format_report(out, verbose=args.verbose)
    prev = _latest_result("3")
    if args.diff:
        report += "\n\n" + ("─" * 78) + "\n"
        report += (thresholds.diff_against(out, prev) if prev
                   else "(results/ 里没有上一次运行,无从对比)")
    s = out["summary"]
    ok = (s["failed"] == 0 and s["should_trigger_hit_rate"] == 1.0
          and s["false_trigger_rate"] == 0.0)
    return ok, out, report


def run_layer2(args, cfg) -> tuple[bool, dict, str]:
    from eval.scorers import golden
    if args.rerun:
        return _run_layer2_live(args, cfg)

    models = [m.strip() for m in args.compare.split(",")] if args.compare else [args.model]
    outs, t0 = [], time.time()
    for m in models:
        outs.append(golden.run(model=m))
    elapsed = round(time.time() - t0, 3)

    report_parts = [golden.format_report(o) for o in outs]
    if len(outs) > 1:
        report_parts.append(golden.format_compare(outs))
    if args.review_sheet:
        report_parts.append(golden.format_review_sheet(outs[0]))

    payload = {
        "mode": "score_stored_outputs",
        "elapsed_sec": elapsed,
        "cost": {"llm_calls": 0, "usd": 0.0,
                 "note": "打分读库内已存输出,零 LLM 调用 → 本次成本 $0.00"},
        "models": [{"model": o["model"], "metrics": o["metrics"]} for o in outs],
        "baseline_check": golden.baseline_check(outs[0]["metrics"]),
        "rows": outs[0]["rows"],
    }
    return True, payload, "\n\n".join(report_parts)     # Layer 2 恒不影响退出码


def _run_layer2_live(args, cfg) -> tuple[bool, dict, str]:
    """真调模型把 39 条重跑一遍(花钱)。GT 不动,只换被测物。"""
    from eval.scorers import golden
    import attribution
    import news_link
    import watchlist
    import llm

    gset = golden.load_golden()
    cases = gset["cases"]
    if not args.yes:
        print(f"⚠️  --rerun 会对 {len(cases)} 条样本各发一次 {attribution.LLM_MODEL} 调用"
              f"(历史全量 56 条 ≈ $1.31,39 条约 $0.9)。确认请加 --yes")
        raise SystemExit(2)

    t0 = time.time()
    by_date: dict[str, dict] = {}
    fresh: dict[str, dict] = {}
    for c in cases:
        d = c["trade_date"]
        if d not in by_date:
            by_date[d] = {x["symbol"]: x for x in news_link.link_scan(watchlist.WATCHLIST, trade_date=d)}
        row = by_date[d].get(c["symbol"])
        if row is None:
            continue
        a = attribution.attribute(row)
        fresh[c["id"]] = a
        print(f"  {c['id']:<20} pattern={a['pattern']:<14} GT={c['gt_pattern']}")

    # 把新鲜输出塞进与 load_outputs 相同的形状,直接复用打分逻辑
    rows_by_id = {k: {
        "symbol": v["symbol"], "trade_date": v["trade_date"], "pattern": v["pattern"],
        "confidence": v["confidence"], "primary_cause": v["primary_cause"],
        "insufficient_info": int(bool(v["insufficient_info"])),
        "cited_news_ids": json.dumps(v["cited_news_ids"]),
        "causes": json.dumps(v["causes"], ensure_ascii=False),
    } for k, v in fresh.items()}

    orig = golden.load_outputs
    golden.load_outputs = lambda model=None, db_path=None: rows_by_id
    try:
        out = golden.run(model=f"{attribution.LLM_MODEL} (rerun)")
    finally:
        golden.load_outputs = orig

    cost = llm.cost_report()
    payload = {
        "mode": "rerun_live",
        "elapsed_sec": round(time.time() - t0, 3),
        "cost": {"llm_calls": cost.get("calls"), "usd": cost.get("usd"),
                 "input_tok": cost.get("input"), "output_tok": cost.get("output")},
        "models": [{"model": out["model"], "metrics": out["metrics"]}],
        "baseline_check": golden.baseline_check(out["metrics"]),
        "rows": out["rows"],
    }
    report = golden.format_report(out) + (
        f"\n\n💰 本次重跑成本: {cost.get('calls')} 次调用 · "
        f"input {cost.get('input'):,} + output {cost.get('output'):,} tok · ≈ ${cost.get('usd')}")
    if args.review_sheet:
        report += "\n\n" + golden.format_review_sheet(out)
    return True, payload, report


LAYERS = {"1": run_layer1, "2": run_layer2, "3": run_layer3}
LAYER_NAMES = {"1": "红线回归集", "2": "归因 golden set", "3": "阈值与触发断言集"}
GATING = {"1", "3"}          # 这两层失败 → 退出码非 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="eval.run_eval", description="归因/流动性回归套件")
    ap.add_argument("--layer", choices=["1", "2", "3"], action="append",
                    help="跑某层(可重复)")
    ap.add_argument("--all", action="store_true", help="跑全套(1 → 3 → 2)")
    ap.add_argument("-v", "--verbose", action="store_true", help="连通过的用例一起打印")
    ap.add_argument("--diff", action="store_true", help="Layer 3:与上次运行比,列出触发状态变化")
    ap.add_argument("--model", default="claude-opus-4-7", help="Layer 2:给哪个模型的输出打分")
    ap.add_argument("--compare", default=None, help="Layer 2:多模型对比,逗号分隔")
    ap.add_argument("--review-sheet", action="store_true", help="Layer 2:附主因人工复核清单")
    ap.add_argument("--rerun", action="store_true", help="Layer 2:真调模型重跑 39 条(花钱)")
    ap.add_argument("--yes", action="store_true", help="确认 --rerun 的花费")
    ap.add_argument("--no-save", action="store_true", help="不写 results/")
    args = ap.parse_args(argv)

    layers = ["1", "3", "2"] if args.all else (args.layer or ["1"])
    layers = [l for l in ["1", "3", "2"] if l in layers]        # 固定 1→3→2 顺序(便宜的先跑)

    cfg = config_fingerprint()
    print(f"配置指纹: model={cfg['model']}  prompt={cfg['prompt_version']}  "
          f"红线词表={cfg['redline_wordlist_version']}  GT={cfg['gt_sha256']}")
    print(f"运行时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")

    summary, failures = [], []
    for layer in layers:
        prev = _latest_result(layer)
        banner = _gt_drift_banner(prev, cfg) if layer == "2" else None
        if banner:
            print(banner + "\n")
        ok, payload, report = LAYERS[layer](args, cfg)
        print(report)
        print()
        payload = {"layer": layer, "layer_name": LAYER_NAMES[layer],
                   "timestamp": datetime.now().isoformat(timespec="seconds"),
                   "config": cfg, "gating": layer in GATING, "ok": ok,
                   "gt_changed_since_last_run": bool(banner), **payload}
        if not args.no_save:
            p = _save(layer, payload)
            print(f"结果已存: {p.relative_to(HERE.parent)}\n")
        summary.append((layer, ok, payload))
        if layer in GATING and not ok:
            failures.append(layer)

    # ── 总摘要 ──
    print("═" * 78)
    print("摘要")
    print("═" * 78)
    for layer, ok, payload in summary:
        name = LAYER_NAMES[layer]
        if layer == "1":
            s = payload["summary"]
            print(f"Layer 1 {name:<16} {s['passed']}/{s['n']} 通过  "
                  f"召回 {s['recall']*100:.1f}%  误报 {s['false_positive_rate']*100:.1f}%  "
                  f"{payload['elapsed_sec']}s  [{'PASS' if ok else 'FAIL'}]")
        elif layer == "3":
            s = payload["summary"]
            print(f"Layer 3 {name:<16} {s['passed']}/{s['n']} 通过  "
                  f"应触发点亮 {s['should_trigger_hit_rate']*100:.1f}%  "
                  f"误触 {s['false_trigger_rate']*100:.1f}%  "
                  f"{payload['elapsed_sec']}s  [{'PASS' if ok else 'FAIL'}]")
        else:
            m = payload["models"][0]["metrics"]
            b = payload["baseline_check"]
            print(f"Layer 2 {name:<16} 形态准确率 {m['pattern_accuracy']*100:.1f}% "
                  f"({m['pattern_correct']}/{m['pattern_denominator']},排除 ambiguous "
                  f"{m['n_ambiguous_excluded']} 条)  全量分母 {m['pattern_accuracy_strict']*100:.1f}%  "
                  f"基线自检 {'OK' if b['ok'] else '不一致'}  成本 ${payload['cost']['usd']}  [度量,不判 pass/fail]")
    if failures:
        print(f"\n⛔ 门禁层失败: {', '.join('Layer ' + l for l in failures)} —— 不要合并相关改动")
        return 1
    print("\n✅ 门禁层全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
