"""Questionnaire UI, source tracking and archive exports against isolated local mocks."""
from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'src/mvp/static'
EDGE = Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')


def run(run_id='run-a', enabled=True, selected=None):
    return {'id': run_id, 'project_id': 22 if run_id == 'run-b' else 11,
            'status': 'created', 'category': '文具', 'settings': {'survey_enabled': enabled, 'survey_enabled_wave2': True},
            'category_scope': {'status': 'confirmed'}, 'selected': selected}


class SurveyMock:
    def __init__(self):
        self.run = run()
        self.source = None
        self.imports = []
        self.reimports = 0
        self.exports = []
        self.opened = []
        self.hold_questionnaire = False
        self.hold_selection = False
        self.hold_export = False
        self.hold_enabled = False
        self.fail_enabled = False
        self.pending = []
        self.errors = []
        self.questionnaire_queries = []
        self.selection_queries = []
        self.enabled_waves = []

    def payload(self, rid='run-a', wave=1):
        self.questionnaire_queries.append(wave)
        if wave == 2:
            return {'questionnaire': {'enabled': self.run['settings'].get('survey_enabled_wave2', True), 'status': 'awaiting_responses',
                    'selected_product': self.run.get('selected'), 'txt_path': 'questionnaire/wave2/v1.txt', 'version': 1,
                    'questions': [{'id': 'q1', 'title': '体验', 'type': 'single'}]},
                    'job': None, 'source': None, 'history_count': 0}
        return {'questionnaire': {'enabled': self.run['settings']['survey_enabled'] if rid == 'run-a' else False,
                'status': 'awaiting_responses', 'txt_path': 'survey/v1.txt', 'version': 1,
                'questions': [{'id': 'q1', 'title': '年龄', 'type': 'single'},
                    {'id': 'q2', 'title': '体验', 'type': 'matrix', 'rows': ['功能', '外观']},
                    {'id': 'q3', 'title': '偏好', 'type': 'multiple'}]},
                'job': None, 'source': copy.deepcopy(self.source) if rid == 'run-a' else None, 'history_count': 0}

    def preview(self, sheet='答卷'):
        return {'selection_id': 'selection-a', 'filename': '文具答卷.xlsx', 'source_path': r'C:\问卷\文具答卷.xlsx',
                'sheets': ['说明', '答卷'], 'sheet_name': sheet,
                'columns': [{'key': k, 'label': v} for k, v in [('A', '年龄'), ('B', '功能'), ('C', '外观'), ('D', '偏好')]],
                'rows': [{'A': '19–25岁', 'B': '满意', 'C': '一般', 'D': '设计;实用'}],
                'suggested_mapping': {'q1': 'A', 'q2': {'功能': 'B', '外观': 'C'}, 'q3': 'D'},
                'questions': self.payload()['questionnaire']['questions']}

    def reply(self, route, payload, status=200):
        route.fulfill(status=status, content_type='application/json', body=json.dumps(payload, ensure_ascii=False))

    def handle(self, route):
        req = route.request
        parsed = urlsplit(req.url)
        path = parsed.path
        if path.startswith('/chat-assets/'):
            import mimetypes
            asset = (STATIC / 'chat-vendor' / path.removeprefix('/chat-assets/')).resolve()
            assert asset.is_relative_to((STATIC / 'chat-vendor').resolve())
            return route.fulfill(content_type=mimetypes.guess_type(asset.name)[0] or 'application/octet-stream', body=asset.read_bytes())
        if path == '/':
            html = '''<!doctype html><html data-ui-surface="research"><head><meta charset="utf-8"><style>body{background:#000;color:#eee;font:14px sans-serif}</style><style>'''
            html += (STATIC / 'ui-survey.css').read_text(encoding='utf-8')
            html += '''</style></head><body data-ui-surface="research"><select id="project"><option value="11">项目一</option><option value="22">项目二</option></select><nav id="ui-utility-panel"></nav><label><input type="checkbox" id="surveyEnabled">消费者问卷</label><div class="field"><input id="surveyPath"></div><section data-ui-survey-home="brief"></section><section data-ui-survey-home="collection" data-ui-survey-wave="1"></section><section data-ui-survey-home="deep" data-ui-survey-wave="2"></section><script>window.currentRun=''' + json.dumps(self.run) + ''';window.__workbenchResearchContext=()=>currentRun;window.setRun=run=>{currentRun=run;document.getElementById('project').value=String(run.project_id);window.dispatchEvent(new CustomEvent('workbench:research-context',{detail:{run}}));};</script><script>'''
            html += (STATIC / 'ui-survey.js').read_text(encoding='utf-8') + '</script></body></html>'
            return route.fulfill(content_type='text/html', body=html)
        rid = path.split('/')[5] if path.startswith('/api/v1/research/runs/') else ''
        if path.endswith('/questionnaire'):
            wave = int(parse_qs(parsed.query).get('wave', ['1'])[0])
            if self.hold_questionnaire and rid == 'run-a':
                self.pending.append((route, self.payload(rid, wave)))
                return
            return self.reply(route, self.payload(rid, wave))
        if path.endswith('/questionnaire/enabled'):
            if self.fail_enabled:
                return self.reply(route, {'detail': '问卷设置保存失败'}, status=500)
            wave = int(parse_qs(parsed.query).get('wave', ['1'])[0])
            self.enabled_waves.append(wave)
            setting = 'survey_enabled_wave2' if wave == 2 else 'survey_enabled'
            self.run['settings'][setting] = req.post_data_json['enabled']
            payload = {'run': self.run}
            if self.hold_enabled:
                self.pending.append((route, payload))
                return
            return self.reply(route, payload)
        if path.endswith('/questionnaire/download'):
            return route.fulfill(content_type='text/plain; charset=utf-8', body='1.您如何使用文具？[单选题]\n学习\n工作')
        if path.endswith('/questionnaire/select-file') or '/questionnaire/selections/' in path:
            self.selection_queries.append(int(parse_qs(parsed.query).get('wave', ['1'])[0]))
            value = self.preview(parse_qs(parsed.query).get('sheet_name', ['说明'])[0])
            if self.hold_selection:
                self.pending.append((route, value))
                return
            return self.reply(route, value)
        if path.endswith('/questionnaire/import'):
            self.imports.append(req.post_data_json)
            self.source = {'source_kind': 'local_file', 'source_path': r'C:\问卷\文具答卷.xlsx',
                'original_filename': '文具答卷.xlsx', 'sheet_name': req.post_data_json['sheet_name'],
                'snapshot_path': r'C:\项目资料\run-a\survey\答卷_v1.xlsx', 'answer_version': 1,
                'valid_row_count': 42, 'track_source_changes': True, 'source_status': 'unchanged',
                'imported_at': '2026-11-11T10:00:00Z'}
            return self.reply(route, {'source': self.source})
        if path.endswith('/questionnaire/source'):
            return self.reply(route, {'source': self.source, 'history_count': 0})
        if path.endswith('/questionnaire/source/reimport'):
            self.reimports += 1
            self.source.update(answer_version=2, valid_row_count=45, source_status='unchanged')
            return self.reply(route, {'source': self.source})
        if path.endswith('/questionnaire/source/tracking'):
            self.source['track_source_changes'] = req.post_data_json['enabled']
            return self.reply(route, {'source': self.source})
        if '/projects/' in path and path.endswith('/files'):
            return self.reply(route, {'directory': r'C:\项目资料\项目一', 'runs': [run(), run('run-old')], 'files': [{'id':'shared', 'name':'企业信息.xlsx', 'relative_path':'uploads/企业信息.xlsx', 'size':100, 'group':'企业资料', 'download_href':'/api/v1/research/projects/11/files/shared'}]})
        if path.endswith('/files'):
            names = [('答卷.xlsx', 'survey/答卷.xlsx', True), ('过程.json', 'process/过程.json', True), ('旧问卷.txt', 'survey/旧问卷.txt', False)] if rid == 'run-a' else [('旧研究.md', '旧研究.md', True)]
            files = [{'id': str(i), 'name': name, 'relative_path': rel, 'group': '消费者问卷' if rel.startswith('survey/') else '过程数据', 'size': 50, 'current': current, 'download_href': f'/api/v1/research/runs/{rid}/files/{i}'} for i, (name, rel, current) in enumerate(names)]
            return self.reply(route, {'directory': 'C:/项目资料/' + rid, 'files': files})
        if path.endswith('/files/open-folder'):
            self.opened.append(rid)
            return self.reply(route, {'opened': True})
        if path.endswith('/exports'):
            self.exports.append((rid, req.post_data_buffer))
            payload = {'file': {'name': 'result.png', 'download_href': f'/api/v1/research/runs/{rid}/files/export'}}
            if self.hold_export:
                self.pending.append((route, payload))
                return
            return self.reply(route, payload)
        if '/files/' in path:
            return route.fulfill(content_type='application/octet-stream', headers={'Content-Disposition': 'attachment; filename="result.png"'}, body=b'saved file')
        return self.reply(route, {}, 404)


@pytest.fixture
def survey_page():
    if sync_playwright is None or not EDGE.is_file():
        pytest.skip('Local Playwright and Edge are required')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=str(EDGE), args=['--no-sandbox'])
        page = browser.new_page(viewport={'width': 1200, 'height': 850}, accept_downloads=True)
        mock = SurveyMock()
        page.on('pageerror', lambda error: mock.errors.append(str(error)))
        page.route('**/*', mock.handle)
        yield page, mock
        assert not mock.errors
        browser.close()


def test_existing_run_can_enable_and_preview_questionnaire(survey_page):
    page, mock = survey_page
    mock.run['settings']['survey_enabled'] = False
    page.goto('http://survey.test/')
    home = page.locator('[data-ui-survey-home="brief"]')
    page.wait_for_function("document.querySelector('.ui-survey-state')?.textContent.includes('本次未启用')")
    home.get_by_role('checkbox', name='启用本次消费者问卷').check()
    home.get_by_role('button', name='预览问卷', exact=True).click()
    assert '您如何使用文具' in page.locator('dialog pre').inner_text()
    page.evaluate('setRun(' + json.dumps(run('run-b', False)) + ')')
    assert page.locator('dialog').count() == 0
    assert mock.run['settings']['survey_enabled'] is True


def test_wave2_questionnaire_can_be_disabled_independently(survey_page):
    page, mock = survey_page
    mock.run = run(enabled=False, selected='保温杯')
    page.goto('http://survey.test/')
    deep = page.locator('[data-ui-survey-home="deep"]')
    page.wait_for_function("document.querySelector('[data-ui-survey-home=deep] .ui-survey-state')?.textContent.includes('问卷已按已选单品生成')")

    assert deep.is_visible()
    assert '第二波 · 已选单品消费者问卷' in deep.inner_text()
    assert deep.get_by_role('checkbox', name='启用本次消费者问卷').is_checked()
    assert deep.get_by_role('checkbox', name='启用本次消费者问卷').count() == 1
    assert 2 in mock.questionnaire_queries
    assert deep.get_by_role('link', name='下载问卷 TXT').get_attribute('href').endswith('/download?wave=2')

    deep.get_by_role('checkbox', name='启用本次消费者问卷').uncheck()
    page.wait_for_function("document.querySelector('[data-ui-survey-home=deep] .ui-survey-state')?.textContent.includes('单品分析会继续')")
    assert mock.run['settings']['survey_enabled_wave2'] is False
    assert mock.run['settings']['survey_enabled'] is False
    assert 2 in mock.enabled_waves
    assert not deep.get_by_role('button', name='生成单品问卷').count()
    assert not deep.get_by_role('button', name='选择单品问卷结果表').count()

    deep.get_by_role('checkbox', name='启用本次消费者问卷').check()
    page.wait_for_function("document.querySelector('[data-ui-survey-home=deep] .ui-survey-state')?.textContent.includes('问卷已按已选单品生成')")
    assert mock.run['settings']['survey_enabled'] is False
    deep.get_by_role('button', name='选择单品问卷结果表', exact=True).click()
    page.get_by_role('button', name='确认导入结果表', exact=True).wait_for()
    assert mock.selection_queries == [2]


def test_switch_responds_immediately_and_rolls_back_failed_save(survey_page):
    page, mock = survey_page
    mock.run['settings']['survey_enabled'] = False
    mock.hold_enabled = True
    page.goto('http://survey.test/')
    home = page.locator('[data-ui-survey-home="brief"]')
    toggle = home.locator('.ui-survey-switch')
    checkbox = home.get_by_role('checkbox', name='启用本次消费者问卷')
    page.wait_for_function("document.querySelector('.ui-survey-state')?.textContent.includes('本次未启用')")
    styles = page.evaluate("""element=>({
      inputOpacity:getComputedStyle(element.querySelector('input')).opacity,
      trackRadius:getComputedStyle(element.querySelector('span'),'::before').borderRadius,
      knobTransition:getComputedStyle(element.querySelector('span'),'::after').transitionProperty
    })""", toggle.element_handle())
    assert styles['inputOpacity'] == '0'
    assert styles['trackRadius'] == '11px'
    assert 'transform' in styles['knobTransition']
    checkbox.focus()
    assert page.evaluate("element=>getComputedStyle(element.querySelector('span'),'::before').outlineStyle", toggle.element_handle()) == 'solid'
    motion = checkbox.evaluate("""input => {
      const card = input.closest('.ui-survey-card');
      const toolbar = card.querySelector('.ui-survey-toolbar');
      const refresh = toolbar.querySelector('button');
      const left = refresh.getBoundingClientRect().left;
      input.click();
      const region = card.querySelector('.ui-survey-content');
      const resize = region.getAnimations()[0];
      const incoming = region.firstElementChild;
      return {
        sameSwitch: card.querySelector('.ui-survey-switch input') === input,
        sameRefresh: toolbar.querySelector('button') === refresh && refresh.getBoundingClientRect().left === left,
        expanding: resize?.effect.getKeyframes().at(-1).height !== '0px',
        enteringInert: incoming.inert,
        trackOpacity: getComputedStyle(input.nextElementSibling, '::before').opacity,
      };
    }""")
    assert motion == {'sameSwitch': True, 'sameRefresh': True, 'expanding': True,
                      'enteringInert': True, 'trackOpacity': '1'}
    assert mock.pending
    assert checkbox.is_checked()
    assert checkbox.is_disabled()
    assert toggle.locator('span').inner_text() == '已开启'
    mock.reply(*mock.pending.pop(0))
    page.wait_for_function("!document.querySelector('[data-ui-survey-home=brief] .ui-survey-switch input').disabled")
    home.locator('.ui-survey-content[data-motion]').wait_for(state='detached')
    assert toggle.locator('span').evaluate("label => getComputedStyle(label,'::after').transform") == 'matrix(1, 0, 0, 1, 18, -8)'

    exit_motion = checkbox.evaluate("""input => {
      const card = input.closest('.ui-survey-card');
      input.click();
      const region = card.querySelector('.ui-survey-content');
      const outgoing = region.querySelector('.ui-survey-content-exit');
      const resize = region.getAnimations()[0];
      const fade = outgoing.getAnimations()[0];
      return {
        exitingInert: outgoing.inert && outgoing.getAttribute('aria-hidden') === 'true',
        fadeBeforeCollapse: fade.effect.getTiming().duration === resize.effect.getTiming().delay,
        exitHeight: resize.effect.getKeyframes().at(-1).height,
      };
    }""")
    assert exit_motion == {'exitingInert': True, 'fadeBeforeCollapse': True, 'exitHeight': '0px'}
    mock.reply(*mock.pending.pop(0))
    home.locator('.ui-survey-content[data-motion]').wait_for(state='detached')
    assert not checkbox.is_checked()

    mock.hold_enabled = False
    mock.fail_enabled = True
    page.locator('[data-ui-survey-home="brief"] .ui-survey-switch').click()
    page.wait_for_function("document.querySelector('[data-ui-survey-home=brief] .ui-survey-error')?.textContent.includes('问卷设置保存失败')")
    assert not checkbox.is_checked()
    assert toggle.locator('span').inner_text() == '未启用'


def test_native_selection_mapping_and_source_tracking(survey_page):
    page, mock = survey_page
    page.goto('http://survey.test/')
    home = page.locator('[data-ui-survey-home="brief"]')
    home.get_by_role('button', name='选择问卷结果表', exact=True).click()
    page.get_by_label('答卷工作表', exact=True).select_option('答卷')
    page.wait_for_function("document.querySelector('[aria-label=\"答卷工作表\"]')?.value==='答卷' && !document.querySelector('[aria-label=\"答卷工作表\"]').disabled")
    page.get_by_label('题目列：体验 · 外观', exact=True).select_option('C')
    page.get_by_role('button', name='确认导入结果表', exact=True).click()
    home.get_by_text('文具答卷.xlsx', exact=True).wait_for()
    assert mock.imports == [{'selection_id': 'selection-a', 'sheet_name': '答卷', 'mapping': {'q1': 'A', 'q2': {'功能': 'B', '外观': 'C'}, 'q3': 'D'}, 'track_source_changes': True}]
    home.get_by_text('查看来源路径与归档位置', exact=True).click()
    assert r'C:\问卷\文具答卷.xlsx' in home.inner_text()
    assert '42 份有效样本' in home.inner_text()
    mock.source['source_status'] = 'source_changed'
    home.get_by_role('button', name='刷新问卷', exact=True).click()
    home.get_by_role('button', name='导入源表新版本', exact=True).click()
    page.wait_for_function("document.querySelector('.ui-survey-source')?.textContent.includes('答卷第2版')")
    assert mock.reimports == 1
    home.get_by_role('checkbox', name='跟踪源文件更新').uncheck()
    page.wait_for_function("!document.querySelector('.ui-survey-source input').checked")
    assert mock.source['track_source_changes'] is False


def test_files_filter_history_switch_and_open(survey_page):
    page, mock = survey_page
    page.goto('http://survey.test/')
    page.get_by_role('button', name='项目文件', exact=True).click()
    page.get_by_role('link', name='答卷.xlsx', exact=True).wait_for()
    assert page.locator('dialog tbody tr').count() == 3
    page.get_by_role('checkbox', name='显示历史版本').uncheck()
    assert page.locator('dialog tbody tr').count() == 2
    page.get_by_label('文件类型', exact=True).select_option('survey')
    assert page.locator('dialog tbody tr').count() == 1
    page.get_by_label('文件类型', exact=True).select_option('all')
    page.get_by_label('选择研究文件夹', exact=True).select_option('run-old')
    page.get_by_role('link', name='旧研究.md', exact=True).wait_for()
    page.get_by_role('button', name='打开文件夹', exact=True).click()
    page.wait_for_timeout(50)
    assert mock.opened == ['run-old']
    page.get_by_label('选择研究文件夹', exact=True).select_option('__project__')
    shared = page.get_by_role('link', name='企业信息.xlsx', exact=True)
    shared.wait_for()
    assert shared.get_attribute('href').endswith('/projects/11/files/shared')
    assert page.get_by_role('button', name='打开文件夹', exact=True).is_disabled()


def test_stale_questionnaire_and_file_picker_do_not_cross_projects(survey_page):
    page, mock = survey_page
    mock.hold_questionnaire = True
    page.goto('http://survey.test/')
    page.wait_for_function("window.WorkbenchArchive!==undefined")
    page.wait_for_timeout(50)
    assert mock.pending
    page.evaluate('setRun(' + json.dumps(run('run-b', False)) + ')')
    for route, payload in mock.pending:
        mock.reply(route, payload)
    mock.pending.clear()
    home = page.locator('[data-ui-survey-home="brief"]')
    page.wait_for_function("document.querySelector('.ui-survey-state')?.textContent.includes('本次未启用')")
    assert not home.get_by_role('checkbox', name='启用本次消费者问卷').is_checked()
    mock.hold_questionnaire = False
    page.evaluate('setRun(' + json.dumps(run()) + ')')
    mock.hold_selection = True
    home.get_by_role('button', name='选择问卷结果表', exact=True).click()
    page.wait_for_timeout(50)
    assert mock.pending
    page.evaluate('setRun(' + json.dumps(run('run-b', False)) + ')')
    for route, payload in mock.pending:
        mock.reply(route, payload)
    page.wait_for_timeout(50)
    assert page.locator('dialog').count() == 0
    assert '源文件' not in home.inner_text()


def test_png_export_persists_binary_in_captured_run(survey_page):
    page, mock = survey_page
    mock.hold_export = True
    page.goto('http://survey.test/')
    data = b'\x89PNG\r\n\x1a\nfixture-png-binary'
    uri = 'data:image/png;base64,' + base64.b64encode(data).decode()
    page.evaluate("uri=>{window.exportPromise=WorkbenchArchive.download(uri,'chart.png','image/png','run-a');}", uri)
    page.wait_for_timeout(50)
    assert mock.pending
    page.evaluate('setRun(' + json.dumps(run('run-b', False)) + ')')
    with page.expect_download():
        for route, payload in mock.pending:
            mock.reply(route, payload)
    page.evaluate('window.exportPromise')
    assert len(mock.exports) == 1
    assert mock.exports[0][0] == 'run-a'
    assert data in mock.exports[0][1]
    assert b'data:image/png' not in mock.exports[0][1]


def test_generated_page_keeps_existing_survey_and_archive_modules():
    html = (STATIC / 'research.html').read_text(encoding='utf-8')
    assert 'data-workbench-ui="survey"' in html
    assert html.index('data-workbench-ui="journey"') < html.index('data-workbench-ui="survey"') < html.index('data-workbench-ui="chat"')


def test_chat_table_chart_diagram_and_html_exports_share_archive(survey_page):
    page, mock = survey_page
    page.goto('http://survey.test/')
    page.evaluate("""()=>{const pane=document.createElement('section');pane.dataset.uiJourneyPane='discussion';pane.dataset.active='false';document.body.append(pane);const target=document.createElement('div');target.id='export-fixture';document.body.append(target);}""")
    page.add_style_tag(content=(STATIC / 'ui-chat.css').read_text(encoding='utf-8'))
    page.add_script_tag(content=(STATIC / 'ui-chat.js').read_text(encoding='utf-8'))
    page.evaluate(r"""()=>WorkbenchChat.renderInto(document.getElementById('export-fixture'),'',[
        {type:'table',title:'回收统计',columns:['年龄','人数'],rows:[['19-25',42]]},
        {type:'chart',title:'偏好图',option:{xAxis:{type:'category',data:['设计','实用']},yAxis:{type:'value'},series:[{type:'bar',data:[12,20]}]}},
        {type:'mermaid',title:'取证流程',code:'flowchart LR\n A[回收] --> B[分析]'},
        {type:'html',title:'研究预览',html:'<p>已归档的研究预览</p>'}
    ],{runId:'run-a',conversationId:null,epoch:1})""")
    target = page.locator('#export-fixture')
    target.locator('.chat-chart canvas').wait_for()
    target.locator('.chat-diagram svg').wait_for()
    for label in ['CSV', 'PNG', 'SVG']:
        with page.expect_download():
            target.get_by_role('button', name=label, exact=True).click()
    target.get_by_role('button', name='打开 HTML', exact=True).click()
    with page.expect_download():
        page.get_by_role('button', name='下载 HTML', exact=True).click()
    assert len(mock.exports) == 4
    assert all(rid == 'run-a' for rid, _ in mock.exports)
    assert '人数' in mock.exports[0][1].decode('utf-8', errors='replace')
    assert b'\x89PNG\r\n\x1a\n' in mock.exports[1][1]
    assert b'<svg' in mock.exports[2][1]
    assert '已归档的研究预览'.encode() in mock.exports[3][1]
