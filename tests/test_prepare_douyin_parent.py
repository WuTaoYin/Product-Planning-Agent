"""Offline review-path tests with injected visible readers and reviewer."""
import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SPEC = importlib.util.spec_from_file_location("prepare_douyin_parent", ROOT / "scripts/prepare_douyin_parent.py")
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
URL = "https://www.douyin.com/video/1234567890123456789"
SESSION = {"browser_ready": True, "port": 9222}


def approve(rows, category, selected, use_llm, research_scope):
    assert use_llm is True and research_scope["profile"] == "custom"
    for row in rows:
        row.update(relevance="relevant", relevance_model="offline_test_model",
            requires_heritage_evidence=False, scope_evidence_valid=False)


def caption(text="故宫博物院文创冰箱贴的使用体验", *args):
    return {"status": "available", "text": text, "source_selector": '[data-e2e="video-desc"]'}


def test_caption_policy_skips_native_summary_and_reviews_published_text():
    result = m.prepare(URL, session_options=SESSION,
        native_reader=lambda *args: pytest.fail("caption policy must skip native summary"),
        caption_reader=caption, reviewer=approve)
    assert result["status"] == "ready"
    assert result["parent"]["relevance"] == "relevant"
    assert result["evidence"]["native_summary"]["native_summary_status"] == "not_requested_caption_policy"
    assert result["evidence"]["content_policy"] == "visible_publication_caption_only"


def test_visible_caption_fallback_keeps_source_and_disclaimer():
    text = "故宫博物院文创[陶瓷]冰箱贴😍\n使用体验"
    result = m.prepare(URL, session_options=SESSION,
        native_reader=lambda *a, **k: pytest.fail("caption policy must skip native summary"),
        caption_reader=lambda *a: caption(text),
        reviewer=approve)
    assert result["status"] == "ready"
    assert result["evidence"]["caption"]["text"] == text
    assert result["parent"]["summary_origin"] == "video_caption"
    assert result["parent"]["content_basis"] == "video_caption_text_only"
    assert result["parent"]["video_caption_source_field"] == "desc"


@pytest.mark.parametrize("state", ["action_required", "failed", "timeout", "unexpected_navigation"])
def test_caption_reader_failure_stops_without_review(state):
    result = m.prepare(URL, session_options=SESSION,
        native_reader=lambda *a, **k: pytest.fail("caption policy must skip native summary"),
        caption_reader=lambda *a, **k: {"status": state, "text": ""},
        reviewer=lambda *a, **k: pytest.fail("no review without source"))
    assert result["status"] == state and result["reason"] == "parent_caption_" + state and result["parent"] is None


def test_no_browser_ready_or_missing_caption_does_not_review():
    result = m.prepare(URL, session_options={"browser_ready": False},
        native_reader=lambda *a, **k: pytest.fail("no browser"))
    assert result["status"] == "action_required"
    result = m.prepare(URL, session_options=SESSION,
        native_reader=lambda *a, **k: pytest.fail("caption policy must skip native summary"),
        caption_reader=lambda *a: {"status": "missing_content", "text": ""},
        reviewer=lambda *a, **k: pytest.fail("no content"))
    assert result["status"] == "missing_content"


@pytest.mark.parametrize("relevance, expected", [("irrelevant", "irrelevant"),
    ("pending_ai_screening", "review_failed"), ("pending_scope_evidence", "review_failed")])
def test_irrelevant_or_unfinished_review_cannot_release_comments(relevance, expected):
    def review(rows, *a, **k):
        rows[0].update(relevance=relevance, relevance_model="offline_test_model")
    result = m.prepare(URL, session_options=SESSION,
        native_reader=lambda *a, **k: pytest.fail("caption policy must skip native summary"),
        caption_reader=caption, reviewer=review)
    assert result["status"] == expected and result["parent"] is None
    assert result["evidence"]["reviewed_parent"]["relevance"] == relevance


def test_review_exception_retains_source_and_never_approves():
    def fail(*a, **k):
        raise RuntimeError("test model unavailable")
    result = m.prepare(URL, session_options=SESSION,
        native_reader=lambda *a, **k: pytest.fail("caption policy must skip native summary"),
        caption_reader=caption, reviewer=fail)
    assert result["status"] == "review_failed" and result["parent"] is None
    assert result["evidence"]["caption"]["text"]
