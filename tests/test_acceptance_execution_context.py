import copy
import hashlib
import json

import pytest
from docx import Document
from openpyxl import load_workbook

from mvp.pipeline import acceptance, acceptance_refresh, store


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = {'id': 'run', 'mode': 'live', 'status': 'completed_with_gaps', 'synthetic': False,
             'category': '文物文创', 'selected': '毛绒玩偶', 'stages': [], 'events': [],
             'settings': {'selection_mode': 'delegated', 'selection_authorization': '本次委托',
                          'target_comments_per_platform': 1000, 'collect_ecommerce_reviews': False},
             'selection_decision': {'selected': '毛绒玩偶', 'actor': 'delegated_agent', 'authorization': '本次委托'},
             'results': {'survey': {'sample_size': 407}}, 'artifacts': []}
    (tmp_path / 'bundle_w1.json').write_text(json.dumps({'products': [], 'videos': [], 'comments': [], 'sources': []}), encoding='utf-8')
    (tmp_path / 'cleaning_w1.json').write_text('{"rows":[]}', encoding='utf-8')
    monkeypatch.setattr(store, 'get', lambda rid: copy.deepcopy(state))
    monkeypatch.setattr(store, 'run_dir', lambda rid: tmp_path)
    def mutate(rid, fn):
        draft = copy.deepcopy(state)
        fn(draft)
        state.clear(); state.update(draft)
        return copy.deepcopy(state)
    monkeypatch.setattr(store, 'mutate', mutate)
    return state, tmp_path


def test_acceptance_discloses_real_delegation_and_first_wave_count_scope(env):
    state, root = env
    result, path = acceptance.export('run', destination=root/'original')
    text = '\n'.join(p.text for p in Document(path/'六平台实测总报告.docx').paragraphs)
    assert result['wave'] == 1 and result['count_scope'] == 'canonical_current_and_historical_records'
    assert '用户明确授权代理选品' in text and '这不是用户人工确认' in text
    assert '第一波和第二波之间保留人工选品确认。未经确认' not in text
    assert '第二波另见' in text


def test_incomplete_delegation_is_not_invented_as_human_confirmation():
    assert '须核对' in acceptance.selection_execution_note({'settings': {'selection_mode': 'delegated'}})
    assert '默认任务' in acceptance.selection_execution_note({})


def test_acceptance_exports_one_human_comment_workbook_with_parent_and_reply_fields(env):
    state, root = env
    bundle = {
        'products': [], 'sources': [],
        'videos': [{'id': 'BV-1', 'platform': 'bilibili', 'title': '文创使用实测',
                    'source_url': 'https://www.bilibili.com/video/BV-1', 'historical': False, 'synthetic': False}],
        'comments': [
            {'id': 'root-1', 'native_comment_id': 'root-1', 'evidence_id': 'e1', 'platform': 'bilibili',
             'product_id': 'BV-1', 'source_url': 'https://www.bilibili.com/video/BV-1', 'published_at': '2026-11-10',
             'original_text': '一级评论', 'original_text_raw': '一级评论', 'comment_level': 1, 'parent_comment_id': None,
             'collected_at': '2026-11-10T10:00:00Z', 'synthetic': False, 'historical': False},
            {'id': 'reply-1', 'native_comment_id': 'reply-1', 'evidence_id': 'e2', 'platform': 'bilibili',
             'product_id': 'BV-1', 'source_url': 'https://www.bilibili.com/video/BV-1', 'published_at': '2026-11-10',
             'original_text': '楼中楼回复', 'original_text_raw': '楼中楼回复', 'comment_level': 2, 'parent_comment_id': 'root-1',
             'collected_at': '2026-11-10T10:00:00Z', 'synthetic': False, 'historical': False},
        ],
    }
    (root / 'bundle_w1.json').write_text(json.dumps(bundle, ensure_ascii=False), encoding='utf-8')
    result, directory = acceptance.export('run', destination=root / 'human-output')
    sheet = load_workbook(directory / '评论明细.xlsx', read_only=True).active
    values = list(sheet.iter_rows(values_only=True))
    headers = values[0]
    row = dict(zip(headers, values[2]))
    assert row['平台'] == 'B站'
    assert row['视频/帖子'] == '文创使用实测'
    assert row['来源链接'] == 'https://www.bilibili.com/video/BV-1'
    assert row['评论时间'] == '2026-11-10'
    assert row['评论'] == '楼中楼回复'
    assert row['评论层级'] == 2 and row['回复对象编号'] == 'root-1'
    assert result['actual_unique_total'] == 2


def register_old(state, root):
    result, path = acceptance.export('run', destination=root/'original')
    state['results']['acceptance'] = {key: result[key] for key in ('target_total', 'actual_unique_total', 'all_platforms_passed', 'platforms')}
    p = path/'六平台实测总报告.docx'
    state['artifacts'] = [{'id': 'old', 'stage': 'acceptance', 'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}]
    return p


def test_refresh_keeps_old_bytes_inputs_analysis_and_stats(env):
    state, root = env
    old = register_old(state, root); old_bytes = old.read_bytes(); before = copy.deepcopy(state)
    result = acceptance_refresh.refresh_acceptance('run', '按本任务实际授权更新台账说明')
    assert old.read_bytes() == old_bytes
    assert state['results'] == before['results'] and state['settings'] == before['settings']
    assert state['selected'] == before['selected'] and state['status'] == before['status']
    assert all('acceptance_refresh_' in a['path'] for a in state['artifacts'])
    assert result['refresh']['analysis_and_counts_unchanged']
    baseline = json.loads(open(result['refresh']['baseline_path'], encoding='utf-8').read())
    assert baseline['previous_artifacts'] == before['artifacts']


@pytest.mark.parametrize('changes', [{'status': 'running'}, {'synthetic': True}, {'agent_dispatch': {'status': 'unknown'}},
                                    {'execution_owner': {'state': 'running'}}])
def test_refresh_rejects_active_unreconciled_or_synthetic_state(env, changes):
    state, root = env
    register_old(state, root); state.update(changes)
    with pytest.raises(ValueError):
        acceptance_refresh.refresh_acceptance('run', '按本任务实际授权更新台账说明')


def test_refresh_does_not_publish_changed_inputs_or_state(env, monkeypatch):
    state, root = env
    register_old(state, root); before = copy.deepcopy(state)
    original = acceptance.export
    def concurrent(*args, **kwargs):
        value = original(*args, **kwargs)
        (root/'bundle_w1.json').write_text('{"comments": [1]}', encoding='utf-8')
        return value
    monkeypatch.setattr(acceptance, 'export', concurrent)
    with pytest.raises(ValueError, match='期间变化'):
        acceptance_refresh.refresh_acceptance('run', '按本任务实际授权更新台账说明')
    assert state == before
