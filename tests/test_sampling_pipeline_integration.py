"""Versioned sampling entry points; no network, model or production database."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis_gateway as gateway, api, engine, sampling


def bundle(text="用了两次就掉色", comment_id="c1"):
    return {"products": [], "videos": [], "sources": [], "comments": [
        {"id": comment_id, "native_comment_id": comment_id, "native_parent_id": "sku1",
         "platform": "jd", "text": text, "source_id": "s1", "evidence_id": "e:" + comment_id,
         "sampling_stream": "general", "keep": True}]}


def test_api_defaults_freeze_new_policy_without_global_budget():
    settings = api._check_settings({})
    assert settings["sampling_policy"] == sampling.POLICY_VERSION
    assert settings["sampling_config_sha256"] == sampling.policy_info()["config_sha256"]
    assert settings["collect_ecommerce_reviews"] is True
    assert "max_keywords" not in settings and "target_comments_per_platform" not in settings
    assert api._check_settings({"collect_ecommerce_reviews": False})["collect_ecommerce_reviews"] is False
    assert api._check_settings({"comments_per_item": 50})["comments_per_item"] == 50
    assert api._check_settings(settings) == settings


def test_api_accepts_known_frozen_v1_hash_and_rejects_unknown_v1_hash():
    legacy_hash = "f21d84ec39519c0a88820d090879cafe0c2f1ae57d581f99aaca2a6c0c021cbc"
    settings = api._check_settings({"sampling_policy": "adaptive_evidence_v1",
                                    "sampling_config_sha256": legacy_hash})
    assert settings["sampling_policy"] == "adaptive_evidence_v1"
    assert settings["sampling_config_sha256"] == legacy_hash
    with pytest.raises(ValueError, match="摘要"):
        api._check_settings({"sampling_policy": "adaptive_evidence_v1", "sampling_config_sha256": "unknown"})


@pytest.mark.parametrize("provider", ["legacy", "external"])
def test_legacy_and_external_do_not_silently_adopt_sampling(provider):
    settings = api._check_settings({"analysis_provider": provider})
    assert "sampling_policy" not in settings
    assert settings["collect_ecommerce_reviews"] is False
    with pytest.raises(ValueError):
        api._check_settings({"analysis_provider": provider, "sampling_policy": sampling.POLICY_VERSION})


@pytest.mark.parametrize("keywords", ["缺点", [""], [False], ["x" * 151], ["a"] * 101])
def test_diagnostic_keywords_reject_invalid_input(keywords):
    with pytest.raises(ValueError):
        api._check_settings({"diagnostic_keywords": keywords})


def test_snapshot_hash_includes_cross_wave_baseline():
    raw = bundle()
    baseline = sampling.wave_fingerprints(raw)
    context = {"sampling_policy": sampling.POLICY_VERSION, "previous_wave_summary": baseline}
    first = gateway.input_snapshot(raw, {}, 2, "书签", research_context=context)
    assert first == gateway.input_snapshot(copy.deepcopy(raw), {}, 2, "书签", research_context=copy.deepcopy(context))
    other = gateway.input_snapshot(raw, {}, 2, "书签", research_context={**context, "previous_wave_summary": None})
    assert first["input_snapshot_id"] != other["input_snapshot_id"]


def test_gateway_annotates_copy_and_exposes_reused_evidence(monkeypatch):
    from mvp.pipeline import analysis
    captured = []
    monkeypatch.setattr(analysis, "analyze_wave2", lambda b, *a, **kw: captured.append(b) or {"pain_ranking": []})
    raw = bundle()
    original = copy.deepcopy(raw)
    audit = sampling.compare_waves(raw, sampling.wave_fingerprints(raw))
    context = {"sampling_policy": sampling.POLICY_VERSION,
               "previous_wave_summary": sampling.wave_fingerprints(raw), "cross_wave_collection_audit": audit}
    result = gateway.analyze("evidence_v2", gateway.input_snapshot(raw, {}, 2, "书签", context), use_llm=False)
    assert raw == original
    assert captured[0]["cross_wave_evidence_audit"]["status"] == "all_observed_comments_reused"
    assert result["cross_wave_evidence_audit"]["independent_validation_passed"] is False
    assert result["analysis_provider"]["sampling_policy_version"] == sampling.POLICY_VERSION


def test_gateway_historical_snapshot_not_relabelled(monkeypatch):
    from mvp.pipeline import evidence_analysis
    captured = []
    monkeypatch.setattr(evidence_analysis, "analyze_wave1", lambda b, *a, **kw: captured.append(b) or {})
    result = gateway.analyze("evidence_v2", gateway.input_snapshot(bundle(), {}, 1), use_llm=False)
    assert "sampling_policy" not in result
    assert "sampling_policy" not in captured[0]


def test_plan_only_activation_is_consistent_at_gateway(monkeypatch):
    from mvp.pipeline import evidence_analysis
    monkeypatch.setattr(evidence_analysis, "analyze_wave1", lambda *a, **kw: {})
    raw = {**bundle(), "sampling_plan": {"version": sampling.POLICY_VERSION}}
    result = gateway.analyze("evidence_v2", gateway.input_snapshot(raw, {}, 1), use_llm=False)
    assert result["sampling_policy"] == sampling.POLICY_VERSION
    assert result["analysis_provider"]["sampling_policy_version"] == sampling.POLICY_VERSION


def test_engine_compares_full_collection_not_only_kept_subset(tmp_path, monkeypatch):
    state = {"status": "waiting_product_confirmation", "category": "文创", "selected": "书签",
             "settings": api._check_settings({}), "results": {}}
    monkeypatch.setattr(engine.store, "get", lambda _: state)
    monkeypatch.setattr(engine.store, "run_dir", lambda _: tmp_path)
    full = bundle()
    (tmp_path / "bundle_w1.json").write_text(json.dumps(full), encoding="utf-8")
    (tmp_path / "analysis_input_w1.json").write_text(json.dumps({"bundle": {"comments": []}}), encoding="utf-8")
    (tmp_path / "bundle_w2.json").write_text(json.dumps(full), encoding="utf-8")
    context = engine._research_context("test", 2, {"categories": ["书签"]}, full)
    assert context["baseline_scope"] == "wave1_full_collection"
    assert context["cross_wave_collection_audit"]["status"] == "all_observed_comments_reused"
    state["settings"] = {"analysis_provider": "legacy"}
    assert engine._research_context("test", 2, {}, full) is None


def test_engine_fails_closed_on_config_drift(monkeypatch):
    state = {"status": "created", "settings": {"sampling_policy": sampling.POLICY_VERSION, "sampling_config_sha256": "wrong"}}
    monkeypatch.setattr(engine.store, "get", lambda _: state)
    with pytest.raises(ValueError, match="冻结"):
        engine._research_context("test", 1, {}, {})


def test_engine_resumes_frozen_v1_hash_with_legacy_checkpoint_defaults(tmp_path, monkeypatch):
    legacy_hash = "f21d84ec39519c0a88820d090879cafe0c2f1ae57d581f99aaca2a6c0c021cbc"
    state = {"status": "created", "category": "文创", "selected": None,
             "settings": {"sampling_policy": "adaptive_evidence_v1", "sampling_config_sha256": legacy_hash},
             "results": {}}
    monkeypatch.setattr(engine.store, "get", lambda _: state)
    monkeypatch.setattr(engine.store, "run_dir", lambda _: tmp_path)
    context = engine._research_context("test", 1, {}, {"products": [], "videos": [], "comments": [], "sources": []})
    assert context["sampling_policy"] == "adaptive_evidence_v1"
    assert context["sampling_config_sha256"] == legacy_hash
    assert context["sampling_plan"]["version"] == "adaptive_evidence_v1"
    assert context["sampling_plan"]["comment_checkpoint"] == 20


def test_sampling_stage_and_snapshot_are_saved_without_model_or_network(tmp_path, monkeypatch):
    from mvp.pipeline import evidence_analysis
    state = {"status": "created", "category": "文创", "settings": api._check_settings({"use_llm": False}),
             "selected": None, "results": {}, "stages": []}
    monkeypatch.setattr(engine.store, "get", lambda _: state)
    monkeypatch.setattr(engine.store, "run_dir", lambda _: tmp_path)
    monkeypatch.setattr(engine.store, "event", lambda *a, **kw: None)
    monkeypatch.setattr(engine.store, "mutate", lambda _, fn: fn(state))
    monkeypatch.setattr(engine, "_report", lambda *a, **kw: None)
    monkeypatch.setattr(evidence_analysis, "analyze_wave1", lambda *a, **kw: {"ranking": []})
    raw = bundle()
    (tmp_path / "bundle_w1.json").write_text(json.dumps(raw), encoding="utf-8")
    engine._evidence_stages("test", 1, {"categories": ["书签"]}, raw)
    assert (tmp_path / "sampling_w1.json").is_file()
    assert state["results"]["sampling_wave1"]["analysis_assessment"]["population_saturation_established"] is False
    result = engine._analyze("test", 1, raw, {"categories": ["书签"]})
    snapshot = json.loads((tmp_path / "analysis_input_w1.json").read_text(encoding="utf-8"))
    assert snapshot["research_context"]["sampling_policy"] == sampling.POLICY_VERSION
    assert result["analysis_provider"]["sampling_policy_version"] == sampling.POLICY_VERSION
    old_id = state["results"]["sampling_wave1"]["input_snapshot_id"]
    raw["comments"].append({**raw["comments"][0], "native_parent_id": "sku2", "evidence_id": "e2"})
    engine._evidence_stages("test", 1, {"categories": ["书签"]}, raw)
    revised = state["results"]["sampling_wave1"]
    assert revised["input_snapshot_id"] != old_id
    assert revised["analysis_assessment"]["strata"][0]["raw_count"] == 2


@pytest.mark.parametrize("survey_enabled_wave2", [True, False])
def test_full_two_wave_flow_keeps_reused_evidence_unverified(tmp_path, monkeypatch, survey_enabled_wave2):
    from mvp import db
    from mvp.pipeline import analysis, collectors, reports, store, survey
    from _feedback_audit_fixture import reviewed_row
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'isolated.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    raw = {"products": [{"id": "sku1", "native_product_id": "sku1", "platform": "jd", "name": "文创冰箱贴",
                         "category": "冰箱贴", "price": 20, "evidence_id": "p1", "keep": True, "synthetic": True}],
           "comments": [reviewed_row({"id": "c1", "native_comment_id": "c1", "product_id": "sku1", "platform": "jd",
                         "text": "用了两次就掉色", "category": "冰箱贴", "evidence_id": "c1", "synthetic": True,
                         "keep": True, "analysis_method": "llm_semantic_cleaning", "context_relevance": "direct",
                         "sampling_stream": "general", "pain_points": ["掉色"], "severity": 3})],
           "videos": [], "sources": [], "limitations": [], "synthetic": True}
    monkeypatch.setattr(collectors, "collect_bundle", lambda *a, **kw: copy.deepcopy(raw))
    monkeypatch.setattr(reports, "generate_report", lambda *a, **kw: [])
    monkeypatch.setattr(analysis, "build_brief", lambda *a, **kw: {"category": "文创", "categories": ["冰箱贴"], "keywords": ["文创 冰箱贴"]})
    monkeypatch.setattr(analysis, "clean_products", lambda rows, *a, **kw: {"rows": copy.deepcopy(rows), "summary": {"semantic_status": "completed"}})
    monkeypatch.setattr(analysis, "clean_comments", lambda rows, **kw: {"rows": copy.deepcopy(rows), "summary": {"semantic_status": "completed"}})
    monkeypatch.setattr(survey, "generate_synthetic_survey", lambda *a, **kw: {"status": "ready", "rows": [], "synthetic": True, "sample_size": 0})
    try:
        state = store.create(db.get_active_project_id(), "文创", "backtest",
                             api._check_settings({"use_llm": False, "analyze_expectations": False,
                                                  "survey_enabled_wave2": survey_enabled_wave2}), None)
        run_id = state["id"]
        engine.execute(run_id)
        first = store.get(run_id)
        assert first["status"] == "waiting_product_confirmation", first.get("error")
        assert "sampling_wave1" in first["results"]
        engine.confirm(run_id, "冰箱贴", auto_start=False)
        engine.execute(run_id)
        last = store.get(run_id)
        assert last["status"] in {"completed", "completed_with_gaps"}, last.get("error")
        assert last["results"]["survey_wave2"]["status"] == ("ready" if survey_enabled_wave2 else "disabled")
        assert next(stage for stage in last["stages"] if stage["key"] == "survey_wave2")["status"] == (
            "completed" if survey_enabled_wave2 else "skipped")
        audit = last["results"]["wave2"]["cross_wave_evidence_audit"]
        assert audit["status"] == "all_observed_comments_reused"
        assert audit["independent_validation_passed"] is False
        cleaning_audit = last["results"]["wave2"]["pain_cleaning_wave_comparability"]
        assert cleaning_audit["overlapping_evidence_id_count"] == 1
        assert cleaning_audit["wave_change_inference_allowed"] is False
        assert "sampling_wave2" in last["results"]
        assert last["results"]["wave2"]["pain_ranking"][0]["score"] is None
    finally:
        db.get_engine().dispose()
        db._engine = db._SessionLocal = None
