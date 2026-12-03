"""Safe XHS worker evidence; all browser/platform dependencies are fake."""
import json
from types import SimpleNamespace

import pytest

from mvp.pipeline import collectors as c, xhs_native as x


@pytest.fixture
def worker(monkeypatch, collector_runtime_stub):
    import httpx
    class Engine:
        def __init__(self, **kwargs):
            pass
        def get_note(self, identifier, **kwargs):
            return {'id': identifier, 'type': 'normal', 'text': '公开商品说明'}
    original = c.importlib.import_module
    monkeypatch.setattr(c.importlib, 'import_module', lambda name: SimpleNamespace(XiaohongshuEngine=Engine)
        if name == 'cn_scraper_mcp.engines.xiaohongshu' else original(name))
    monkeypatch.setattr(c, '_config', lambda: {'platforms': [{'id': 'xiaohongshu',
        'engine': 'xiaohongshu.XiaohongshuEngine', 'login_required': True}]})
    monkeypatch.setattr(c, '_session_options', lambda *a: {'browser_ready': True, 'port': 9255})
    monkeypatch.setattr(c, '_xhs_detail_request', lambda item, deadline: (
        {'id': item['id'], 'type': 'normal', 'text': '公开商品说明'},
        {'id': item['id'], 'status': 'success'}))
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: SimpleNamespace(json=lambda: [{'url': 'https://www.xiaohongshu.com/'}]))
    return lambda: c._worker_execute({'action': 'search', 'platform': {'id': 'xiaohongshu'},
        'keywords': ['文创'], 'limit': 3})


@pytest.mark.parametrize('state,reason,status', [('available', 'first_rendered_search_cards_only', 'success'),
    ('unavailable', 'navigation_pending', 'failed'),
    ('needs_human', 'official_login_or_verification_required', 'action_required')])
def test_worker_keeps_safe_diagnostics_on_success_failure_and_human_request(monkeypatch, worker, state, reason, status):
    at = '2026-11-10T08:09:10.123456+00:00'
    observed = {'status': state, 'reason': reason, 'observed_at': at,
        'items': [{'id': '66ab12345678901234567890', 'title': '文创', 'url': 'https://www.xiaohongshu.com/explore/66ab12345678901234567890'}]
            if state == 'available' else [],
        'navigation_error_type': 'RuntimeError', 'navigation_error_code': 'net::ERR_ABORTED',
        'elapsed_seconds': 1.25, 'existing_page_reused': True, 'returned_count': 1 if state == 'available' else 0,
        'sample_complete': False, 'observed_page_states': ['navigation_error', 'official_search_loading'],
        'candidate_card_count': 3, 'accepted_item_count': 1, 'rejected_item_count': 2,
        'validation_rejection_counts': {'invalid_link': 1, 'duplicate_note_id': 1, 'private_note': 'PRIVATE'},
        'page_host': 'www.xiaohongshu.com', 'page_path': '/search_result', 'query_matches': True,
        'document_ready_state': 'complete', 'cookies': 'PRIVATE', 'exception': 'PRIVATE',
        'page_text': 'PRIVATE', 'search_url': 'https://www.xiaohongshu.com/?auth=PRIVATE'}
    monkeypatch.setattr(x, 'read_xhs_search', lambda *a, **kw: observed)
    result = worker()
    assert result['status'] == status and result['search_reason'] == reason
    diagnostics = result['search_diagnostics']
    for field in ('status', 'reason', 'observed_at', 'navigation_error_type', 'navigation_error_code',
        'elapsed_seconds', 'existing_page_reused', 'returned_count', 'sample_complete',
        'candidate_card_count', 'accepted_item_count', 'rejected_item_count', 'page_host',
        'page_path', 'query_matches', 'document_ready_state', 'observed_page_states'):
        assert diagnostics[field] == observed[field]
    assert diagnostics['validation_rejection_counts'] == {'invalid_link': 1, 'duplicate_note_id': 1}
    assert 'PRIVATE' not in json.dumps(result)


def test_safe_diagnostics_reject_wrong_types_ranges_and_auth_data():
    unsafe = {'status': 'PRIVATE', 'reason': 'PRIVATE', 'navigation_error_type': 'RuntimeError PRIVATE',
        'navigation_error_code': 'net::ERR_ABORTED https://private.invalid/?token=PRIVATE',
        'elapsed_seconds': float('nan'), 'returned_count': True, 'candidate_card_count': -1,
        'accepted_item_count': 1000001, 'existing_page_reused': 1, 'sample_complete': 'true',
        'observed_at': '2026-99-10T08:09:10+00:00', 'document_ready_state': 'PRIVATE',
        'page_host': 'private.example', 'page_path': '/login?token=PRIVATE', 'query_matches': 'PRIVATE',
        'validation_rejection_counts': {'invalid_link': -1, 'duplicate_note_id': False, 'PRIVATE': 1},
        'observed_page_states': ['navigation_error', 'PRIVATE', {'cookie': 'PRIVATE'}], 'html': 'PRIVATE'}
    assert x.safe_search_diagnostics(unsafe) == {'validation_rejection_counts': {},
        'observed_page_states': ['navigation_error']}
