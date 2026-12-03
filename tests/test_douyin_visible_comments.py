"""Research worker uses the local Skill reader; all platform IO is mocked."""
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mvp.pipeline import collectors as c, douyin_native as native, douyin_visible_comments as local
from mvp.pipeline import tikhub_comments as tikhub
from mvp.pipeline.platform_lock import douyin_lock

VIDEO = "7624519913835334897"
URL = "https://www.douyin.com/video/" + VIDEO


def parent(**changes):
    return {"id": VIDEO, "source_url": URL, "title": "文创书签", "is_video": True,
            "summary": "文创书签使用体验", "summary_origin": "video_caption",
            "content_basis": "video_caption_text_only", "relevance": "relevant",
            "relevance_model": "deepseek-test", **changes}


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "_session_options", lambda *_: {"browser_ready": True, "port": 9222})
    monkeypatch.setattr(local, "douyin_lock", lambda job, root, **_: douyin_lock(job, root, path=tmp_path / "browser.lock"))
    monkeypatch.setattr(tikhub, "collect", lambda *a, **k: pytest.fail("Douyin must never call TikHub"))
    monkeypatch.setattr(c.importlib, "import_module", lambda *a, **k: pytest.fail("Douyin comments must not import a signed engine"))


def worker(items=None, **changes):
    return c._worker_execute({"action": "comments", "platform": {"id": "douyin"},
        "items": [parent()] if items is None else items, "video_fallback": "caption", "limit": 5, **changes})


def test_worker_routes_to_same_local_reader_and_preserves_source_text(monkeypatch, isolated):
    calls = []
    text = "@朋友 想要[陶瓷]款😍\n更耐用一点"
    def read(identifier, **options):
        calls.append((identifier, options))
        return {"status": "success", "comments": [{"id": "comment-1", "native_comment_id": "comment-1",
            "text": text, "published_at": "2026-11-10", "product_id": VIDEO, "source_url": URL}]}
    monkeypatch.setattr(native, "read_douyin_comments", read)
    result = worker()
    assert result["status"] == "success" and len(calls) == 1
    identifier, options = calls[0]
    assert identifier == VIDEO and options["content_gate"] == parent()
    assert options["preserve_original_text"] and options["preserve_verification_page"]
    assert options["video_fallback"] == "caption" and options["limit"] == 5
    row = result["comments"][0]
    assert row["original_text"] == row["text"] == text
    assert (row["source_url"], row["product_id"], row["native_comment_id"], row["published_at"]) == (URL, VIDEO, "comment-1", "2026-11-10")
    assert row["comment_semantic_status"] == "not_reviewed" and row["usable_as_research_finding"] is False
    assert result["reply_pagination_supported"] is False


@pytest.mark.parametrize("changes", [
    {"relevance": "pending_ai_screening"}, {"relevance_model": None}, {"summary": ""},
    {"summary_origin": "source_text_not_video_summary"}, {"is_video": False},
    {"id": "123"}, {"source_url": "https://example.com/video/" + VIDEO},
    {"source_url": "https://www.douyin.com/video/1234567890123"},
    {"requires_heritage_evidence": True, "scope_evidence_valid": False},
    {"requires_heritage_evidence": True, "scope_evidence_valid": True, "scope_evidence": "编造引文"},
])
def test_parent_gate_blocks_before_reader_or_provider(monkeypatch, isolated, changes):
    monkeypatch.setattr(native, "read_douyin_comments", lambda *a, **k: pytest.fail("Unreviewed parent must not be read"))
    result = worker([parent(**changes)])
    assert result["status"] == "blocked" and result["comments"] == []
    assert result["item_states"][0]["status"] == "content_gate_blocked"


def test_each_parent_has_100_comment_cap_even_for_legacy_5000_request(monkeypatch, isolated):
    limits = []
    def read(identifier, **options):
        limits.append(options["limit"])
        return {"status": "success", "comments": [{"id": str(i), "text": "正文"} for i in range(105)]}
    monkeypatch.setattr(native, "read_douyin_comments", read)
    result = worker(limit=5000)
    assert limits == [100] and len(result["comments"]) == 100
    assert result["requested_limit_per_parent"] == 5000 and result["effective_limit_per_parent"] == 100


def test_challenge_keeps_partial_data_and_stops_source_without_fallback(monkeypatch, isolated):
    calls = []
    def read(identifier, **options):
        calls.append(identifier)
        return {"status": "partial", "stop_reason": "action_required", "verification_page_retained": True,
                "comments": [{"text": "已经读到的原文"}]}
    monkeypatch.setattr(native, "read_douyin_comments", read)
    result = worker([parent(), parent(id="7624519913835334898", source_url=URL[:-1] + "8")])
    assert result["status"] == "partial" and result["stop_source"] and len(result["comments"]) == 1 and calls == [VIDEO]
    assert result["item_states"][0]["verification_page_retained"] is True


def test_prepared_session_and_remaining_budget_are_required(monkeypatch, isolated):
    monkeypatch.setattr(native, "read_douyin_comments", lambda *a, **k: pytest.fail("Reader must remain unattempted"))
    monkeypatch.setattr(c, "_session_options", lambda *_: {"browser_ready": False})
    assert worker()["status"] == "action_required"
    result = local.collect({"items": [parent()], "video_fallback": "caption"},
        {"browser_ready": True, "port": 9222}, time.monotonic() - 1, c._content_gate_passed)
    assert result["status"] == "timeout" and result["budget_exhausted"]


@pytest.mark.parametrize("route", ["imported_parents", "comment_retry"])
def test_partial_verification_stops_upper_level_batches(monkeypatch, route):
    from mvp.pipeline import comment_recovery
    videos = [parent(id=str(int(VIDEO) + i), source_url="https://www.douyin.com/video/" + str(int(VIDEO) + i),
                     platform="douyin", evidence_id="v-" + str(i)) for i in range(4)]
    bundle = {"category": "文创", "mode": "live", "synthetic": False,
              "products": [], "comments": [], "videos": videos, "sources": [], "limitations": []}
    calls = []
    def partial(request, timeout):
        calls.append(request)
        return {"status": "partial", "stop_source": True, "reply_pagination_supported": False,
                "collection_completeness": "bounded_sample_unknown", "item_states": [],
                "comments": [{"id": "ui-row-1", "text": "保留的局部评论", "product_id": VIDEO, "source_url": URL}]}
    monkeypatch.setattr(c, "_worker_request", partial)
    settings = {"video_fallback": "caption", "target_comments_per_platform": 2000}
    if route == "imported_parents":
        c._collect_imported_video_comments(bundle, videos, "文创", {}, settings)
    else:
        bundle = comment_recovery.retry(bundle, {}, settings, ["douyin"])
    assert len(calls) == 1 and len(bundle["comments"]) == 1
    assert bundle["sources"][-1]["stop_source"] is True
    assert bundle["sources"][-1]["reply_pagination_supported"] is False


@pytest.mark.parametrize("response", [
    {"status": "unknown", "comments": []},
    {"status": "success", "comments": [{"text": "其他作品", "product_id": "7624519913835334898"}]},
])
def test_unknown_or_conflicting_response_stops_without_relabeling(monkeypatch, isolated, response):
    monkeypatch.setattr(native, "read_douyin_comments", lambda *a, **k: response)
    result = worker()
    assert result["stop_source"] and result["comments"] == []
    assert result["status"] in {"unknown", "failed"}


def test_busy_skill_browser_is_not_reused(monkeypatch, tmp_path):
    lock = tmp_path / "browser.lock"
    lock.write_text("prior task still owns the browser", encoding="utf-8")
    monkeypatch.setattr(native, "read_douyin_comments", lambda *a, **k: pytest.fail("Busy browser must not be read"))
    result = local.collect({"items": [parent()], "video_fallback": "caption"},
        {"browser_ready": True, "port": 9222}, time.monotonic() + 30, c._content_gate_passed, platform_lock_path=lock)
    assert result["status"] == "action_required" and result["reason"] == "douyin_platform_busy"
    assert lock.read_text(encoding="utf-8") == "prior task still owns the browser"


@pytest.mark.parametrize("platform", ["bilibili", "xiaohongshu", "weibo"])
def test_other_platform_comment_routes_still_use_tikhub(monkeypatch, platform):
    monkeypatch.setattr(c, "_session_options", lambda *_: pytest.fail("TikHub needs no browser"))
    calls = []
    monkeypatch.setattr(tikhub, "collect", lambda request, wanted, *a: calls.append(wanted) or {"status": "success"})
    assert c._worker_execute({"action": "comments", "platform": {"id": platform}, "collection_routes": {platform: "api"}})["status"] == "success"
    assert calls == [platform]


def test_original_text_mode_selects_skill_dom_without_global_mutation(monkeypatch):
    text = "@朋友 想要[陶瓷]款😍"
    scripts = []
    class Comments:
        def evaluate_all(self, script, limit):
            scripts.append(script)
            return [{"text": text, "source_position": 1, "native_comment_id": None}]
    class Page:
        url = URL
        def locator(self, selector):
            return Comments()
    monkeypatch.setattr(native, "_blocked", lambda page: False)
    before = native._COMMENTS_DOM
    result = native._read_comments_page(Page(), VIDEO, 5, time.monotonic() + 5, preserve_original_text=True)
    assert result["comments"][0]["text"] == text and scripts == [native.ORIGINAL_COMMENTS_DOM]
    assert native._COMMENTS_DOM == before
