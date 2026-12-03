"""Caption-policy regression tests use fake engines and never a live browser."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mvp.pipeline import collectors as c
from mvp.pipeline import douyin_native as d


@pytest.fixture
def worker_runtime(tmp_path, monkeypatch):
    (tmp_path / 'third_party/cn-scraper-mcp/src').mkdir(parents=True)
    (tmp_path / 'third_party/runtime/curl_cffi').mkdir(parents=True)
    monkeypatch.setattr(c, 'ROOT', tmp_path)
    monkeypatch.setattr(c, '_session_options', lambda platform: {'browser_ready': True, 'port': 9222})
    import httpx
    monkeypatch.setattr(httpx, 'get', lambda *a, **k: SimpleNamespace(json=lambda: [{'url': 'https://www.douyin.com/'}]))
    return tmp_path


@pytest.mark.parametrize('platform', ['bilibili', 'douyin'])
def test_caption_worker_never_requests_native_summary(worker_runtime, monkeypatch, platform):
    class Engine:
        def __init__(self, **kwargs):
            pass
        def search(self, keyword, limit):
            return {'items': [{'bvid': 'BV-caption', 'title': '博物馆文创书签', 'desc': '文物书签使用体验'}]}
        def get_video(self, identifier):
            return {'title': '博物馆文创书签', 'desc': '文物书签使用体验'}
    original_import = c.importlib.import_module
    monkeypatch.setattr(c.importlib, 'import_module', lambda name: SimpleNamespace(Engine=Engine) if name == 'cn_scraper_mcp.engines.' + platform else original_import(name))
    monkeypatch.setattr(c, '_config', lambda: {'platforms': [{'id': platform, 'engine': platform + '.Engine', 'login_required': platform == 'douyin'}]})
    monkeypatch.setattr(c, '_native_bilibili_summary', lambda *a, **k: pytest.fail('caption must skip Bilibili native summary'))
    monkeypatch.setattr(c, '_native_douyin_summary', lambda *a, **k: pytest.fail('caption must skip Douyin native summary'))
    monkeypatch.setattr(c, '_search_douyin_videos', lambda *a, **k: {'status': 'success', 'items': [{'video_id': '7624519913835334897', 'title': '博物馆文创书签', 'desc': '文物书签使用体验'}]})
    result = c._worker_execute({'action': 'search', 'platform': {'id': platform}, 'keywords': ['文物文创'], 'limit': 2, 'video_fallback': 'caption'})
    assert result['status'] == 'success'
    row = result['items'][0]
    assert row['summary'] == '文物书签使用体验'
    assert row['summary_origin'] == 'video_caption'
    assert row['content_basis'] == 'video_caption_text_only'
    assert row['native_summary_status'] == 'not_requested_caption_policy'
    assert row['relevance'] == 'pending_ai_screening'
    assert not c._content_gate_passed(row, 'caption')


def test_caption_gate_cannot_reuse_native_approval_and_requires_fresh_relevance():
    native = {'id': '7624519913835334897', 'summary': '官方总结', 'summary_origin': 'douyin_native_ai_summary',
              'content_basis': 'platform_native_summary_basis_unverified', 'relevance': 'relevant', 'relevance_model': 'deepseek-test'}
    assert c._content_gate_passed(native, 'native_only')
    assert d._comment_gate(native['id'], native, 'native_only')
    assert not c._content_gate_passed(native, 'caption')
    assert not d._comment_gate(native['id'], native, 'caption')
    caption = {**native, 'summary': '文物文创发布文案', 'summary_origin': 'video_caption', 'content_basis': 'video_caption_text_only'}
    assert c._content_gate_passed(caption, 'caption')
    assert d._comment_gate(caption['id'], caption, 'caption')
    caption['relevance'] = 'pending_ai_screening'
    assert not c._content_gate_passed(caption, 'caption')
    assert not d._comment_gate(caption['id'], caption, 'caption')


def test_imported_native_summary_is_not_used_when_caption_is_requested(tmp_path, monkeypatch):
    path = tmp_path / 'videos.json'
    path.write_text(json.dumps([{'id': 'BV-imported', 'is_video': True, 'title': '文创书签', 'desc': '博物馆书签文案',
        'summary': '官方总结另一个方向', 'summary_origin': 'bilibili_native_ai_summary'}], ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(c, '_collect_existing', lambda *a, **k: None)
    monkeypatch.setattr(c, '_local_export_inputs', lambda *a, **k: [])
    seen = []
    def screen(videos, *args, **kwargs):
        seen.extend(dict(row) for row in videos)
    monkeypatch.setattr(c, '_screen_videos', screen)
    bundle = c.collect_bundle('文创', {}, 1, tmp_path / 'out', mode='existing',
        settings={'video_fallback': 'caption', 'input_paths': [{'path': str(path), 'kind': 'video', 'platform': 'bilibili'}]})
    assert seen[0]['summary'] == '博物馆书签文案'
    assert seen[0]['summary_origin'] == 'video_caption'
    assert bundle['videos'][0]['raw']['summary'] == '官方总结另一个方向'
    assert bundle['videos'][0]['video_caption_source_field'] == 'desc'
