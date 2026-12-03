"""Deliverables must preserve evidence and never execute untrusted input."""
import copy
import csv
import hashlib
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from mvp.pipeline.reports import generate_report, cloud_specs


def test_analysis_report_keeps_rows_but_has_no_word_fallback(tmp_path):
    raw = '=HYPERLINK("https://evil.example","x")'
    rows = [dict(text=raw, platform='测试平台', evidence_id='ev-1', synthetic=True),
            dict(text='<script>alert(1)</script>中文原文', evidence_id='ev-2', synthetic=True)]
    artifacts = generate_report(tmp_path, 'wave1', '第一波阶段结果',
                                {'mode': 'backtest', 'summary': {'kept': 2}, 'rows': rows}, rows)
    by_type = {a['media_type']: a for a in artifacts}
    snapshot = json.loads(Path(by_type['application/json']['path']).read_text('utf-8'))
    assert snapshot['rows'][0]['text'] == raw
    assert snapshot['synthetic'] is True
    with Path(by_type['text/csv']['path']).open(encoding='utf-8-sig', newline='') as stream:
        exported = list(csv.DictReader(stream))
    assert exported[0]['text'] == "'" + raw
    sheet = load_workbook(by_type['application/vnd.openxmlformats-officedocument.spreadsheetml.sheet']['path']).active
    assert sheet.cell(2, 1).data_type != 'f'
    human = Path(by_type['text/html']['path']).read_text('utf-8')
    assert '<script>alert(1)</script>' not in human
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in human
    assert not any(a['media_type'].endswith('wordprocessingml.document') for a in artifacts)
    assert all(Path(a['path']).is_absolute() and len(a['sha256']) == 64 for a in artifacts)


def test_comment_cleaning_workbook_uses_human_facing_comment_schema(tmp_path):
    artifacts = generate_report(tmp_path, 'cleaning_wave1', '第一波评论清洗报告',
        {'summary': {'input_count': 1}}, rows=[{
            'id': 'reply-1', 'original_id': 'reply-1', 'native_comment_id': 'reply-1', 'evidence_id': 'e-1',
            'platform': 'bilibili', 'parent_title': '文创使用实测', 'source_url': 'https://www.bilibili.com/video/BV1',
            'published_at': '2026-11-10', 'collected_at': '2026-11-10T10:00:00Z', 'product_id': 'BV1',
            'original_text': '收边很牢', 'original_text_raw': '收边很牢', 'comment_level': 2,
            'parent_comment_id': 'root-1', 'keep': True, 'analysis_method': 'llm', 'reason': '相关',
            'themes': ['做工'], 'pain_points': [], 'consumer_expectations': ['保持耐用'], 'sentiment': 'positive'
        }])
    workbook_path = next(Path(item['path']) for item in artifacts if item['media_type'].endswith('spreadsheetml.sheet'))
    sheet = load_workbook(workbook_path, read_only=True).active
    rows = list(sheet.iter_rows(values_only=True))
    headers = rows[0]
    assert headers[:7] == ('平台', '视频/帖子', '来源链接', '评论时间', '评论原文', '评论层级', '回复对象编号')
    assert len(headers) == 17
    row = dict(zip(headers, rows[1]))
    assert row['视频/帖子'] == '文创使用实测' and row['评论原文'] == '收边很牢'
    assert row['评论层级'] == 2 and row['回复对象编号'] == 'root-1'
    assert row['清洗状态'] == '保留' and row['证据编号'] == 'e-1'


def test_word_uses_only_explicit_verified_raw_context_and_excludes_analysis(tmp_path):
    from docx import Document

    source = {'id': 'c-1', 'evidence_id': 'ev-1', 'platform': 'bilibili',
              'published_at': '2025-06-01', 'text': '完整评论原文：包装边角容易压坏',
              'raw': {'message': '平台原字段也保留'}}
    machine = {'keep': True, 'reason': '原文与产品相关', 'severity': 0.8,
               'themes': ['包装保护'], 'cleaned_text': '模型改写，不是原始数据'}
    payload = {'summary': 'AI结论：包装应加强', 'recommendation': '采用加厚礼盒',
               'weights': {'pain': .7, 'sales': .3}, 'ranking': [{'category': '礼盒', 'score': 92}],
               'rows': [{'text': source['text'], **machine}]}
    context = {'sets': [{'phase': 'retained', 'record_type': 'comments', 'records': [source]}],
               'sources': [{'path': 'verified-source.json', 'sha256': 'a' * 64, 'kind': 'bundle'}],
               'counts': {'comments.retained': 1}}

    artifacts = generate_report(tmp_path, 'cleaning_wave1', '第一波评论清洗', payload,
                                rows=payload['rows'], raw_evidence_context=context)
    by_type = {a['media_type']: a for a in artifacts}
    assert {'application/json', 'text/html',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document'} <= set(by_type)
    word = Document(by_type['application/vnd.openxmlformats-officedocument.wordprocessingml.document']['path'])
    word_text = '\n'.join(p.text for p in word.paragraphs) + '\n' + '\n'.join(
        cell.text for table in word.tables for row in table.rows for cell in row.cells)
    assert '完整评论原文：包装边角容易压坏' in word_text
    assert '平台原字段也保留' in word_text
    for analysis in ('AI结论：包装应加强', '采用加厚礼盒', '包装保护', '原文与产品相关',
                     '模型改写，不是原始数据', '0.8', '92'):
        assert analysis not in word_text
    html_text = Path(by_type['text/html']['path']).read_text('utf-8')
    assert 'AI结论：包装应加强' in html_text and '92' in html_text
    assert all(a.get('word_content') == 'raw_source_only' for a in artifacts
               if a['media_type'].endswith('wordprocessingml.document'))


def test_raw_word_cache_reuses_verified_source_volume_across_stage_lineage(tmp_path):
    from docx import Document

    record = {'evidence_id': 'comment-1', 'platform': 'bilibili', 'text': '原评论文本', 'keep': True,
              'cleaned_text': 'AI改写文本', 'reason': '机器判断字段',
              '_raw_evidence_processing': {'sentiment': 'positive'}}
    cache = {}
    first_context = {'sets': [{'phase': 'retained', 'record_type': 'comments', 'records': [record]}],
                     'sources': [{'path': 'verified.json', 'sha256': 'a'*64, 'kind': 'bundle'}],
                     'dependencies': []}
    first = generate_report(tmp_path, 'cleaning_wave1', '第一波清洗', {'summary': {'kept': 1}},
                            raw_evidence_context=first_context, raw_word_cache=cache)
    first_word = next(a for a in first if a.get('raw_evidence') is True and a['media_type'].endswith('wordprocessingml.document'))
    linked_set = {**first_context['sets'][0], 'origin_stage': 'cleaning_wave1', 'wave': 1,
                  'data_scope': 'supporting_raw_inputs'}
    second_context = {**first_context, 'sets': [linked_set]}
    second = generate_report(tmp_path, 'expectations_wave1', '消费者期望', {'summary': {'count': 1}},
                             raw_evidence_context=second_context, raw_word_cache=cache)
    second_word = next(a for a in second if a.get('raw_evidence') is True and a['media_type'].endswith('wordprocessingml.document'))
    assert second_word['path'] == first_word['path']
    assert second_word['reused_raw_word'] is True and second_word['raw_origin_stage'] == 'cleaning_wave1'
    doc = Document(second_word['path'])
    text = '\n'.join(p.text for p in doc.paragraphs) + '\n' + '\n'.join(
        cell.text for table in doc.tables for row in table.rows for cell in row.cells)
    assert '原评论文本' in text and 'AI改写文本' not in text and '机器判断字段' not in text


def _two_raw_sets():
    return {'sets': [
        {'phase': 'raw', 'record_type': 'products', 'records': [
            {'evidence_id': 'p1', 'raw': {'name': '商品原文'}}]},
        {'phase': 'raw', 'record_type': 'comments', 'records': [
            {'evidence_id': 'c1', 'raw': {'text': '评论原文'}}]}],
        'sources': [{'path': 'verified-source.json', 'sha256': 'a' * 64}],
        'dependencies': [{'stage': 'collection_wave1'}]}


def _word_artifacts(items):
    return [a for a in items if a.get('media_type', '').endswith('wordprocessingml.document')]


def test_multi_set_word_export_renders_each_set_once_and_keeps_cache_isolated(tmp_path):
    from mvp.pipeline.raw_evidence_word import FORMAT_VERSION
    from mvp.pipeline.reports import RAW_WORD_CACHE_VERSION

    cache = {}
    context = _two_raw_sets()
    before = copy.deepcopy(context)
    first = _word_artifacts(generate_report(tmp_path, 'collection_wave1', '采集原始资料', {},
        raw_evidence_context=context, raw_word_cache=cache))
    assert len(first) == 2 and len({a['path'] for a in first}) == 2
    assert {(a['record_type'], a['phase'], a['record_count']) for a in first} == {
        ('products', 'raw', 1), ('comments', 'raw', 1)}
    assert sum(a['record_count'] for a in first) == 2
    assert context == before
    assert len(cache) == 2 and all(len(volumes) == 1 for volumes in cache.values())
    for item in first:
        assert item['format_version'] == FORMAT_VERSION
        assert item['raw_word_cache_version'] == RAW_WORD_CACHE_VERSION
        assert item['raw_set_total_records'] == 1
        assert item['raw_evidence_sources'] == context['sources']
        assert item['raw_dependencies'] == context['dependencies']
    comment = next(a for a in first if a['record_type'] == 'comments')
    subset = {**context, 'sets': [{**context['sets'][1], 'origin_stage': 'collection_wave1',
                                 'wave': 1, 'data_scope': 'supporting_raw_inputs'}]}
    second = _word_artifacts(generate_report(tmp_path, 'expectations_wave1', '消费者期望原始输入', {},
        raw_evidence_context=subset, raw_word_cache=cache))
    assert len(second) == 1 and second[0]['path'] == comment['path']
    assert second[0]['record_type'] == 'comments' and second[0]['reused_raw_word'] is True
    assert second[0]['raw_origin_stage'] == 'collection_wave1'


@pytest.mark.parametrize('poison', [
    'mixed_set', 'duplicate_volume', 'old_format', 'missing_cache_version',
    'wrong_phase', 'wrong_type', 'wrong_range', 'wrong_count', 'wrong_total', 'changed_file'])
def test_word_cache_rejects_poisoned_or_obsolete_volumes(tmp_path, poison):
    cache = {}
    context = _two_raw_sets()
    first = _word_artifacts(generate_report(tmp_path, 'collection_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache=cache))
    comment = next(a for a in first if a['record_type'] == 'comments')
    product = next(a for a in first if a['record_type'] == 'products')
    key = comment['raw_set_fingerprint']
    contaminated = copy.deepcopy(cache[key])
    if poison == 'mixed_set':
        contaminated.append(copy.deepcopy(product))
    elif poison == 'duplicate_volume':
        contaminated.append(copy.deepcopy(comment))
    elif poison == 'old_format':
        contaminated[0]['format_version'] = 'raw_evidence_word_v2_source_only'
    elif poison == 'missing_cache_version':
        contaminated[0].pop('raw_word_cache_version')
    elif poison == 'wrong_phase':
        contaminated[0]['phase'] = 'removed'
    elif poison == 'wrong_type':
        contaminated[0]['record_type'] = 'products'
    elif poison == 'wrong_range':
        contaminated[0]['record_range'] = [2, 2]
    elif poison == 'wrong_count':
        contaminated[0]['record_count'] = 2
    elif poison == 'wrong_total':
        contaminated[0]['raw_set_total_records'] = 2
    else:
        Path(comment['path']).write_bytes(b'changed after registration')
    cache[key] = contaminated
    subset = {**context, 'sets': [context['sets'][1]]}
    second = _word_artifacts(generate_report(tmp_path, 'evidence_wave1', '原始输入', {},
        raw_evidence_context=subset, raw_word_cache=cache))
    assert len(second) == 1 and second[0]['record_type'] == 'comments'
    assert second[0]['path'] != comment['path']
    assert not second[0].get('reused_raw_word')
    assert cache[key] == second


def test_word_cache_fingerprint_changes_with_renderer_format(tmp_path, monkeypatch):
    from mvp.pipeline import raw_evidence_word

    cache = {}
    context = _two_raw_sets()
    context['sets'] = [context['sets'][0]]
    first = _word_artifacts(generate_report(tmp_path, 'collection_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache=cache))[0]
    monkeypatch.setattr(raw_evidence_word, 'FORMAT_VERSION', 'raw_evidence_word_future_test')
    second = _word_artifacts(generate_report(tmp_path, 'evidence_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache=cache))[0]
    assert second['raw_set_fingerprint'] != first['raw_set_fingerprint']
    assert second['format_version'] == 'raw_evidence_word_future_test'
    assert second['path'] != first['path'] and not second.get('reused_raw_word')


def test_fresh_worker_cache_seeds_registered_volumes_and_deduplicates_stage_aliases(tmp_path, monkeypatch):
    from mvp.pipeline import raw_evidence_word
    from mvp.pipeline.reports import seed_registered_raw_word_cache

    context = _two_raw_sets()
    first = _word_artifacts(generate_report(tmp_path / 'artifacts', 'collection_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache={}))
    registered = copy.deepcopy(first)
    registered.extend(dict(a, id='another-stage-' + a['id'], stage='wave1') for a in first)
    before = copy.deepcopy(registered)
    fresh_cache = seed_registered_raw_word_cache(registered, tmp_path)
    assert sum(map(len, fresh_cache.values())) == 2
    assert registered == before
    # The fresh process has no in-memory history; the registry is sufficient.
    monkeypatch.setattr(raw_evidence_word, 'make_raw_evidence_documents',
                        lambda *a, **kw: pytest.fail('Verified source volumes must not be reauthored'))
    second = _word_artifacts(generate_report(tmp_path / 'fresh', 'evidence_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache=fresh_cache))
    assert {a['path'] for a in second} == {a['path'] for a in first}
    assert all(a['reused_raw_word'] is True for a in second)


@pytest.mark.parametrize('damage', ['old_format', 'old_cache_version', 'external_path', 'changed_hash',
    'invalid_fingerprint', 'missing_fingerprint', 'nonraw', 'wrong_content', 'wrong_media'])
def test_registered_word_cache_seed_rejects_untrusted_or_obsolete_artifacts(tmp_path, damage):
    from mvp.pipeline.reports import seed_registered_raw_word_cache

    context = _two_raw_sets()
    context['sets'] = [context['sets'][0]]
    original = _word_artifacts(generate_report(tmp_path / 'run' / 'artifacts', 'collection_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache={}))[0]
    item = copy.deepcopy(original)
    if damage == 'old_format':
        item['format_version'] = 'raw_evidence_word_v2_source_only'
    elif damage == 'old_cache_version':
        item['raw_word_cache_version'] = 'old-contract'
    elif damage == 'external_path':
        outside = tmp_path / 'outside.docx'
        outside.write_bytes(Path(item['path']).read_bytes())
        item['path'] = str(outside)
    elif damage == 'changed_hash':
        Path(item['path']).write_bytes(b'file changed after registry commit')
    elif damage == 'invalid_fingerprint':
        item['raw_set_fingerprint'] = 'approximate-source-name'
    elif damage == 'missing_fingerprint':
        item.pop('raw_set_fingerprint')
    elif damage == 'nonraw':
        item['raw_evidence'] = False
    elif damage == 'wrong_content':
        item['word_content'] = 'analysis_summary'
    else:
        item['media_type'] = 'application/json'
    assert seed_registered_raw_word_cache([item], tmp_path / 'run') == {}


@pytest.mark.parametrize('damage', ['mixed_set', 'missing_volume'])
def test_seeded_candidates_still_require_complete_single_set_validation(tmp_path, damage):
    from mvp.pipeline.reports import seed_registered_raw_word_cache

    context = _two_raw_sets()
    if damage == 'missing_volume':
        context['sets'] = [{'phase': 'raw', 'record_type': 'comments', 'records': [
            {'evidence_id': f'c{i}', 'raw': {'text': f'评论原文{i}'}} for i in range(101)]}]
    first = _word_artifacts(generate_report(tmp_path / 'artifacts', 'collection_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache={}))
    if damage == 'mixed_set':
        comments = next(a for a in first if a['record_type'] == 'comments')
        product = next(a for a in first if a['record_type'] == 'products')
        poisoned = [comments, dict(product, raw_set_fingerprint=comments['raw_set_fingerprint'])]
        context['sets'] = [context['sets'][1]]
    else:
        poisoned = first[:1]
    fresh_cache = seed_registered_raw_word_cache(poisoned, tmp_path)
    assert fresh_cache  # Seeding verifies files, not the yet-unknown target plan.
    second = _word_artifacts(generate_report(tmp_path / 'fresh', 'evidence_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache=fresh_cache))
    assert not any(a.get('reused_raw_word') for a in second)
    assert all(Path(a['path']).parent == tmp_path / 'fresh' for a in second)
    assert {a['record_type'] for a in second} == {'comments'}
    assert sum(a['record_count'] for a in second) == (101 if damage == 'missing_volume' else 1)


def test_engine_report_initializes_fresh_cache_from_verified_registry(tmp_path, monkeypatch):
    from mvp.pipeline import engine, raw_evidence_context, raw_evidence_word

    context = _two_raw_sets()
    first = _word_artifacts(generate_report(tmp_path / 'artifacts', 'collection_wave1', '原始输入', {},
        raw_evidence_context=context, raw_word_cache={}))
    state = {'id': 'isolated-resume', 'project_id': 1, 'category': '文创', 'mode': 'existing',
             'synthetic': False, 'status': 'interrupted', 'artifacts': first}
    monkeypatch.setattr(engine, '_RAW_WORD_CACHES', {})
    monkeypatch.setattr(engine, '_check', lambda run_id: copy.deepcopy(state))
    monkeypatch.setattr(engine.store, 'run_dir', lambda run_id: tmp_path)
    def mutate(run_id, fn):
        fn(state)
        return copy.deepcopy(state)
    monkeypatch.setattr(engine.store, 'mutate', mutate)
    monkeypatch.setattr(raw_evidence_context, 'load_raw_evidence_context', lambda *a, **kw: context)
    monkeypatch.setattr(raw_evidence_word, 'make_raw_evidence_documents',
                        lambda *a, **kw: pytest.fail('Fresh resumed engine should reuse registered raw Word'))
    engine._report(state['id'], 'evidence_wave1', '原始输入', {})
    reused = _word_artifacts([a for a in state['artifacts'] if a.get('stage') == 'evidence_wave1'])
    assert len(reused) == 2 and all(a['reused_raw_word'] for a in reused)
    assert {a['path'] for a in reused} == {a['path'] for a in first}


def test_direct_raw_word_regeneration_preserves_registered_same_stage_files(tmp_path):
    context = _two_raw_sets()
    context['sets'] = [context['sets'][1]]
    first = _word_artifacts(generate_report(tmp_path, 'cleaning_wave1', '旧原始输入', {},
        raw_evidence_context=context, raw_word_cache={}))
    first_bytes = {a['path']: Path(a['path']).read_bytes() for a in first}
    # An empty cache models a fresh caller that cannot approve the old cache.
    second = _word_artifacts(generate_report(tmp_path, 'cleaning_wave1', '重新生成的原始输入', {},
        raw_evidence_context=context, raw_word_cache={}))
    assert len(first) == len(second) == 1
    assert first[0]['name'] == second[0]['name']
    assert first[0]['path'] != second[0]['path']
    assert Path(second[0]['path']).is_relative_to(tmp_path)
    assert not second[0].get('reused_raw_word')
    for item in first:
        assert Path(item['path']).read_bytes() == first_bytes[item['path']]
        assert hashlib.sha256(first_bytes[item['path']]).hexdigest() == item['sha256']


def test_engine_fresh_worker_regeneration_keeps_other_stage_registry_and_old_snapshots_valid(tmp_path, monkeypatch):
    from mvp.pipeline import engine, raw_evidence_context

    context = _two_raw_sets()
    context['sets'] = [context['sets'][1]]
    state = {'id': 'isolated-snapshot-resume', 'project_id': 1, 'category': '文创', 'mode': 'existing',
             'synthetic': False, 'status': 'interrupted', 'artifacts': []}
    monkeypatch.setattr(engine, '_RAW_WORD_CACHES', {})
    monkeypatch.setattr(engine, '_check', lambda run_id: copy.deepcopy(state))
    monkeypatch.setattr(engine.store, 'run_dir', lambda run_id: tmp_path)
    def mutate(run_id, fn):
        fn(state)
        return copy.deepcopy(state)
    monkeypatch.setattr(engine.store, 'mutate', mutate)
    monkeypatch.setattr(raw_evidence_context, 'load_raw_evidence_context', lambda *a, **kw: context)

    engine._report(state['id'], 'cleaning_wave1', '旧清洗原始输入', {'marker': 'old'})
    first = copy.deepcopy(state['artifacts'])
    old_bytes = {a['path']: Path(a['path']).read_bytes() for a in first}
    engine._report(state['id'], 'expectations_wave1', '消费者期望原始输入', {})
    expectations = [a for a in state['artifacts'] if a['stage'] == 'expectations_wave1']
    first_word = _word_artifacts(first)[0]
    assert _word_artifacts(expectations)[0]['path'] == first_word['path']
    assert _word_artifacts(expectations)[0]['reused_raw_word'] is True

    # Old cache metadata must remain rejected. Losing the worker cache must
    # regenerate into a new snapshot, not repair or overwrite the old path.
    for item in _word_artifacts(state['artifacts']):
        item['raw_word_cache_version'] = 'obsolete-contract'
    expectations = copy.deepcopy([a for a in state['artifacts'] if a['stage'] == 'expectations_wave1'])
    engine._RAW_WORD_CACHES.clear()
    engine._report(state['id'], 'cleaning_wave1', '新清洗原始输入', {'marker': 'new'})
    regenerated = [a for a in state['artifacts'] if a['stage'] == 'cleaning_wave1']
    assert [a for a in state['artifacts'] if a['stage'] == 'expectations_wave1'] == expectations
    assert not any(a.get('reused_raw_word') for a in _word_artifacts(regenerated))
    assert {a['path'] for a in first}.isdisjoint(a['path'] for a in regenerated)
    assert {a['media_type'] for a in regenerated} >= {'application/json', 'text/html'}
    for item in first:
        assert Path(item['path']).read_bytes() == old_bytes[item['path']]
        assert hashlib.sha256(old_bytes[item['path']]).hexdigest() == item['sha256']
    for item in state['artifacts']:
        assert hashlib.sha256(Path(item['path']).read_bytes()).hexdigest() == item['sha256']
    for item in regenerated:
        assert Path(item['path']).parent == tmp_path / 'artifacts' / f"cleaning_wave1_{item['snapshot_id']}"
    old_json = next(a for a in first if a['media_type'] == 'application/json')
    new_json = next(a for a in regenerated if a['media_type'] == 'application/json')
    assert json.loads(Path(old_json['path']).read_text('utf-8'))['payload']['marker'] == 'old'
    assert json.loads(Path(new_json['path']).read_text('utf-8'))['payload']['marker'] == 'new'


def test_ranking_charts_share_scores_and_reports_are_idempotent(tmp_path):
    payload = {'ranking': [{'category': '帆布包', 'hot_score': 81, 'potential_score': 74,
                            'evidence_ids': ['p-1','c-1']},
                           {'category': '笔记本', 'hot_score': 30, 'potential_score': None}],
               'weights': {'demand': .5, 'competition': .5},
               'sensitivity': {'stable': True}, 'caveats': ['样本非随机抽取']}
    assert [s['metric'] for s in cloud_specs(payload)] == ['hot_score','potential_score']
    first = generate_report(tmp_path, '../wave1', '文创第一波品类评估', payload)
    second = generate_report(tmp_path, '../wave1', '文创第一波品类评估', payload)
    assert {a['id'] for a in first} == {a['id'] for a in second}
    assert all(Path(a['path']).parent == tmp_path for a in second)
    assert not list(tmp_path.glob('*.part'))
    charts = [a for a in second if a['media_type']=='image/png']
    assert len(charts) == 2
    html_path = next(a['path'] for a in second if a['media_type']=='text/html')
    chart_html = Path(html_path).read_text('utf-8')
    assert '品类火爆程度' in chart_html and '品类潜力程度' in chart_html
    assert '81.00' in chart_html and '74.00' in chart_html
    assert 'p-1' in chart_html and '样本非随机抽取' in chart_html
    assert '未绘制无有效数值的 1 个候选：笔记本' in chart_html
    assert '>无有效分数</text>' not in chart_html


def test_price_clouds_use_real_analysis_field_names():
    specs = cloud_specs({'price_bands':[{'low':20,'high':40,'product_count':15,'score':62}]})
    assert [row['metric'] for row in specs] == ['product_count','score']
    assert specs[0]['title'] == '采集样本数最多价格带'
    assert '销量信号' in specs[1]['note'] and '不代表低竞争' in specs[1]['note']


def test_evidence_candidate_chart_describes_products_without_inventing_scores(tmp_path):
    from copy import deepcopy
    from mvp.pipeline.reports import _cloud_points, _cloud_notes

    payload = {'logic_version': 'evidence_v2.0', 'selection_policy': 'evidence_candidate_review',
               'score_status': 'not_scored_unvalidated_weights',
               'ranking': [{'category': '书签', 'hot_score': None, 'potential_score': None,
                            'rank': None, 'eligible_for_selection': True,
                            'raw_metrics': {'product_count': 3}, 'evidence_ids': ['p1']},
                           {'category': '帆布包', 'hot_score': None, 'potential_score': None,
                            'rank': None, 'eligible_for_selection': False,
                            'raw_metrics': {'product_count': 0}, 'evidence_ids': []}]}
    before = deepcopy(payload)
    spec, = cloud_specs(payload)
    assert spec['metric'] == 'product_count' and spec['title'] == '已采商品证据分布'
    assert [p['value'] for p in _cloud_points(spec)] == [3, 0]
    assert '不是潜力排名' in '\n'.join(_cloud_notes(spec))
    output = generate_report(tmp_path, 'wave1', '第一波三源证据与研究候选报告', payload)
    human = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert '已采商品证据分布' in human and '品类火爆程度' not in human and '品类潜力程度' not in human
    snapshot = json.loads(Path(next(a['path'] for a in output if a['media_type'] == 'application/json')).read_text('utf-8'))
    assert snapshot['payload'] == payload == before


def test_evidence_price_chart_omits_unvalidated_opportunity_score():
    payload = {'price_scoring_status': 'not_scored_unvalidated_weights',
               'price_bands': [{'id': 'b1', 'low': 20, 'high': 40, 'product_count': 2, 'score': None}]}
    spec, = cloud_specs(payload)
    assert spec['metric'] == 'product_count'
    assert '不是市场商品总量' in spec['note']


def test_evidence_planning_inherits_each_wave_method_without_legacy_score_charts(tmp_path):
    payload = {'selected': '书签',
               'wave1': {'logic_version': 'evidence_v2.0', 'selection_policy': 'evidence_candidate_review',
                         'ranking': [{'category': '书签', 'hot_score': None, 'potential_score': None,
                                      'rank': None, 'eligible_for_selection': True, 'raw_metrics': {'product_count': 2}}]},
               'wave2': {'logic_version': 'evidence_v2.0', 'price_scoring_status': 'not_scored_unvalidated_weights',
                         'price_bands': [{'low': 20, 'high': 40, 'product_count': 2, 'score': None}],
                         'concept': {'name': '待验证概念'}}}
    output = generate_report(tmp_path, 'planning', '新品商品企划书', payload)
    assert len([a for a in output if a['media_type'] == 'image/png']) == 2
    human = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert '已采商品证据分布' in human and '采集样本数最多价格带' in human
    assert '品类火爆程度' not in human and '品类潜力程度' not in human and '各价格区间机会评分' not in human


def test_unscored_pain_chart_uses_parent_content_count_and_preserves_null_scores(tmp_path):
    from mvp.pipeline.reports import _cloud_notes, _cloud_points, _cloud_svg

    payload = {'pain_scoring_status': 'not_scored_unvalidated_weights',
               'pain_ranking': [{'pain': '掉色', 'score': None, 'rank': None,
                                 'content_count': 2, 'content_denominator': 5,
                                 'comment_count': 9, 'ranking_status': 'descriptive_only_unvalidated_weights'}]}
    original = json.loads(json.dumps(payload))
    spec, = cloud_specs(payload)
    assert spec['metric'] == 'content_count'
    assert _cloud_points(spec)[0]['value'] == 2
    notes = '\n'.join(_cloud_notes(spec))
    assert '合格父内容数' in notes and '总体发生率' in notes and '未计算综合分和潜力排名' in notes
    assert '圆大小=采集商品记录数' not in notes
    assert '>2</text>' in _cloud_svg(spec)
    output = generate_report(tmp_path, 'wave2', '痛点描述性统计', payload)
    assert len([item for item in output if item['media_type'] == 'image/png']) == 1
    human = Path(next(item['path'] for item in output if item['media_type'] == 'text/html')).read_text('utf-8')
    assert '用户痛点观察分布' in human and '合格父内容数' in human
    snapshot = json.loads(Path(next(item['path'] for item in output if item['media_type'] == 'application/json')).read_text('utf-8'))
    assert snapshot['payload'] == payload == original


def test_historical_pain_chart_retains_original_score_metric():
    from mvp.pipeline.reports import _cloud_points

    spec, = cloud_specs({'pain_ranking': [{'pain': '掉色', 'score': 60, 'count': 9}]})
    assert spec['metric'] == 'score' and spec['title'] == '用户痛点分布'
    assert _cloud_points(spec)[0]['value'] == 60


def test_synthetic_chart_label_is_visible_and_does_not_change_metrics(tmp_path):
    from copy import deepcopy
    from PIL import Image, ImageChops
    from mvp.pipeline.reports import _cloud_png, _cloud_svg

    spec = {'title': '品类潜力程度', 'metric': 'potential_score',
            'rows': [{'category': '文件夹', 'potential_score': 56.46}]}
    baseline = deepcopy(spec)
    real_path, synthetic_path = tmp_path / 'real.png', tmp_path / 'synthetic.png'
    _cloud_png(spec, real_path)
    _cloud_png({**spec, 'synthetic': True}, synthetic_path)
    assert spec == baseline
    real, synthetic = Image.open(real_path), Image.open(synthetic_path)
    assert real.size == synthetic.size
    # The standalone PNG must carry a visible label in the reserved top-right
    # margin; the data plot itself must remain pixel-identical.
    assert ImageChops.difference(real.crop((950, 26, 1500, 88)),
                                synthetic.crop((950, 26, 1500, 88))).getbbox()
    assert not ImageChops.difference(real.crop((0, 90, *real.size)),
                                    synthetic.crop((0, 90, *synthetic.size))).getbbox()
    assert '模拟回测 含合成样本' not in _cloud_svg(spec)
    assert '模拟回测 含合成样本' in _cloud_svg({**spec, 'synthetic': True})


def test_report_propagates_synthetic_marker_to_charts_only_as_presentation(tmp_path):
    payload = {'synthetic': True, 'ranking': [{'category': '文件夹', 'hot_score': 55.43,
                                             'potential_score': 56.46}]}
    before = json.loads(json.dumps(payload))
    output = generate_report(tmp_path, 'wave1', '文具流程回测', payload)
    snapshot = json.loads(Path(next(a['path'] for a in output if a['media_type'] == 'application/json')).read_text('utf-8'))
    human = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert snapshot['payload'] == before == payload
    assert human.count('模拟回测 含合成样本') == 2
    assert all(a['synthetic'] for a in output)


def test_expectation_chart_uses_feedback_counts_instead_of_missing_product_scores():
    specs = cloud_specs({'ranking': [{'dimension': '功能实用', 'comment_count': 3}]})
    assert len(specs) == 1 and specs[0]['metric'] == 'comment_count'
    assert specs[0]['title'] == '消费者期望分布'
    from mvp.pipeline.reports import _cloud_points
    assert _cloud_points(specs[0])[0]['label'] == '功能实用'


def test_recommended_price_cloud_marks_ai_choice_not_only_highest_score(tmp_path):
    payload={'price_bands':[{'id':'wide','low':25,'high':55,'product_count':5,'score':60},
                            {'id':'narrow','low':55,'high':57,'product_count':1,'score':80}],
             'recommended_band':{'id':'wide','low':25,'high':55,'method':'llm_constrained_interpretation'}}
    output=generate_report(tmp_path,'wave2','区间比较',payload)
    path=next(a['path'] for a in output if a['media_type']=='text/html')
    content=Path(path).read_text('utf-8')
    assert '各价格区间机会评分' in content and 'AI优先验证' in content
    assert '成功概率或盈利' in content and '空心虚线=未达推荐门槛' in content
    assert payload['price_bands'][0]['score']==60


def test_nested_planning_keeps_snapshot_and_surfaces_both_waves(tmp_path):
    payload={'selected':'帆布包','synthetic':True,
             'wave1':{'ranking':[{'category':'帆布包','hot_score':80,'potential_score':70}],
                      'recommendation':{'category':'帆布包','numeric_claims':[{'metric':'hot_score','value':80}],
                                        'numeric_validation':{'status':'passed'},
                                        'llm_validation_audit':[{'status':'accepted'}]}},
             'wave2':{'pain_ranking':[{'pain':'掉色','score':60}],
                      'price_bands':[{'low':30,'high':50,'product_count':3,'score':67}],
                      'recommended_band':{'low':30,'high':50},
                      'target_audience':{'primary_observed_age':{'label':'19至25岁'}},
                      'concept':{'name':'耐用包','numeric_reference':{'internal':'audit-only'},
                                 'numeric_validation':{'status':'passed','prose_assertions_checked':[]}}}}
    output=generate_report(tmp_path,'planning','新品商品企划书',payload)
    assert len([a for a in output if a['media_type']=='image/png'])==5
    snapshot=json.loads(Path(next(a['path'] for a in output if a['media_type']=='application/json')).read_text('utf-8'))
    assert snapshot['payload']==payload
    assert not any(a['media_type'].endswith('wordprocessingml.document') for a in output)
    human=Path(next(a['path'] for a in output if a['media_type']=='text/html')).read_text('utf-8')
    assert '数值与排名核验：已通过' in human and 'llm_validation_audit' not in human
    assert '30' in human and '19至25岁' in human


def test_empty_stage_still_produces_readable_deliverables(tmp_path):
    output = generate_report(tmp_path, 'sources', '来源可用性检查', {'sources': [], 'limitations':['登录后重试']})
    assert {'application/json','text/html'} <= {a['media_type'] for a in output}
    assert not any(a['media_type'].endswith('wordprocessingml.document') for a in output)


def test_industrial_stage_exports_full_records_without_scores(tmp_path):
    rows = [{'requirement_id': 'req-1', 'need': '降低易碎风险',
             'technical_requirement': '比较保护结构对破损风险的影响',
             'validation_method': '样品试验条件待确定', 'target_value': None,
             'verification_status': 'not_tested', 'evidence_ids': ['comment-1']}]
    payload = {'rows': rows, 'source_register': [{'id': 'method-1', 'title': '方法摘要'}],
               'summary': {'input_count': 1}, 'limitations': ['尚未做实物试验']}
    output = generate_report(tmp_path, 'industrial_wave1', '文创工业流程对照', payload)
    by_type = {a['media_type']: a for a in output}
    assert {'application/json', 'text/csv', 'text/html',
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'} <= set(by_type)
    assert 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' not in by_type
    assert 'image/png' not in by_type
    snapshot = json.loads(Path(by_type['application/json']['path']).read_text('utf-8'))
    assert snapshot['payload'] == payload and snapshot['rows'] == rows
    html_text = Path(by_type['text/html']['path']).read_text('utf-8')
    assert '不要求评分先完成' in html_text and '降低易碎风险' in html_text


def test_planning_preserves_delegated_decision_and_industrial_evidence(tmp_path):
    decision = {'actor': 'delegated_agent', 'selected': '书签',
                'authorization': '本次中间选品授权代理决定', 'reason': '研究验证'}
    industrial = {'rows': [{'requirement_id': 'req-2', 'need': '边缘体验'}],
                  'limitations': ['待样品验证']}
    payload = {'selected': '书签', 'selection_decision': decision,
               'wave1': {'ranking': []}, 'wave2': {'concept': {'name': '书签'}},
               'industrial_wave1': industrial, 'industrial_wave2': industrial}
    output = generate_report(tmp_path, 'planning', '文创产品企划', payload)
    by_type = {a['media_type']: a for a in output}
    snapshot = json.loads(Path(by_type['application/json']['path']).read_text('utf-8'))
    assert snapshot['payload'] == payload
    assert 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' not in by_type
    html_text = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert 'delegated_agent' in html_text and decision['authorization'] in html_text
    assert 'req-2' in html_text and '边缘体验' in html_text


def test_requirement_matrix_is_used_for_full_table_without_scoring(tmp_path):
    payload = {'requirement_matrix': [{'requirement_id': 'req-3', 'need': '安装适配'}]}
    output = generate_report(tmp_path, 'industrial', '需求设计与验证', payload)
    csv_path = next(a['path'] for a in output if a['media_type'] == 'text/csv')
    with Path(csv_path).open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]['requirement_id'] == 'req-3'


def test_survey_analysis_is_html_not_a_word_narrative(tmp_path):
    payload = {'sample_size': 407, 'premium_semantics': '额外溢价意愿，不是绝对售价',
               'age_mapping_basis': '用户提供截图', 'method': 'fixed_script_v1',
               'pain_points': [{'label': '价格偏高', 'count': 272}],
               'purchase_factors': [{'label': '外观颜值', 'count': 227}],
               'warnings': ['职业仅保留原始代码'],
               'source': {'path': '407份.xlsx', 'sha256': 'test-hash', 'type': 'user_questionnaire'}}
    output = generate_report(tmp_path, 'survey', '问卷质量与消费者统计报告', payload)
    assert not any(a['media_type'].endswith('wordprocessingml.document') for a in output)
    html_text = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert '额外溢价意愿，不是绝对售价' in html_text and 'fixed_script_v1' in html_text
    assert '407' in html_text and '价格偏高' in html_text


def test_empty_error_containers_do_not_create_empty_headings(tmp_path):
    output = generate_report(tmp_path, 'cleaning', '清洗报告',
                             {'summary': {'input_count': 1, 'errors': []}, 'errors': {},
                              'warnings': ['仍保留有内容的提示']})
    assert not any(a['name'].endswith('.docx') for a in output)
    html_text = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert '仍保留有内容的提示' in html_text
    output = generate_report(tmp_path, 'failed', '失败说明', {'errors': ['采集超时']})
    assert not any(a['name'].endswith('.docx') for a in output)
    failed_html = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert '采集超时' in failed_html


def test_cloud_omits_missing_metrics_and_marks_ineligible_evidence_without_changing_table(tmp_path):
    from mvp.pipeline.reports import _cloud_points, _cloud_svg
    rows = [{'category': '毛绒玩偶', 'potential_score': 79.525, 'eligible_for_selection': True,
             'raw_metrics': {'product_count': 2, 'comment_count': 0}},
            {'category': '冰箱贴', 'potential_score': 35.7777, 'eligible_for_selection': False,
             'raw_metrics': {'product_count': 0, 'comment_count': 65}},
            {'category': '书签', 'potential_score': None},
            {'category': '笔记本', 'potential_score': ''},
            {'category': '雨伞', 'potential_score': False}]
    payload = {'ranking': rows}
    spec = cloud_specs(payload)[0]
    points = _cloud_points(spec)
    assert len(points) == 2 and points[1]['eligible'] is False
    assert points[0]['sample_text'] == '商品 n=2；评论 n=0'
    svg = _cloud_svg(spec)
    assert 'stroke-dasharray="5 4"' in svg and '未达推荐门槛' in svg
    assert '未绘制无有效数值的 3 个候选' in svg and '书签、笔记本、雨伞' in svg
    assert '圆大小=旧逻辑摘要分' in svg
    output = generate_report(tmp_path, 'wave1', '第一波评估', payload)
    snapshot = json.loads(Path(next(a['path'] for a in output if a['name'].endswith('.json'))).read_text('utf-8'))
    assert snapshot['payload'] == payload and snapshot['rows'] == rows


def test_execution_context_is_separate_from_immutable_analysis_payload(tmp_path):
    payload = {'recommendation': {'category': '毛绒玩偶', 'requires_confirmation': True}}
    context = {'selection_mode': 'delegated', 'selection_authorization': '本次用户授权代理选择'}
    output = generate_report(tmp_path, 'wave1', '第一波评估', payload, execution_context=context)
    snapshot = json.loads(Path(next(a['path'] for a in output if a['name'].endswith('.json'))).read_text('utf-8'))
    assert snapshot['payload'] == payload and snapshot['execution_context'] == context
    assert not any(a['name'].endswith('.docx') for a in output)
    html_text = Path(next(a['path'] for a in output if a['media_type'] == 'text/html')).read_text('utf-8')
    assert 'selection_mode' in html_text and '本次用户授权代理选择' in html_text

