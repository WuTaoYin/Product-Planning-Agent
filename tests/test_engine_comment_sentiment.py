"""Pipeline orchestration contracts; models, providers and storage are isolated."""
import copy
import json

import pytest

from mvp.pipeline import analysis_gateway, comment_sentiment, engine
from mvp.services import llm_client


@pytest.fixture
def orchestration(tmp_path, monkeypatch):
    state = {"status": "running", "synthetic": False, "selected": "冰箱贴",
             "settings": {"use_llm": True, "analysis_provider": "external"}}
    stages, reports = [], []
    monkeypatch.setattr(engine, "_check", lambda _run: state)
    monkeypatch.setattr(engine, "_ensure_stage", lambda *args: None)
    monkeypatch.setattr(engine, "_research_context", lambda *args: {"scope": "frozen-context"})
    monkeypatch.setattr(engine.store, "run_dir", lambda _run: tmp_path)
    monkeypatch.setattr(engine, "_stage", lambda *args, **kwargs: stages.append((args, kwargs)))
    monkeypatch.setattr(engine, "_report", lambda *args, **kwargs: reports.append((args, kwargs)))
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(analysis_gateway, "analyze", lambda _provider, snapshot, **kwargs: {
        "analysis_provider": {"id": "external", "input_snapshot_id": snapshot["input_snapshot_id"]}})
    return state, stages, reports, tmp_path


def original_bundle():
    return {"comments": [{"evidence_id": "c:original", "text": "虽然贵，但是做工精细",
                           "category": "冰箱贴", "synthetic": False}],
            "videos": [{"evidence_id": "v:original", "title": "原始父文案"}],
            "products": [], "synthetic": False}


@pytest.mark.parametrize("wave", [1, 2])
def test_sentiment_binds_to_each_frozen_wave_before_provider_mutation(orchestration, monkeypatch, wave):
    state, stages, reports, root = orchestration
    bundle, calls = original_bundle(), []
    original = copy.deepcopy(bundle)

    def provider(_provider, snapshot, **kwargs):
        frozen = json.loads((root / f"analysis_input_w{wave}.json").read_text("utf-8"))
        assert frozen["bundle"] == original
        snapshot["bundle"]["comments"][0]["text"] = "provider working annotation"
        snapshot["bundle"]["videos"].append({"evidence_id": "provider:added"})
        return {"analysis_provider": {"id": "external", "input_snapshot_id": snapshot["input_snapshot_id"]}}

    def materialize(directory, frozen_bundle, passed_wave, selected, input_id, **kwargs):
        frozen = json.loads((root / f"analysis_input_w{wave}.json").read_text("utf-8"))
        assert directory == root and frozen_bundle == frozen["bundle"] == original
        assert passed_wave == wave and selected == ("冰箱贴" if wave == 2 else None)
        assert input_id == frozen["input_snapshot_id"]
        calls.append(input_id)
        kwargs["progress"](1, 1, 0)
        return {"status": "completed", "input_snapshot_id": input_id,
                "summary": {"analyzed_comment_count": 1}, "source_sha256": "source-bound"}

    monkeypatch.setattr(analysis_gateway, "analyze", provider)
    monkeypatch.setattr(comment_sentiment, "materialize_reviewed_bundle", materialize)
    result = engine._analyze("isolated", wave, bundle, {"categories": ["冰箱贴"]})
    assert len(calls) == 1
    assert result["comment_sentiment"]["summary"] == {"analyzed_comment_count": 1}
    assert result["comment_sentiment"]["wave"] == wave
    assert any("评论属性情感 1/1" in args[3] for args, _ in stages)
    assert reports[-1][0][3]["comment_sentiment"] == result["comment_sentiment"]
    assert stages[-1][1]["result"]["comment_sentiment"]["status"] == "completed"


@pytest.mark.parametrize("disabled,expected_status,reason", [
    ("llm", "disabled", "llm_disabled"),
    ("feature", "disabled", "comment_sentiment_disabled"),
    ("synthetic_run", "disabled", "synthetic_input"),
    ("synthetic_bundle", "disabled", "synthetic_input"),
    ("synthetic_comment", "disabled", "synthetic_input"),
    ("unconfigured", "not_materialized", "llm_not_configured"),
])
def test_disabled_or_unconfigured_sentiment_makes_no_model_work(orchestration, monkeypatch,
                                                              disabled, expected_status, reason):
    state, _, _, _ = orchestration
    bundle = original_bundle()
    if disabled == "llm": state["settings"]["use_llm"] = False
    if disabled == "feature": state["settings"]["comment_sentiment_enabled"] = False
    if disabled == "synthetic_run": state["synthetic"] = True
    if disabled == "synthetic_bundle": bundle["synthetic"] = True
    if disabled == "synthetic_comment": bundle["comments"][0]["synthetic"] = True
    if disabled == "unconfigured": monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(comment_sentiment, "materialize_reviewed_bundle", lambda *args, **kwargs: pytest.fail("paid work disabled"))
    result = engine._analyze("isolated", 1, bundle, {})
    assert result["comment_sentiment"]["status"] == expected_status
    assert result["comment_sentiment"]["reason"] == reason
    assert result["comment_sentiment"]["summary"]["analyzed_comment_count"] == 0


def test_partial_sentiment_stops_publication_and_can_resume_same_snapshot(orchestration, monkeypatch):
    _, stages, reports, root = orchestration
    calls = []

    def materialize(directory, bundle, wave, selected, input_id, **kwargs):
        calls.append(input_id)
        marker = directory / "successful-sentiment-batch.json"
        if len(calls) == 1:
            marker.write_text("cached valid result", "utf-8")
            kwargs["progress"](1, 2, 1)
            return {"status": "partial", "input_snapshot_id": input_id}
        assert marker.read_text("utf-8") == "cached valid result"
        return {"status": "completed", "input_snapshot_id": input_id,
                "summary": {"analyzed_comment_count": 2}}

    monkeypatch.setattr(comment_sentiment, "materialize_reviewed_bundle", materialize)
    with pytest.raises(engine.StageExecutionError, match="属性情感生成未完整完成") as caught:
        engine._analyze("isolated", 2, original_bundle(), {})
    assert caught.value.stage == "scoring_wave2"
    assert reports == []
    assert not any(args[2] == "completed" for args, _ in stages)
    result = engine._analyze("isolated", 2, original_bundle(), {})
    assert calls[0] == calls[1]
    assert result["comment_sentiment"]["status"] == "completed"
    assert (root / "analysis_input_w2.json").is_file()


def test_materialization_failure_has_safe_resumable_error(orchestration, monkeypatch):
    _, _, reports, _ = orchestration
    def fail(*args, **kwargs):
        raise RuntimeError("provider secret text must not reach stage")
    monkeypatch.setattr(comment_sentiment, "materialize_reviewed_bundle", fail)
    with pytest.raises(engine.StageExecutionError) as caught:
        engine._analyze("isolated", 1, original_bundle(), {})
    assert caught.value.stage == "scoring_wave1"
    assert "可恢复重试" in str(caught.value)
    assert "secret" not in str(caught.value)
    assert reports == []


def test_waiting_provider_does_not_materialize_sentiment(orchestration, monkeypatch):
    _, _, _, _ = orchestration
    def waiting(*args, **kwargs):
        raise analysis_gateway.ProviderNotReady("external result pending")
    monkeypatch.setattr(analysis_gateway, "analyze", waiting)
    monkeypatch.setattr(comment_sentiment, "materialize_reviewed_bundle", lambda *args, **kwargs: pytest.fail("provider not ready"))
    monkeypatch.setattr(engine, "_wait", lambda *args, **kwargs: None)
    assert engine._analyze("isolated", 1, original_bundle(), {}) is None
