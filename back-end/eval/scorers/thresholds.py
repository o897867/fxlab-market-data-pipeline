"""Layer 3 打分器 · 阈值与触发断言集。

跑的是**冻结输入 → 生产判定函数 → 期望触发状态**,零 LLM、零网络:
  anomaly           anomaly.detect / session_breakdown        (输入 = eval_fixture.db 的 price_bars)
  liquidity_daily   liquidity_push.check_daily_triggers       (输入 = fixture 的走廊/SRF + 冻结 RRP)
  liquidity_weekly  liquidity_interpret._weekly(as_of=…)      (输入 = fixture 的 liquidity_weekly)
  conflict          conflict_detector.detect_conflicts        (输入 = 用例里内联冻结的 dict)

conflict 用例的输入直接写在 threshold_cases.json 里,不查库:detect_conflicts 是纯函数,
把输入内联 = 断言只对检测逻辑负责,不会因为库里那条归因被重跑而变色。

唯一的网络依赖(liquidity_push._rrp_daily → FRED)在这里被冻结快照顶替。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import anomaly
import conflict_detector
import liquidity_interpret
import liquidity_push

FIXTURE_DIR = Path(__file__).parent.parent / "fixtures"
FIXTURE_DB = FIXTURE_DIR / "eval_fixture.db"
RRP_JSON = FIXTURE_DIR / "rrp_daily.json"


# ── 冻结输入接线 ──────────────────────────────────────────────────────
def _install_frozen_rrp() -> int:
    """把 liquidity_push._rrp_daily(FRED 实时)换成冻结快照,使本层彻底离线。

    维持与生产同签名同语义(含 lookback_days 回看裁剪),只是数据来自 JSON。
    """
    obs = json.loads(RRP_JSON.read_text(encoding="utf-8"))["observations"]

    def _frozen(as_of: str, lookback_days: int = 45):
        start = (date.fromisoformat(as_of) - timedelta(days=lookback_days)).isoformat()
        return sorted((d, v) for d, v in obs.items() if start <= d <= as_of)

    liquidity_push._rrp_daily = _frozen
    return len(obs)


def _conn() -> sqlite3.Connection:
    if not FIXTURE_DB.exists():
        raise SystemExit(f"缺冻结输入 {FIXTURE_DB} —— 跑 python -m eval.fixtures.build_fixtures")
    c = sqlite3.connect(f"file:{FIXTURE_DB}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


# ── 各 kind 的执行器:返回 (actual dict, checks list[(name, ok, expected, got)]) ──
def _check(name, expected, got, ok=None):
    return {"name": name, "expected": expected, "got": got,
            "ok": bool(got == expected if ok is None else ok)}


def _near(name, expected, got, tol):
    ok = got is not None and abs(got - expected) <= tol
    return {"name": name, "expected": f"{expected}±{tol}", "got": got, "ok": ok}


def _run_anomaly(case: dict, conn) -> tuple[dict, list]:
    e = case["expect"]
    r = anomaly.detect(case["symbol"], target_date=case["trade_date"], conn=conn)
    if not r:
        return {"error": "detect() 返回 None(该日无数据/历史不足)"}, [
            _check("detect 有结果", True, False)]
    sessions = anomaly.session_breakdown(conn, case["symbol"], case["trade_date"])
    peak = next((s for s in sessions if s.get("is_peak")), None)
    actual = {
        "is_anomaly": r.get("is_anomaly"), "z_score": _r(r.get("z_score"), 4),
        "ret_full": _r(r.get("ret_full"), 6), "threshold": r.get("threshold"),
        "sigma_effective": _r(r.get("sigma_effective"), 6),
        "peak_session": (peak or {}).get("session"),
        "peak_range_pct": _r((peak or {}).get("range_pct"), 6),
        "sessions": {s["session"]: _r(s["range_pct"], 4) for s in sessions},
    }
    checks = [_check("is_anomaly", e["is_anomaly"], actual["is_anomaly"])]
    if "z_score" in e:
        checks.append(_near("z_score", e["z_score"], actual["z_score"], e.get("z_tol", 0.02)))
    if "peak_session" in e:
        checks.append(_check("peak_session", e["peak_session"], actual["peak_session"]))
    if "peak_range_pct" in e:
        checks.append(_near("peak_range_pct", e["peak_range_pct"], actual["peak_range_pct"],
                            e.get("range_tol", 0.0005)))
    if "threshold" in e:
        checks.append(_check("threshold", e["threshold"], actual["threshold"]))
    return actual, checks


def _run_liquidity_daily(case: dict, conn) -> tuple[dict, list]:
    e = case["expect"]
    triggers = liquidity_push.check_daily_triggers(conn, case["as_of"])
    types = sorted(t["type"] for t in triggers)
    actual = {"types": types, "details": [t["detail"] for t in triggers]}
    checks = []
    if e.get("types_empty"):
        checks.append(_check("无任何触发", [], types))
    if "types_exact" in e:
        checks.append(_check("触发类型集(精确)", sorted(e["types_exact"]), types))
    for t in e.get("types_include", []):
        checks.append(_check(f"必须点亮 {t}", True, t in types, ok=t in types))
    for t in e.get("types_exclude", []):
        checks.append(_check(f"不得点亮 {t}", True, t not in types, ok=t not in types))
    for frag in e.get("detail_contains", []):
        hit = any(frag in d for d in actual["details"])
        checks.append(_check(f"detail 含「{frag}」", True, hit, ok=hit))
    return actual, checks


def _run_liquidity_weekly(case: dict, conn) -> tuple[dict, list]:
    e = case["expect"]
    w = liquidity_interpret._weekly(conn, case["as_of"])
    if not w:
        return {"error": "无该周数据"}, [_check("有该周结论", True, False)]
    actual = {k: w.get(k) for k in ("week_date", "net_liquidity", "net_wow", "net_wow_pct",
                                    "stance", "driver", "trend", "pctile_1y", "qt", "rrp_note")}
    checks = [_check("week_date", case["as_of"], actual["week_date"])]
    if "stance" in e:
        checks.append(_check("stance(放水/抽水/持平)", e["stance"], actual["stance"]))
    if "net_wow" in e:
        checks.append(_near("net_wow($B)", e["net_wow"], actual["net_wow"], e.get("wow_tol", 0.5)))
    if "driver" in e:
        checks.append(_check("driver", e["driver"], actual["driver"]))
    if "trend" in e:
        checks.append(_check("trend", e["trend"], actual["trend"]))
    return actual, checks


def _run_conflict(case: dict, conn) -> tuple[dict, list]:
    e = case["expect"]
    i = case["input"]
    res = conflict_detector.detect_conflicts(i["attribution"], i.get("link_result"), i.get("cohort"))
    inv = sorted(x["type"] for x in res["investigation"])
    comp = sorted(x["type"] for x in res["compliance"])
    actual = {"investigation": inv, "compliance": comp,
              "details": [x["detail"] for x in res["investigation"] + res["compliance"]]}
    checks = []
    if "investigation_exact" in e:
        checks.append(_check("调查触发集(精确)", sorted(e["investigation_exact"]), inv))
    for t in e.get("investigation_include", []):
        checks.append(_check(f"必须触发 {t}", True, t in inv, ok=t in inv))
    for t in e.get("investigation_exclude", []):
        checks.append(_check(f"不得触发 {t}", True, t not in inv, ok=t not in inv))
    if "compliance_exact" in e:
        checks.append(_check("合规触发集(精确)", sorted(e["compliance_exact"]), comp))
    return actual, checks


RUNNERS = {"anomaly": _run_anomaly, "liquidity_daily": _run_liquidity_daily,
           "liquidity_weekly": _run_liquidity_weekly, "conflict": _run_conflict}


def _r(v, n):
    return round(v, n) if isinstance(v, (int, float)) else v


# ── 主入口 ────────────────────────────────────────────────────────────
def run(cases: list[dict]) -> dict:
    n_obs = _install_frozen_rrp()
    conn = _conn()
    results = []
    try:
        for c in cases:
            runner = RUNNERS.get(c["kind"])
            if runner is None:
                results.append({**_base(c), "passed": False, "checks": [],
                                "actual": {}, "error": f"未知 kind {c['kind']}"})
                continue
            try:
                actual, checks = runner(c, conn)
                err = None
            except Exception as ex:  # noqa: BLE001 — 用例炸了算 fail,不拖垮整套
                actual, checks, err = {}, [_check("执行未抛异常", True, False)], f"{type(ex).__name__}: {ex}"
            results.append({**_base(c), "actual": actual, "checks": checks,
                            "passed": bool(checks) and all(k["ok"] for k in checks), "error": err})
    finally:
        conn.close()

    should = [r for r in results if r["polarity"] == "should_trigger"]
    shouldnt = [r for r in results if r["polarity"] == "should_not_trigger"]
    return {
        "results": results,
        "summary": {
            "n": len(results),
            "passed": sum(r["passed"] for r in results),
            "failed": sum(not r["passed"] for r in results),
            "n_should_trigger": len(should),
            "should_trigger_hit_rate": round(sum(r["passed"] for r in should) / len(should), 4) if should else 1.0,
            "n_should_not_trigger": len(shouldnt),
            "false_trigger_rate": round(sum(not r["passed"] for r in shouldnt) / len(shouldnt), 4) if shouldnt else 0.0,
            "failed_ids": [r["id"] for r in results if not r["passed"]],
            "rrp_frozen_observations": n_obs,
        },
    }


def _base(c: dict) -> dict:
    return {"id": c["id"], "kind": c["kind"], "polarity": c.get("polarity", "should_trigger"),
            "title": c.get("title", ""), "why": c.get("why", ""),
            "thresholds": c.get("thresholds", []), "note": c.get("note")}


# ── 报告 ──────────────────────────────────────────────────────────────
def format_report(out: dict, verbose: bool = False) -> str:
    s = out["summary"]
    lines = [
        "═" * 78,
        "Layer 3 · 阈值与触发断言集",
        "═" * 78,
        f"用例 {s['n']}  通过 {s['passed']}  失败 {s['failed']}",
        f"应触发 {s['n_should_trigger']} 条 → 点亮率 {s['should_trigger_hit_rate']*100:.1f}%(验收线 100%)",
        f"不应触发 {s['n_should_not_trigger']} 条 → 误触率 {s['false_trigger_rate']*100:.1f}%(验收线 0%)",
        "",
        f"{'用例':<26}{'类型':<18}{'极性':<10}{'结果'}",
        "─" * 78,
    ]
    pol_cn = {"should_trigger": "应触发", "should_not_trigger": "不应触发"}
    for r in out["results"]:
        lines.append(f"{r['id']:<26}{r['kind']:<18}{pol_cn.get(r['polarity'], r['polarity']):<10}"
                     f"{'pass' if r['passed'] else 'FAIL'}")
    lines.append("")
    for r in out["results"]:
        if r["passed"] and not verbose:
            continue
        lines.append(f"── {r['id']}  {r['title']}   [{'pass' if r['passed'] else 'FAIL'}]")
        if r["why"]:
            lines.append(f"   用例意图: {r['why']}")
        if r["thresholds"]:
            lines.append(f"   相关阈值: {', '.join(r['thresholds'])}")
        for k in r["checks"]:
            lines.append(f"   {'✓' if k['ok'] else '✗'} {k['name']}: 期望 {k['expected']} / 实际 {k['got']}")
        if r["actual"].get("details"):
            for d in r["actual"]["details"]:
                lines.append(f"      · {d}")
        if r.get("error"):
            lines.append(f"   错误: {r['error']}")
        if r.get("note"):
            lines.append(f"   备注: {r['note']}")
        lines.append("")
    if not s["failed"]:
        lines.append("✅ 全部通过:应触发全点亮、不应触发零误触")
    else:
        lines.append(f"⛔ 失败用例: {s['failed_ids']}")
    return "\n".join(lines)


def diff_against(out: dict, prev: dict) -> str:
    """阈值改动后:列出触发状态发生变化的用例(和上一次运行比)。"""
    prev_by_id = {r["id"]: r for r in prev.get("results", [])}
    rows = []
    for r in out["results"]:
        p = prev_by_id.get(r["id"])
        if p is None:
            rows.append(f"  + {r['id']:<26} 新增用例 → {'pass' if r['passed'] else 'FAIL'}")
            continue
        now_state, was_state = _state(r), _state(p)
        if now_state != was_state:
            rows.append(f"  ~ {r['id']:<26} {was_state} → {now_state}"
                        + ("" if r["passed"] == p["passed"] else
                           f"   [{'pass' if p['passed'] else 'FAIL'}→{'pass' if r['passed'] else 'FAIL'}]"))
    for pid in prev_by_id:
        if pid not in {r["id"] for r in out["results"]}:
            rows.append(f"  - {pid:<26} 用例已删除")
    if not rows:
        return "触发状态与上次运行完全一致(无变化)"
    return "触发状态变化明细:\n" + "\n".join(rows)


def _state(r: dict) -> str:
    a = r.get("actual") or {}
    if "types" in a:
        return f"types={a['types']}"
    if "investigation" in a:
        return f"inv={a['investigation']}"
    if "is_anomaly" in a:
        return f"is_anomaly={a['is_anomaly']} z={a.get('z_score')}"
    if "stance" in a:
        return f"stance={a['stance']} wow={a.get('net_wow')}"
    return "n/a"
