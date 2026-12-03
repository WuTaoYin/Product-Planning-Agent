"""Independent screenshot regression through the actual generic VOC HTTP entry.

All state is isolated; GET must never invoke a model or rewrite saved analyses.
"""
import json

import pytest

from _retail_fixture import retail_csv
from fastapi.testclient import TestClient

from mvp import db
from mvp.app import app
from mvp.pipeline import engine
from mvp.services import cleaning, consumer_analysis, llm_client, project, upload


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('MVP_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('MVP_DB_URL', f"sqlite:///{tmp_path / 'acceptance.db'}")
    monkeypatch.setenv('PIPELINE_RUNS_DIR', str(tmp_path / 'runs'))
    monkeypatch.setattr(upload, 'UPLOAD_ROOT', str(tmp_path / 'uploads'))
    monkeypatch.setattr(llm_client, 'check_configured', lambda: False)
    monkeypatch.setattr(llm_client, 'get_llm_config', lambda: {'configured': False, 'provider': None, 'model': None})
    monkeypatch.setattr(llm_client, 'sdk_available', lambda: False)
    def forbidden(*args, **kwargs):
        raise AssertionError('No model call is authorized in the screenshot regression')
    monkeypatch.setattr(llm_client, 'chat_json', forbidden)
    db._engine = None
    db._SessionLocal = None
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client
    engine._running.clear()
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def _uploaded(pid, content, filename='regression.csv'):
    value = upload.upload_dataset(filename, content, 'reviews', source='回归测试文件', project_id=pid)
    previous = db.get_active_project_id()
    try:
        project.set_active_project(pid)
        cleaning.clean_and_validate(value['id'])
    finally:
        db.set_active_project_id(previous)
    return value['id']


def test_synthetic_csv_does_not_treat_business_travel_as_pain(env):
    pid = next(p['id'] for p in db.list_projects() if p['is_demo'])
    raw = retail_csv("reviews.csv")
    did = _uploaded(pid, raw, 'screenshot-source.csv')
    consumer_analysis.analyze_consumer(dataset_id=did, project_id=pid)
    response = env.get('/api/v1/analysis/consumer/voc', params={'project_id': pid})
    assert response.status_code == 200, response.text
    value = response.json()
    assert value['data_source']['project']['id'] == pid
    assert value['data_source']['project']['is_demo'] is True
    voc = value['voc']
    assert voc['review_count'] == 32
    assert voc['logic_version'] == 'enterprise_voc_evidence_v2.2'
    for topic in voc['core_pain_points']:
        records = topic.get('reviews') or []
        assert not any('出差旅行携带方便' in r['text'] for r in records)
        assert topic.get('pain') != '差'
        assert topic['count'] == len({r['evidence_id'] for r in records})
        assert topic['denominator'] == 32
        assert topic['ratio'] == pytest.approx(topic['count'] / 32, abs=.0005)
        for row in records:
            assert row.get('platform') in (None, '', 'unknown')
            assert row['source_row'] >= 2
            assert row['file_name'] == 'screenshot-source.csv'
            assert row['evidence_id'] and row.get('membership_basis')


def test_post_response_provenance_uses_requested_project_not_global_active(env):
    requested = project.create_project('被请求的项目', 'isolated')['id']
    active = project.create_project('另一激活项目', 'isolated')['id']
    project.set_active_project(active)
    did = _uploaded(requested, '评价编号,评分,评价内容\na,2,包装破损，物流体验差\nb,5,出差携带方便\n'.encode('utf-8-sig'))
    response = env.post('/api/v1/analysis/consumer/voc', json={'project_id': requested, 'dataset_id': did})
    assert response.status_code == 200, response.text
    assert response.json()['data_source']['project']['id'] == requested
    assert db.get_active_project_id() == active


def test_cached_model_representatives_are_not_full_population_frequency_or_rewritten(env):
    pid = project.create_project('缓存引用核验', 'isolated')['id']
    did = _uploaded(pid, '评价编号,评分,评价内容\na,2,包装破损，物流体验差\nb,5,出差携带方便\nc,4,包装结实\n'.encode('utf-8-sig'))
    saved = db.add_consumer_analysis(dataset_id=did, project_id=pid, review_count=3,
        requirement_categories='[]', pain_points=json.dumps([
            {'pain': '包装破损', 'evidence': ['[a] 包装破损，物流体验差', '[a] 包装破损，物流体验差']},
            {'pain': '伪造主题', 'evidence': ['[b] 不存在的破损原文']},
        ], ensure_ascii=False),
        scenarios='[]', attribute_sentiments='[]', model_used='historical-model', status='done')
    before = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    first = env.get('/api/v1/analysis/consumer/voc', params={'project_id': pid})
    second = env.get('/api/v1/analysis/consumer/voc', params={'project_id': pid})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    value = first.json()['voc']
    assert value['core_pain_points'] == []
    assert value['semantic_review']['status'] == 'pending_review'
    topic, = value['pending_pain_points']
    assert topic['statistical_unit'] == 'verified_evidence'
    assert topic['count'] == 1
    assert topic['ratio'] is None and topic['denominator'] is None
    assert topic['count_basis'] == 'verified_representative_evidence_only'
    assert topic['reviews'][0]['text'] == '包装破损，物流体验差'
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == before


def test_get_rejects_saved_analysis_whose_source_was_deactivated(env):
    pid = project.create_project('已停用来源', 'isolated')['id']
    did = _uploaded(pid, '评分,评价内容\n2,包装破损\n'.encode('utf-8-sig'))
    consumer_analysis.analyze_consumer(dataset_id=did, project_id=pid)
    before = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    db.set_dataset_active(did, False)
    response = env.get('/api/v1/analysis/consumer/voc', params={'project_id': pid})
    assert response.status_code == 200
    assert response.json()['voc'] is None
    assert '停用' in response.json()['error']
    assert response.json()['data_source']['datasets']['reviews']['count'] == 0
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == before
    assert db.get_dataset(did).is_active is False


def test_get_rejects_historical_cross_project_dataset_link(env):
    owner = project.create_project('来源所有项目', 'isolated')['id']
    requested = project.create_project('错误历史归属', 'isolated')['id']
    did = _uploaded(owner, '评分,评价内容\n2,包装破损\n'.encode('utf-8-sig'))
    db.add_consumer_analysis(dataset_id=did, project_id=requested, review_count=1,
        requirement_categories='[]', pain_points='[]', scenarios='[]',
        attribute_sentiments='[]', model_used='rule_based_fallback', status='done')
    before = db.get_latest_consumer_analysis(project_id=requested).to_dict()
    response = env.get('/api/v1/analysis/consumer/voc', params={'project_id': requested})
    assert response.status_code == 200
    assert response.json()['voc'] is None
    assert '不属于' in response.json()['error']
    assert response.json()['data_source']['project']['id'] == requested
    assert db.get_latest_consumer_analysis(project_id=requested).to_dict() == before
