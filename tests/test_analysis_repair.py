import copy
import hashlib
import json

import pytest

from mvp.pipeline import analysis_repair, store


@pytest.fixture
def repair_env(tmp_path, monkeypatch):
    state = {"id": "run", "status": "completed_with_gaps", "selected": "毛绒玩偶",
             "settings": {"analysis_provider": "legacy"},
             "selection_decision": {"actor": "delegated_agent", "selected": "毛绒玩偶", "authorization": "本次明确委托"},
             "results": {"survey": {"sample_size": 407}, "collection_wave1": {"product_count": 2},
                         "collection_wave2": {"product_count": 1}, "wave1": {"ranking": [{"category": "毛绒玩偶", "potential_score": 79}]}},
             "stages": [{"key": k, "status": "completed"} for k in
                        ["survey", "collection_wave1", "collection_wave2", "selection", "wave1", "wave2", "planning"]],
             "events": [], "cleaning_progress": {"wave1": {"input_count": 10}}, "artifacts": []}
    for wave in (1, 2):
        (tmp_path / f"bundle_w{wave}.json").write_text(json.dumps({"selected": "毛绒玩偶" if wave == 2 else None, "comments": []}), encoding="utf-8")
    report = tmp_path / "wave1.docx"
    report.write_bytes(b"unchanged-report-bytes")
    state["artifacts"] = [{"id": "old", "stage": "wave1", "path": str(report), "sha256": hashlib.sha256(report.read_bytes()).hexdigest()}]
    monkeypatch.setattr(store, "get", lambda rid: copy.deepcopy(state))
    monkeypatch.setattr(store, "run_dir", lambda rid: tmp_path)
    def mutate(rid, fn):
        candidate = copy.deepcopy(state)
        fn(candidate)
        state.clear()
        state.update(candidate)
        return copy.deepcopy(state)
    monkeypatch.setattr(store, "mutate", mutate)
    return state, tmp_path


def test_repair_archives_old_results_preserves_collection_survey_and_authorized_choice(repair_env):
    state, root = repair_env
    before = copy.deepcopy(state)
    raw = [(root / f"bundle_w{x}.json").read_bytes() for x in (1, 2)]
    result = analysis_repair.prepare_analysis_repair("run", "修正逐条评论研究范围判定")
    assert result["status"] == "interrupted"
    assert result["selected"] == before["selected"]
    assert result["selection_decision"] == before["selection_decision"]
    assert result["results"]["survey"] == before["results"]["survey"]
    assert result["results"]["collection_wave1"] == before["results"]["collection_wave1"]
    assert "wave1" not in result["results"]
    assert "cleaning_progress" not in result
    assert next(s for s in result["stages"] if s["key"] == "selection")["status"] == "completed"
    assert next(s for s in result["stages"] if s["key"] == "wave2")["status"] == "pending"
    audit = result["analysis_repair_history"][-1]
    baseline = json.loads(open(audit["baseline_path"], encoding="utf-8").read())
    assert baseline["run"] == before
    assert open(baseline["artifact_archive"][0]["archived_path"], "rb").read() == b"unchanged-report-bytes"
    assert [(root / f"bundle_w{x}.json").read_bytes() for x in (1, 2)] == raw


@pytest.mark.parametrize("status", ["running", "waiting_sources", "interrupted", "cancelled"])
def test_repair_rejects_noncompleted_runs(repair_env, status):
    state, _ = repair_env
    state["status"] = status
    with pytest.raises(ValueError):
        analysis_repair.prepare_analysis_repair("run", "修正逐条评论研究范围判定")


@pytest.mark.parametrize("dispatch", [{"status": "unknown"}, {"status": "running"}, {"requires_reconciliation": True}])
def test_repair_respects_unreconciled_dispatch(repair_env, dispatch):
    state, _ = repair_env
    state["agent_dispatch"] = dispatch
    with pytest.raises(ValueError):
        analysis_repair.prepare_analysis_repair("run", "修正逐条评论研究范围判定")


def test_repair_refuses_mismatched_second_wave_or_damaged_report(repair_env):
    state, root = repair_env
    (root / "bundle_w2.json").write_text('{"selected":"帆布包"}', encoding="utf-8")
    with pytest.raises(ValueError, match="不匹配"):
        analysis_repair.prepare_analysis_repair("run", "修正逐条评论研究范围判定")
    (root / "bundle_w2.json").write_text('{"selected":"毛绒玩偶"}', encoding="utf-8")
    (root / "wave1.docx").write_bytes(b"changed")
    with pytest.raises(ValueError, match="完整性"):
        analysis_repair.prepare_analysis_repair("run", "修正逐条评论研究范围判定")
    assert state["status"] == "completed_with_gaps"


def test_repair_requires_a_concrete_reason(repair_env):
    with pytest.raises(ValueError):
        analysis_repair.prepare_analysis_repair("run", " ")


def test_repair_accepts_idle_derived_analysis_failure_and_archives_error(repair_env):
    state, _ = repair_env
    state.update(status="failed", error="selected scope inherited by first wave")
    next(s for s in state["stages"] if s["key"] == "wave1")["status"] = "failed"
    result = analysis_repair.prepare_analysis_repair("run", "修正第一波误用第二波选品范围")
    assert result["status"] == "interrupted" and "error" not in result
    audit = result["analysis_repair_history"][-1]
    baseline = json.loads(open(audit["baseline_path"], encoding="utf-8").read())
    assert baseline["run"]["status"] == "failed"
    assert baseline["run"]["error"] == "selected scope inherited by first wave"


@pytest.mark.parametrize("failed_key", ["collection_wave1", "collection_wave2", None])
def test_repair_failure_cannot_skip_collection_or_unknown_failure(repair_env, failed_key):
    state, _ = repair_env
    state["status"] = "failed"
    if failed_key:
        next(s for s in state["stages"] if s["key"] == failed_key)["status"] = "failed"
    with pytest.raises(ValueError, match="派生分析"):
        analysis_repair.prepare_analysis_repair("run", "修正第一波误用第二波选品范围")
