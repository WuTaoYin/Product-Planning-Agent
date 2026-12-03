"""Source retries preserve other platforms, native identities and durable audit."""
import copy
import hashlib
import json
import sys
from concurrent.futures import Future
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.pipeline import api, collectors as c, engine, store


def bundle(**changes):
    return {"category": "文创", "mode": "live", "products": [], "comments": [], "videos": [],
            "sources": [], "limitations": [], "synthetic": False, **changes}


def comment(platform="bilibili", parent="video-a", native="native-a", evidence="e1", text="希望更耐用"):
    return {"id": "position-0", "native_comment_id": native, "source_position": 0,
            "platform": platform, "product_id": parent, "source_id": "source-" + evidence,
            "evidence_id": evidence, "text": text, "original_text": text, "raw": {}}


def test_merge_native_identity_requires_platform_parent_and_native_id():
    old = bundle(comments=[comment(), comment(native=None, evidence="ui-old"),
                           comment(platform="xiaohongshu", evidence="xhs-old")])
    fresh = bundle(comments=[comment(evidence="e2", text="修改后的原文"), comment(parent="video-b", evidence="other-parent"),
        comment(native=None, evidence="ui-new"), comment(native="native-b", evidence="other-user")])
    preserved = copy.deepcopy(old)
    result = c.merge_source_retry(old, fresh, ["bilibili"], "retry-1", {"video_fallback": "caption"})
    assert old == preserved
    assert len(result["comments"]) == 6
    merged = result["comments"][0]
    assert merged["text"] == "希望更耐用"
    assert merged["evidence_refs"] == ["e1", "e2"]
    assert merged["observations"][1]["text"] == "修改后的原文"
    assert result["comments"][2] == old["comments"][2]
    assert result["source_retry_history"][0]["merged_native_duplicates"]["comments"] == 1


def test_merge_products_never_coalesces_cross_platform_or_title_only_records():
    product = {"name": "相同商品", "price": 30, "sales": 10, "platform": "taobao", "source_url": "https://item.taobao.com/item.htm?id=123", "evidence_id": "p1", "raw": {}}
    unknown = {"name": "无原生标识", "platform": "taobao", "evidence_id": "u1", "raw": {}}
    old = bundle(products=[product, unknown])
    fresh = bundle(products=[{**product, "price": 35, "sales": 20, "evidence_id": "p2"},
        {**product, "platform": "tmall", "source_url": "https://detail.tmall.com/item.htm?id=123", "evidence_id": "t1"},
        {**unknown, "evidence_id": "u2"}])
    result = c.merge_source_retry(old, fresh, ["taobao", "tmall"], "r", {})
    assert len(result["products"]) == 4
    assert result["products"][0]["price"] == 35
    assert len(result["products"][0]["observations"]) == 2


def test_merge_video_prefer_approved_native_and_recalculate_whole_bundle_flags():
    pending = {"id": "BV1", "platform": "bilibili", "is_video": True, "summary": "", "evidence_id": "v-old", "raw": {"bvid": "BV1"}, "relevance": "pending_content"}
    native = {**pending, "summary": "官方摘要", "summary_origin": "bilibili_native_ai_summary", "relevance": "relevant", "relevance_model": "deepseek", "evidence_id": "v-new"}
    old = bundle(videos=[pending], video_fallback_required=True, pending_video_ids=["v-old"])
    result = c.merge_source_retry(old, bundle(videos=[native]), ["bilibili"], "r", {})
    assert len(result["videos"]) == 1 and result["videos"][0]["summary"] == "官方摘要"
    assert result["video_fallback_required"] is False and result["pending_video_ids"] == []
    assert result["video_screening_pending"] is False
    reverse = c.merge_source_retry(bundle(videos=[native]), bundle(videos=[pending]), ["bilibili"], "r2", {})
    assert reverse["videos"][0]["relevance"] == "relevant"


def test_merge_archives_old_ecommerce_comments_and_retains_failed_source_attempts():
    old = bundle(comments=[comment(platform="jd"), comment()], sources=[{"platform": "bilibili", "source_id": "s-old", "status": "success"}])
    acquired = bundle(comments=[comment(platform="jd", evidence="forbidden")], sources=[{"platform": "jd", "source_id": "s-retry", "status": "blocked"}])
    result = c.merge_source_retry(old, acquired, ["jd"], "r", {})
    assert len(result["comments"]) == 1 and len(result["archived_ecommerce_comments"]) == 1
    assert len(result["sources"]) == 2 and result["sources"][-1]["status"] == "blocked"
    assert result["source_retry_history"][-1]["excluded_unrequested_or_ecommerce"]["comments"] == 1


def test_retry_only_collects_live_selected_sources_without_reimports_or_reviews(monkeypatch, tmp_path):
    calls = []
    def live(fresh, category, brief, selected, settings, checkpoint, progress):
        calls.append(settings)
        fresh["comments"] = [comment()]
    monkeypatch.setattr(c, "_collect_live", live)
    for name in ("_collect_existing", "_local_export_inputs", "_import_inputs", "_collect_imported_video_comments", "_collect_ecommerce_comments"):
        monkeypatch.setattr(c, name, lambda *a, **kw: pytest.fail("retry must never import history or collect ecommerce reviews"))
    result = c.retry_sources(bundle(), "文创", {}, 1, tmp_path, platforms=["bilibili"], retry_id="r", settings={"include_existing": True, "input_paths": ["private.csv"], "collect_ecommerce_reviews": True})
    assert calls[0]["platforms"] == ["bilibili"]
    assert calls[0]["include_existing"] is False and calls[0]["input_paths"] == []
    assert calls[0]["collect_ecommerce_reviews"] is False
    assert result["counts"]["comments"] == 1
    assert (tmp_path / "source_retry_collection.json").is_file()


@pytest.fixture
def task_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'retry.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    old_engine, old_session = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(engine, "_running", {})
    from mvp.pipeline import reports
    monkeypatch.setattr(reports, "generate_report", lambda *a, **kw: [])
    run = store.create(db.get_active_project_id(), "文创", "live", {"platforms": ["bilibili", "xiaohongshu", "jd"], "use_llm": False}, None)
    def ready(s):
        s.update(status="waiting_sources", category_scope={"status": "confirmed"})
        s["results"].update({"brief": {"categories": ["书签"]}, "survey": {"status": "ready"}, "expectations_wave1": {"old": True}, "wave1": {"old": True}})
        for stage in s["stages"]:
            if stage["key"] in {"survey", "collection_wave1", "collection_wave2", "selection"}:
                stage["status"] = "completed"
        s["collection_progress"] = {"wave1": {"xiaohongshu": {"actual_comments": 50}}}
    store.mutate(run["id"], ready)
    store.write_json(store.run_dir(run["id"]) / "bundle_w1.json", bundle(comments=[comment(platform="xiaohongshu", evidence="x1")]))
    yield run["id"], tmp_path
    db.get_engine().dispose()
    db._engine, db._SessionLocal = old_engine, old_session


def test_prepare_snapshot_is_byte_exact_and_downstream_invalidation_keeps_survey(task_env):
    rid, _ = task_env
    raw = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    state = engine.prepare_source_retry(rid, 1, ["bilibili", "bilibili"])
    request = state["source_retry_request"]
    assert Path(request["snapshot_path"]).read_bytes() == raw
    assert request["snapshot_sha256"] == hashlib.sha256(raw).hexdigest()
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == raw
    assert state["results"]["survey"] == {"status": "ready"}
    assert "wave1" not in state["results"] and "expectations_wave1" not in state["results"]
    assert state["collection_progress"]["wave1"]["xiaohongshu"] == {"actual_comments": 50}
    assert next(s for s in state["stages"] if s["key"] == "collection_wave2")["status"] == "completed"
    with pytest.raises(ValueError, match="未完成重试"):
        engine.prepare_source_retry(rid, 1, ["jd"])


@pytest.mark.parametrize("wave", [1, 2])
def test_prepare_archives_only_invalidated_wave_analysis_progress(task_env, wave):
    rid, _ = task_env
    old_cleaning = {"done": 897, "total": 897}
    old_expectations = {"done": 324, "total": 324}
    def progress(s):
        s["cleaning_progress"] = {"wave1": {**old_cleaning}, "wave2": {"done": 12, "total": 12}}
        s["expectation_progress"] = {"wave1": {**old_expectations}, "wave2": {"done": 8, "total": 8}}
        if wave == 2:
            s["selected"] = "书签"
    store.mutate(rid, progress)
    if wave == 2:
        store.write_json(store.run_dir(rid) / "bundle_w2.json", bundle())
    before = store.get(rid)
    after = engine.prepare_source_retry(rid, wave, ["bilibili"])
    other = f"wave{3 - wave}"
    archived = after["source_retry_request"]["previous_progress"]
    for key in ("cleaning_progress", "expectation_progress"):
        assert f"wave{wave}" not in after[key]
        assert after[key][other] == before[key][other]
        assert archived[key] == before[key][f"wave{wave}"]


@pytest.mark.parametrize("dispatch", [{"status": "queued"}, {"status": "pending"}, {"status": "running"}, {"status": "unknown"}, {"status": "completed", "requires_reconciliation": True}])
def test_prepare_rejects_active_or_uncertain_dispatch(task_env, dispatch):
    rid, _ = task_env
    store.mutate(rid, lambda s: s.update(agent_dispatch=dispatch))
    with pytest.raises(ValueError, match="调度"):
        engine.prepare_source_retry(rid, 1, ["bilibili"])


def test_prepare_rejects_live_local_future_even_if_state_was_mislabelled(task_env):
    rid, _ = task_env
    engine._running[rid] = Future()
    store.mutate(rid, lambda s: s.update(status="interrupted"))
    with pytest.raises(ValueError, match="工作线程"):
        engine.prepare_source_retry(rid, 1, ["bilibili"])
    with pytest.raises(ValueError, match="工作线程"):
        engine.update_feedback_policy(rid, False, True)


@pytest.mark.parametrize("change, wave, platforms, expected", [
    ({"status": "running"}, 1, ["bilibili"], "执行"),
    ({"status": "completed"}, 1, ["bilibili"], "已结束"),
    ({"mode": "backtest"}, 1, ["bilibili"], "真实"),
    ({"category_scope": {"status": "pending"}}, 1, ["bilibili"], "确认"),
    ({"selected": "书签"}, 1, ["bilibili"], "第二波"),
    ({}, 2, ["bilibili"], "选定"), ({}, 1, ["douyin"], "未在本任务"),
    ({}, True, ["bilibili"], "波次"), ({}, 3, ["bilibili"], "波次"),
    ({}, 1, [], "平台"), ({}, 1, ["invalid"], "平台"),
    ({"comment_retry_request": {"id": "old"}}, 1, ["bilibili"], "未完成"),
])
def test_prepare_rejects_inconsistent_task_or_inputs(task_env, change, wave, platforms, expected):
    rid, _ = task_env
    store.mutate(rid, lambda s: s.update(change))
    with pytest.raises(ValueError, match=expected):
        engine.prepare_source_retry(rid, wave, platforms)


def test_wave2_retry_preserves_wave1_selection_and_survey(task_env):
    rid, _ = task_env
    def selected(s):
        s["selected"] = "书签"
        s["decision"] = {"actor": "user"}
        s["results"].update(wave2={"old": True}, planning={"old": True}, expectations_wave2={"old": True})
    store.mutate(rid, selected)
    store.write_json(store.run_dir(rid) / "bundle_w2.json", bundle())
    before = store.get(rid)
    after = engine.prepare_source_retry(rid, 2, ["jd"])
    assert after["results"]["wave1"] == before["results"]["wave1"]
    assert after["results"]["survey"] == before["results"]["survey"]
    assert after["selected"] == "书签" and after["decision"] == before["decision"]
    assert "wave2" not in after["results"] and "planning" not in after["results"]
    assert next(s for s in after["stages"] if s["key"] == "selection")["status"] == "completed"


def test_collect_executes_exact_retry_and_clears_request_only_after_success(task_env, monkeypatch):
    rid, _ = task_env
    engine.prepare_source_retry(rid, 1, ["bilibili"])
    calls = []
    def retry(original, *args, **kw):
        calls.append(kw)
        return c.merge_source_retry(original, bundle(comments=[comment(evidence="new")]), kw["platforms"], kw["retry_id"], kw["settings"])
    monkeypatch.setattr(c, "retry_sources", retry)
    result = engine._collect(rid, 1, {})
    state = store.get(rid)
    assert calls[0]["platforms"] == ["bilibili"] and len(result["comments"]) == 2
    assert "source_retry_request" not in state
    assert state["source_retry_history"][0]["status"] == "completed"
    assert state["results"]["collection_wave1"]["comment_count"] == 2
    assert state["results"]["survey"] == {"status": "ready"}


def test_collect_failure_keeps_retry_durable_and_original_raw_unchanged(task_env, monkeypatch):
    rid, _ = task_env
    engine.prepare_source_retry(rid, 1, ["bilibili"])
    before = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    def fail(*a, **kw):
        raise RuntimeError("isolated retry failure")
    monkeypatch.setattr(c, "retry_sources", fail)
    with pytest.raises(RuntimeError):
        engine._collect(rid, 1, {})
    assert "source_retry_request" in store.get(rid)
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == before


def test_collect_wave1_does_not_consume_wave2_retry(task_env, monkeypatch):
    rid, _ = task_env
    store.mutate(rid, lambda s: s.update(selected="书签"))
    store.write_json(store.run_dir(rid) / "bundle_w2.json", bundle())
    engine.prepare_source_retry(rid, 2, ["bilibili"])
    monkeypatch.setattr(c, "retry_sources", lambda *a, **kw: pytest.fail("wrong wave consumed retry"))
    assert engine._collect(rid, 1, {})["comments"][0]["platform"] == "xiaohongshu"
    assert store.get(rid)["source_retry_request"]["wave"] == 2


def test_collect_resume_after_raw_commit_does_not_repeat_retry(task_env, monkeypatch):
    rid, _ = task_env
    prepared = engine.prepare_source_retry(rid, 1, ["bilibili"])
    raw = engine._load_bundle(rid, 1)
    raw["source_retry_history"] = [{"id": prepared["source_retry_request"]["id"]}]
    store.write_json(store.run_dir(rid) / "bundle_w1.json", raw)
    monkeypatch.setattr(c, "retry_sources", lambda *a, **kw: pytest.fail("already committed retry repeated"))
    engine._collect(rid, 1, {})
    assert "source_retry_request" not in store.get(rid)


def test_source_retry_api_dispatches_only_through_dsh(task_env, monkeypatch):
    rid, _ = task_env
    from fastapi import FastAPI
    application = FastAPI()
    application.include_router(api.router)
    calls = []
    monkeypatch.setattr(api.dsh_dispatch, "submit", lambda *a: calls.append(a) or {"status": "queued"})
    monkeypatch.setattr(engine, "start", lambda *a, **kw: pytest.fail("must dispatch via dsh"))
    with TestClient(application) as client:
        response = client.post(f"/api/v1/research/runs/{rid}/retry-sources", json={"wave": 1, "platforms": ["jd"]})
        assert response.status_code == 200, response.text
        assert calls == [(rid, "resume")]
        for invalid in ({"wave": True, "platforms": ["jd"]}, {"wave": 1, "platforms": ["jd"], "cookies": "forbidden"}, {"wave": 3, "platforms": ["jd"]}):
            assert client.post(f"/api/v1/research/runs/{rid}/retry-sources", json=invalid).status_code == 422
