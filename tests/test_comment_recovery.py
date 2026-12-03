"""Real process import and durable, scoped comment-node recovery contracts."""
import copy
import json
import runpy
from pathlib import Path

import pytest

from mvp import db
from mvp.pipeline import collectors as c, comment_recovery as recovery, engine, store


def test_alibaba_imports_in_actual_script_namespace():
    script = runpy.run_path(c.__file__)
    assert not script["__package__"]
    for platform in ("taobao", "tmall"):
        result = script["_ecommerce_comments_worker"]({"items": []}, platform,
            {"browser_ready": True, "comment_adapter": "taobao-review-playwright"})
        assert result["status"] == "no_visible_comments"


def bundle():
    return {"mode": "live", "category": "文物文创", "products": [], "videos": [],
            "comments": [{"id": "c1", "product_id": "p1", "platform": "taobao", "text": "磁力不足",
                          "evidence_id": "old", "evidence_refs": ["old"]}],
            "sources": [{"source_id": "original", "platform": "taobao", "kind": "comment", "status": "failed"}],
            "limitations": [], "synthetic": False}


def test_recovery_merges_observations_without_counting_same_record_twice(monkeypatch):
    original = bundle()
    def collect(scratch, category, brief, settings, *args):
        assert settings["platforms"] == ["taobao"] and settings["_reuse_content_reviews"]
        scratch["comments"].extend([
            {**original["comments"][0], "evidence_id": "again"},
            {**original["comments"][0], "id": "c2", "evidence_id": "independent"}])
        scratch["sources"].append({"source_id": "retry", "kind": "comment"})
    monkeypatch.setattr(c, "_collect_ecommerce_comments", collect)
    monkeypatch.setattr(c, "_worker_request", lambda *a: pytest.fail("no other platform or search requested"))
    result = recovery.retry(original, {}, {"platforms": ["taobao"]}, ["taobao"])
    assert len(original["comments"]) == 1
    assert len(result["comments"]) == 2  # same wording on distinct comment IDs survives
    assert result["comments"][0]["evidence_refs"] == ["old", "again"]
    assert result["comment_retries"][-1]["new_records"] == 1
    assert result["sources"][0]["source_id"] == "original"


def test_social_recovery_never_sends_unreviewed_content(monkeypatch):
    original = bundle()
    original["videos"] = [{"id": "unreviewed", "platform": "xiaohongshu", "summary": "文案", "relevance": "pending_ai_screening"}]
    monkeypatch.setattr(c, "_worker_request", lambda *a: pytest.fail("content gate must precede comment request"))
    result = recovery.retry(original, {}, {}, ["xiaohongshu"])
    assert result["sources"][-1]["status"] == "content_gate_blocked"
    assert result["comment_retries"][-1]["retrieved_records"] == 0


def test_weibo_targeted_recovery_prioritizes_visible_comment_counts(monkeypatch):
    original = bundle()
    original["videos"] = [
        {"id": "low", "platform": "weibo", "is_video": False, "relevance": "relevant", "summary": "书写工具",
         "summary_origin": "source_text_not_video_summary", "content_basis": "platform_text_post",
         "relevance_model": "test", "raw": {"comments": 1}},
        {"id": "high", "platform": "weibo", "is_video": False, "relevance": "relevant", "summary": "书写工具",
         "summary_origin": "source_text_not_video_summary", "content_basis": "platform_text_post",
         "relevance_model": "test", "raw": {"comments": 16}},
        {"id": "medium", "platform": "weibo", "is_video": False, "relevance": "relevant", "summary": "书写工具",
         "summary_origin": "source_text_not_video_summary", "content_basis": "platform_text_post",
         "relevance_model": "test", "raw": {"comments": 7}},
    ]
    attempted = []

    def worker(request, timeout):
        attempted.extend(item["id"] for item in request["items"])
        return {"status": "empty", "comments": [], "item_states": []}

    monkeypatch.setattr(c, "_worker_request", worker)
    result = recovery.retry(original, {}, {"target_comments_per_platform": 10, "comments_per_item": 5,
                                           "video_fallback": "caption"}, ["weibo"])
    assert attempted == ["high", "medium", "low"]
    source = result["sources"][-1]
    assert source["parent_selection_order"] == "visible_comment_count_desc"
    assert "not representative" in source["parent_selection_bias"]


@pytest.fixture
def persisted(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'retry.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    old_engine, old_session = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    state = store.create(db.get_active_project_id(), "文物文创", "live",
                         {"platforms": ["taobao"], "collect_ecommerce_reviews": True}, None)
    raw = bundle()
    store.write_json(store.run_dir(state["id"]) / "bundle_w1.json", raw)
    yield state["id"], raw
    db.get_engine().dispose()
    db._engine, db._SessionLocal = old_engine, old_session


def test_ecommerce_retry_is_rejected_when_policy_is_missing(persisted):
    rid, _ = persisted
    store.mutate(rid, lambda s: s["settings"].pop("collect_ecommerce_reviews"))
    with pytest.raises(ValueError, match="停用"):
        engine.prepare_comment_retry(rid, ["taobao"])


def test_schedule_preserves_questionnaire_and_human_product_gate(persisted):
    rid, raw = persisted
    store.mutate(rid, lambda s: s.update(status="waiting_product_confirmation", results={"survey": {"sample_size": 407}, "wave1": {"stale": True}}))
    state = engine.prepare_comment_retry(rid, ["taobao"])
    assert state["selected"] is None and state["status"] == "interrupted"
    assert state["results"] == {"survey": {"sample_size": 407}}
    assert json.loads((store.run_dir(rid) / "bundle_w1.json").read_text(encoding="utf-8")) == raw
    assert len(list((store.run_dir(rid) / "history").glob("before_comment_retry_*.json"))) == 1
    store.mutate(rid, lambda s: s.update(status="running"))
    with pytest.raises(ValueError, match="当前执行"):
        engine.prepare_comment_retry(rid, ["taobao"])


def test_interrupted_retry_reuses_snapshot_without_searching_again(persisted, monkeypatch):
    rid, raw = persisted
    engine.prepare_comment_retry(rid, ["taobao"])
    # Simulate a restart after the retry stage was marked running.
    store.mutate(rid, lambda s: next(stage for stage in s["stages"] if stage["key"] == "collection_wave1").update(status="running"))
    monkeypatch.setattr(c, "collect_bundle", lambda *a, **kw: pytest.fail("must reuse durable collection"))
    monkeypatch.setattr(recovery, "retry", lambda old, *a, **kw: {**copy.deepcopy(old), "recovered": True})
    monkeypatch.setattr(engine, "_report", lambda *a, **kw: None)
    result = engine._collect(rid, 1, {})
    assert result["recovered"] is True
    assert "comment_retry_request" not in store.get(rid)
    assert engine._done(store.get(rid), "collection_wave1")
