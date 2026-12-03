"""XHS search readiness without platform requests or browser actions."""
from types import SimpleNamespace

import pytest

from mvp.pipeline import xhs_native as x


KEYWORD = '文创'
SEARCH_URL = 'https://www.xiaohongshu.com/search_result/?keyword=%E6%96%87%E5%88%9B&source=web_explore_feed&type=51'
ID = '66ab12345678901234567890'
HREF = f'https://www.xiaohongshu.com/explore/{ID}?xsec_token=unit-token&xsec_source=pc_search'
ROW = {'noteId': ID, 'title': '文创用品分享', 'href': HREF, 'xsec_token': 'unit-token',
       'source_position': 1, 'visible': True}


class Locator:
    def __init__(self, visible=False): self.visible = visible
    def count(self): return int(self.visible)
    def nth(self, index): return self
    def is_visible(self): return self.visible


class Page:
    def __init__(self, rows=None, url=SEARCH_URL, blocked=False, diagnostics=None):
        self.url, self.rows, self.blocked = url, rows or [], blocked
        self.closed = False
        self.navigations, self.waits = [], []
        self.on_wait = None
        self.dom_reads = 0
        self.foreground = False
        self.diagnostics = diagnostics

    def locator(self, selector):
        if selector != x._CARDS: return Locator(self.blocked)
        page = self
        class Cards:
            def evaluate_all(self, script, limit):
                assert 'innerText' in script and 'getBoundingClientRect' in script
                page.dom_reads += 1
                return {'rows': page.rows, 'diagnostics': page.diagnostics or {
                    'candidate_card_count': len(page.rows), 'scanned_card_count': len(page.rows),
                    'visible_card_count': len(page.rows), 'matching_link_card_count': len(page.rows),
                    'nonempty_title_card_count': len(page.rows), 'extracted_row_count': len(page.rows),
                    'document_ready_state': 'complete'}}
        return Cards()

    def get_by_text(self, *args, **kwargs): return Locator(self.blocked)
    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)
        if self.on_wait: self.on_wait()
    def goto(self, url, **kwargs): self.url = url; self.navigations.append((url, kwargs))
    def set_default_timeout(self, milliseconds): self.default_timeout = milliseconds
    def close(self, **kwargs): self.closed = True
    def bring_to_front(self): self.foreground = True


def result():
    return {'status': 'unavailable', 'items': [], 'observed_page_states': []}


def run_page(monkeypatch, page, limit=1):
    ticks = iter(index/100 for index in range(100))
    monkeypatch.setattr(x.time, 'monotonic', lambda: next(ticks))
    return x._read_page(page, KEYWORD, limit, .09, result())


def fake_runtime(monkeypatch, page, original=None, count=1):
    import playwright.sync_api as api
    original = original or Page(url='https://www.xiaohongshu.com/explore')
    context = SimpleNamespace(pages=[original], new_page=lambda: page)
    browser = SimpleNamespace(contexts=[context] * count)
    runtime = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a, **k: browser))
    class Runtime:
        def __enter__(self): return runtime
        def __exit__(self, *args): pass
    monkeypatch.setattr(api, 'sync_playwright', Runtime)
    return original


def test_rendered_cards_produce_metadata_with_bound_access_token(monkeypatch):
    output = run_page(monkeypatch, Page([ROW]))
    item, = output['items']
    assert output['status'] == 'available' and output['returned_count'] == 1
    assert item['id'] == item['noteId'] == ID and item['xsec_token'] == 'unit-token'
    assert item['url'] == item['href'] == f'https://www.xiaohongshu.com/explore/{ID}'
    assert 'xsec_token' not in item['url'] and item['detail_access_token_present']
    assert item['title'] == ROW['title'] and item['search_keyword'] == KEYWORD
    assert item['summary'] == '' and item['summary_origin'] == 'unavailable'
    assert item['content_basis'] == 'search_metadata_only' and item['likes'] is None
    assert 'type' not in item and 'is_video' not in item and 'author' not in item


def test_late_render_after_initial_empty_read_is_polled(monkeypatch):
    page = Page()
    page.on_wait = lambda: setattr(page, 'rows', [ROW])
    output = run_page(monkeypatch, page)
    assert output['status'] == 'available' and page.dom_reads == 2


def test_browser_error_page_can_recover_without_reload_and_remains_in_trace(monkeypatch):
    page = Page([ROW], url='chrome-error://chromewebdata/')
    page.on_wait = lambda: setattr(page, 'url', SEARCH_URL)
    output = run_page(monkeypatch, page)
    assert output['status'] == 'available' and 'browser_error_page' in output['observed_page_states']
    assert not page.navigations


def test_persistent_browser_error_returns_unavailable_without_dom_read(monkeypatch):
    page = Page([ROW], url='chrome-error://chromewebdata/')
    output = run_page(monkeypatch, page)
    assert output['status'] == 'unavailable' and output['reason'] == 'browser_error_page'
    assert page.dom_reads == 0


def test_empty_render_timeout_is_not_reported_as_zero_market_demand(monkeypatch):
    output = run_page(monkeypatch, Page())
    assert output['status'] == 'unavailable' and not output['items']
    assert output['reason'] == 'no_rendered_cards_before_deadline'


def test_captcha_or_login_modal_stops_before_card_read(monkeypatch):
    page = Page([ROW], blocked=True)
    assert run_page(monkeypatch, page)['status'] == 'needs_human' and page.dom_reads == 0


def test_official_ip_risk_error_code_is_not_misreported_as_no_results(monkeypatch):
    page = Page([ROW], url='https://www.xiaohongshu.com/404?error_code=300012')
    output = run_page(monkeypatch, page)
    assert output['status'] == 'needs_human' and output['reason'] == 'official_ip_risk'
    assert page.dom_reads == 0


@pytest.mark.parametrize('url,status', [
    ('https://www.xiaohongshu.com/login', 'needs_human'),
    ('https://www.xiaohongshu.com/search_result/?keyword=其他', 'unavailable'),
    ('https://evil.example/search_result/?keyword=文创', 'unavailable'),
])
def test_other_query_or_navigation_never_reads_cards(monkeypatch, url, status):
    page = Page([ROW], url=url)
    assert run_page(monkeypatch, page)['status'] == status and page.dom_reads == 0


@pytest.mark.parametrize('changes', [
    {'visible': False}, {'title': ''}, {'noteId': '66ab00000000000000000000'},
    {'href': HREF.replace('www.xiaohongshu.com', 'evil.example')}, {'xsec_token': 'wrong-token'},
    {'href': HREF.replace('https://', 'https://user:pass@')},
])
def test_unrelated_hidden_or_token_mismatched_rows_are_rejected(changes):
    assert x._items([{**ROW, **changes}], KEYWORD, SEARCH_URL, 5) == []


def test_limit_deduplicates_notes_and_does_not_fill_missing_rows(monkeypatch):
    output = run_page(monkeypatch, Page([ROW, ROW]), limit=5)
    assert output['status'] == 'available' and len(output['items']) == 1
    assert output['sample_complete'] is False


def test_absent_access_token_is_explicit_metadata_only():
    item, = x._items([{**ROW, 'href': f'https://www.xiaohongshu.com/explore/{ID}', 'xsec_token': ''}], KEYWORD, SEARCH_URL, 1)
    assert item['detail_access_token_present'] is False and item['xsec_token'] == ''


def test_same_keyword_existing_page_is_readonly_and_left_open(monkeypatch):
    page = Page([ROW])
    fake_runtime(monkeypatch, page, original=page)
    output = x.read_xhs_search(KEYWORD, limit=1)
    assert output['status'] == 'available' and output['existing_page_reused']
    assert not page.navigations and not page.closed


def test_own_temporary_page_is_navigated_and_closed_only_by_owner(monkeypatch):
    page = Page([ROW])
    original = fake_runtime(monkeypatch, page)
    output = x.read_xhs_search(KEYWORD, limit=1)
    assert output['status'] == 'available' and not output['existing_page_reused']
    assert page.closed and not original.closed and not original.navigations
    assert page.navigations[0][0] == SEARCH_URL and page.navigations[0][1]['timeout'] <= 10000


def test_navigation_error_is_preserved_even_when_page_recovers(monkeypatch):
    page = Page([ROW])
    fake_runtime(monkeypatch, page)
    def goto(*args, **kwargs):
        page.url = SEARCH_URL
        raise RuntimeError('net::ERR_ABORTED private diagnostic data')
    page.goto = goto
    output = x.read_xhs_search(KEYWORD, limit=1)
    assert output['status'] == 'available' and output['navigation_error_code'] == 'net::ERR_ABORTED'
    assert 'navigation_error' in output['observed_page_states'] and page.closed
    assert 'private diagnostic' not in str(output)


@pytest.mark.parametrize('count', [0, 2])
def test_requires_exactly_one_prepared_context(monkeypatch, count):
    page = Page([ROW])
    fake_runtime(monkeypatch, page, count=count)
    assert x.read_xhs_search(KEYWORD)['status'] == 'needs_human'
    assert not page.navigations


@pytest.mark.parametrize('changes', [
    {'keyword': ''}, {'keyword': 'x\ny'}, {'keyword': 'x'*101}, {'port': True}, {'port': 80},
    {'limit': 0}, {'limit': True}, {'limit': 21}, {'timeout_seconds': 0}, {'timeout_seconds': 91},
])
def test_invalid_inputs_do_not_connect(changes):
    with pytest.raises(ValueError):
        x.read_xhs_search(**{'keyword': KEYWORD, **changes})


def test_search_url_matches_keyword_and_optional_trailing_slash():
    assert x._same_search('https://www.xiaohongshu.com/search_result?keyword=文创', KEYWORD)
    assert x._same_search(SEARCH_URL, KEYWORD)
    assert not x._same_search('https://www.xiaohongshu.com/search_result?keyword=其他', KEYWORD)
    assert not x._same_search('https://u:p@www.xiaohongshu.com/search_result?keyword=文创', KEYWORD)


@pytest.mark.parametrize('reuse', [False, True])
def test_explicit_official_challenge_retains_page_and_foregrounds(monkeypatch, reuse):
    page = Page([ROW], blocked=True)
    original = fake_runtime(monkeypatch, page, original=page if reuse else None)
    output = x.read_xhs_search(KEYWORD, limit=1)
    assert output['status'] == 'needs_human' and output['verification_page_retained']
    assert output['temporary_page_status'] == ('reused' if reuse else 'retained_for_human')
    assert page.foreground and not page.closed and not original.closed
    assert page.dom_reads == 0
    assert bool(page.navigations) is (not reuse)


@pytest.mark.parametrize('destination,retained', [
    ('https://www.xiaohongshu.com/login?token=SECRET', True),
    ('https://www.xiaohongshu.com/404?error_code=300012&token=SECRET', True),
    ('https://evil.example/login?token=SECRET', False),
    ('https://user:pass@www.xiaohongshu.com/login?token=SECRET', False),
])
def test_only_explicit_official_navigation_is_retained(monkeypatch, destination, retained):
    page = Page()
    original = fake_runtime(monkeypatch, page)
    page.goto = lambda *a, **kw: setattr(page, 'url', destination)
    output = x.read_xhs_search(KEYWORD, limit=1)
    assert bool(output.get('verification_page_retained')) is retained
    assert page.closed is (not retained) and page.foreground is retained and not original.closed
    assert 'SECRET' not in str(x.safe_search_diagnostics(output))


def test_pending_navigation_has_no_card_observation_and_does_not_keep_page(monkeypatch):
    page = Page(url='about:blank')
    original = fake_runtime(monkeypatch, page)
    def goto(*a, **kw):
        raise RuntimeError('net::ERR_CONNECTION_CLOSED https://private.invalid/?cookie=SECRET')
    page.goto = goto
    ticks = iter(index/10 for index in range(100))
    monkeypatch.setattr(x.time, 'monotonic', lambda: next(ticks))
    output = x.read_xhs_search(KEYWORD, limit=1, timeout_seconds=1)
    assert output['status'] == 'unavailable' and output['reason'] == 'navigation_pending'
    assert output['navigation_error_code'] == 'net::ERR_CONNECTION_CLOSED'
    assert output['card_extraction_attempts'] == page.dom_reads == 0
    assert page.closed and not page.foreground and not original.closed
    assert output['observed_page_states'] == ['navigation_error', 'navigation_pending']
    assert not output.get('verification_page_retained') and 'SECRET' not in str(output)


def test_late_navigation_commit_recovers_without_retry_and_keeps_error(monkeypatch):
    page = Page([ROW], url='about:blank')
    fake_runtime(monkeypatch, page)
    def goto(url, **kwargs):
        page.navigations.append((url, kwargs))
        raise RuntimeError('net::ERR_ABORTED auth=SECRET')
    page.goto = goto
    page.on_wait = lambda: setattr(page, 'url', SEARCH_URL)
    ticks = iter(index/100 for index in range(100))
    monkeypatch.setattr(x.time, 'monotonic', lambda: next(ticks))
    output = x.read_xhs_search(KEYWORD, limit=1, timeout_seconds=1)
    assert output['status'] == 'available' and page.dom_reads == 1 and len(page.navigations) == 1
    assert output['navigation_error_code'] == 'net::ERR_ABORTED'
    assert output['observed_page_states'] == ['navigation_error', 'navigation_pending', 'official_search_loading', 'available']
    assert page.closed and not output.get('verification_page_retained') and 'SECRET' not in str(output)


@pytest.mark.parametrize('rows,counts,expected', [
    ([], {'candidate_card_count': 0, 'visible_card_count': 0}, 'no_candidate_cards'),
    ([], {'candidate_card_count': 2, 'visible_card_count': 0}, 'no_visible_cards'),
    ([], {'candidate_card_count': 2, 'visible_card_count': 2}, 'visible_candidates_not_extracted'),
    ([{**ROW, 'xsec_token': 'conflict'}], {'candidate_card_count': 1, 'visible_card_count': 1}, 'extracted_rows_rejected'),
])
def test_no_accepted_cards_keeps_failure_with_distinct_count_evidence(monkeypatch, rows, counts, expected):
    output = run_page(monkeypatch, Page(rows, diagnostics=counts))
    assert output['status'] == 'unavailable' and output['reason'] == 'no_rendered_cards_before_deadline'
    assert output['extraction_state'] == expected and output['accepted_item_count'] == 0
    assert output['card_diagnostics_basis'] == 'latest_visible_dom_observation'
    assert output['card_extraction_attempts'] > 0 and not output['items']
    if rows:
        assert output['validation_rejection_counts']['access_token_mismatch'] == 1
        assert output['rejected_item_count'] == 1


def test_validation_counts_account_for_each_rejection_without_exporting_rows():
    rejected_rows = [None, {**ROW, 'visible': False}, {**ROW, 'title': ''},
        {**ROW, 'href': HREF.replace('www.xiaohongshu.com', 'evil.example')},
        {**ROW, 'xsec_token': 'conflict'}, ROW, ROW]
    diagnostics = {}
    items = x._items(rejected_rows, KEYWORD, SEARCH_URL, 5, diagnostics=diagnostics)
    assert len(items) == 1
    assert diagnostics == {'validation_input_count': 7, 'validation_examined_count': 7,
        'accepted_item_count': 1, 'rejected_item_count': 6, 'validation_rejection_counts': {
            'invalid_row': 2, 'invalid_fields': 1, 'invalid_link': 1, 'duplicate_note_id': 1,
            'access_token_mismatch': 1}}
    assert 'unit-token' not in str(diagnostics) and ROW['title'] not in str(diagnostics)
