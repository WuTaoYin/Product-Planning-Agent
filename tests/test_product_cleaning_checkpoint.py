"""Bounded product-cleaning concurrency preserves per-batch evidence and caches."""
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from mvp.pipeline import analysis
from mvp.services import llm_client


def products(count):
    return [{'id': str(i), 'evidence_id': 'p:' + str(i), 'name': '书签' + str(i),
             'category': '书签', 'price': i + .5, 'sales': i + 1} for i in range(count)]


BRIEF = {'category': '文创', 'categories': ['书签']}


def answer(prompt):
    # Reverse model order so application must join by ID and preserve input order.
    request = json.loads(prompt.split('\n上次输出未通过结构校验。')[0])
    return {'rows': [{'id': row['id'], 'evidence_id': row['evidence_id'], 'relevant': True,
                     'reason': '相关商品', 'suggested_category': '书签',
                     'attribute_consistency': 'insufficient_evidence',
                     'attribute_notes': '未提供详细规格', 'confidence': .9}
                    for row in reversed(request['inputs'])]}


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(llm_client, 'check_configured', lambda: True)
    monkeypatch.setattr(llm_client, 'get_llm_config', lambda: {'model': 'fixture-model'})


def test_cache_enables_three_workers_with_stable_rows_and_measurements(tmp_path, monkeypatch):
    barrier = threading.Barrier(3, timeout=5)
    lock = threading.Lock()
    active = peak = 0
    starts = []
    def model(system, prompt, **kwargs):
        nonlocal active, peak
        offset = int(json.loads(prompt)['inputs'][0]['id'])
        with lock:
            active += 1
            peak = max(peak, active)
            starts.append(offset)
        try:
            if offset < 48:
                barrier.wait()
            time.sleep(.02 if offset == 0 else .005)
            return answer(prompt)
        finally:
            with lock:
                active -= 1
    monkeypatch.setattr(llm_client, 'chat_json', model)
    source = products(64)
    result = analysis.clean_products(source, BRIEF, batch_cache_dir=tmp_path)
    assert peak == 3 and sorted(starts) == [0, 16, 32, 48]
    assert result['semantic_status'] == 'completed'
    assert [r['id'] for r in result['rows']] == [r['id'] for r in source]
    assert [(r['price'], r['sales']) for r in result['rows']] == [(r['price'], r['sales']) for r in source]
    assert len(list(tmp_path.glob('*.json'))) == 4


def test_without_cache_remains_serial(monkeypatch):
    active = peak = 0
    def model(system, prompt, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            time.sleep(.005)
            return answer(prompt)
        finally:
            active -= 1
    monkeypatch.setattr(llm_client, 'chat_json', model)
    assert analysis.clean_products(products(33), BRIEF)['semantic_status'] == 'completed'
    assert peak == 1


def test_cached_batches_resume_and_only_changed_batch_calls_model(tmp_path, monkeypatch):
    calls = []
    def model(system, prompt, **kwargs):
        calls.append(json.loads(prompt)['inputs'][0]['id'])
        return answer(prompt)
    monkeypatch.setattr(llm_client, 'chat_json', model)
    rows = products(33)
    first = analysis.clean_products(rows, BRIEF, batch_cache_dir=tmp_path)
    assert len(calls) == 3
    calls.clear()
    second = analysis.clean_products(rows, BRIEF, batch_cache_dir=tmp_path)
    assert calls == [] and second == first
    rows[0]['name'] = '来源标题更新后的书签'
    third = analysis.clean_products(rows, BRIEF, batch_cache_dir=tmp_path)
    assert calls == ['0'] and third['semantic_status'] == 'completed'


@pytest.mark.parametrize('failure', ['model_error', 'missing_id', 'wrong_evidence'])
def test_failed_batch_stays_pending_and_successful_batches_resume(tmp_path, monkeypatch, failure):
    calls = []
    def first_model(system, prompt, **kwargs):
        data = json.loads(prompt.split('\n上次输出未通过结构校验。')[0])
        offset = data['inputs'][0]['id']
        calls.append(offset)
        result = answer(prompt)
        if offset == '16':
            if failure == 'model_error':
                raise RuntimeError('fixture unavailable')
            if failure == 'missing_id':
                result['rows'].pop()
            else:
                result['rows'][0]['evidence_id'] = 'invented'
        return result
    monkeypatch.setattr(llm_client, 'chat_json', first_model)
    rows = products(33)
    first = analysis.clean_products(rows, BRIEF, batch_cache_dir=tmp_path)
    assert first['semantic_status'] == 'partial'
    assert first['summary']['semantic_completed_count'] == 17
    assert first['summary']['semantic_pending_count'] == 16
    assert first['summary']['errors'][0]['offset'] == 16
    assert len(list(tmp_path.glob('*.json'))) == 2
    assert all(r['analysis_method'] == 'pending' for r in first['rows'][16:32])
    calls.clear()
    monkeypatch.setattr(llm_client, 'chat_json', lambda system, prompt, **kw: calls.append(json.loads(prompt)['inputs'][0]['id']) or answer(prompt))
    resumed = analysis.clean_products(rows, BRIEF, batch_cache_dir=tmp_path)
    assert calls == ['16'] and resumed['semantic_status'] == 'completed'
    assert resumed['summary']['semantic_completed_count'] == 33


def test_worker_checkpoint_cancellation_is_not_converted_to_failed_batch(tmp_path, monkeypatch):
    class StopRequested(Exception):
        pass
    def checkpoint():
        raise StopRequested('cancelled')
    monkeypatch.setattr(llm_client, 'chat_json', lambda *a, **kw: pytest.fail('cancelled batch must not call model'))
    with pytest.raises(StopRequested, match='cancelled'):
        analysis.clean_products(products(64), BRIEF, checkpoint=checkpoint, batch_cache_dir=tmp_path)
    assert list(tmp_path.glob('*.json')) == []


def test_collection_checkpoint_propagates_after_cache_save(tmp_path, monkeypatch):
    class StopRequested(Exception):
        pass
    main_thread = threading.get_ident()
    def checkpoint():
        if threading.get_ident() == main_thread:
            raise StopRequested('cancelled after batch')
    monkeypatch.setattr(llm_client, 'chat_json', lambda system, prompt, **kw: answer(prompt))
    with pytest.raises(StopRequested, match='cancelled after batch'):
        analysis.clean_products(products(16), BRIEF, checkpoint=checkpoint, batch_cache_dir=tmp_path)
    assert len(list(tmp_path.glob('*.json'))) == 1
    monkeypatch.setattr(llm_client, 'chat_json', lambda *a, **kw: pytest.fail('completed cancelled batch should reuse cache'))
    assert analysis.clean_products(products(16), BRIEF, batch_cache_dir=tmp_path)['semantic_status'] == 'completed'
