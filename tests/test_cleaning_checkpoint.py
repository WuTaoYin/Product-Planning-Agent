"""Successful semantic batches survive retries; changed inputs invalidate caches."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from mvp.pipeline.analysis import clean_comments
from mvp.services import llm_client


def answer(prompt):
    return {'rows': [{**{k: r[k] for k in ('id', 'evidence_id')}, 'keep': True, 'reason': '明确产品反馈',
                      'themes': [], 'pain_points': [], 'sentiment': 'neutral', 'confidence': .9, 'severity': 1}
                     for r in json.loads(prompt)['inputs']]}


def test_completed_batches_are_reused_without_recalling_model_and_text_changes_invalidate(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_client, 'check_configured', lambda: True)
    monkeypatch.setattr(llm_client, 'get_llm_config', lambda: {'model': 'fixture-model'})
    calls = []
    def model(system, prompt, **kw):
        calls.append(prompt)
        return answer(prompt)
    monkeypatch.setattr(llm_client, 'chat_json', model)
    rows = [{'id': str(i), 'platform': 'bilibili', 'product_id': 'video', 'text': f'产品建议{i}'} for i in range(49)]
    progress = []
    first = clean_comments(rows, batch_cache_dir=tmp_path, progress=progress.append)
    assert len(calls) == 3 and len(progress) == 3
    assert first['summary']['semantic_completed_count'] == 49
    calls.clear()
    second = clean_comments(rows, batch_cache_dir=tmp_path)
    assert not calls and second['summary']['cache_reused_count'] == 49
    assert second['rows'] == first['rows']
    rows[0]['text'] = '更改后的真实输入必须重新分析'
    changed = clean_comments(rows, batch_cache_dir=tmp_path)
    assert len(calls) == 1 and changed['summary']['cache_reused_count'] == 25


def test_failed_batch_does_not_invalidate_other_successful_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_client, 'check_configured', lambda: True)
    monkeypatch.setattr(llm_client, 'get_llm_config', lambda: {'model': 'fixture-model'})
    def first_model(system, prompt, **kw):
        return {'rows': []} if json.loads(prompt)['inputs'][0]['id'] == '24' else answer(prompt)
    monkeypatch.setattr(llm_client, 'chat_json', first_model)
    rows = [{'id': str(i), 'text': f'产品建议{i}'} for i in range(48)]
    first = clean_comments(rows, batch_cache_dir=tmp_path)
    assert first['summary']['semantic_status'] == 'partial'
    assert first['summary']['semantic_completed_count'] == 24
    calls = []
    monkeypatch.setattr(llm_client, 'chat_json', lambda system, prompt, **kw: calls.append(prompt) or answer(prompt))
    second = clean_comments(rows, batch_cache_dir=tmp_path)
    assert len(calls) == 1 and second['summary']['semantic_status'] == 'completed'
    assert second['summary']['cache_reused_count'] == 24
