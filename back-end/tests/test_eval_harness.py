"""eval harness 的 CI 门禁面。

Layer 1 / Layer 3 是纯确定性、零 LLM、零网络的回归网 —— 挂进 pytest,
红线词表或阈值一改就在这里红。Layer 2 涉及库内模型输出与人工复核,是度量不是断言,
不进门禁(只在 `python -m eval.run_eval --layer 2` 手动跑)。
"""
import json
from pathlib import Path

import pytest

EVAL = Path(__file__).parent.parent / "eval"


def _cases(name):
    return json.loads((EVAL / name).read_text(encoding="utf-8"))["cases"]


@pytest.mark.unit
def test_layer1_redline_no_missed_and_no_false_positive():
    from eval.scorers import redline
    out = redline.run(_cases("redline_cases.json"))
    s = out["summary"]
    assert s["missed"] == [], f"红线漏检:{s['missed']}\n{redline.format_report(out)}"
    assert s["false_positives"] == [], f"红线误伤:{s['false_positives']}\n{redline.format_report(out)}"
    assert s["recall"] == 1.0 and s["false_positive_rate"] == 0.0


@pytest.mark.unit
def test_layer3_thresholds_all_trigger_states_hold():
    from eval.scorers import thresholds
    if not (EVAL / "fixtures" / "eval_fixture.db").exists():
        pytest.skip("缺 eval_fixture.db(跑 python -m eval.fixtures.build_fixtures)")
    out = thresholds.run(_cases("threshold_cases.json"))
    s = out["summary"]
    assert s["failed"] == 0, f"触发断言失败:{s['failed_ids']}\n{thresholds.format_report(out)}"
    assert s["should_trigger_hit_rate"] == 1.0
    assert s["false_trigger_rate"] == 0.0


@pytest.mark.unit
def test_golden_set_is_read_only_by_construction():
    """结构性护栏:打分模块不得提供任何写 GT 的入口(尺子不许跟着被测物动)。"""
    from eval.scorers import golden
    assert not hasattr(golden, "save_golden")
    assert not hasattr(golden, "write_golden")
    src = (EVAL / "scorers" / "golden.py").read_text(encoding="utf-8")
    assert "GOLDEN_PATH.write_text" not in src
    assert 'open(GOLDEN_PATH, "w")' not in src


@pytest.mark.unit
def test_golden_set_shape():
    g = json.loads((EVAL / "golden_set.json").read_text(encoding="utf-8"))
    cases = g["cases"]
    assert len(cases) == g["meta"]["n_cases"] == 39
    assert len({c["id"] for c in cases}) == 39
    for c in cases:
        assert c["gt_pattern"] in {"idiosyncratic", "sector", "market", "unclear"}
        assert c["sample_class"] in {"A", "B", "C"}
        # 争议样本必须归 C 类,且 C 类必须是争议样本
        assert (c["sample_class"] == "C") == bool(c["ambiguous"])
