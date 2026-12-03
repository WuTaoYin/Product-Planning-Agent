"""Execution contracts: real gates, isolated data, durable state and cancellation."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.pipeline import engine, store
from mvp.pipeline.survey import load_survey as load_real_survey


@pytest.fixture
def task_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'research.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    from mvp.pipeline import analysis, collectors, reports, survey
    bundle = {"products": [{"id": "p1", "name": "测试商品", "category": "包袋", "price": 20,
                             "evidence_id": "e1", "synthetic": True}],
              "comments": [{"id": "c1", "text": "袋子容量太小", "category": "包袋", "product_id": "p1",
                            "evidence_id": "c:e1", "synthetic": True}],
              "videos": [{"id": "v1", "summary": "模拟视频材料", "relevance": "relevant", "synthetic": True}],
              "sources": [], "limitations": [], "synthetic": True}
    monkeypatch.setattr(collectors, "collect_bundle", lambda *a, **kw: json.loads(json.dumps(bundle)))
    monkeypatch.setattr(reports, "generate_report", lambda *a, **kw: [])
    monkeypatch.setattr(analysis, "build_brief", lambda *a, **kw: {"categories": ["包袋"], "keywords": ["包袋"]})
    monkeypatch.setattr(analysis, "clean_comments", lambda rows, **kw: {"rows": [{**r, "keep": True} for r in rows], "summary": {"semantic_status": "completed"}})
    monkeypatch.setattr(analysis, "analyze_wave1", lambda *a, **kw: {"ranking": [{"category": "包袋", "hot_score": 50, "potential_score": 40}], "recommendation": {"category": "包袋", "llm_status": "completed"}})
    monkeypatch.setattr(analysis, "analyze_wave2", lambda *a, **kw: {"pain_ranking": [], "concept": {"description": "回测概念"}})
    monkeypatch.setattr(survey, "generate_synthetic_survey", lambda *a, **kw: {"status": "ready", "synthetic": True, "rows": [], "sample_size": 10})
    monkeypatch.setattr(survey, "load_survey", lambda *a, **kw: {"status": "ready", "synthetic": False, "rows": [], "sample_size": 10})
    yield db.get_active_project_id(), bundle
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def create(pid, mode="backtest"):
    return store.create(pid, "文创", mode, {"use_llm": False}, None)


def test_explicit_delegation_runs_both_waves_without_faking_human_choice(task_env):
    pid, _ = task_env
    run = store.create(pid, "文创", "backtest", {"use_llm": False, "selection_mode": "delegated",
        "selection_authorization": "本次中间的品类选择由Agent直接选择，跑两波"}, None)
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "completed", state.get("error")
    assert state["selected"] == "包袋"
    assert state["decision"]["actor"] == "delegated_agent"
    assert state["selection_decision"]["authorization"].endswith("跑两波")
    assert all(key in state["results"] for key in ("evidence_wave1", "evidence_wave2", "wave1", "wave2"))
    assert state["results"]["wave1"]["analysis_provider"]["id"] == "legacy"
    assert state["results"]["brief"]["selection_mode"] == "delegated"
    assert state["results"]["brief"]["selection_requires_confirmation"] is False
    assert state["results"]["brief"]["selection_authorization"].endswith("跑两波")


def test_delegated_selection_without_authorization_cannot_cross_gate(task_env):
    pid, _ = task_env
    run = store.create(pid, "文创", "backtest", {"use_llm": False, "selection_mode": "delegated"}, None)
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "failed"
    assert state["selected"] is None and "collection_wave2" not in state["results"]
    assert "授权" in state["error"]


def test_external_scoring_absence_preserves_delivered_data_and_resumes_without_recollect(task_env, monkeypatch):
    from mvp.pipeline import collectors
    pid, _ = task_env
    run = store.create(pid, "文创", "backtest", {"use_llm": False, "analysis_provider": "external"}, None)
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "waiting_scoring"
    assert "evidence_wave1" in state["results"] and "cleaning_wave1" in state["results"]
    assert "wave1" not in state["results"] and state["selected"] is None
    snapshot = json.loads((store.run_dir(run["id"]) / "analysis_input_w1.json").read_text("utf-8"))
    store.write_json(store.run_dir(run["id"]) / "external_result_w1.json", {
        "status": "completed", "provider_version": "test-contract", "input_snapshot_id": snapshot["input_snapshot_id"],
        "evidence_refs": ["e1"], "result_payload": {"ranking": [{"category": "包袋", "potential_score": 40}],
            "recommendation": {"category": "包袋", "llm_status": "completed"}}})
    monkeypatch.setattr(collectors, "collect_bundle", lambda *a, **kw: pytest.fail("must not recollect"))
    engine.execute(run["id"])
    assert store.get(run["id"])["status"] == "waiting_product_confirmation"


def test_nested_provider_failure_ends_parent_wave_and_resumes_from_preserved_inputs(task_env, monkeypatch):
    from mvp.pipeline import analysis_gateway, collectors
    pid, _ = task_env
    run = create(pid)
    original = analysis_gateway.analyze
    calls = []

    def fail_once(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise ImportError("provider dependency unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(analysis_gateway, "analyze", fail_once)
    engine.execute(run["id"])
    failed = store.get(run["id"])
    stages = {s["key"]: s for s in failed["stages"]}
    assert failed["status"] == "failed"
    assert stages["scoring_wave1"]["status"] == stages["wave1"]["status"] == "failed"
    assert stages["wave1"]["finished_at"]
    assert not any(s["status"] == "running" for s in failed["stages"])
    assert stages["evidence_wave1"]["status"] == stages["cleaning_wave1"]["status"] == "completed"
    assert failed["selected"] is None and "wave1" not in failed["results"]
    monkeypatch.setattr(collectors, "collect_bundle", lambda *a, **kw: pytest.fail("must not recollect"))
    engine.execute(run["id"])
    restored = store.get(run["id"])
    assert restored["status"] == "waiting_product_confirmation"
    assert restored["selected"] is None and len(calls) == 2


def test_two_wave_waits_for_product_then_continues(task_env, monkeypatch):
    pid, _ = task_env
    run = create(pid)
    engine.execute(run["id"])
    first = store.get(run["id"])
    assert first["status"] == "waiting_product_confirmation"
    assert first["results"]["brief"]["selection_mode"] == "manual"
    assert first["results"]["brief"]["selection_requires_confirmation"] is True
    assert "selection_authorization" not in first["results"]["brief"]
    assert "wave2" not in first["results"]
    with pytest.raises(ValueError, match="已有"):
        engine.confirm(run["id"], "无证据商品")
    monkeypatch.setattr(engine, "start", lambda rid: store.get(rid))
    engine.confirm(run["id"], "包袋")
    engine.execute(run["id"])
    last = store.get(run["id"])
    assert last["status"] == "completed"
    assert last["decision"]["actor"] == "user"
    assert "wave2" in last["results"]


@pytest.mark.parametrize("wave,selected", [(1, None), (2, "包袋")])
def test_wave_collection_plan_is_passed_to_actual_collector(task_env, monkeypatch, wave, selected):
    from mvp.pipeline import collectors
    pid, _ = task_env
    run = store.create(pid, "文创", "existing", {"use_llm": False}, None, require_category_confirmation=True)
    if wave == 1:
        engine.confirm_scope(run["id"], "文创", "文创实物", "全国", [], collection_plan=None)
    else:
        engine.confirm_scope(run["id"], "文创", "文创实物", "全国", [], collection_plan=None)
        store.mutate(run["id"], lambda state: state.update(
            status="waiting_product_confirmation",
            results={"wave1": {"logic_version": "evidence_v2.0", "selection_policy": "evidence_candidate_review",
                                "ranking": [{"category": "包袋", "eligible_for_selection": True, "evidence_ids": ["p1"]}]}}))
        engine.confirm(run["id"], selected, auto_start=False)
    plan = {"keywords": ["文创 包袋", "包袋 文创礼品"], "target_comments_per_platform": 321,
            "items_per_keyword": 13, "comments_per_item": 47}
    store.mutate(run["id"], lambda state: state.setdefault("collection_plans", {}).__setitem__(str(wave), plan))
    brief = {"keywords": ["旧自动关键词"], "categories": ["杯子"], "scope": {"category": "文创"}}
    captured = []
    monkeypatch.setattr(engine, "_done", lambda state, key: False)
    monkeypatch.setattr(engine, "_stage", lambda *args, **kwargs: None)

    def collect(_category, _brief, _project_id, _output_dir, *, selected=None, settings, **kwargs):
        captured.append((selected, settings))
        return {"products": [], "comments": [], "videos": [], "sources": [], "limitations": [], "synthetic": True}

    monkeypatch.setattr(collectors, "collect_bundle", collect)
    engine._collect(run["id"], wave, brief)
    assert len(captured) == 1
    actual_selected, settings = captured[0]
    assert actual_selected == selected
    assert settings["collection_keywords"] == plan["keywords"]
    assert (settings["max_keywords"], settings["target_comments_per_platform"],
            settings["items_per_keyword"], settings["comments_per_item"]) == (2, 321, 13, 47)


def test_wave_one_progress_uses_confirmed_wave_target(task_env):
    pid, _ = task_env
    run = store.create(pid, "文创", "existing", {"use_llm": False, "target_comments_per_platform": 100}, None)
    store.mutate(run["id"], lambda state: state.setdefault("collection_plans", {}).update({
        "1": {"target_comments_per_platform": 240}}))
    engine._collection_progress(run["id"], 1, {"platform": "douyin", "phase": "searching", "actual_comments": 0})
    assert store.get(run["id"])["collection_progress"]["wave1"]["douyin"]["target"] == 240


def test_live_acceptance_uses_wave_one_target_when_global_setting_differs(task_env, monkeypatch):
    from mvp.pipeline import acceptance
    pid, _ = task_env
    run = store.create(pid, "文创", "live", {"use_llm": False, "target_comments_per_platform": 100}, None)
    store.mutate(run["id"], lambda state: state.setdefault("collection_plans", {}).update({
        "1": {"target_comments_per_platform": 240}}))
    run_dir = store.run_dir(run["id"])
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "bundle_w1.json").write_text("{}", encoding="utf-8")
    calls = []

    def export(run_id, *, target, destination):
        calls.append((run_id, target))
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "acceptance.xlsx").write_bytes(b"fixture")
        return ({"target_total": target, "actual_unique_total": 0, "all_platforms_passed": False,
                 "platforms": []}, destination)

    monkeypatch.setattr(acceptance, "export", export)
    engine._publish_live_acceptance(run["id"])
    assert calls == [(run["id"], 240)]
    assert store.get(run["id"])["results"]["acceptance"]["target_total"] == 240


def test_human_choice_can_be_saved_before_embedded_agent_dispatch(task_env, monkeypatch):
    pid, _ = task_env
    run = create(pid)
    engine.execute(run["id"])
    monkeypatch.setattr(engine, "start", lambda rid: pytest.fail("must dispatch through Agent"))
    chosen = engine.confirm(run["id"], "包袋", auto_start=False)
    assert chosen["status"] == "created"
    assert chosen["selected"] == "包袋"
    assert chosen["decision"]["actor"] == "user"
    assert "wave2" not in chosen["results"]


def test_real_task_rejects_synthetic_entities(task_env):
    pid, _ = task_env
    run = create(pid, mode="live")
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "failed"
    assert "模拟数据" in state["error"]


def test_missing_survey_does_not_block_passive_first_wave(task_env, monkeypatch, tmp_path):
    pid, bundle = task_env
    for kind in ("products", "comments", "videos"):
        for row in bundle[kind]:
            row["synthetic"] = False
    bundle["synthetic"] = False
    from mvp.pipeline import survey
    monkeypatch.setattr(survey, "load_survey", lambda *a, **kw: {"status": "not_applicable", "rows": []})
    run = store.create(pid, "文创", "existing", {"use_llm": False, "survey_enabled": True},
                       str(tmp_path / "missing-survey-fixture.xlsx"))
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "waiting_product_confirmation"
    assert "wave1" in state["results"] and "cleaning_wave1" in state["results"]
    snapshot = json.loads((store.run_dir(run["id"]) / "analysis_input_w1.json").read_text("utf-8"))
    assert snapshot["bundle"]["survey"]["prediction_status"] == "pending_matching_questionnaire"
    assert any("问卷缺失" in item for item in state["results"]["collection_wave1"]["limitations"])
    assert next(stage for stage in state["stages"] if stage["key"] == "survey")["status"] == "waiting"
    assert (store.run_dir(run["id"]) / "bundle_w1.json").is_file()
    assert state["results"]["evidence_wave1"]["summary"]["product_count"] == 1


def test_first_wave_survey_opt_out_still_waits_for_required_second_wave_survey(task_env, monkeypatch):
    from mvp.pipeline import collectors
    pid, bundle = task_env
    for kind in ("products", "comments", "videos"):
        for row in bundle[kind]:
            row["synthetic"] = False
    bundle["synthetic"] = False
    run = store.create(pid, "文创", "existing", {
        "use_llm": False, "survey_enabled": False, "survey_enabled_wave2": True,
    }, None)
    engine.execute(run["id"])
    first_wave = store.get(run["id"])
    assert first_wave["status"] == "waiting_product_confirmation"
    assert first_wave["results"]["survey"]["status"] == "disabled"
    first_survey = first_wave["results"]["survey"]
    assert next(stage for stage in first_wave["stages"] if stage["key"] == "survey")["status"] == "skipped"

    monkeypatch.setattr(engine, "start", lambda rid: store.get(rid))
    engine.confirm(run["id"], "包袋")
    collection_calls = []

    def collect(_category, _brief, _project_id, _output_dir, *, selected=None, **_kwargs):
        collection_calls.append(selected)
        return json.loads(json.dumps(bundle))

    monkeypatch.setattr(collectors, "collect_bundle", collect)
    original_survey = engine._survey

    def wave2_waits_for_answers(run_id, defer_wait=False, wave=1):
        if wave == 2:
            saved = store.get(run_id).get("results", {}).get("survey_wave2", {})
            if saved.get("status") == "ready":
                return saved
            return {"status": "awaiting_responses", "sample_size": 0, "rows": [],
                    "selected_product": store.get(run_id)["selected"]}
        return original_survey(run_id, defer_wait=defer_wait, wave=wave)

    monkeypatch.setattr(engine, "_survey", wave2_waits_for_answers)
    engine.execute(run["id"])

    waiting = store.get(run["id"])
    stages = {stage["key"]: stage for stage in waiting["stages"]}
    assert waiting["status"] == "waiting_survey"
    assert waiting["selected"] == "包袋"
    assert waiting["results"]["survey"] == first_survey
    assert waiting["results"]["survey"]["status"] == "disabled"
    assert waiting["results"]["survey_wave2"]["status"] == "awaiting_responses"
    assert stages["survey_wave2"]["status"] == "waiting"
    assert "collection_wave2" in waiting["results"]
    assert collection_calls == ["包袋"]

    wave1_results = json.loads(json.dumps(waiting["results"]))
    def adopt_wave2_answers(state):
        state["status"] = "created"
        state["survey_source_wave2"] = {"answer_version": 1, "valid_row_count": 3}
        state["survey_path_wave2"] = "second-wave-survey-snapshot.csv"
        state["survey_codebook_wave2"] = {"wave": 2, "selected_product": "包袋"}
        state["results"]["survey_wave2"] = {"status": "ready", "sample_size": 3,
                                              "selected_product": "包袋", "rows": []}
        stage = next(item for item in state["stages"] if item["key"] == "survey_wave2")
        stage.update(status="completed", message="第二波单品问卷已导入")
    store.mutate(run["id"], adopt_wave2_answers)
    monkeypatch.setattr(collectors, "collect_bundle", lambda *args, **kwargs: pytest.fail("resume must reuse both collection bundles"))
    engine.execute(run["id"])

    resumed = store.get(run["id"])
    assert resumed["status"] == "completed"
    assert resumed["selected"] == "包袋"
    assert resumed["results"]["survey"] == first_survey
    assert resumed["results"]["survey_wave2"]["sample_size"] == 3
    assert resumed["results"]["wave1"] == wave1_results["wave1"]
    assert collection_calls == ["包袋"]


def test_zero_products_still_delivers_cleaning_and_source_coverage(task_env, monkeypatch):
    pid, bundle = task_env
    bundle["products"] = []
    for row in bundle["comments"] + bundle["videos"]:
        row["synthetic"] = False
    bundle["synthetic"] = False
    from mvp.pipeline import survey
    monkeypatch.setattr(survey, "load_survey", lambda *a, **kw: {"status": "not_applicable", "rows": []})
    run = create(pid, "existing")
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "waiting_sources"
    assert state["results"]["evidence_wave1"]["summary"]["product_count"] == 0
    assert state["results"]["evidence_wave1"]["summary"]["comment_count"] == 1
    assert (store.run_dir(run["id"]) / "cleaning_w1.json").is_file()
    assert next(stage for stage in state["stages"] if stage["key"] == "wave1")["status"] == "pending"


@pytest.mark.parametrize("case", ["different_category", "conflicting_codebook", "unknown_theme", "missing_file"])
def test_real_unused_workbook_waits_after_reporting_and_preserves_collection(task_env, monkeypatch, tmp_path, case):
    from openpyxl import Workbook
    from mvp.pipeline import survey
    pid, bundle = task_env
    for kind in ("products", "comments", "videos"):
        for row in bundle[kind]:
            row["synthetic"] = False
    bundle["synthetic"] = False
    path = tmp_path / "questionnaire.xlsx"
    if case != "missing_file":
        workbook = Workbook()
        sheet = workbook.active
        sheet["A1"] = "文创消费问卷" if case != "unknown_theme" else "消费问卷"
        sheet["H1"] = "您的年龄"
        sheet["BK1"] = "愿意多支付多少溢价" if case == "unknown_theme" else "愿意为文创多支付多少溢价"
        sheet["H2"], sheet["BK2"] = 2, 3
        workbook.save(path)
        workbook.close()
    settings = {"use_llm": False, "survey_enabled": True}
    category = "书写工具" if case == "different_category" else "文创"
    if case == "conflicting_codebook":
        settings["survey_codebook"] = {"category": "文具"}
    monkeypatch.setattr(survey, "load_survey", load_real_survey)
    run = store.create(pid, category, "existing", settings, str(path))
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "waiting_product_confirmation", state.get("error")
    assert "error" not in state
    assert state["results"]["survey"]["status"] == ("missing" if case == "missing_file" else "not_applicable")
    assert state["results"]["survey"]["rows"] == []
    assert "wave1" in state["results"]
    assert next(stage for stage in state["stages"] if stage["key"] == "survey")["status"] == "waiting"
    assert next(stage for stage in state["stages"] if stage["key"] == "collection_wave1")["status"] == "completed"
    assert (store.run_dir(run["id"]) / "bundle_w1.json").is_file()
    assert list((store.run_dir(run["id"]) / "history").glob("survey_*.json"))


def test_native_video_fallback_needs_explicit_decision(task_env):
    pid, bundle = task_env
    bundle["video_fallback_required"] = True
    run = create(pid)
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "waiting_product_confirmation"
    assert "wave1" in state["results"]
    assert any("原生内容材料不足" in item for item in state["results"]["collection_wave1"]["limitations"])


def test_completed_stages_not_recomputed(task_env, monkeypatch):
    pid, _ = task_env
    run = create(pid)
    engine.execute(run["id"])
    from mvp.pipeline import collectors
    def prohibited(*a, **kw):
        raise AssertionError("must reuse completed collection")
    monkeypatch.setattr(collectors, "collect_bundle", prohibited)
    engine.execute(run["id"])
    assert store.get(run["id"])["status"] == "waiting_product_confirmation"


def test_restart_recovery_and_project_filter(task_env):
    pid, _ = task_env
    run = create(pid)
    store.mutate(run["id"], lambda s: s.update(status="running"))
    assert store.recover_interrupted() == 0
    assert store.recover_interrupted(run_id=run["id"], recover_legacy=True,
        recovery_reason="隔离测试确认该旧任务没有活动执行器") == 1
    assert store.get(run["id"])["status"] == "interrupted"
    assert len(store.list_runs(pid)) == 1
    other = db.add_project("other-research")
    assert store.list_runs(other.id) == []


def test_cancellation_not_overwritten_by_worker(task_env):
    pid, _ = task_env
    run = create(pid)
    engine.cancel(run["id"])
    engine.execute(run["id"])
    assert store.get(run["id"])["status"] == "cancelled"
    assert store.get(run["id"])["results"] == {}


def test_questionnaire_and_collection_join_before_passive_analysis(task_env, monkeypatch):
    """Both channels finish before passive analysis continues independently."""
    import threading
    from mvp.pipeline import collectors, survey
    pid, bundle = task_env
    joined = threading.Barrier(2, timeout=5)
    statuses = []
    def collect(*args, **kwargs):
        joined.wait()
        statuses.append(store.get(run["id"])["status"])
        return json.loads(json.dumps(bundle))
    def missing(*args, **kwargs):
        joined.wait()
        return {"status": "missing", "rows": []}
    monkeypatch.setattr(collectors, "collect_bundle", collect)
    monkeypatch.setattr(survey, "generate_synthetic_survey", missing)
    run = store.create(pid, "文创", "backtest", {"use_llm": False, "survey_enabled": True}, None)
    store.mutate(run["id"], lambda s: s.update(status="running"))
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert statuses == ["running"]
    assert state["status"] == "waiting_product_confirmation"
    assert state["results"]["evidence_wave1"]["summary"]["product_count"] == 1
    assert next(stage for stage in state["stages"] if stage["key"] == "survey")["status"] == "waiting"
    assert state["results"]["collection_wave1"]["product_count"] == 1


def test_unrelated_video_never_contributes_to_analysis(task_env, monkeypatch):
    from mvp.pipeline import analysis
    pid, bundle = task_env
    bundle["videos"].append({"id": "unrelated", "summary": "其他主题", "relevance": "irrelevant"})
    captured = []
    def analyze(data, *args, **kwargs):
        captured.extend(data["videos"])
        return {"ranking": [{"category": "包袋", "potential_score": 45}], "recommendation": {"category": "包袋"}}
    monkeypatch.setattr(analysis, "analyze_wave1", analyze)
    run = create(pid)
    engine.execute(run["id"])
    assert [v["id"] for v in captured] == ["v1"]
    assert len(engine._load_bundle(run["id"], 1)["videos"]) == 2


def test_social_comments_require_screened_parent_but_mall_reviews_do_not():
    bundle = {"videos": [{"id": "v1", "platform": "douyin", "relevance": "relevant"},
                          {"id": "v2", "platform": "douyin", "relevance": "irrelevant"}],
              "comments": [{"id": "c1", "evidence_id": "e1", "platform": "douyin", "product_id": "v1"},
                           {"id": "c2", "evidence_id": "e2", "platform": "douyin", "product_id": "v2"},
                           {"id": "c3", "evidence_id": "e3", "platform": "douyin", "product_id": "sku1", "source_id": "mall"}],
              "sources": [{"source_id": "mall", "channel": "ecommerce"}], "limitations": []}
    analyzed = engine._analysis_bundle(bundle)
    assert [c["id"] for c in analyzed["comments"]] == ["c1", "c3"]
    assert analyzed["excluded_social_comment_evidence"] == ["e2"]
    assert len(bundle["comments"]) == 3  # Original source/cleaning attachments are untouched.
    assert "1条社交评论" in analyzed["limitations"][0]


def test_product_semantic_failure_stops_before_comment_and_ranking(task_env, monkeypatch):
    from mvp.pipeline import analysis
    pid, bundle = task_env
    run = create(pid)
    store.mutate(run["id"], lambda state: state["settings"].update(use_llm=True))
    attempted = []
    def failure(rows, *args, **kwargs):
        attempted.append("product")
        return {"rows": [{**row, "keep": True} for row in rows], "summary": {"semantic_status": "failed"}}
    def prohibited(*args, **kwargs):
        raise AssertionError("No downstream analysis after failed product semantics")
    monkeypatch.setattr(analysis, "clean_products", failure)
    monkeypatch.setattr(analysis, "clean_comments", prohibited)
    monkeypatch.setattr(analysis, "analyze_wave1", prohibited)
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "failed" and "商品语义清洗" in state["error"]
    assert attempted == ["product"] and "wave1" not in state["results"]
    assert "products_cleaning_wave1" not in state["results"]  # failed cache not reusable
    persisted = json.loads((store.run_dir(run["id"]) / "products_cleaning_w1.json").read_text(encoding="utf-8"))
    assert persisted["summary"]["semantic_status"] == "failed"
    assert persisted["rows"][0]["price"] == bundle["products"][0]["price"]


def test_cleaning_pipeline_preserves_observed_values_without_model_estimation(task_env):
    pid, bundle = task_env
    run = create(pid)
    products = bundle["products"]
    products[0].update(price=29.9, sales=None, sales_raw="未公开", sales_window="unspecified")
    store.mutate(run["id"], lambda state: state["results"].update(brief={"category": "文创", "categories": ["包袋"]}))
    cleaned = engine._clean(run["id"], 1, json.loads(json.dumps(bundle)))
    actual = cleaned["products"][0]
    assert {key: actual[key] for key in ("price", "sales", "sales_raw", "sales_window", "evidence_id")} == {
        key: products[0][key] for key in ("price", "sales", "sales_raw", "sales_window", "evidence_id")}
    assert actual["analysis_method"] == "rule_based_backtest"
    assert store.get(run["id"])["results"]["products_cleaning_wave1"]["semantic_status"] == "not_requested_backtest"


@pytest.mark.parametrize("wave,expected_selected", [(1, None), (2, "包袋")])
def test_repair_preserved_selection_only_scopes_second_wave_products(task_env, monkeypatch, wave, expected_selected):
    from mvp.pipeline import analysis
    pid, bundle = task_env
    run = create(pid)
    store.mutate(run["id"], lambda state: (state.update(selected="包袋"),
        state["results"].update(brief={"category": "文创", "categories": ["包袋", "摆件"]})))
    observed = []
    original = analysis.clean_products
    def products(rows, brief, **kwargs):
        observed.append(brief["selected"])
        return original(rows, brief, **kwargs)
    monkeypatch.setattr(analysis, "clean_products", products)
    engine._clean(run["id"], wave, json.loads(json.dumps(bundle)))
    assert observed == [expected_selected]


def test_comment_retry_reuses_successful_product_cleaning_until_input_changes(task_env, monkeypatch):
    from mvp.pipeline import analysis
    pid, bundle = task_env
    run = create(pid)
    store.mutate(run["id"], lambda state: (state["settings"].update(use_llm=True),
                     state["results"].update(brief={"category": "文创", "categories": ["包袋"]})))
    calls = {"product": 0, "comment": 0}
    def products(rows, *args, **kwargs):
        calls["product"] += 1
        return {"rows": [{**row, "keep": True} for row in rows], "summary": {"semantic_status": "completed"}}
    def comments(rows, **kwargs):
        calls["comment"] += 1
        return {"rows": [{**row, "keep": True} for row in rows],
                "summary": {"semantic_status": "failed" if calls["comment"] == 1 else "completed"}}
    monkeypatch.setattr(analysis, "clean_products", products)
    monkeypatch.setattr(analysis, "clean_comments", comments)
    with pytest.raises(RuntimeError, match="语义清洗"):
        engine._clean(run["id"], 1, json.loads(json.dumps(bundle)))
    assert store.get(run["id"])["results"]["products_cleaning_wave1"]["semantic_status"] == "completed"
    engine._clean(run["id"], 1, json.loads(json.dumps(bundle)))
    assert calls == {"product": 1, "comment": 2}
    # New upload invalidates the result key even though old JSON still exists.
    engine.invalidate_for_input(run["id"], "product", {"id": "new", "kind": "product", "name": "new.csv", "path": "fixture.csv"})
    assert "products_cleaning_wave1" not in store.get(run["id"])["results"]
    assert (store.run_dir(run["id"]) / "products_cleaning_w1.json").is_file()
    engine._clean(run["id"], 1, json.loads(json.dumps(bundle)))
    assert calls == {"product": 2, "comment": 3}


def test_cleaning_recomputes_when_registered_bundle_source_changes(task_env, monkeypatch):
    import copy
    import hashlib
    from mvp.pipeline import analysis

    pid, bundle = task_env
    run = create(pid)
    root = store.run_dir(run["id"])
    store.write_json(root / "bundle_w1.json", bundle)
    store.mutate(run["id"], lambda state: state["results"].update(
        brief={"category": "文创", "categories": ["包袋"]}))
    engine._clean(run["id"], 1, copy.deepcopy(bundle))
    old_sha = hashlib.sha256((root / "bundle_w1.json").read_bytes()).hexdigest()
    store.mutate(run["id"], lambda state: state["artifacts"].append({
        "stage": "products_cleaning_wave1",
        "raw_evidence_sources": [{"kind": "bundle", "path": str(root / "bundle_w1.json"),
                                  "sha256": old_sha}],
    }))

    updated = copy.deepcopy(bundle)
    updated["products"].append({"id": "p2", "name": "第二件测试商品", "category": "包袋",
                                "price": 25, "evidence_id": "e2", "synthetic": True})
    store.write_json(root / "bundle_w1.json", updated)
    original = analysis.clean_products
    calls = []

    def counted(rows, brief, **kwargs):
        calls.append(len(rows))
        return original(rows, brief, **kwargs)

    monkeypatch.setattr(analysis, "clean_products", counted)
    engine._clean(run["id"], 1, copy.deepcopy(updated))
    assert calls == [2]
    state = store.get(run["id"])
    assert state["results"]["products_cleaning_wave1"]["input_count"] == 2
    current_sha = hashlib.sha256((root / "bundle_w1.json").read_bytes()).hexdigest()
    product_sources = [source for artifact in state["artifacts"] if artifact.get("stage") == "products_cleaning_wave1"
                       for source in artifact.get("raw_evidence_sources", []) if source.get("kind") == "bundle"]
    assert all(source["sha256"] == current_sha for source in product_sources)
    assert engine._stage_bundle_source_matches(state, run["id"], "products_cleaning_wave1", 1)


def test_second_wave_all_products_excluded_never_infers_price(task_env, monkeypatch):
    from mvp.pipeline import analysis
    pid, _ = task_env
    run = create(pid)
    def products(rows, brief, **kwargs):
        return {"rows": [{**row, "keep": not bool(brief.get("selected"))} for row in rows],
                "summary": {"semantic_status": "completed"}}
    monkeypatch.setattr(analysis, "clean_products", products)
    engine.execute(run["id"])
    assert store.get(run["id"])["status"] == "waiting_product_confirmation"
    monkeypatch.setattr(engine, "start", lambda rid: store.get(rid))
    engine.confirm(run["id"], "包袋")
    def prohibited(*args, **kwargs):
        raise AssertionError("No prices or concept without retained products")
    monkeypatch.setattr(analysis, "analyze_wave2", prohibited)
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == "waiting_sources" and "不能推断售价" in state["waiting_reason"]
    assert "wave2" not in state["results"] and "planning" not in state["results"]
    audit = json.loads((store.run_dir(run["id"]) / "products_cleaning_w2.json").read_text(encoding="utf-8"))
    assert audit["rows"] and all(row["keep"] is False for row in audit["rows"])


@pytest.mark.parametrize("allow_partial,expected", [(False, "waiting_sources"), (True, "completed_with_gaps")])
def test_second_wave_zero_effective_comments_needs_explicit_gap_decision(task_env, monkeypatch, allow_partial, expected):
    from mvp.pipeline import analysis
    pid, bundle = task_env
    run = create(pid)
    engine.execute(run["id"])
    monkeypatch.setattr(engine, "start", lambda rid: store.get(rid))
    engine.confirm(run["id"], "包袋")
    store.mutate(run["id"], lambda state: state["settings"].update(allow_partial_sources=allow_partial))
    monkeypatch.setattr(analysis, "clean_comments", lambda rows, **kw: {
        "rows": [{**row, "keep": False, "reason": "无效评论"} for row in rows], "summary": {"semantic_status": "completed"}})
    engine.execute(run["id"])
    state = store.get(run["id"])
    assert state["status"] == expected
    assert ("wave2" in state["results"]) is allow_partial
    if not allow_partial:
        assert "缺少有效评论" in state["waiting_reason"]


@pytest.mark.parametrize("action", ["start", "confirm"])
def test_cancel_race_rechecked_inside_state_mutation(task_env, monkeypatch, action):
    pid, _ = task_env
    run = create(pid)
    if action == "confirm":
        store.mutate(run["id"], lambda state: state.update(status="waiting_product_confirmation", results={
            "wave1": {"ranking": [{"category": "包袋", "potential_score": 80, "eligible_for_selection": True}]}}))
    original_mutate = store.mutate
    injected = []
    def racing_mutate(run_id, fn):
        if fn.__name__ in {"begin", "choose"}:
            original_mutate(run_id, lambda state: state.update(status="cancelled"))
            injected.append(fn.__name__)
        return original_mutate(run_id, fn)
    monkeypatch.setattr(store, "mutate", racing_mutate)
    with pytest.raises(ValueError, match="状态"):
        engine.start(run["id"]) if action == "start" else engine.confirm(run["id"], "包袋")
    state = store.get(run["id"])
    assert injected and state["status"] == "cancelled"
    assert state["selected"] is None and "decision" not in state
    assert run["id"] not in engine._running


@pytest.mark.parametrize("changed", ["eligibility", "dispatch"])
def test_confirmation_rechecks_candidate_and_dispatch_inside_mutation(task_env, monkeypatch, changed):
    pid, _ = task_env
    run = create(pid)
    store.mutate(run["id"], lambda s: s.update(status="waiting_product_confirmation", results={"wave1": {
        "selection_policy": "evidence_candidate_review", "logic_version": "evidence_v2.0", "ranking": [
            {"category": "包袋", "eligible_for_selection": True, "evidence_ids": ["e1"], "potential_score": None}]}}))
    original_mutate = store.mutate

    def racing_mutate(run_id, fn):
        if fn.__name__ == "choose":
            def invalidate(state):
                if changed == "eligibility":
                    state["results"]["wave1"]["ranking"][0]["eligible_for_selection"] = False
                else:
                    state["agent_dispatch"] = {"status": "unknown", "requires_reconciliation": True}
            original_mutate(run_id, invalidate)
        return original_mutate(run_id, fn)

    monkeypatch.setattr(store, "mutate", racing_mutate)
    monkeypatch.setattr(engine, "_report", lambda *a, **kw: pytest.fail("invalid decision was reported"))
    with pytest.raises(ValueError, match="已有|调度"):
        engine.confirm(run["id"], "包袋", auto_start=False)
    state = store.get(run["id"])
    assert state["status"] == "waiting_product_confirmation"
    assert state["selected"] is None and "decision" not in state
