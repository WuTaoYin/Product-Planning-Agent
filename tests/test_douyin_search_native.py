"""Rendered-search contracts; no network, authentication, or LLM calls."""
from types import SimpleNamespace

import pytest

from mvp.pipeline import douyin_native as d


ID = '7666058963447922826'
KEYWORD = '文创 测评'
SEARCH_URL = 'https://www.douyin.com/search/%E6%96%87%E5%88%9B%20%E6%B5%8B%E8%AF%84?type=general'
ROW = {'dom_id': f'waterfall_item_{ID}', 'title': '文创开箱测评', 'visible': True, 'source_position': 1}


class SearchPage:
    def __init__(self, rows=None, blocked=False, url=SEARCH_URL):
        self.rows = rows or []
        self.blocked = blocked
        self.url = url
        self.closed = False
        self.goto_urls = []
        self.dom_reads = 0
        self.waits = []

    def locator(self, selector):
        assert selector == d._SEARCH_CARD_SELECTOR
        page = self

        class Cards:
            def evaluate_all(self, script, limit):
                assert '.search-result-card' in script and '.BjLsdJMi' in script
                assert 'getComputedStyle' in script
                assert 'getBoundingClientRect' in script
                page.dom_reads += 1
                return page.rows
        return Cards()

    def set_default_timeout(self, milliseconds):
        self.default_timeout = milliseconds

    def goto(self, url, **kwargs):
        self.url = url
        self.goto_urls.append((url, kwargs))

    def close(self, **kwargs):
        self.closed = True

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)


def run_page(monkeypatch, page, limit=1):
    ticks = iter(index/100 for index in range(200))
    monkeypatch.setattr(d.time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(d, '_blocked', lambda page: page.blocked)
    result = {'status': 'unavailable', 'items': []}
    return d._read_search_page(page, KEYWORD, limit, .08, result)


def fake_browser(monkeypatch, page, contexts=1, existing=None):
    import playwright.sync_api as api
    existing = existing or SearchPage(url='https://www.douyin.com/jingxuan')
    context = SimpleNamespace(pages=[existing], new_page=lambda: page)
    browser = SimpleNamespace(contexts=[context] * contexts)  # no close()
    runtime = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *args, **kwargs: browser))

    class Runtime:
        def __enter__(self):
            return runtime

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(api, 'sync_playwright', Runtime)
    monkeypatch.setattr(d, '_blocked', lambda page: page.blocked)
    return existing


def test_visible_numbered_card_becomes_metadata_with_provenance(monkeypatch):
    result = run_page(monkeypatch, SearchPage([ROW]))
    assert result['status'] == 'available'
    item, = result['items']
    assert item['id'] == ID and item['url'] == f'https://www.douyin.com/video/{ID}'
    assert item['title'] == ROW['title'] and item['search_keyword'] == KEYWORD
    assert item['search_url'] == SEARCH_URL and item['search_rank'] == 1
    assert item['content_basis'] == 'metadata_only'
    assert item['source_basis'] == 'official_rendered_search_card'
    assert 'summary' not in item and 'comments' not in item and 'author' not in item


def test_unrelated_hidden_or_unvalidated_cards_are_not_accepted(monkeypatch):
    page = SearchPage([
        dict(ROW, visible=False), dict(ROW, dom_id='user_1234567890123'),
        dict(ROW, dom_id='waterfall_item_https://evil.example'), dict(ROW, title=''),
        dict(ROW, visible='true'), dict(ROW, title='x'*2001),
    ])
    result = run_page(monkeypatch, page)
    assert result['status'] == 'unavailable' and not result['items']


def test_sample_limit_deduplicates_and_does_not_scroll(monkeypatch):
    result = run_page(monkeypatch, SearchPage([ROW, ROW, dict(ROW, dom_id='waterfall_item_7624519913835334897')]))
    assert len(result['items']) == 1


def test_partial_sample_is_preserved_without_filling_or_guessing(monkeypatch):
    result = run_page(monkeypatch, SearchPage([ROW]), limit=2)
    assert result['status'] == 'partial' and len(result['items']) == 1
    assert result['reason'] == 'first_rendered_cards_only'


def test_deadline_without_cards_returns_bounded_unavailable(monkeypatch):
    page = SearchPage()
    result = run_page(monkeypatch, page)
    assert result['reason'] == 'timeout_no_rendered_cards' and not result['items']
    assert page.dom_reads < 10 and all(0 < value <= 250 for value in page.waits)


def test_challenge_stops_before_reading_cards(monkeypatch):
    page = SearchPage([ROW], blocked=True)
    result = run_page(monkeypatch, page)
    assert result['status'] == 'needs_human' and not result['items']
    assert page.dom_reads == 0


@pytest.mark.parametrize('url', [
    'https://evil.example/search/文创 测评',
    'https://www.douyin.com/search/其他品类',
    'https://www.douyin.com/user/self',
    'http://www.douyin.com/search/文创 测评',
])
def test_redirect_to_other_query_or_origin_stops(monkeypatch, url):
    page = SearchPage([ROW], url=url)
    result = run_page(monkeypatch, page)
    assert result['reason'] == 'unexpected_navigation' and page.dom_reads == 0


def test_observed_jingxuan_redirect_path_is_accepted():
    assert d._search_url_matches('https://www.douyin.com/jingxuan/search/文创%20测评?type=general', KEYWORD)


def test_reader_navigates_and_closes_only_its_owned_page(monkeypatch):
    page = SearchPage([ROW])
    existing = fake_browser(monkeypatch, page)
    result = d.read_douyin_search(KEYWORD, limit=1)
    assert result['status'] == 'available' and result['items'][0]['id'] == ID
    assert page.closed and not existing.closed and not existing.goto_urls
    assert page.goto_urls[0][0] == SEARCH_URL
    assert 0 < page.goto_urls[0][1]['timeout'] <= 30000
    assert result['elapsed_seconds'] >= 0 and not result['summary_or_comments_collected']


@pytest.mark.parametrize('contexts,status', [(0, 'needs_human'), (2, 'configuration_error')])
def test_reader_requires_exactly_one_prepared_context(monkeypatch, contexts, status):
    page = SearchPage([ROW])
    fake_browser(monkeypatch, page, contexts=contexts)
    result = d.read_douyin_search(KEYWORD, limit=1)
    assert result['status'] == status and not result['items']
    assert not page.closed and not page.goto_urls


def test_reader_closes_own_page_on_navigation_timeout_without_raw_error(monkeypatch):
    page = SearchPage([ROW])
    fake_browser(monkeypatch, page)

    class TimeoutError(Exception):
        pass

    def timeout(*args, **kwargs):
        raise TimeoutError('sensitive session details must not escape')

    page.goto = timeout
    result = d.read_douyin_search(KEYWORD, limit=1)
    assert result['status'] == 'unavailable' and result['reason'] == 'timeout'
    assert page.closed and 'sensitive session' not in str(result)


@pytest.mark.parametrize('keyword,port,limit,timeout', [
    ('', 9222, 1, 30), ('x\ny', 9222, 1, 30), ('x'*101, 9222, 1, 30),
    (KEYWORD, True, 1, 30), (KEYWORD, 80, 1, 30), (KEYWORD, 9222, True, 30),
    (KEYWORD, 9222, 0, 30), (KEYWORD, 9222, 21, 30),
    (KEYWORD, 9222, 1, True), (KEYWORD, 9222, 1, 0), (KEYWORD, 9222, 1, 91),
])
def test_invalid_inputs_do_not_connect(keyword, port, limit, timeout):
    with pytest.raises(ValueError):
        d.read_douyin_search(keyword, port, limit, timeout)
