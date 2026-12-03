"""Fake-page verification handoff tests; never connect to a real browser."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from mvp.pipeline import douyin_native as native
SPEC = importlib.util.spec_from_file_location("prepare_retention_test", ROOT / "scripts/prepare_douyin_parent.py")
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)
ID = "1234567890123456789"


class Page:
    def __init__(self, url):
        self.url, self.closed, self.foreground = url, False, False

    def goto(self, url, **kwargs):
        self.url = url

    def close(self, **kwargs):
        self.closed = True

    def bring_to_front(self):
        self.foreground = True


def install_runtime(monkeypatch, reuse=False):
    import playwright.sync_api as api
    original = Page("https://www.douyin.com/video/" + ID if reuse else "https://www.douyin.com/jingxuan")
    temporary = Page("about:blank")
    context = SimpleNamespace(pages=[original], new_page=lambda: temporary)
    browser = SimpleNamespace(contexts=[context])
    runtime = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a, **k: browser))
    class Runtime:
        def __enter__(self):
            return runtime
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(api, "sync_playwright", Runtime)
    return original, temporary


@pytest.mark.parametrize("preserve", [False, True])
def test_native_summary_retention_is_opt_in(monkeypatch, preserve):
    original, temporary = install_runtime(monkeypatch)
    monkeypatch.setattr(native, "_read_page", lambda *a, **k: {"native_summary_status": "action_required", "summary": ""})
    result = native.read_douyin_native_summary(ID, preserve_verification_page=preserve)
    assert temporary.closed is (not preserve)
    assert temporary.foreground is preserve
    assert original.closed is False
    assert bool(result.get("verification_page_retained")) is preserve


def test_caption_keeps_and_foregrounds_its_verification_page(monkeypatch):
    original, temporary = install_runtime(monkeypatch)
    monkeypatch.setattr(native, "_blocked", lambda page: True)
    result = prepare.read_caption(ID, 9222, 5)
    assert result["status"] == "action_required" and result["verification_page_retained"]
    assert temporary.foreground and not temporary.closed and not original.closed


@pytest.mark.parametrize("reuse", [False, True])
@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("partial", [False, True])
def test_comment_verification_retention(monkeypatch, reuse, preserve, partial):
    original, temporary = install_runtime(monkeypatch, reuse=reuse)
    page = original if reuse else temporary
    response = ({"status": "partial", "stop_reason": "action_required", "comments": [{"text": "原文"}]}
                if partial else {"status": "action_required", "comments": []})
    monkeypatch.setattr(native, "_comment_gate", lambda *a: True)
    monkeypatch.setattr(native, "_read_comments_page", lambda *a: response)
    result = native.read_douyin_comments(ID, content_gate={}, preserve_verification_page=preserve)
    assert result is response
    assert bool(result.get("verification_page_retained")) is preserve
    assert page.foreground is preserve
    assert page.closed is (not reuse and not preserve)
    assert not original.closed
    if partial:
        assert result["comments"] == [{"text": "原文"}]


def test_comment_success_still_closes_owned_page(monkeypatch):
    original, temporary = install_runtime(monkeypatch)
    monkeypatch.setattr(native, "_comment_gate", lambda *a: True)
    monkeypatch.setattr(native, "_read_comments_page", lambda *a: {"status": "success", "comments": []})
    result = native.read_douyin_comments(ID, content_gate={}, preserve_verification_page=True)
    assert temporary.closed and not temporary.foreground and not original.closed
    assert not result.get("verification_page_retained")
