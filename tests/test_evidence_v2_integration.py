"""Offline integration contracts for the evidence-v2 software rollout.

These are software acceptance tests with explicitly synthetic fixtures.  They
do not constitute a predictive backtest or a validation of commercial weights.
All persistence is isolated from the application's real database/run directory.
"""
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys
import urllib.request

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.app import app
from mvp.pipeline import analysis, analysis_gateway, api, collectors, engine, store
from mvp.services import llm_client
from _feedback_audit_fixture import reviewed_row


PREFIX = "/api/v1/research"


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("This integration test must not call a network, collector or model")

    monkeypatch.setattr(collectors, "collect_bundle", forbidden)
    monkeypatch.setattr(llm_client, "chat_json", forbidden)
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {
        "configured": False, "provider": None, "model": None})
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    for name in ("MVP_LLM_API_KEY", "MVP_LLM_MODEL", "MVP_LLM_BASE_URL", "DEEPSEEK_API_KEY",
                 "COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                 "PIPELINE_ALLOW_LOCAL_CONFIG", "MVP_LLM_ALLOW_LOCAL_TEST_CONFIG"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'evidence_integration.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    yield db.get_active_project_id(), tmp_path
    engine._running.clear()
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


@pytest.fixture
def reviewed_evidence():
    brief = {"category": "文创", "categories": ["帆布包", "笔记本"], "keywords": ["帆布包", "笔记本"]}
    products = [{
        "id": "import-one", "native_product_id": "sku-one", "evidence_id": "product:one",
        "name": "合成测试帆布包", "category": "帆布包", "platform": "jd", "price": 20,
        "currency": "CNY", "sales": 200, "sales_window": "30d", "sales_unit": "units",
        "collected_at": "2026-11-01T12:00:00+08:00", "keep": True, "synthetic": True,
    }, {
        "id": "import-two", "native_product_id": "sku-two", "evidence_id": "product:two",
        "name": "另一合成测试帆布包", "category": "帆布包", "platform": "jd", "price": 30,
        "currency": "CNY", "sales": 900, "sales_window": "cumulative", "sales_unit": "units",
        "collected_at": "2026-11-01T12:00:00+08:00", "keep": True, "synthetic": True,
    }]
    videos = [{"id": "video-one", "evidence_id": "video:one", "platform": "bilibili",
               "category": "帆布包", "title": "合成帆布包展示文案", "summary": "袋身材料与日常携带",
               "relevance": "relevant", "synthetic": True}]
    comments = [{
        "id": "comment-good", "evidence_id": "comment:good", "platform": "哔哩哔哩",
        "category": "帆布包", "text": "测试评论：袋身容易掉色", "product_id": "video-one",
        "parent_evidence_id": "video:one", "context_relevance": "direct",
        "analysis_method": "llm_semantic_cleaning", "keep": True, "pain_points": ["掉色"],
        "severity": 2, "synthetic": True,
    }, {
        "id": "comment-excluded", "evidence_id": "comment:excluded", "platform": "bilibili",
        "category": "帆布包", "text": "测试无关评论", "product_id": "video-one",
        "parent_evidence_id": "video:one", "context_relevance": "off_topic",
        "analysis_method": "llm_semantic_cleaning", "keep": False, "pain_points": ["不相关噪声"],
        "severity": 5, "synthetic": True,
    }]
    comments[0] = reviewed_row(comments[0])
    return {"products": products, "comments": comments, "videos": videos, "sources": [],
            "limitations": [], "survey": {"status": "ready", "rows": [], "sample_size": 0,
                                            "synthetic": True}, "synthetic": True}, brief


def test_api_new_runs_use_new_method_and_expose_version(isolated_db):
    pid, tmp_path = isolated_db
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        response = client.get(PREFIX + "/capabilities")
        assert response.status_code == 200, response.text
        method = response.json()["analysis_method"]
        assert method["default_provider"] == "evidence_v2"
        assert method["logic_version"] == "evidence_v2.0"
        assert method["composite_weights_calibrated"] is False
        assert len(method["config_sha256"]) == 64
        response = client.post(PREFIX + "/runs", json={
            "project_id": pid, "category": "文创", "mode": "backtest", "settings": {"use_llm": False}})
        assert response.status_code == 201, response.text
        state = response.json()["run"]
        assert state["settings"]["analysis_provider"] == "evidence_v2"
        assert state["status"] == "waiting_category_confirmation"
        assert state["results"] == {} and state["selected"] is None
        assert "证据" in next(row["title"] for row in state["stages"] if row["key"] == "wave1")
        assert store.run_dir(state["id"]).is_relative_to(tmp_path)
        response = client.post(PREFIX + "/runs", json={
            "project_id": pid, "category": "文创", "settings": {"analysis_provider": "not-a-provider"}})
        assert response.status_code == 400
        response = client.post(PREFIX + "/runs", json={
            "project_id": pid, "category": "文创", "settings": {"selection_mode": "delegated"}})
        assert response.status_code == 400 and "授权" in response.text


def test_actual_wave1_gateway_is_unscored_and_keeps_sources_separate(reviewed_evidence):
    bundle, brief = reviewed_evidence
    original = deepcopy(bundle)
    # A repeated import of the same native SKU cannot count as another product.
    bundle["products"].append({**bundle["products"][0], "id": "reimport-one", "evidence_id": "product:reimport"})
    snapshot = analysis_gateway.input_snapshot(bundle, brief, 1)
    before = deepcopy(snapshot)
    result = analysis_gateway.analyze("evidence_v2", snapshot, use_llm=True)
    assert snapshot == before
    assert result["analysis_provider"]["id"] == "evidence_v2"
    assert result["analysis_provider"]["input_snapshot_id"] == snapshot["input_snapshot_id"]
    assert result["analysis_provider"]["provider_version"] == result["logic_version"] == "evidence_v2.0"
    assert result["signal_validation"]["predictive_backtest_completed"] is False
    assert result["signal_validation"]["empirical_weights"] is None
    assert result["weights"] == {} and result["recommendation"]["category"] is None
    assert result["recommendation"]["llm_status"] == "not_required"
    assert result["ranking_status"] == "brief_order_not_commercial_rank"
    assert [row["category"] for row in result["ranking"]] == brief["categories"]
    candidate, absent = result["ranking"]
    assert all(row[key] is None for row in result["ranking"] for key in ("hot_score", "potential_score", "rank"))
    assert candidate["raw_metrics"]["product_count"] == len(original["products"]) == 2
    assert candidate["raw_metrics"]["semantic_comment_count"] == 1
    assert len(candidate["sales_strata"]) == 1 and candidate["sales_strata"][0]["median"] == 200
    assert len(candidate["unverified_sales_observations"]) == 1
    assert "sales_window_unknown_or_cumulative" in candidate["unverified_sales_observations"][0]["reasons"]
    assert candidate["social_evidence"]["observed_parent_content_count"] == 1
    assert candidate["survey_evidence"]["status"] == "unknown"
    assert all(value["status"] == "unknown" for value in candidate["gates"].values())
    assert analysis_gateway.selectable_candidate(result, candidate)
    assert not analysis_gateway.selectable_candidate(result, absent)
    assert not analysis_gateway.selectable_candidate({**result, "logic_version": "unknown"}, candidate)
    assert not analysis_gateway.selectable_candidate(result, {**candidate, "evidence_ids": []})
    assert result["synthetic"] is True and result["usable_as_real_finding"] is False


def test_actual_wave2_gateway_removes_composite_scores_and_excluded_refs(reviewed_evidence):
    bundle, brief = reviewed_evidence
    snapshot = analysis_gateway.input_snapshot(bundle, brief, 2, "帆布包")
    original = deepcopy(snapshot)
    result = analysis_gateway.analyze("evidence_v2", snapshot, use_llm=False)
    assert snapshot == original
    assert result["analysis_provider"]["id"] == "evidence_v2"
    assert result["logic_version"] == "evidence_v2.0"
    assert result["weights"] == {"pain": None, "price": None}
    assert result["recommended_band"] is None
    assert result["price_scoring_status"] == "not_scored_unvalidated_weights"
    assert result["competitor_order"] == "source_order_not_sales_rank"
    assert [row["evidence_id"] for row in result["competitors"]] == ["product:one", "product:two"]
    assert all(row["score"] is None and row["coverage"] is None and row["contributions"] == {}
               and row["metrics"]["sales_signal"] is None for row in result["price_bands"])
    assert result["comment_scope_audit"]["eligible_evidence_ids"] == ["comment:good"]
    assert result["pain_evidence_status"] == "single_source_observation"
    assert [row["pain"] for row in result["pain_ranking"]] == ["掉色"]
    pain = result["pain_ranking"][0]
    assert pain["score"] is None and pain["rank"] is None and pain["coverage"] is None
    assert pain["severity_median_interval"] == [2, 2]
    assert pain["metrics"]["cross_platform"] is None
    assert pain["source_replication"]["cross_platform_reproduced"] is False
    assert pain["evidence_ids"] == ["comment:good"]
    assert "comment:excluded" not in result["evidence"]
    assert "comment:excluded" not in result["concept"]["evidence_ids"]
    assert all("comment:excluded" not in row["evidence_ids"] for row in result["concept"]["requirements"])
    assert result["concept"]["profitability"] is None and result["concept"]["roi"] is None


def test_explicit_legacy_provider_remains_distinct_and_selectable(reviewed_evidence):
    bundle, brief = reviewed_evidence
    assert api._check_settings({"analysis_provider": "legacy"})["analysis_provider"] == "legacy"
    snapshot = analysis_gateway.input_snapshot(bundle, brief, 1)
    result = analysis_gateway.analyze("legacy", snapshot, use_llm=False)
    assert result["analysis_provider"]["id"] == "legacy"
    assert result["analysis_provider"]["input_snapshot_id"] == snapshot["input_snapshot_id"]
    assert result.get("logic_version") != "evidence_v2.0"
    candidate = next(row for row in result["ranking"] if row["category"] == "帆布包")
    assert candidate["potential_score"] is not None
    assert analysis_gateway.selectable_candidate(result, candidate)
    assert not analysis_gateway.selectable_candidate(result, {**candidate, "potential_score": None})


def _run_first_wave(pid, bundle, brief, monkeypatch, **settings):
    from mvp.pipeline import product_taxonomy, taxonomy

    monkeypatch.setattr(analysis, "build_brief", lambda *args, **kwargs: deepcopy(brief))
    monkeypatch.setattr(engine, "_first_wave_inputs", lambda *args: (deepcopy(bundle), deepcopy(bundle["survey"])))
    monkeypatch.setattr(engine, "_source_gate", lambda *args: True)
    monkeypatch.setattr(engine, "_clean", lambda _rid, _wave, value: value)
    monkeypatch.setattr(engine, "_evidence_stages", lambda *args: None)
    monkeypatch.setattr(engine, "_publish_live_acceptance", lambda *args: None)
    monkeypatch.setattr(engine, "_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(taxonomy, "normalize_brief", lambda value: deepcopy(value))
    monkeypatch.setattr(taxonomy, "classify_bundle", lambda value, _brief: {
        **deepcopy(value), "taxonomy": {"version": taxonomy.VERSION, "assignments": []}})
    monkeypatch.setattr(product_taxonomy, "discover_product_forms", lambda _rows, categories: {
        "categories": list(categories), "records": []})
    run = store.create(pid, "文创", "backtest", {
        "analysis_provider": "evidence_v2", "use_llm": False, **settings}, None)
    engine.execute(run["id"])
    return store.get(run["id"])


def test_engine_uses_actual_gateway_and_manual_gate_without_numeric_scores(isolated_db, reviewed_evidence, monkeypatch):
    pid, tmp_path = isolated_db
    bundle, brief = reviewed_evidence
    first = _run_first_wave(pid, bundle, brief, monkeypatch)
    assert first["status"] == "waiting_product_confirmation", first.get("error")
    assert first["selected"] is None and "wave2" not in first["results"]
    result = first["results"]["wave1"]
    assert result["logic_version"] == "evidence_v2.0"
    assert result["ranking"][0]["potential_score"] is None
    path = store.run_dir(first["id"]) / "analysis_input_w1.json"
    assert path.is_relative_to(tmp_path) and path.is_file()
    saved_snapshot = path.read_bytes()
    assert json.loads(saved_snapshot)["input_snapshot_id"] == result["analysis_provider"]["input_snapshot_id"]
    with pytest.raises(ValueError, match="已有"):
        engine.confirm(first["id"], "笔记本", auto_start=False)
    chosen = engine.confirm(first["id"], "帆布包", auto_start=False)
    assert chosen["status"] == "created" and chosen["selected"] == "帆布包"
    assert chosen["decision"]["actor"] == "user"
    assert "wave2" not in chosen["results"]
    assert path.read_bytes() == saved_snapshot


def test_engine_completes_both_actual_analysis_waves_after_user_confirmation(isolated_db, reviewed_evidence, monkeypatch):
    pid, tmp_path = isolated_db
    bundle, brief = reviewed_evidence
    first = _run_first_wave(pid, bundle, brief, monkeypatch)
    assert first["status"] == "waiting_product_confirmation", first.get("error")
    # Collection is a reviewed synthetic fixture, while both analysis calls,
    # versioned snapshots, persistent workflow gates and planning are real.
    source_summary = {"limitations": [], "synthetic": True, "product_count": len(bundle["products"])}
    engine._stage(first["id"], "collection_wave1", "completed", "隔离合成输入", result=source_summary)
    def second_wave_fixture(run_id, wave, _brief):
        assert wave == 2
        engine._stage(run_id, "collection_wave2", "completed", "隔离合成输入", result=source_summary)
        return deepcopy(bundle)
    monkeypatch.setattr(engine, "_collect", second_wave_fixture)
    engine.confirm(first["id"], "帆布包", auto_start=False)
    engine.execute(first["id"])
    state = store.get(first["id"])
    assert state["status"] == "completed", state.get("error")
    assert state["selected"] == "帆布包" and state["decision"]["actor"] == "user"
    for key in ("wave1", "wave2"):
        assert state["results"][key]["analysis_provider"]["id"] == "evidence_v2"
        assert state["results"][key]["logic_version"] == "evidence_v2.0"
        assert state["results"][key]["signal_validation"]["predictive_backtest_completed"] is False
    second = state["results"]["wave2"]
    assert second["weights"] == {"pain": None, "price": None}
    assert second["recommended_band"] is None and second["concept"]["roi"] is None
    assert all(row["score"] is None for row in second["pain_ranking"] + second["price_bands"])
    snapshot_path = store.run_dir(first["id"]) / "analysis_input_w2.json"
    assert snapshot_path.is_relative_to(tmp_path) and snapshot_path.is_file()
    saved = json.loads(snapshot_path.read_text("utf-8"))
    assert saved["selected"] == "帆布包"
    assert saved["input_snapshot_id"] == second["analysis_provider"]["input_snapshot_id"]
    assert next(stage for stage in state["stages"] if stage["key"] == "planning")["status"] == "completed"


@pytest.mark.parametrize("authorized", [False, True])
def test_new_method_does_not_auto_select_without_evidence_recommendation(isolated_db, reviewed_evidence, monkeypatch, authorized):
    pid, _ = isolated_db
    bundle, brief = reviewed_evidence
    settings = {"selection_mode": "delegated"}
    if authorized:
        settings["selection_authorization"] = "本隔离测试允许按有证据的推荐选品"
    first = _run_first_wave(pid, bundle, brief, monkeypatch, **settings)
    assert first["status"] == "waiting_product_confirmation", first.get("error")
    assert first["selected"] is None and "wave2" not in first["results"]
    assert first["results"]["wave1"]["recommendation"]["category"] is None
    assert first.get("decision") is None
    with pytest.raises(ValueError, match="推荐候选" if authorized else "授权"):
        engine._delegated_selection(first["id"])


def test_completed_historical_wave1_is_preserved_without_reanalysis(isolated_db, reviewed_evidence, monkeypatch):
    pid, _ = isolated_db
    bundle, brief = reviewed_evidence
    first = _run_first_wave(pid, bundle, brief, monkeypatch)
    legacy = analysis_gateway.analyze("legacy", analysis_gateway.input_snapshot(bundle, brief, 1), use_llm=False)
    def save_legacy(state):
        state["settings"]["analysis_provider"] = "legacy"
        state["results"]["wave1"] = deepcopy(legacy)
    store.mutate(first["id"], save_legacy)
    def prohibited(*args, **kwargs):
        pytest.fail("A completed historical wave must not be reanalyzed during rollout")
    monkeypatch.setattr(engine, "_analyze", prohibited)
    engine.execute(first["id"])
    saved = store.get(first["id"])
    assert saved["status"] == "waiting_product_confirmation"
    assert saved["results"]["wave1"] == legacy
    assert saved["results"]["wave1"]["analysis_provider"]["id"] == "legacy"


@pytest.mark.parametrize("evidence_id,accepted", [("comment:good", True), ("comment:excluded", False), ("fabricated:ref", False)])
def test_wave2_local_stub_validates_evidence_without_composite_score(reviewed_evidence, monkeypatch, evidence_id, accepted):
    """A deterministic in-process stub exercises validation, never a real LLM."""
    bundle, brief = reviewed_evidence
    requests = []
    def local_stub(_system, payload, **kwargs):
        requests.append(json.loads(payload))
        return {"band_id": None, "rationale": "根据已核实评论提出材料改进假设，价格仍待验证。",
                "evidence_ids": [evidence_id], "numeric_claims": [], "concept": {
                    "name": "测试材料改进概念", "value_proposition": "针对评论反映的材料问题提出待验证方案",
                    "features": ["验证袋身色牢度"], "validation_plan": ["开展目标用户概念测试与样品试验"]}}
    monkeypatch.setattr(llm_client, "chat_json", local_stub)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    result = analysis_gateway.analyze("evidence_v2", analysis_gateway.input_snapshot(bundle, brief, 2, "帆布包"), use_llm=True)
    assert requests and all("comment:excluded" not in request["available_evidence_ids"] for request in requests)
    assert all(not request["primary_claim_options"] for request in requests)
    assert result["recommended_band"] is None
    assert result["concept"]["price_band_id"] is None
    if accepted:
        assert result["concept"]["llm_status"] == "completed"
        assert result["concept"]["numeric_claims"] == []
        assert result["concept"]["evidence_ids"] == ["comment:good"]
        assert result["concept"]["numeric_validation"]["status"] == "passed"
        assert len(requests) == 1
    else:
        assert result["concept"]["llm_status"].startswith("failed:")
        assert evidence_id not in result["concept"]["evidence_ids"]
        assert len(requests) == 2


@pytest.mark.parametrize("variant,accepted", [
    ("unscored_band_hypothesis", True),
    ("fabricated_score_claim", False),
    ("fabricated_score_prose", False),
])
def test_wave2_band_hypothesis_cannot_invent_a_composite_score(reviewed_evidence, monkeypatch, variant, accepted):
    """Exercise the actual W2 validator with local deterministic responses."""
    bundle, brief = reviewed_evidence
    requests = []
    selected_band_ids = []
    def local_stub(_system, payload, **kwargs):
        request = json.loads(payload)
        requests.append(request)
        band = next(row for row in request["price_bands"] if row["eligible_for_recommendation"])
        selected_band_ids.append(band["id"])
        response = {
            "band_id": band["id"],
            "rationale": "依据已观察商品提出价格区间实验假设，尚未验证最优售价。",
            "evidence_ids": [band["evidence_ids"][0]], "numeric_claims": [],
            "concept": {"name": "材料改进与定价实验概念", "value_proposition": "验证材料改进及价格接受度",
                        "features": ["验证袋身色牢度"], "validation_plan": ["开展样品测试和目标用户价格实验"]},
        }
        if variant == "fabricated_score_claim":
            response["numeric_claims"] = [{"metric": "score", "object_id": band["id"],
                                           "value": 90, "comparison": "equal"}]
        elif variant == "fabricated_score_prose":
            response["rationale"] = band["id"] + "综合得分90分。"
        return response
    monkeypatch.setattr(llm_client, "chat_json", local_stub)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    result = analysis_gateway.analyze("evidence_v2", analysis_gateway.input_snapshot(bundle, brief, 2, "帆布包"), use_llm=True)
    assert requests and len(set(selected_band_ids)) == 1
    selected_id = selected_band_ids[0]
    for request in requests:
        assert not request["primary_claim_options"]
        assert "score" not in request["numeric_reference"][selected_id]["metrics"]
        assert next(row for row in request["price_bands"] if row["id"] == selected_id)["score"] is None
    if accepted:
        assert len(requests) == 1
        assert result["concept"]["llm_status"] == "completed"
        assert result["concept"]["price_band_id"] == selected_id
        assert result["concept"]["numeric_claims"] == []
        assert result["concept"]["numeric_validation"]["status"] == "passed"
        assert result["recommended_band"]["id"] == selected_id
        assert result["recommended_band"]["score"] is None
        assert result["recommended_band"]["classification"] == "HYPOTHESIS"
        assert result["recommended_band"]["numeric_claims"] == []
    else:
        assert len(requests) == 2
        assert result["concept"]["llm_status"].startswith("failed:")
        assert result["concept"]["price_band_id"] is None
        assert result["recommended_band"] is None
        assert result["concept"].get("numeric_validation", {}).get("status") != "passed"
        assert not any(row["status"] == "accepted" for row in result["concept"]["llm_validation_audit"])
