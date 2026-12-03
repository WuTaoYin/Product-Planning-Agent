"""Single-page parent preparation without browser or platform connections."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from mvp.pipeline import douyin_native

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('parent_content_test', ROOT / 'scripts/prepare_douyin_parent.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
ID = '1234567890123456789'
URL = 'https://www.douyin.com/video/' + ID
TEXT = '故宫博物院文创[陶瓷]冰箱贴😍\n完整发布文案使用体验'


class Page:
    def __init__(self, url, clock, text=TEXT, visible=True):
        self.url, self.clock, self.text, self.visible = url, clock, text, visible
        self.closed = self.foreground = False
        self.navigations = []
        self.selectors = []
        self.on_wait = None
    def goto(self, url, **kwargs):
        self.navigations.append((url, kwargs))
        self.url = url
        self.clock[0] += 2
    def locator(self, selector):
        self.selectors.append(selector)
        assert selector == '[data-e2e="video-desc"]'
        page = self
        class Nodes:
            def count(self): return 1 if page.text is not None else 0
            def nth(self, index): return self
            def is_visible(self): return page.visible
            def inner_text(self, **kwargs): return page.text
        return Nodes()
    def wait_for_timeout(self, milliseconds):
        self.clock[0] += milliseconds/1000
        if self.on_wait: self.on_wait()
    def close(self, **kwargs): self.closed = True
    def bring_to_front(self): self.foreground = True


def install(monkeypatch, reuse=False, text=TEXT, visible=True):
    import playwright.sync_api as api
    clock = [100.0]
    original = Page(URL if reuse else 'https://www.douyin.com/jingxuan', clock, text, visible)
    created = Page('about:blank', clock, text, visible)
    creations = []
    def new_page():
        creations.append(1)
        return created
    context = SimpleNamespace(pages=[original], new_page=new_page)
    browser = SimpleNamespace(contexts=[context])
    runtime = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a, **kw: browser))
    class Runtime:
        def __enter__(self): return runtime
        def __exit__(self, *a): pass
    monkeypatch.setattr(api, 'sync_playwright', Runtime)
    monkeypatch.setattr(m.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(douyin_native, '_blocked', lambda page: False)
    monkeypatch.setattr(douyin_native, '_read_page', lambda *a, **k: pytest.fail('caption policy must skip native summary'))
    return original, created, clock, creations


@pytest.mark.parametrize('reuse', [False, True])
def test_same_page_and_shared_deadline_preserve_caption_original(monkeypatch, reuse):
    original, created, clock, creations = install(monkeypatch, reuse=reuse)
    result = m.read_parent_content(ID, 9222, 30)
    page = original if reuse else created
    assert result['native_summary']['native_summary_status'] == 'not_requested_caption_policy'
    assert result['caption']['status'] == 'available' and result['caption']['text'] == TEXT
    assert result['caption']['diagnostics']['candidate_count'] == 1
    assert result['caption']['diagnostics']['visible_count'] == 1
    assert result['caption']['diagnostics']['publication_text_complete'] == 'unknown'
    assert result['ui_diagnostics']['navigation_count'] == (0 if reuse else 1)
    assert result['ui_diagnostics']['same_page_for_content_stages'] is True
    assert len(creations) == (0 if reuse else 1) and len(page.navigations) == (0 if reuse else 1)
    assert clock[0] - 100 <= 30 and not original.closed
    assert created.closed is (not reuse)


@pytest.mark.parametrize('text,visible,expected_visible', [(None, True, 0), ('', True, 1), (TEXT, False, 0)])
def test_no_caption_retains_counts_and_never_uses_title(monkeypatch, text, visible, expected_visible):
    original, created, clock, creations = install(monkeypatch, text=text, visible=visible)
    result = m.read_parent_content(ID, 9222, 30)
    caption = result['caption']
    assert caption['status'] == 'missing_content' and caption['text'] == ''
    assert caption['diagnostics']['candidate_count'] == (0 if text is None else 1)
    assert caption['diagnostics']['visible_count'] == expected_visible
    assert caption['diagnostics']['nonempty_count'] == 0
    assert caption['reason'] == 'caption_candidates_unavailable_before_deadline'
    assert 29.9 <= clock[0] - 100 <= 30.001
    assert created.closed and not original.closed and len(created.navigations) == 1


def test_caption_can_render_late_on_same_page(monkeypatch):
    original, created, clock, creations = install(monkeypatch, text=None)
    created.on_wait = lambda: setattr(created, 'text', TEXT)
    result = m.read_parent_content(ID, 9222, 30)
    assert result['caption']['text'] == TEXT and result['caption']['diagnostics']['observations'] == 2
    assert len(created.navigations) == len(creations) == 1


def test_caption_policy_never_enters_native_summary(monkeypatch):
    original, created, clock, creations = install(monkeypatch)
    result = m.read_parent_content(ID, 9222, 30)
    assert result['caption']['status'] == 'available'
    assert created.selectors == ['[data-e2e="video-desc"]']
    assert created.closed
    assert not original.closed


def test_caption_verification_retained_without_retry(monkeypatch):
    original, created, clock, creations = install(monkeypatch)
    monkeypatch.setattr(douyin_native, '_blocked', lambda page: True)
    result = m.read_parent_content(ID, 9222, 30)
    assert result['caption']['status'] == 'action_required'
    assert result['caption']['verification_page_retained'] and created.foreground and not created.closed
    assert len(created.navigations) == 1 and not original.closed


def test_combined_content_default_is_used_then_fresh_review(monkeypatch):
    calls = []
    def combined(video_id, port, timeout):
        calls.append((video_id, port, timeout))
        return {'native_summary': {'native_summary_status': 'not_requested_caption_policy'},
            'caption': {'status': 'available', 'text': TEXT}, 'ui_diagnostics': {'navigation_count': 1}}
    monkeypatch.setattr(m, 'read_parent_content', combined)
    def review(rows, category, selected, use_llm, research_scope):
        assert use_llm is True
        assert rows[0]['summary'] == TEXT and rows[0]['video_caption_source_field'] == 'desc'
        rows[0].update(relevance='relevant', relevance_model='offline_test_model',
            requires_heritage_evidence=True, scope_evidence='故宫博物院', scope_evidence_valid=True)
    result = m.prepare(URL, session_options={'browser_ready': True, 'port': 9222}, reviewer=review)
    assert calls == [(ID, 9222, 30)] and result['status'] == 'ready'
    assert result['evidence']['caption']['text'] == TEXT
    assert result['parent']['video_caption_scope'] == 'published_caption'
    assert result['evidence']['ui_diagnostics'] == {'navigation_count': 1}
