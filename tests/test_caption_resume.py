"""Explicit native-summary wait migration; fake sources only, no live calls."""
import copy
import hashlib
import json
import sys
from concurrent.futures import Future
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.pipeline import api, collectors, engine, store


@pytest.fixture
def task(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'caption.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    previous = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(engine, "_running", {})
    monkeypatch.setattr(engine, "_report", lambda *a, **kw: None)
    dispatches = []
    monkeypatch.setattr(api.dsh_dispatch, "get_dispatch", lambda rid: store.get(rid).get("agent_dispatch"))
    monkeypatch.setattr(api.dsh_dispatch, "submit", lambda *a: dispatches.append(a) or {"status": "queued"})
    monkeypatch.setattr(engine, "start", lambda *a, **kw: pytest.fail("Only the DSH dispatch may start execution"))
    run = store.create(db.get_active_project_id(), "文创", "live", {
        "platforms": ["jd", "bilibili"], "video_fallback": "native_only",
        "allow_partial_sources": False, "use_llm": True}, None)
    rid = run["id"]
    native = {"id": "BV-old", "platform": "bilibili", "is_video": True,
              "summary": "旧官方总结", "summary_origin": "bilibili_native_ai_summary",
              "relevance": "relevant", "relevance_model": "deepseek",
              "evidence_id": "v-old", "source_id": "s-bili", "raw": {"bvid": "BV-old"}}
    raw = {"mode": "live", "synthetic": False, "products": [
        {"platform": "jd", "name": "博物馆书签", "price": 20, "sales": 100, "raw": {}}],
        "videos": [native], "comments": [{"platform": "bilibili", "product_id": "BV-old",
            "native_comment_id": "1", "text": "旧评论原文", "evidence_id": "c-old", "source_id": "s-bili", "raw": {}}],
        "sources": [{"platform": "jd", "source_id": "s-jd"},
                    {"platform": "bilibili", "source_id": "s-bili"}],
        "limitations": [], "video_fallback_required": True}
    def waiting(s):
        s.update(status="waiting_video_fallback", waiting_reason="旧总结不可用", category_scope={"status": "confirmed"})
        s["results"].update(brief={"categories": ["书签"]}, survey={"status": "ready"}, wave1={"old": True})
        for stage in s["stages"]:
            if stage["key"] == "collection_wave1":
                stage["status"] = "waiting"
            if stage["key"] == "survey":
                stage["status"] = "completed"
    store.mutate(rid, waiting)
    store.write_json(store.run_dir(rid) / "bundle_w1.json", raw)
    application = FastAPI()
    application.include_router(api.router)
    with TestClient(application) as client:
        yield rid, raw, client, dispatches
    db.get_engine().dispose()
    db._engine, db._SessionLocal = previous


@pytest.mark.parametrize("wave", [1, 2])
@pytest.mark.parametrize("collection_status", ["waiting", "completed"])
def test_explicit_caption_resume_snapshots_only_current_wave_and_dispatches(task, wave, collection_status):
    rid, raw, client, dispatches = task
    if wave == 2:
        def selected(s):
            s["selected"] = "书签"
            s["decision"] = {"actor": "user"}
            s["results"].update(wave2={"old": True}, planning={"old": True})
        store.mutate(rid, selected)
        store.write_json(store.run_dir(rid) / "bundle_w2.json", raw)
    def stage_state(s):
        next(n for n in s["stages"] if n["key"] == f"collection_wave{wave}")["status"] = collection_status
    store.mutate(rid, stage_state)
    before = store.get(rid)
    path = store.run_dir(rid) / f"bundle_w{wave}.json"
    original = path.read_bytes()
    response = client.post(f"/api/v1/research/runs/{rid}/resume", json={"video_fallback": "caption", "allow_partial_sources": True})
    assert response.status_code == 200, response.text
    state = store.get(rid)
    request = state["source_retry_request"]
    assert request["wave"] == wave and request["platforms"] == ["bilibili"]
    assert request["policy_change"] == {"from": "native_only", "to": "caption"}
    assert Path(request["snapshot_path"]).read_bytes() == original == path.read_bytes()
    assert request["snapshot_sha256"] == hashlib.sha256(original).hexdigest()
    assert state["settings"]["video_fallback"] == "caption"
    assert state["settings"]["allow_partial_sources"] is True
    assert state["results"]["survey"] == before["results"]["survey"]
    assert f"wave{wave}" not in state["results"]
    if wave == 2:
        assert state["selected"] == "书签" and state["decision"] == before["decision"]
        assert state["results"]["wave1"] == before["results"]["wave1"]
    assert dispatches == [(rid, "resume")]
    # A retry after an uncertain HTTP response reuses its durable request.
    again = client.post(f"/api/v1/research/runs/{rid}/resume", json={"video_fallback": "caption"})
    assert again.status_code == 200
    assert store.get(rid)["source_retry_request"]["id"] == request["id"]


@pytest.mark.parametrize("fresh_kind", ["failed_search", "missing_caption", "approved_caption"])
def test_policy_retry_never_uses_old_native_success_when_fresh_caption_missing(task, monkeypatch, fresh_kind):
    rid, original, client, _ = task
    assert client.post(f"/api/v1/research/runs/{rid}/resume", json={"video_fallback": "caption"}).status_code == 200
    attempts = []
    def live(fresh, category, brief, selected, settings, checkpoint, progress):
        attempts.append(copy.deepcopy(settings))
        assert fresh["products"] == []
        assert settings["platforms"] == ["bilibili"] and settings["video_fallback"] == "caption"
        if fresh_kind != "failed_search":
            video = {"id": "BV-old", "platform": "bilibili", "is_video": True, "raw": {"bvid": "BV-old"},
                     "summary": "", "relevance": "pending_content", "summary_origin": "unavailable"}
            if fresh_kind == "approved_caption":
                video.update(summary="博物馆文物书签展示", summary_origin="video_caption",
                             content_basis="video_caption_text_only", relevance="relevant", relevance_model="deepseek")
                fresh["comments"] = [{"platform": "bilibili", "product_id": "BV-old", "text": "新评论", "evidence_id": "c-new"}]
            fresh["videos"] = [video]
    monkeypatch.setattr(collectors, "_collect_live", live)
    monkeypatch.setattr(collectors, "collect_bundle", lambda *a, **kw: pytest.fail("Do not recollect commerce, survey or history"))
    result = engine._collect(rid, 1, {})
    assert len(attempts) == 1 and result["products"] == original["products"]
    archive = result["archived_video_policy_evidence"][0]
    assert archive["videos"] == original["videos"] and archive["comments"] == original["comments"]
    assert all(v.get("summary_origin") != "bilibili_native_ai_summary" for v in result["videos"])
    assert not any(c.get("evidence_id") == "c-old" for c in result["comments"])
    if fresh_kind == "approved_caption":
        assert engine._source_gate(rid, result, 1) is True
        assert result["comments"][0]["text"] == "新评论"
    else:
        assert engine._source_gate(rid, result, 1) is True
        assert any("社媒文案尚待相关性审核" in item or "没有通过审核的社媒内容" in item
                   for item in result["limitations"])
        assert engine._analysis_bundle(result)["comments"] == []


@pytest.mark.parametrize("status,previous,body", [
    ("created", "caption", {"video_fallback": "caption"}),
    ("waiting_sources", "caption", {"video_fallback": "caption"}),
    ("waiting_video_fallback", "native_only", {}),
    ("waiting_video_fallback", "native_only", {"video_fallback": "native_only"}),
    ("waiting_video_fallback", "native_only", {"video_fallback": "transcript"}),
    ("waiting_video_fallback", "native_only", {"video_fallback": "manual_summary"}),
    ("waiting_video_fallback", "transcript", {"video_fallback": "caption"}),
])
def test_other_resumes_never_add_migration_retry(task, status, previous, body):
    rid, _, client, dispatches = task
    def setup(s):
        s["status"] = status
        s["settings"]["video_fallback"] = previous
    store.mutate(rid, setup)
    raw = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    response = client.post(f"/api/v1/research/runs/{rid}/resume", json=body)
    assert response.status_code == 200, response.text
    state = store.get(rid)
    assert "source_retry_request" not in state and "wave1" in state["results"]
    assert state["settings"]["video_fallback"] == body.get("video_fallback", previous)
    assert (store.run_dir(rid) / "bundle_w1.json").read_bytes() == raw
    assert not list((store.run_dir(rid) / "history").glob("before_source_retry*"))
    assert dispatches == [(rid, "resume")]


@pytest.mark.parametrize("status", ["completed", "completed_with_gaps", "cancelled"])
def test_finished_history_is_not_modified_by_caption_resume(task, status):
    rid, _, client, dispatches = task
    store.mutate(rid, lambda s: s.update(status=status))
    before = store.get(rid)
    response = client.post(f"/api/v1/research/runs/{rid}/resume", json={"video_fallback": "caption"})
    assert response.status_code == 400
    assert store.get(rid) == before and dispatches == []


@pytest.mark.parametrize("blocked", ["future", "uncertain_dispatch", "missing_bundle", "unconfirmed_scope"])
def test_failed_migration_validation_does_not_change_policy(task, blocked):
    rid, _, client, dispatches = task
    if blocked == "future":
        engine._running[rid] = Future()
    elif blocked == "uncertain_dispatch":
        store.mutate(rid, lambda s: s.update(agent_dispatch={"status": "unknown"}))
    elif blocked == "missing_bundle":
        (store.run_dir(rid) / "bundle_w1.json").unlink()
    else:
        store.mutate(rid, lambda s: s.update(category_scope={"status": "pending"}))
    before = store.get(rid)
    response = client.post(f"/api/v1/research/runs/{rid}/resume", json={"video_fallback": "caption"})
    assert response.status_code in {400, 409}, response.text
    assert store.get(rid) == before and dispatches == []


def test_caption_pending_ai_message_and_content_report_use_publication_text(task, monkeypatch):
    rid, _, _, _ = task
    store.mutate(rid, lambda s: s["settings"].update(video_fallback="caption"))
    pending = {"products": [{"name": "商品"}], "videos": [], "video_screening_pending": True}
    assert engine._source_gate(rid, pending, 1) is True
    assert any("社媒文案尚待相关性审核" in item for item in pending["limitations"])
    reports = []
    monkeypatch.setattr(engine, "_report", lambda *a, **kw: reports.append(a[3]))
    engine._collection_progress(rid, 1, {"platform": "bilibili", "phase": "content_reviewed", "reviews": []})
    assert reports[0]["summary"]["policy"].startswith("软件先按发布标题或文案")
