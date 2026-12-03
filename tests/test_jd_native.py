"""JD visible review contracts: no real browser, credentials, API or LLM calls."""
from types import SimpleNamespace

import pytest

from mvp.pipeline import jd_native as j


@pytest.fixture(autouse=True)
def optional_jd_parser():
    try:
        j._parser()
    except FileNotFoundError:
        pytest.skip("The pinned optional JD parser is not installed")


SKU = '100000000001'
URL = f'https://item.jd.com/{SKU}.html'
GATE = {'id': SKU, 'platform': 'jd', 'content_text': '文创帆布包商品文案',
        'content_source_url': URL, 'content_relevance': 'relevant',
        'content_relevance_model': 'deepseek-chat'}
ROW = {'content': '布料厚实，背带有点短', 'date': '2026-11-08', 'spec': '蓝色', 'source_position': 1}


class Locator:
    def __init__(self, visible=False, click=None):
        self.visible, self.callback = visible, click
        self.clicks = 0

    def count(self): return int(self.visible)
    def nth(self, index): return self
    def is_visible(self): return self.visible
    def click(self, **kwargs):
        self.clicks += 1
        if self.callback: self.callback()


class Page:
    def __init__(self, rows=None, control=False, blocked=False, url=URL):
        self.rows = rows or []
        self.url = url
        self.blocked = blocked
        self.control = Locator(control)
        self.closed = False
        self.navigations = []
        self.dom_reads = 0
        self.waits = []

    def locator(self, selector):
        if selector != j._CARD_SELECTOR:
            return Locator(self.blocked)
        page = self
        class Cards:
            def evaluate_all(self, script, limit):
                assert '.jdc-pc-rate-card-main-desc' in script
                page.dom_reads += 1
                return page.rows
        return Cards()

    def get_by_role(self, role, **kwargs): return self.control
    def get_by_text(self, text, **kwargs): return Locator(self.blocked) if text is j._BLOCK else self.control
    def wait_for_timeout(self, milliseconds): self.waits.append(milliseconds)
    def goto(self, url, **kwargs): self.url = url; self.navigations.append(url)
    def set_default_timeout(self, milliseconds): self.default_timeout = milliseconds
    def close(self, **kwargs): self.closed = True


def run_page(monkeypatch, page, limit=5, allow=True):
    ticks = iter(index/100 for index in range(100))
    monkeypatch.setattr(j.time, 'monotonic', lambda: next(ticks))
    result = {'status': 'no_visible_comments', 'comments': [], 'review_control_clicked': False}
    return j._read_page(page, SKU, limit, .08, result, allow)


def fake_runtime(monkeypatch, page, original=None, count=1):
    import playwright.sync_api as api
    original = original or Page(url='https://www.jd.com/')
    context = SimpleNamespace(pages=[original], new_page=lambda: page)
    browser = SimpleNamespace(contexts=[context] * count)  # no close method
    runtime = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a, **k: browser))
    class Runtime:
        def __enter__(self): return runtime
        def __exit__(self, *args): pass
    monkeypatch.setattr(api, 'sync_playwright', Runtime)
    return original


def test_visible_comments_keep_real_text_fields_and_upstream_provenance(monkeypatch):
    result = run_page(monkeypatch, Page([ROW]))
    row, = result['comments']
    assert result['status'] == 'success'
    assert row['text'] == ROW['content'] and row['original_text'] == ROW['content']
    assert row['published_at'] == ROW['date'] and row['product_variant'] == ROW['spec']
    assert row['product_id'] == SKU and row['source_url'] == URL
    assert 'jingdong-scraper@e0c606' in row['upstream_reference']
    assert row['native_comment_id'] is None and row['likes'] is None and row['rating'] is None
    assert row['synthetic'] is False and 'nickname' not in row and 'user_id' not in row


def test_missing_date_and_variant_stay_null_and_user_mentions_are_redacted():
    row, = j._normalize_rows([dict(ROW, content='@某用户 布料不错', date='', spec=None)], SKU, URL+'?tracking=x', 5)
    assert row['text'] == '[用户提及已脱敏] 布料不错' and row['original_text'] == row['text']
    assert row['published_at'] is None and row['product_variant'] is None
    assert row['source_url'] == URL and row['privacy_redactions'] == ['in_comment_user_mentions']


def test_duplicate_text_cards_are_preserved_for_later_semantic_cleaning():
    rows = j._normalize_rows([ROW, dict(ROW, source_position=2)], SKU, URL, 5)
    assert len(rows) == 2 and rows[0]['id'] != rows[1]['id']


def test_limit_is_bounded_and_rows_need_real_visible_content():
    rows = j._normalize_rows([dict(ROW, content=''), dict(ROW, source_position=True), ROW,
                             dict(ROW, source_position=2)], SKU, URL, 1)
    assert len(rows) == 1 and rows[0]['source_position'] == 1


def test_no_visible_comments_is_not_proof_of_zero_comments(monkeypatch):
    page = Page()
    result = run_page(monkeypatch, page)
    assert result['status'] == 'no_visible_comments' and not result['comments']
    assert page.dom_reads < 10 and all(0 < value <= 250 for value in page.waits)


def test_one_visible_review_control_click_can_reveal_cards(monkeypatch):
    page = Page(control=True)
    page.control.callback = lambda: setattr(page, 'rows', [ROW])
    result = run_page(monkeypatch, page)
    assert result['status'] == 'success' and page.control.clicks == 1
    assert result['review_control_clicked']


def test_ineffective_review_control_is_not_repeated(monkeypatch):
    page = Page(control=True)
    assert run_page(monkeypatch, page)['status'] == 'no_visible_comments'
    assert page.control.clicks == 1


def test_readonly_option_does_not_click_controls(monkeypatch):
    page = Page(control=True)
    assert run_page(monkeypatch, page, allow=False)['status'] == 'no_visible_comments'
    assert page.control.clicks == 0


def test_challenge_stops_before_card_read_or_control_click(monkeypatch):
    page = Page([ROW], control=True, blocked=True)
    assert run_page(monkeypatch, page)['status'] == 'action_required'
    assert page.dom_reads == 0 and page.control.clicks == 0


@pytest.mark.parametrize('url,status', [
    ('https://item.jd.com/100000000002.html', 'unexpected_navigation'),
    ('https://evil.example/100000000001.html', 'unexpected_navigation'),
    ('https://passport.jd.com/new/login.aspx', 'action_required'),
])
def test_wrong_sku_or_unexpected_navigation_never_reads_comments(monkeypatch, url, status):
    page = Page([ROW], url=url)
    assert run_page(monkeypatch, page)['status'] == status and page.dom_reads == 0


@pytest.mark.parametrize('changes', [
    {'id': '100000000002'}, {'platform': 'taobao'}, {'content_text': ''},
    {'content_relevance': 'pending_ai_screening'}, {'content_relevance_model': ''},
    {'content_source_url': 'https://evil.example/'},
    {'content_source_url': 'https://item.jd.com/100000000002.html'},
])
def test_product_gate_precedes_browser_connection(monkeypatch, changes):
    import playwright.sync_api as api
    monkeypatch.setattr(api, 'sync_playwright', lambda: pytest.fail('must gate before connecting'))
    result = j.read_jd_comments(SKU, content_gate={**GATE, **changes})
    assert result['status'] == 'content_gate_blocked' and not result['comments']


def test_reuses_exact_sku_page_without_navigation_or_closing_user_page(monkeypatch):
    page = Page([ROW])
    fake_runtime(monkeypatch, page, original=page)
    result = j.read_jd_comments(SKU, content_gate=GATE)
    assert result['status'] == 'success' and result['existing_page_reused']
    assert not page.navigations and not page.closed


def test_closes_only_own_temporary_page(monkeypatch):
    page = Page([ROW])
    original = fake_runtime(monkeypatch, page)
    result = j.read_jd_comments(SKU, content_gate=GATE)
    assert result['status'] == 'success' and not result['existing_page_reused']
    assert page.navigations == [URL] and page.closed and not original.closed


def test_navigation_timeout_cleans_own_page_without_raw_session_details(monkeypatch):
    page = Page([ROW])
    fake_runtime(monkeypatch, page)
    class TimeoutError(Exception): pass
    def fail(*args, **kwargs): raise TimeoutError('private details')
    page.goto = fail
    result = j.read_jd_comments(SKU, content_gate=GATE)
    assert result['status'] == 'timeout' and page.closed
    assert 'private details' not in str(result)


@pytest.mark.parametrize('count', [0, 2])
def test_requires_one_prepared_jd_context(monkeypatch, count):
    page = Page([ROW])
    fake_runtime(monkeypatch, page, count=count)
    result = j.read_jd_comments(SKU, content_gate=GATE)
    assert result['status'] == 'action_required' and not page.navigations


@pytest.mark.parametrize('changes', [
    {'sku': 'not-a-sku'}, {'url': 'https://item.jd.com.evil.example/100000000001.html'},
    {'url': 'https://item.jd.com/100000000002.html'}, {'url': 'https://u:p@item.jd.com/100000000001.html'},
    {'port': True}, {'port': 80}, {'limit': 0}, {'limit': 101}, {'limit': True},
    {'timeout_seconds': 0}, {'timeout_seconds': 91}, {'allow_open_reviews': 'yes'},
])
def test_invalid_inputs_do_not_connect(changes):
    with pytest.raises(ValueError):
        j.read_jd_comments(**{'sku': SKU, 'content_gate': GATE, **changes})
