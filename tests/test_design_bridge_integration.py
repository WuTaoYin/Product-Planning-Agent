"""Research snapshots, human inputs, and source-only design brief exports."""
import copy
import io
from pathlib import Path

from docx import Document

from test_pipeline_api import api_env, create
from mvp.pipeline import engine, store
from mvp.pipeline.design_handoff import build_design_brief
from mvp.pipeline.reports import generate_report


def test_real_snapshot_shapes_support_design_projection_without_rewriting_research(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    rid = run['id']
    wave1 = {'ranking': [{'category': '帆布包', 'evidence_ids': ['p-1']}], 'recommendation': {}}
    wave2 = {'selected': '帆布包', 'pain_ranking': [{'pain': '挂扣松脱', 'count': 1, 'evidence_ids': ['c-1']}],
             'concept': {'name': '原产品概念'}, 'evidence': ['c-1']}
    cleaning = {'summary': {'retained_count': 1}, 'rows': [
        {'id': 'c-1', 'evidence_id': 'c-1', 'platform': 'bilibili', 'original_text': '挂扣容易松脱', 'keep': True}]}
    def complete(s):
        s['status'] = 'completed_with_gaps'
        s['selected'] = '帆布包'
        s['design_direction'] = {'culture_ip': '几何图案', 'product': '旅行收纳袋', 'style': '现代简约'}
        s['results'] = {'wave1': wave1, 'wave2': wave2, 'cleaning': cleaning['summary']}
        for node in s['stages']:
            node['status'] = 'completed' if node['key'] in s['results'] else 'pending'
    store.mutate(rid, complete)
    for key, payload in [('wave1', wave1), ('wave2', wave2), ('cleaning', cleaning)]:
        engine._report(rid, key, key, payload, rows=payload.get('rows'))
    brief = build_design_brief(store.get(rid))
    planning = {'selected': '帆布包', 'wave1': wave1, 'wave2': wave2,
                'validation': {'prototype': '未执行'}, 'design_brief': brief}
    engine._report(rid, 'planning', '设计衔接企划', planning)
    def finish_planning(s):
        s['results']['planning'] = {**planning['validation'], 'design_brief': brief}
        next(n for n in s['stages'] if n['key'] == 'planning')['status'] = 'completed'
    store.mutate(rid, finish_planning)
    before = copy.deepcopy(store.get(rid))
    response = client.get(f'/api/v1/research/runs/{rid}/design-brief')
    assert response.status_code == 200, response.text
    result = response.json()['design_brief']
    assert store.get(rid) == before
    assert result['direction']['product'] == '旅行收纳袋'
    assert 'creator_path' not in result
    assert result['evidence_mapping'][0]['evidence_ids'] == ['c-1']
    assert '2.2' in result['evidence_mapping'][0]['target_steps']
    assert len(result['revision']) == 64
    comments = next(row for row in result['research_inputs'] if row['source_stage'] == 'cleaning')
    assert comments['observations']['retained_count'] == 1
    assert comments['source_snapshot']['snapshot_id']
    assert result['conflicts'][0]['type'] == 'selected_product_differs'


def test_engine_planning_handoff_reads_full_cleaning_snapshot_when_state_only_has_summary(api_env, monkeypatch):
    """Exercise the real _clean->_report->planning path with offline providers."""
    from mvp.pipeline import analysis, collectors
    client, pid, _ = api_env
    run = create(client, pid, mode='backtest', settings={
        'use_llm': False, 'analysis_provider': 'legacy', 'selection_mode': 'delegated',
        'selection_authorization': '隔离回测授权自动选择单品并跑两波',
        'survey_enabled': False, 'survey_enabled_wave2': False,
    })
    rid = run['id']
    bundle = {
        'products': [{'id': 'p1', 'name': '博物馆帆布包', 'category': '帆布包', 'price': 30,
                      'evidence_id': 'p-1', 'synthetic': True}],
        'comments': [{'id': 'c1', 'evidence_id': 'c-1', 'platform': 'bilibili', 'product_id': 'v1',
                      'category': '帆布包', 'text': '挂扣容易松脱', 'original_text': '挂扣容易松脱',
                      'synthetic': True}],
        'videos': [{'id': 'v1', 'platform': 'bilibili', 'summary': '博物馆帆布包挂扣展示',
                    'relevance': 'relevant', 'synthetic': True}],
        'sources': [], 'limitations': [], 'synthetic': True,
    }
    monkeypatch.setattr(collectors, 'collect_bundle', lambda *a, **kw: copy.deepcopy(bundle))
    monkeypatch.setattr(analysis, 'build_brief', lambda *a, **kw: {
        'categories': ['帆布包'], 'keywords': ['博物馆帆布包']})
    monkeypatch.setattr(analysis, 'clean_products', lambda rows, *a, **kw: {
        'rows': [{**row, 'keep': True} for row in rows], 'summary': {'semantic_status': 'completed'}})
    monkeypatch.setattr(analysis, 'clean_comments', lambda rows, **kw: {
        'rows': [{**row, 'keep': True} for row in rows],
        'summary': {'semantic_status': 'completed', 'retained_count': len(rows)}})
    monkeypatch.setattr(engine, '_evidence_stages', lambda *a, **kw: None)
    wave1 = {'ranking': [{'category': '帆布包', 'hot_score': 50, 'potential_score': 40}],
             'recommendation': {'category': '帆布包', 'llm_status': 'completed'}}
    wave2 = {'selected': '帆布包', 'pain_ranking': [{'pain': '挂扣松脱', 'count': 1,
             'evidence_ids': ['c-1']}], 'concept': {'name': '原研究概念'}, 'evidence': ['c-1']}
    monkeypatch.setattr(engine, '_analyze', lambda _rid, wave, *a, **kw: copy.deepcopy(wave1 if wave == 1 else wave2))

    engine.execute(rid)

    current = store.get(rid)
    assert current['status'] == 'completed', current.get('error')
    assert current['results']['cleaning'] == {'semantic_status': 'completed', 'retained_count': 1}
    assert 'rows' not in current['results']['cleaning']
    response = client.get(f'/api/v1/research/runs/{rid}/stages/planning')
    assert response.status_code == 200, response.text
    saved = response.json()['payload']['design_brief']
    material = next(row for row in saved['research_inputs'] if row['source_stage'] == 'cleaning')
    assert material['observations']['retained_count'] == 1
    assert material['observations']['preview'][0]['original_text'] == '挂扣容易松脱'
    cleaning_artifact = next(row for row in current['artifacts']
                             if row['stage'] == 'cleaning' and row['media_type'] == 'application/json')
    assert material['source_snapshot']['snapshot_id'] == cleaning_artifact['snapshot_id']
    assert material['source_snapshot']['sha256'] == cleaning_artifact['sha256']
    assert material['source_snapshot']['artifact_id'] == cleaning_artifact['id']
    assert saved['source_register']
    dynamic = client.get(f'/api/v1/research/runs/{rid}/design-brief')
    assert dynamic.status_code == 200, dynamic.text
    live_material = next(row for row in dynamic.json()['design_brief']['research_inputs']
                         if row['source_stage'] == 'cleaning')
    assert live_material['observations'] == material['observations']
    assert live_material['source_snapshot'] == material['source_snapshot']


def test_user_direction_export_is_actual_input_and_not_model_conclusions(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    rid = run['id']
    before = store.get(rid)
    url = f'/api/v1/research/runs/{rid}/design-brief'
    assert client.get(url + '/raw-word').status_code == 404
    saved = client.post(url, json={'culture_ip': '自选文化原型', 'product': '毛线挂件', 'style': '国潮风'})
    assert saved.status_code == 200, saved.text
    after = store.get(rid)
    assert after['results'] == before['results'] and after['selected'] == before['selected']
    assert after['stages'] == before['stages']
    assert saved.json()['design_brief']['prototype'] is None
    exported = client.get(url + '/raw-word')
    assert exported.status_code == 200
    document = Document(io.BytesIO(exported.content))
    text = '\n'.join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    assert '自选文化原型' in text and 'user_proposed' in text
    assert 'design_requirement' not in text and 'pain_ranking' not in text
    assert client.post(url, json={'culture_ip': ' ', 'product': '挂件', 'style': '风格'}).status_code == 422


def test_planning_html_renders_design_stages_with_escaped_inputs(tmp_path):
    brief = build_design_brief({'category': '文创', 'id': 'test', 'stages': [], 'results': {}})
    brief['direction']['culture_ip'] = '<script>danger()</script>'
    payload = {'wave1': {}, 'wave2': {}, 'design_brief': brief}
    artifacts = generate_report(tmp_path, 'planning', '设计任务书', payload)
    html = Path(next(a['path'] for a in artifacts if a['media_type'] == 'text/html')).read_text('utf-8')
    assert '团队讨论与定稿' in html and '厂家沟通与人工精修' in html
    assert '<script>danger()' not in html
    assert '&lt;script&gt;danger()' in html
    assert not any(a.get('raw_evidence') for a in artifacts)
