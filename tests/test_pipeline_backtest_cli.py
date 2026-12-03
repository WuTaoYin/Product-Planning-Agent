"""The integration runner must exercise the current provider and its real gate."""
from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pipeline_backtest_cli", ROOT / "scripts/run_pipeline_backtest.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def state(*rows, **result):
    return {"synthetic": True, "mode": "backtest", "results": {"wave1": {
        "selection_policy": "evidence_candidate_review", "logic_version": "evidence_v2.0",
        "ranking": list(rows), "recommendation": {"category": None}, **result}}}


def candidate(name, **extra):
    return {"category": name, "eligible_for_selection": True,
            "evidence_ids": ["product:" + name], "potential_score": None, **extra}


def test_current_unscored_candidate_can_exercise_second_wave():
    source = state(candidate("missing", evidence_ids=[]), candidate("reviewed"))
    before = deepcopy(source)
    assert runner._select_synthetic_candidate(source) == "reviewed"
    assert source == before


@pytest.mark.parametrize("change", [
    {"synthetic": False}, {"mode": "live"}, {"mode": "existing"},
])
def test_runner_cannot_confirm_real_task(change):
    with pytest.raises(ValueError, match="合成"):
        runner._select_synthetic_candidate({**state(candidate("a")), **change})


def test_unknown_version_or_ineligible_evidence_cannot_pass_gate():
    with pytest.raises(RuntimeError, match="no eligible"):
        runner._select_synthetic_candidate(state(candidate("a"), logic_version="unknown"))
    with pytest.raises(RuntimeError, match="no eligible"):
        runner._select_synthetic_candidate(state(candidate("a", eligible_for_selection=False)))


def test_legacy_recommendation_must_still_pass_actual_gate():
    source = state(candidate("bad", eligible_for_selection=False, potential_score=99),
                   candidate("good", potential_score=1), selection_policy=None,
                   logic_version="legacy", recommendation={"category": "bad"})
    assert runner._select_synthetic_candidate(source) == "good"
