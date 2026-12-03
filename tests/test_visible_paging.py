import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from mvp.pipeline.visible_paging import read_pages
from mvp.pipeline.taobao_comments import read_taobao_comments, _CONTROLS
from mvp.pipeline.xhs_comments import read_xhs_comments


class Page:
    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.scan = 0
        self.scrolls = 0
    def locator(self, selector):
        return self
    def evaluate_all(self, script, limit=None):
        if limit is None:
            self.scrolls += 1
            return True
        rows = self.snapshots[min(self.scan, len(self.snapshots) - 1)]
        self.scan += 1
        return rows
    def wait_for_timeout(self, delay):
        pass


def row(text, pos=1, native=None):
    return {'text': text, 'source_position': pos, 'native_comment_id': native}


def test_repeated_scans_do_not_inflate_counts_but_independent_same_text_stays():
    page = Page([[row('同样痛点', 1), row('同样痛点', 2)],
                 [row('同样痛点', 1), row('同样痛点', 2), row('新的反馈', 3)]])
    result = read_pages(page, '.comment', 'extractor', 100, time.monotonic()+10,
                        blocked=lambda p: False, validate=lambda p: True)
    assert len(result['rows']) == 3
    assert [r['text'] for r in result['rows']].count('同样痛点') == 2
    assert result['stop_reason'] == 'no_new_visible_records'
    assert page.scrolls <= 20


def test_virtualized_reordered_rows_and_native_ids_stay_stable():
    page = Page([[row('a', 1, 'c1'), row('b', 2, 'c2')],
                 [row('b', 1, 'c2'), row('c', 2, 'c3')]])
    result = read_pages(page, '.comment', 'extractor', 3, time.monotonic()+10,
                        blocked=lambda p: False, validate=lambda p: True)
    assert [r['native_comment_id'] for r in result['rows']] == ['c1', 'c2', 'c3']
    assert result['stop_reason'] == 'requested_limit'


def test_verification_stops_scrolling_and_preserves_collected_feedback():
    page = Page([[row('已经取得的评论')]])
    result = read_pages(page, '.comment', 'extractor', 100, time.monotonic()+10,
                        blocked=lambda p: p.scan > 0, validate=lambda p: True)
    assert len(result['rows']) == 1 and result['stop_reason'] == 'action_required'
    assert page.scan == 1


def test_review_controls_accept_count_separators_without_clicking_promotions():
    assert _CONTROLS[0].search('用户评价 · 1万+')
    assert _CONTROLS[0].search('宝贝评价（100）')
    assert _CONTROLS[1].search('查看全部评价 (999+)')
    assert not any(p.search('评价返现活动') or p.search('查看全部图片') for p in _CONTROLS)


@pytest.mark.parametrize('platform', ['taobao', 'tmall', 'xiaohongshu'])
def test_native_comment_readers_require_review_before_browser(monkeypatch, platform):
    import playwright.sync_api as api
    monkeypatch.setattr(api, 'sync_playwright', lambda: pytest.fail('Review gate must precede browser access'))
    if platform == 'xiaohongshu':
        result = read_xhs_comments('a'*24, content_gate={})
    else:
        result = read_taobao_comments('123456', platform=platform, content_gate={})
    assert result['status'] == 'content_gate_blocked'
