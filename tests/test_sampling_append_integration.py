"""API and engine append wiring with a temporary database and fake acquisition."""
from concurrent.futures import Future
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mvp import db
from mvp.pipeline import api, collectors, engine, sampling, store


def comment(platform="jd", parent="sku-1", native="c-1", evidence="old-jd", text="使用后发现做工可以改进"):
    return {"id": "position-0", "platform": platform, "product_id": parent,
            "native_comment_id": native, "evidence_id": evidence, "source_id": "source-" + evidence,
            "text": text, "original_text": text, "sampling_stream": "general", "raw": {}}


def bundle(**changes):
    return {"category": "文创", "mode": "live", "synthetic": False,
            "products": [], "comments": [], "videos": [], "sources": [],
            "survey": {"responses": 77}, "limitations": [], **changes}


@pytest.fixture
def append_run(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'sampling-append-test.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    old_engine, old_session = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(engine, "_running", {})
    monkeypatch.setattr(engine, "_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(collectors, "collect_bundle", lambda *args, **kwargs: pytest.fail("acquisition must be explicitly faked"))
    monkeypatch.setattr(engine, "start", lambda *args, **kwargs: pytest.fail("must not start a real worker"))
    monkeypatch.setattr(api.dsh_dispatch, "submit", lambda *args, **kwargs: pytest.fail("dispatch must be explicitly faked"))
    settings = {"sampling_policy": sampling.POLICY_VERSION, "platforms": ["jd", "douyin", "xiaohongshu"],
                "collect_ecommerce_reviews": True, "use_llm": False, "video_fallback": "caption"}
    run = store.create(db.get_active_project_id(), "文创", "live", settings, None)

    def ready(state):
        state.update(status="waiting_selection", category_scope={"status": "confirmed"})
        state["results"].update(brief={"categories": ["书签"], "keywords": ["文创 书签"]},
                                survey={"status": "ready", "responses": 77},
                                wave1={"ranking": ["书签"]}, evidence_wave1={"old": True},
                                sampling_wave1={"old": True}, expectations_wave1={"old": True})
        for stage in state["stages"]:
            if stage["key"] in {"brief", "survey", "collection_wave1", "cleaning_wave1", "wave1"}:
                stage.update(status="completed", started_at="2026-01-01", finished_at="2026-01-02")
        state["artifacts"] = [{"stage": "survey", "name": "survey-kept"},
                              {"stage": "evidence_wave1", "name": "old-wave1"}]
        state["cleaning_progress"] = {"wave1": {"done": 9, "total": 9}}
        state["expectation_progress"] = {"wave1": {"done": 7, "total": 7}}

    store.mutate(run["id"], ready)
    raw = bundle(comments=[comment(), comment(platform="xiaohongshu", parent="note-1", native="x-1", evidence="old-xhs")])
    # Deliberately non-canonical whitespace verifies byte-exact snapshots.
    path = store.run_dir(run["id"]) / "bundle_w1.json"
    path.write_bytes((json.dumps(raw, ensure_ascii=False, indent=4) + "\n\n").encode("utf-8"))
    try:
        yield run["id"], tmp_path
    finally:
        db.get_engine().dispose()
        db._engine, db._SessionLocal = old_engine, old_session


def client():
    application = FastAPI()
    application.include_router(api.router)
    return TestClient(application)


@pytest.mark.parametrize("changes", [
    {"wave": True}, {"wave": "1"}, {"wave": 1.0}, {"wave": 0}, {"wave": 3},
    {"comments_per_item": True}, {"comments_per_item": "50"}, {"comments_per_item": 50.0},
    {"comments_per_item": 0}, {"comments_per_item": 5001},
    {"items_per_keyword": True}, {"items_per_keyword": "30"}, {"items_per_keyword": 0},
    {"items_per_keyword": 41}, {"items_per_keyword": 20.0},
    {"platforms": []}, {"platforms": "jd"}, {"platforms": ["invalid"]}, {"platforms": ["jd"] * 8},
    {"keywords": []}, {"keywords": "书签"}, {"keywords": [1]}, {"keywords": ["书签"] * 101},
    {"cookies_path": "not-allowed"}, {"sampling_entries": []},
])
def test_api_rejects_invalid_shape_before_preparation_or_dispatch(monkeypatch, changes):
    monkeypatch.setattr(engine, "prepare_sampling_append", lambda *args: pytest.fail("invalid input reached engine"))
    monkeypatch.setattr(api.dsh_dispatch, "submit", lambda *args: pytest.fail("invalid input dispatched"))
    payload = {"wave": 1, "platforms": ["jd"], "comments_per_item": 50, **changes}
    with client() as session:
        response = session.post("/api/v1/research/runs/test-run/append-sampling", json=payload)
    assert response.status_code == 422, response.text


def test_api_passes_append_arguments_and_dispatches_resume_only(monkeypatch):
    calls = []
    monkeypatch.setattr(engine, "prepare_sampling_append", lambda *args: calls.append(("prepare", args)) or {"id": args[0]})
    monkeypatch.setattr(api.dsh_dispatch, "submit", lambda *args: calls.append(("submit", args)) or {"status": "queued"})
    monkeypatch.setattr(engine, "start", lambda *args, **kwargs: pytest.fail("API must use dispatcher"))
    with client() as session:
        response = session.post("/api/v1/research/runs/test-run/append-sampling", json={
            "wave": 2, "platforms": ["jd", "douyin"], "comments_per_item": 200,
            "items_per_keyword": 32, "keywords": ["书签 送礼"]})
    assert response.status_code == 200 and response.json() == {"status": "queued"}
    assert calls == [("prepare", ("test-run", 2, ["jd", "douyin"], 200, ["书签 送礼"], 32)),
                     ("submit", ("test-run", "resume"))]


def test_api_real_preparation_rejects_blank_keywords_without_dispatch(append_run):
    rid, _ = append_run
    before = store.get(rid)
    with client() as session:
        response = session.post(f"/api/v1/research/runs/{rid}/append-sampling", json={
            "wave": 1, "platforms": ["jd"], "comments_per_item": 50, "keywords": ["   "]})
    assert response.status_code == 400 and "关键词" in response.json()["detail"]
    assert store.get(rid) == before


def test_api_prepares_durable_request_before_dispatch_failure(append_run, monkeypatch):
    rid, _ = append_run

    def fail_dispatch(*args):
        assert store.get(rid)["sampling_append_request"]["status"] == "pending"
        raise ValueError("测试调度失败")

    monkeypatch.setattr(api.dsh_dispatch, "submit", fail_dispatch)
    with client() as session:
        response = session.post(f"/api/v1/research/runs/{rid}/append-sampling", json={
            "wave": 1, "platforms": ["jd"], "comments_per_item": 50})
    assert response.status_code == 400
    assert store.get(rid)["sampling_append_request"]["comments_per_item"] == 50


def test_prepare_rejects_active_future_without_snapshot_or_state_change(append_run):
    rid, _ = append_run
    before = store.get(rid)
    engine._running[rid] = Future()
    with pytest.raises(ValueError, match="工作线程"):
        engine.prepare_sampling_append(rid, 1, ["jd"], 50)
    assert store.get(rid) == before
    assert not (store.run_dir(rid) / "history").exists()


@pytest.mark.parametrize("dispatch", [{"status": value} for value in ("pending", "queued", "running", "active", "dispatching", "unknown")]
                         + [{"status": "completed", "requires_reconciliation": True}])
def test_prepare_rejects_active_or_uncertain_dispatch(append_run, dispatch):
    rid, _ = append_run
    store.mutate(rid, lambda state: state.update(agent_dispatch=dispatch))
    before = store.get(rid)
    with pytest.raises(ValueError, match="调度"):
        engine.prepare_sampling_append(rid, 1, ["jd"], 50)
    assert store.get(rid) == before


@pytest.mark.parametrize("already_selected", [False, True])
def test_wave1_append_rejects_selection_or_existing_wave2_bundle(append_run, already_selected):
    rid, _ = append_run
    if already_selected:
        store.mutate(rid, lambda state: state.update(selected="书签"))
    else:
        store.write_json(store.run_dir(rid) / "bundle_w2.json", bundle())
    before = store.get(rid)
    with pytest.raises(ValueError, match="第二波"):
        engine.prepare_sampling_append(rid, 1, ["jd"], 50)
    assert store.get(rid) == before


def test_prepare_snapshots_bytes_and_state_before_invalidating_only_wave1(append_run):
    rid, _ = append_run
    before = store.get(rid)
    raw = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    after = engine.prepare_sampling_append(rid, 1, ["jd", "jd"], 50, [" 文创 书签 ", "文创 书签"], 32)
    request = after["sampling_append_request"]
    snapshot = Path(request["snapshot_path"])
    assert snapshot.read_bytes() == raw == (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    assert request["snapshot_sha256"] == hashlib.sha256(raw).hexdigest()
    archived_state = json.loads(snapshot.with_name(snapshot.stem + "_state.json").read_text(encoding="utf-8"))
    assert archived_state == {key: before.get(key) for key in ("results", "artifacts", "settings", "selected", "status")}
    assert request["platforms"] == ["jd"] and request["keywords"] == ["文创 书签"]
    assert request["items_per_keyword"] == 32
    assert request["settings_snapshot"] == before["settings"]
    assert after["results"]["survey"] == before["results"]["survey"]
    assert after["results"]["brief"] == before["results"]["brief"]
    assert set(after["results"]).isdisjoint({"wave1", "evidence_wave1", "sampling_wave1", "expectations_wave1"})
    assert after["artifacts"] == [{"stage": "survey", "name": "survey-kept"}]
    assert "wave1" not in after["cleaning_progress"] and "wave1" not in after["expectation_progress"]
    for key in ("survey", "collection_wave2", "cleaning", "wave2", "planning"):
        assert next(stage for stage in after["stages"] if stage["key"] == key) == next(stage for stage in before["stages"] if stage["key"] == key)
    assert next(stage for stage in after["stages"] if stage["key"] == "collection_wave1")["status"] == "pending"
    assert after["status"] == "interrupted"
    with pytest.raises(ValueError, match="未完成"):
        engine.prepare_sampling_append(rid, 1, ["jd"], 100)


def test_snapshot_failure_leaves_analysis_and_request_state_untouched(append_run, monkeypatch):
    rid, _ = append_run
    before = store.get(rid)
    raw = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    original_open = Path.open

    def fail_snapshot(path, *args, **kwargs):
        if path.name.startswith("before_sampling_append") and args and args[0] == "xb":
            raise OSError("isolated snapshot write failure")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_snapshot)
    with pytest.raises(OSError, match="snapshot"):
        engine.prepare_sampling_append(rid, 1, ["jd"], 50)
    assert store.get(rid) == before
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == raw


def prepare_wave2(rid):
    def selected(state):
        state.update(selected="书签", decision={"actor": "user"}, status="waiting_sources")
        state["results"].update(wave2={"old": True}, expectations_wave2={"old": True},
                                evidence_wave2={"old": True}, planning={"old": True})
        state["artifacts"].extend([{"stage": "evidence_wave2", "name": "old-wave2"},
                                    {"stage": "planning", "name": "old-plan"}])
        state["cleaning_progress"]["wave2"] = {"done": 5, "total": 5}
        state["expectation_progress"]["wave2"] = {"done": 3, "total": 3}
        for stage in state["stages"]:
            if stage["key"] in {"selection", "collection_wave2", "cleaning", "wave2", "planning"}:
                stage["status"] = "completed"

    store.mutate(rid, selected)
    store.write_json(store.run_dir(rid) / "bundle_w2.json", bundle(selected="书签", comments=[comment(evidence="wave2-old")]))


def test_wave2_append_preserves_wave1_survey_selection_and_other_wave_progress(append_run):
    rid, _ = append_run
    prepare_wave2(rid)
    before = store.get(rid)
    wave1_bytes = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    after = engine.prepare_sampling_append(rid, 2, ["jd"], 100)
    for key in ("survey", "brief", "wave1", "evidence_wave1", "sampling_wave1", "expectations_wave1"):
        assert after["results"][key] == before["results"][key]
    assert after["selected"] == "书签" and after["decision"] == before["decision"]
    assert set(after["results"]).isdisjoint({"wave2", "planning", "evidence_wave2", "expectations_wave2"})
    assert after["artifacts"] == before["artifacts"][:2]
    for key in ("cleaning_progress", "expectation_progress"):
        assert after[key] == {"wave1": before[key]["wave1"]}
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == wave1_bytes
    assert next(stage for stage in after["stages"] if stage["key"] == "selection")["status"] == "completed"


def fake_append_collection(monkeypatch):
    calls = []

    def collect(category, brief, project_id, output_dir, **kwargs):
        calls.append({"category": category, "brief": deepcopy(brief), "project_id": project_id,
                      "output_dir": str(output_dir), **kwargs})
        kwargs["checkpoint"]()
        return bundle(comments=[comment(evidence="same-jd-observed-again"),
                                comment(native="c-2", evidence="new-jd"),
                                comment(platform="douyin", parent="video-1", native="d-1", evidence="new-douyin")],
                      survey={"responses": 999})

    monkeypatch.setattr(collectors, "collect_bundle", collect)
    return calls


def test_collect_merges_append_preserves_ecommerce_and_clears_request_after_completion(append_run, monkeypatch):
    rid, _ = append_run
    prepared = engine.prepare_sampling_append(rid, 1, ["jd", "douyin"], 50, ["文创 书签"], 32)
    request = prepared["sampling_append_request"]
    calls = fake_append_collection(monkeypatch)
    # Pending request must use the captured settings rather than a mutable live view.
    store.mutate(rid, lambda state: state["settings"].update(collect_ecommerce_reviews=False))
    result = engine._collect(rid, 1, {"keywords": ["文创 书签"]})
    after = store.get(rid)
    assert len(calls) == 1 and calls[0]["mode"] == "live"
    assert calls[0]["settings"]["comments_per_item"] == 50
    assert calls[0]["settings"]["items_per_keyword"] == 32
    assert calls[0]["settings"]["platforms"] == ["douyin", "jd"]
    assert calls[0]["settings"]["collect_ecommerce_reviews"] is True
    assert calls[0]["settings"]["sampling_live_append"] is True
    assert result["survey"] == {"responses": 77}
    assert len(result["comments"]) == 4 and sum(row["platform"] == "jd" for row in result["comments"]) == 2
    assert result["comments"][0]["evidence_refs"] == ["old-jd", "same-jd-observed-again"]
    assert any(row["evidence_id"] == "old-xhs" for row in result["comments"])
    assert "archived_ecommerce_comments" not in result
    assert "sampling_append_request" not in after
    assert after["sampling_append_history"][0]["id"] == request["id"]
    assert after["sampling_append_history"][0]["status"] == "completed"
    assert after["sampling_append_history"][0]["collection_result"]["new_counts"]["comments"] == 2
    assert after["results"]["collection_wave1"]["comment_count"] == 4
    assert after["results"]["survey"]["responses"] == 77
    assert engine._load_bundle(rid, 1) == result
    second = engine._collect(rid, 1, {})
    assert second == result and len(calls) == 1
    assert len(store.get(rid)["sampling_append_history"]) == 1


def test_collection_failure_keeps_request_and_original_bytes_for_resumption(append_run, monkeypatch):
    rid, _ = append_run
    prepared = engine.prepare_sampling_append(rid, 1, ["jd", "douyin"], 50)
    before = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    request_id = prepared["sampling_append_request"]["id"]

    def fail(*args, **kwargs):
        raise RuntimeError("isolated collection failure")

    monkeypatch.setattr(collectors, "collect_bundle", fail)
    with pytest.raises(RuntimeError, match="collection failure"):
        engine._collect(rid, 1, {})
    assert store.get(rid)["sampling_append_request"]["id"] == request_id
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == before
    calls = fake_append_collection(monkeypatch)
    recovered = engine._collect(rid, 1, {})
    assert len(calls) == 1 and len(recovered["comments"]) == 4
    assert "sampling_append_request" not in store.get(rid)


def test_resume_after_raw_commit_does_not_recollect_when_reporting_failed(append_run, monkeypatch):
    rid, _ = append_run
    prepared = engine.prepare_sampling_append(rid, 1, ["jd", "douyin"], 50)
    calls = fake_append_collection(monkeypatch)

    def fail_report(*args, **kwargs):
        raise RuntimeError("isolated report failure")

    monkeypatch.setattr(engine, "_report", fail_report)
    with pytest.raises(RuntimeError, match="report failure"):
        engine._collect(rid, 1, {})
    assert len(calls) == 1
    persisted = engine._load_bundle(rid, 1)
    assert persisted["sampling_append_history"][0]["id"] == prepared["sampling_append_request"]["id"]
    assert "sampling_append_request" in store.get(rid)
    monkeypatch.setattr(engine, "_report", lambda *args, **kwargs: None)
    result = engine._collect(rid, 1, {})
    assert result == persisted and len(calls) == 1
    assert "sampling_append_request" not in store.get(rid)
    assert len(store.get(rid)["sampling_append_history"]) == 1


def test_collect_wave1_does_not_consume_pending_wave2_append(append_run, monkeypatch):
    rid, _ = append_run
    prepare_wave2(rid)
    prepared = engine.prepare_sampling_append(rid, 2, ["jd"], 50)
    original = engine._load_bundle(rid, 1)
    assert engine._collect(rid, 1, {}) == original
    assert store.get(rid)["sampling_append_request"]["id"] == prepared["sampling_append_request"]["id"]


def test_collect_wave2_passes_selection_and_updates_only_wave2_bundle(append_run, monkeypatch):
    rid, _ = append_run
    prepare_wave2(rid)
    wave1_bytes = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    before = store.get(rid)
    engine.prepare_sampling_append(rid, 2, ["jd", "douyin"], 100)
    calls = fake_append_collection(monkeypatch)
    result = engine._collect(rid, 2, {"keywords": ["文创 书签"]})
    after = store.get(rid)
    assert len(calls) == 1 and calls[0]["selected"] == "书签"
    assert calls[0]["settings"]["wave"] == 2 and calls[0]["settings"]["comments_per_item"] == 100
    assert result["selected"] == "书签" and len(result["comments"]) == 3
    assert after["sampling_append_history"][0]["wave"] == 2
    assert after["results"]["wave1"] == before["results"]["wave1"]
    assert after["results"]["survey"] == before["results"]["survey"]
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == wave1_bytes


@pytest.mark.parametrize("synthetic_row", [False, True])
def test_prepare_rejects_synthetic_raw_evidence_before_snapshot(append_run, synthetic_row):
    rid, _ = append_run
    raw = engine._load_bundle(rid, 1)
    if synthetic_row:
        raw["comments"][0]["synthetic"] = True
    else:
        raw["synthetic"] = True
    store.write_json(store.run_dir(rid) / "bundle_w1.json", raw)
    before = store.get(rid)
    with pytest.raises(ValueError, match="模拟"):
        engine.prepare_sampling_append(rid, 1, ["jd"], 50)
    assert store.get(rid) == before
    assert not (store.run_dir(rid) / "history").exists()
