"""Report-only refresh tests use an isolated in-memory registry and temp files."""
import copy
import hashlib
import json
import uuid
from pathlib import Path

import pytest

from mvp.pipeline import report_refresh as refresh
from mvp.pipeline.reports import generate_report


class MemoryStore:
    def __init__(self, root, state):
        self.root, self.state = root, copy.deepcopy(state)
        self.before_mutate = None
        self.mutation_count = 0

    def get(self, run_id):
        assert run_id == self.state['id']
        return copy.deepcopy(self.state)

    def run_dir(self, run_id):
        assert run_id == self.state['id']
        return self.root

    def utcnow(self):
        return '2026-11-10T01:00:00+00:00'

    def event(self, state, message, **context):
        state['events'].append({'message': message, **context})

    def mutate(self, run_id, fn):
        if self.before_mutate:
            self.before_mutate(self.state)
        candidate = copy.deepcopy(self.state)
        fn(candidate)
        self.state = candidate
        self.mutation_count += 1
        return copy.deepcopy(candidate)


@pytest.fixture
def registered(monkeypatch, tmp_path):
    run_id = str(uuid.uuid4())
    root = tmp_path / run_id
    root.mkdir()
    (root / 'history').mkdir()
    payloads = {'wave1': {'ranking': [{'category': '毛绒玩偶', 'hot_score': 75.43,
                                     'potential_score': 79.525}],
                          'weights': {'unchanged': 1}, 'recommendation': {'requires_confirmation': True}},
                'survey': {'sample_size': 407, 'premium_semantics': '溢价而非售价'}}
    state = {'id': run_id, 'status': 'completed_with_gaps', 'selected': '毛绒玩偶',
             'settings': {'selection_mode': 'delegated', 'selection_authorization': '用户本次授权'},
             'selection_decision': {'actor': 'delegated_agent', 'selected': '毛绒玩偶'},
             'execution_owner': {'state': 'released'}, 'events': [],
             'stages': [{'key': key, 'status': 'completed', 'title': key + ' title'} for key in payloads],
             'inputs': [{'id': 'immutable-input'}], 'results': copy.deepcopy(payloads), 'artifacts': []}
    for key, payload in payloads.items():
        snapshot_id = uuid.uuid4().hex
        history = {'stage': key, 'snapshot_id': snapshot_id, 'payload': payload, 'rows': None}
        (root / 'history' / f'{key}_{snapshot_id}.json').write_text(json.dumps(history), encoding='utf-8')
        generated = generate_report(root / 'artifacts', key, key + ' original title', payload)
        for item in generated:
            item['snapshot_id'] = snapshot_id
        state['artifacts'].extend(generated)
    backend = MemoryStore(root, state)
    monkeypatch.setattr(refresh, 'store', backend)
    return backend, payloads


def hashes(paths):
    return {str(path): hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in paths}


def test_refresh_uses_registered_snapshot_and_atomically_publishes_new_files(registered):
    backend, payloads = registered
    before = copy.deepcopy(backend.state)
    sources = list(backend.root.glob('history/*.json'))
    old_paths = [a['path'] for a in before['artifacts']]
    original_hashes = hashes(sources + old_paths)
    # A newer unregistered snapshot/file must never become analysis input.
    (backend.root / 'history' / f'wave1_{uuid.uuid4().hex}.json').write_text('{"poison":true}', encoding='utf-8')
    (backend.root / 'artifacts' / 'wave1_unregistered.json').write_text('{"score":999}', encoding='utf-8')
    result = refresh.refresh_reports(before['id'])
    after, audit = result['run'], result['refresh']
    assert backend.mutation_count == 1
    assert audit['report_format_version'] == refresh.REPORT_FORMAT_VERSION
    for key in ['status', 'selected', 'settings', 'selection_decision', 'stages', 'inputs', 'results', 'execution_owner']:
        assert after[key] == before[key]
    assert hashes(sources + old_paths) == original_hashes
    assert len(after['report_history']) == 2 and len(after['report_refresh_history']) == 1
    assert after['events'][-1]['report_refresh_id'] == audit['id']
    assert {a['snapshot_id'] for a in after['artifacts']} == {a['snapshot_id'] for a in before['artifacts']}
    for item in after['artifacts']:
        assert Path(item['path']).parent.name == 'report_refresh_' + audit['id']
        assert hashes([item['path']])[item['path']] == item['sha256']
        if item['name'].endswith('.json'):
            document = json.loads(Path(item['path']).read_text('utf-8'))
            assert document['payload'] == payloads[item['stage']]
            assert document['execution_context']['selection_mode'] == 'delegated'


@pytest.mark.parametrize('status', ['running', 'waiting_selection', 'failed', 'cancelled', 'created'])
def test_refresh_rejects_runs_that_are_not_completed(registered, status):
    backend, _ = registered
    backend.state['status'] = status
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError, match='已完成'):
        refresh.refresh_reports(before['id'])
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize('active', ['owner', 'stage'])
def test_refresh_rejects_any_active_executor_or_stage(registered, active):
    backend, _ = registered
    if active == 'owner':
        backend.state['execution_owner']['state'] = 'running'
    else:
        backend.state['stages'][0]['status'] = 'running'
    with pytest.raises(ValueError):
        refresh.refresh_reports(backend.state['id'])
    assert backend.mutation_count == 0


@pytest.mark.parametrize('damage', ['missing_snapshot', 'wrong_snapshot_stage', 'bad_artifact_hash', 'pending_stage', 'missing_stage'])
def test_refresh_validates_registered_inputs_before_generating(registered, damage):
    backend, _ = registered
    first = backend.state['artifacts'][0]
    path = backend.root / 'history' / f"{first['stage']}_{first['snapshot_id']}.json"
    stages = ['wave1']
    if damage == 'missing_snapshot':
        path.unlink()
    elif damage == 'wrong_snapshot_stage':
        data = json.loads(path.read_text('utf-8')); data['stage'] = 'other'
        path.write_text(json.dumps(data), encoding='utf-8')
    elif damage == 'bad_artifact_hash':
        first['sha256'] = '0' * 64
    elif damage == 'pending_stage':
        backend.state['stages'][0]['status'] = 'pending'
    else:
        stages = ['not_registered']
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError):
        refresh.refresh_reports(backend.state['id'], stages)
    assert backend.state == before and backend.mutation_count == 0
    assert not list((backend.root / 'artifacts').glob('report_refresh_*'))


def test_partial_generation_failure_never_replaces_old_registry(registered, monkeypatch):
    backend, _ = registered
    before = copy.deepcopy(backend.state)
    original = refresh.generate_report
    calls = []
    def fail_second(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 2:
            raise RuntimeError('conversion failed')
        return original(*args, **kwargs)
    monkeypatch.setattr(refresh, 'generate_report', fail_second)
    with pytest.raises(RuntimeError, match='conversion failed'):
        refresh.refresh_reports(before['id'])
    assert calls == ['wave1', 'survey'] and backend.mutation_count == 0
    assert backend.state == before
    assert all(hashes([a['path']])[a['path']] == a['sha256'] for a in before['artifacts'])


def test_refresh_rechecks_workflow_inside_atomic_publish(registered):
    backend, _ = registered
    artifacts = copy.deepcopy(backend.state['artifacts'])
    backend.before_mutate = lambda state: state.update(status='running')
    with pytest.raises(ValueError, match='已完成'):
        refresh.refresh_reports(backend.state['id'], ['survey'])
    assert backend.state['artifacts'] == artifacts and backend.mutation_count == 0


def test_refresh_allows_registered_auxiliary_report_only_after_run_completion(registered):
    backend, _ = registered
    backend.state['stages'] = [stage for stage in backend.state['stages'] if stage['key'] != 'survey']
    result = refresh.refresh_reports(backend.state['id'], ['survey'])
    assert result['refresh']['reports'][0]['completion_basis'] == 'completed_run_registered_auxiliary_snapshot'
    assert result['run']['stages'] == backend.state['stages']


def test_default_refresh_preserves_real_acceptance_export_registry_without_snapshot(registered):
    backend, _ = registered
    # Match the live run's per-platform derived acceptance registry structure.
    directory = backend.root / 'artifacts' / 'acceptance'
    directory.mkdir()
    acceptance = []
    for filename, media in [('B站_全部评论.csv', 'text/csv'), ('实际验收结果.json', 'application/json')]:
        path = directory / filename
        path.write_text('derived platform export', encoding='utf-8')
        acceptance.append({'id': 'acceptance-' + uuid.uuid4().hex[:20], 'stage': 'acceptance',
                           'name': filename, 'path': str(path), 'media_type': media,
                           'sha256': hashes([path])[str(path)], 'synthetic': False,
                           'created_at': backend.utcnow()})
    backend.state['artifacts'].extend(acceptance)
    result = refresh.refresh_reports(backend.state['id'])
    assert result['refresh']['stages'] == ['wave1', 'survey']
    assert result['refresh']['excluded_derived_stages'] == [
        {'stage': 'acceptance', 'reason': 'derived_export_without_report_snapshot'}]
    assert [a for a in result['run']['artifacts'] if a['stage'] == 'acceptance'] == acceptance
    with pytest.raises(ValueError, match='快照'):
        refresh.refresh_reports(backend.state['id'], ['acceptance'])


def test_acceptance_with_registered_result_is_refreshed_as_html_and_raw_only(registered):
    backend, _ = registered
    backend.state['results']['acceptance'] = {'actual_unique_total': 12, 'target_total': 20,
                                               'all_platforms_passed': False, 'platforms': []}
    result = refresh.refresh_reports(backend.state['id'], ['acceptance'])
    stage = [item for item in result['run']['artifacts'] if item['stage'] == 'acceptance']
    assert any(item['media_type'] == 'text/html' for item in stage)
    assert not any(item['media_type'].endswith('wordprocessingml.document') for item in stage)
    assert result['run']['results']['acceptance'] == backend.state['results']['acceptance']


def test_default_refresh_does_not_silently_skip_normal_reports_missing_snapshot(registered):
    backend, _ = registered
    for artifact in backend.state['artifacts']:
        if artifact['stage'] == 'survey':
            artifact.pop('snapshot_id')
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError, match='快照'):
        refresh.refresh_reports(before['id'])
    assert backend.state == before and backend.mutation_count == 0


def test_refresh_can_materialize_missing_completed_scope_as_raw_operation_record(registered):
    backend, _ = registered
    backend.state['stages'].append({'key': 'scope', 'title': '确认研究品类与范围', 'status': 'completed'})
    backend.state['category_scope'] = {'status': 'confirmed', 'original_request': '文创',
        'category': '文物文创', 'description': '全国博物馆及文物衍生品', 'geography': '全国',
        'exclusions': ['普通非遗商品'], 'confirmed_by': 'user', 'confirmed_at': '2026-11-10T00:00:00Z'}
    before_results = copy.deepcopy(backend.state['results'])
    result = refresh.refresh_reports(backend.state['id'], ['scope'])
    stage_words = [item for item in result['run']['artifacts'] if item.get('stage') == 'scope'
                   and item.get('raw_evidence') is True]
    assert len(stage_words) == 1
    assert result['run']['results'] == before_results
    assert result['refresh']['reports'][0]['presentation_snapshot_generated'] is True
    assert Path(stage_words[0]['path']).is_file()


@pytest.fixture
def paused(registered):
    backend, payloads = registered
    backend.state.update(status='waiting_product_confirmation', selected=None,
                         decision=None, selection_decision=None,
                         execution_owner={'state': 'released', 'pid': 12345, 'instance_id': 'exited-worker'},
                         agent_dispatch={'status': 'completed'})
    backend.state['settings'] = {'selection_mode': 'manual'}
    backend.state['stages'].extend([
        {'key': 'collection_wave1', 'status': 'completed', 'title': '第一波采集'},
        {'key': 'cleaning_wave1', 'status': 'completed', 'title': '第一波清洗'},
        {'key': 'selection', 'status': 'waiting', 'title': '等待选品'}])
    backend.owner_status = 'dead'
    backend.owner_checks = []
    def owner_status(owner):
        backend.owner_checks.append(copy.deepcopy(owner))
        return backend.owner_status
    backend.execution_owner_status = owner_status
    return backend, payloads


def _register_auxiliary(backend, key):
    payload = {'raw_input_note': 'fixture only'}
    snapshot_id = uuid.uuid4().hex
    (backend.root / 'history' / f'{key}_{snapshot_id}.json').write_text(
        json.dumps({'stage': key, 'snapshot_id': snapshot_id, 'payload': payload, 'rows': None}), 'utf-8')
    generated = generate_report(backend.root / 'artifacts', key, key + ' fixture', payload)
    for artifact in generated:
        artifact['snapshot_id'] = snapshot_id
    backend.state['artifacts'].extend(generated)


def test_paused_refresh_requires_explicit_opt_in_and_nonempty_stage_list(paused):
    backend, _ = paused
    before = copy.deepcopy(backend.state)
    for kwargs in ({}, {'stages': ['survey']}, {'allow_paused': True},
                   {'allow_paused': True, 'stages': []}):
        with pytest.raises(ValueError):
            refresh.refresh_reports(before['id'], **kwargs)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize('status', ['alive', 'unknown', 'remote'])
def test_paused_refresh_requires_confirmed_dead_owner_process(paused, status):
    backend, _ = paused
    backend.owner_status = status
    with pytest.raises(ValueError, match='进程已确认退出'):
        refresh.refresh_reports(backend.state['id'], ['survey'], allow_paused=True)
    assert backend.owner_checks and backend.mutation_count == 0


@pytest.mark.parametrize('owner', [None, {}, {'state': 'running'}, {'state': 'dead_recovered'}])
def test_paused_refresh_requires_explicit_released_execution_owner(paused, owner):
    backend, _ = paused
    backend.state['execution_owner'] = owner
    with pytest.raises(ValueError, match='已释放'):
        refresh.refresh_reports(backend.state['id'], ['survey'], allow_paused=True)
    assert backend.mutation_count == 0


@pytest.mark.parametrize('dispatch', [
    {'status': 'pending'}, {'status': 'queued'}, {'status': 'running'}, {'status': 'unknown'},
    {'status': 'completed', 'requires_reconciliation': True}])
def test_paused_refresh_rejects_active_or_uncertain_dispatch(paused, dispatch):
    backend, _ = paused
    backend.state['agent_dispatch'] = dispatch
    with pytest.raises(ValueError, match='内部调度'):
        refresh.refresh_reports(backend.state['id'], ['survey'], allow_paused=True)
    assert backend.mutation_count == 0


@pytest.mark.parametrize('stage_status', ['pending', 'waiting', 'running', 'failed'])
def test_paused_refresh_never_publishes_unfinished_stage(paused, stage_status):
    backend, _ = paused
    next(stage for stage in backend.state['stages'] if stage['key'] == 'survey')['status'] = stage_status
    with pytest.raises(ValueError):
        refresh.refresh_reports(backend.state['id'], ['survey'], allow_paused=True)
    assert backend.mutation_count == 0


@pytest.mark.parametrize('key,parent', [
    ('videos_wave1', 'collection_wave1'), ('product_form_discovery', 'collection_wave1'),
    ('taxonomy_wave1', 'collection_wave1'), ('expectations_wave1', 'cleaning_wave1'),
    ('products_cleaning_wave1', 'cleaning_wave1')])
def test_paused_refresh_supports_only_explicit_auxiliary_parent_mapping(paused, key, parent):
    backend, _ = paused
    _register_auxiliary(backend, key)
    before = copy.deepcopy(backend.state)
    result = refresh.refresh_reports(backend.state['id'], [key], allow_paused=True)
    assert result['refresh']['reports'][0]['completion_basis'] == 'completed_parent_stage:' + parent
    for field in ('status', 'selected', 'settings', 'decision', 'selection_decision', 'stages', 'inputs',
                  'results', 'execution_owner', 'agent_dispatch'):
        assert result['run'][field] == before[field]
    assert len(backend.owner_checks) == 2


@pytest.mark.parametrize('key', ['selection', 'unknown_auxiliary', 'videos_wave2', 'acceptance'])
def test_paused_refresh_rejects_selection_and_unmapped_auxiliary(paused, key):
    backend, _ = paused
    _register_auxiliary(backend, key)
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError):
        refresh.refresh_reports(backend.state['id'], [key], allow_paused=True)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize('parent_status', ['pending', 'waiting', 'failed'])
@pytest.mark.parametrize('key,parent', [('videos_wave1', 'collection_wave1'),
                                       ('products_cleaning_wave1', 'cleaning_wave1')])
def test_paused_auxiliary_requires_completed_parent(paused, parent_status, key, parent):
    backend, _ = paused
    _register_auxiliary(backend, key)
    next(stage for stage in backend.state['stages'] if stage['key'] == parent)['status'] = parent_status
    with pytest.raises(ValueError, match='支持节点'):
        refresh.refresh_reports(backend.state['id'], [key], allow_paused=True)
    assert backend.mutation_count == 0


def test_paused_auxiliary_with_real_node_uses_its_status_over_parent(paused):
    backend, _ = paused
    _register_auxiliary(backend, 'expectations_wave1')
    backend.state['stages'].append({'key': 'expectations_wave1', 'status': 'waiting', 'title': '消费者期望'})
    with pytest.raises(ValueError, match='尚未完成'):
        refresh.refresh_reports(backend.state['id'], ['expectations_wave1'], allow_paused=True)
    backend.state['stages'][-1]['status'] = 'completed'
    result = refresh.refresh_reports(backend.state['id'], ['expectations_wave1'], allow_paused=True)
    assert result['refresh']['reports'][0]['completion_basis'] == 'completed_stage'


@pytest.mark.parametrize('race', ['owner_alive', 'owner_running', 'dispatch_queued', 'stage_waiting',
    'selection_changed', 'input_changed', 'status_completed', 'analysis_changed', 'registry_changed'])
def test_paused_refresh_rechecks_every_authorization_at_publish(paused, race):
    backend, _ = paused
    before_artifacts = copy.deepcopy(backend.state['artifacts'])
    def race_change(state):
        if race == 'owner_alive':
            backend.owner_status = 'alive'
        elif race == 'owner_running':
            state['execution_owner']['state'] = 'running'
        elif race == 'dispatch_queued':
            state['agent_dispatch']['status'] = 'queued'
        elif race == 'stage_waiting':
            next(stage for stage in state['stages'] if stage['key'] == 'survey')['status'] = 'waiting'
        elif race == 'selection_changed':
            state['selected'] = '用户刚刚选定的产品'
        elif race == 'input_changed':
            state['inputs'].append({'id': 'new-source'})
        elif race == 'status_completed':
            state['status'] = 'completed'
        elif race == 'analysis_changed':
            state['results']['survey']['sample_size'] = 999
        else:
            next(item for item in state['artifacts'] if item['stage'] == 'survey')['snapshot_id'] = uuid.uuid4().hex
    backend.before_mutate = race_change
    with pytest.raises(ValueError):
        refresh.refresh_reports(backend.state['id'], ['survey'], allow_paused=True)
    assert backend.mutation_count == 0
    if race != 'registry_changed':
        assert backend.state['artifacts'] == before_artifacts


def test_paused_refresh_changes_only_requested_reports_and_preserves_workflow(paused):
    backend, _ = paused
    _register_auxiliary(backend, 'selection')
    nonraw = backend.root / 'artifacts' / 'old_selection.docx'
    nonraw.write_bytes(b'old selection narrative')
    backend.state['artifacts'].append({'id': 'old-selection-word', 'stage': 'selection',
        'path': str(nonraw), 'media_type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'sha256': hashes([nonraw])[str(nonraw)]})
    before = copy.deepcopy(backend.state)
    paths = list(backend.root.glob('history/*.json')) + [item['path'] for item in before['artifacts']]
    original_hashes = hashes(paths)
    result = refresh.refresh_reports(backend.state['id'], ['survey'], allow_paused=True)
    for field in ('status', 'selected', 'settings', 'decision', 'selection_decision', 'stages', 'inputs',
                  'results', 'execution_owner', 'agent_dispatch'):
        assert result['run'][field] == before[field]
    assert [a for a in result['run']['artifacts'] if a['stage'] != 'survey'] == [
        a for a in before['artifacts'] if a['stage'] != 'survey']
    assert hashes(paths) == original_hashes
    assert len(backend.owner_checks) == 2
