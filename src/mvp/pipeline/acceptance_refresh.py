"""Refresh a finished run's derived acceptance export without re-analysis."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import uuid

from . import acceptance, store
from .report_refresh import _assert_idle_completed


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _guard(state):
    _assert_idle_completed(state)
    dispatch = state.get('agent_dispatch') or {}
    if dispatch.get('status') in {'queued', 'running', 'unknown'} or dispatch.get('requires_reconciliation'):
        raise ValueError('调度仍在执行或待核对，不能刷新验收台账')
    if state.get('mode') != 'live' or state.get('synthetic') is not False:
        raise ValueError('实采验收刷新只接受已完成的真实任务')


def refresh_acceptance(run_id: str, reason: str) -> dict:
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 1500:
        raise ValueError('刷新验收台账必须记录明确原因')
    before = store.get(run_id)
    _guard(before)
    target = (before.get('settings') or {}).get('target_comments_per_platform')
    if type(target) is not int or target < 1:
        raise ValueError('任务没有明确的评论采集目标')
    root = store.run_dir(run_id).resolve()
    old = [copy.deepcopy(a) for a in before.get('artifacts', []) if a.get('stage') == 'acceptance']
    if not old:
        raise ValueError('没有已登记的原验收台账')
    for item in old:
        path = Path(item['path']).resolve()
        if not path.is_relative_to(root) or not path.is_file() or _digest(path) != item.get('sha256'):
            raise ValueError('原验收台账完整性校验失败')
    inputs = []
    for name in ('bundle_w1.json', 'cleaning_w1.json'):
        path = root / name
        if not path.is_file():
            raise ValueError('验收输入尚未完整保存')
        inputs.append({'path': str(path), 'sha256': _digest(path)})
    refresh_id = uuid.uuid4().hex
    baseline = root / 'history' / ('acceptance_refresh_' + refresh_id + '.json')
    store.write_json(baseline, {'run_id': run_id, 'previous_artifacts': old,
                              'previous_acceptance': before.get('results', {}).get('acceptance'), 'inputs': inputs})
    directory = root / 'artifacts' / ('acceptance_refresh_' + refresh_id)
    result, directory = acceptance.export(run_id, target=target, destination=directory)
    summary = {key: result[key] for key in ('target_total', 'actual_unique_total', 'all_platforms_passed', 'platforms')}
    if summary != before.get('results', {}).get('acceptance'):
        raise ValueError('验收数据已变化；格式刷新不能改写采集统计')
    media = {'.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
             '.csv': 'text/csv', '.json': 'application/json', '.html': 'text/html'}
    artifacts = [{'id': 'acceptance-' + hashlib.sha256(p.name.encode()).hexdigest()[:20],
                  'stage': 'acceptance', 'name': p.name, 'path': str(p.resolve()), 'media_type': media[p.suffix],
                  'sha256': _digest(p), 'synthetic': False, 'created_at': store.utcnow(),
                  'acceptance_refresh_id': refresh_id}
                 for p in directory.iterdir() if p.is_file() and p.suffix in media]
    audit = {'id': refresh_id, 'reason': reason.strip(), 'created_at': store.utcnow(),
             'baseline_path': str(baseline), 'baseline_sha256': _digest(baseline),
             'previous_artifacts': old, 'inputs': inputs, 'analysis_and_counts_unchanged': True}

    def publish(current):
        _guard(current)
        if current != before or any(_digest(item['path']) != item['sha256'] for item in inputs):
            raise ValueError('任务或验收输入在刷新期间变化，未发布新台账')
        current['artifacts'] = [a for a in current['artifacts'] if a.get('stage') != 'acceptance'] + artifacts
        current.setdefault('acceptance_report_refresh_history', []).append(audit)
        store.event(current, '按实际执行授权刷新第一波验收台账；分析与采集统计未改变', stage='acceptance')
    state = store.mutate(run_id, publish)
    return {'run': state, 'refresh': audit}
