"""Export one real run's six-platform quota evidence, without historical filler."""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import sys
import io
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('MVP_DATA_DIR', str(ROOT / 'mvp_data'))

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from mvp.pipeline import store

PLATFORMS = {'jd': '京东', 'taobao': '淘宝', 'tmall': '天猫', 'douyin': '抖音',
             'bilibili': 'B站', 'xiaohongshu': '小红书', 'weibo': '微博'}
PRIVATE = {'xsec_token', 'access_token', 'authorization', 'cookie', 'cookies',
           'api_key', 'apikey', 'password', 'headers', 'storage_state', 'user_name',
           'nickname', 'phone', 'email', 'author_id', 'user_id', 'userid', 'username'}


def sanitize(value):
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items() if k.lower() not in PRIVATE}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if not isinstance(value, str):
        return value
    value = re.sub(r'sk-[A-Za-z0-9_-]{12,}', '[REDACTED]', value)
    if value.startswith(('https://', 'http://')):
        p = urlsplit(value)
        value = urlunsplit((p.scheme, p.netloc, p.path,
                           urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                                      if k.lower() not in PRIVATE]), p.fragment))
    return value


def json_out(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def unique_comments(comments):
    seen, result = set(), []
    for row in comments:
        if row.get('synthetic'):
            continue
        platform = str(row.get('platform') or '')
        native = row.get('native_comment_id')
        # Native identities preserve same-text comments as separate evidence.
        key = ((platform, 'native', str(native)) if native not in (None, '') else
               (platform, str(row.get('product_id') or row.get('parent_id') or ''),
                'evidence', str(row.get('evidence_id') or row.get('id') or '')))
        if key not in seen:
            seen.add(key)
            result.append(row)
    return result


def write_comment_workbook(path: Path, rows: list[dict]) -> None:
    """Stable human-facing comment schema, independent from AI feature rows."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    columns = ["平台", "视频/帖子", "来源链接", "评论时间", "评论", "评论层级", "回复对象编号",
               "评论编号", "父内容编号", "采集时间", "清洗状态", "证据编号"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "评论明细"
    sheet.append(columns)
    for row in rows:
        values = [row.get(key) for key in columns]
        safe_values = [json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value for value in values]
        sheet.append(["'" + str(value) if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value
                      for value in safe_values])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="173C4B")
    widths = {"平台": 14, "视频/帖子": 36, "来源链接": 52, "评论时间": 22, "评论": 64,
              "评论层级": 12, "回复对象编号": 24, "评论编号": 24, "父内容编号": 24,
              "采集时间": 22, "清洗状态": 14, "证据编号": 24}
    for index, column in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(index)].width = widths[column]
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    stream = io.BytesIO()
    workbook.save(stream)
    path.write_bytes(stream.getvalue())


def new_doc(title):
    doc = Document()
    s = doc.sections[0]
    s.page_width, s.page_height = Cm(21), Cm(29.7)
    s.top_margin = s.bottom_margin = Cm(1.8)
    s.left_margin = s.right_margin = Cm(1.9)
    for name in ('Normal', 'Title', 'Heading 1', 'Heading 2'):
        st = doc.styles[name]
        st.font.name = 'Microsoft YaHei'
        st.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
        st.font.color.rgb = RGBColor(0, 0, 0)
        st.font.size = Pt(10 if name == 'Normal' else 22 if name == 'Title' else 14)
        st.paragraph_format.space_after = Pt(6)
    for border in doc.styles.element.xpath('.//w:pBdr'):
        border.getparent().remove(border)
    doc.core_properties.author = '商品企划研究系统'
    doc.add_paragraph(title, 'Title')
    return doc


def table(doc, headings, rows, widths):
    t = doc.add_table(rows=1, cols=len(headings))
    t.style = 'Table Grid'
    t.autofit = False
    for cell, text in zip(t.rows[0].cells, headings):
        cell.text = str(text)
    repeat = OxmlElement('w:tblHeader')
    t.rows[0]._tr.get_or_add_trPr().append(repeat)
    for row in rows:
        for cell, value in zip(t.add_row().cells, row):
            cell.text = '' if value is None else str(value)
    for row in t.rows:
        for cell, width in zip(row.cells, widths):
            cell.width = Cm(width)
            for p in cell.paragraphs:
                p.paragraph_format.space_after = Pt(4)
                for run in p.runs:
                    run.font.size = Pt(9)
    return t


def selection_execution_note(state):
    settings = state.get('settings') or {}
    decision = state.get('selection_decision') or state.get('decision') or {}
    if settings.get('selection_mode', 'manual') == 'delegated':
        authorization = settings.get('selection_authorization')
        if (isinstance(authorization, str) and authorization.strip()
                and decision.get('actor') == 'delegated_agent'
                and decision.get('authorization') == authorization
                and state.get('selected') and decision.get('selected') == state['selected']):
            return '本任务由用户明确授权代理选品；第一波后按已记录的代理决定选择“' + str(state['selected']) + '”进入第二波。这不是用户人工确认。售价、低竞争及回报仍须另行验证。'
        return '本任务设置为代理选品，但当前授权或决定记录尚不完整；实际选品状态须核对，不能称已由用户人工确认。'
    return '默认任务在第一波和第二波之间保留人工选品确认。实际选择以本任务决定记录为准；回测选择不能冒充真实选择，售价、低竞争及回报仍须另行验证。'


def export(run_id, target=1000, *, destination=None):
    state = store.get(run_id)
    if state['synthetic'] or state['mode'] != 'live':
        raise ValueError('Only a real live run can produce live acceptance reports')
    if state['status'] in {'created', 'running'}:
        raise ValueError('Wait for the actual collection to finish before exporting counts')
    run_root = store.run_dir(run_id)
    path = run_root / 'bundle_w1.json'
    if not path.is_file():
        raise ValueError('No durable first-wave collection snapshot')
    bundle = json.loads(path.read_text(encoding='utf-8'))
    if bundle.get('synthetic') or any(row.get('synthetic') for kind in ('products', 'comments', 'videos') for row in bundle.get(kind, [])):
        raise ValueError('Synthetic evidence is not permitted in the acceptance snapshot')
    clean_path = run_root / 'cleaning_w1.json'
    cleaning = json.loads(clean_path.read_text(encoding='utf-8')) if clean_path.exists() else {}
    clean_map = {r.get('evidence_id'): r for r in cleaning.get('rows', [])}
    from .feedback_policy import split_comments, ECOMMERCE
    reviews_enabled = state.get('settings', {}).get('collect_ecommerce_reviews', True)
    active_comments, archived_comments = split_comments(bundle, reviews_enabled)
    comments = unique_comments(active_comments)
    archived_comments = unique_comments(archived_comments)
    destination = Path(destination) if destination is not None else ROOT / '交付' / '千条评论实测' / run_id
    destination.mkdir(parents=True, exist_ok=True)
    platform_rows, full_rows = [], []
    parents_by_platform_id = {}
    for parent in bundle.get('videos', []) + bundle.get('products', []):
        parents_by_platform_id[(parent.get('platform'), str(parent.get('id', '')))] = parent
    for platform, name in PLATFORMS.items():
        enabled = reviews_enabled or platform not in ECOMMERCE
        platform_target = target if enabled else 0
        rows = [r for r in comments if r['platform'] == platform]
        sources = [sanitize(s) for s in bundle.get('sources', []) if s.get('platform') == platform]
        cleaned = [clean_map[r['evidence_id']] for r in rows if r.get('evidence_id') in clean_map]
        valid = [r for r in cleaned if r.get('keep') and r.get('analysis_method') != 'pending']
        parents = [p for kind in ('products', 'videos') for p in bundle.get(kind, [])
                   if p.get('platform') == platform and not p.get('synthetic')]
        decisions = [d for d in state.get('data_gap_decisions', []) if platform in d.get('platforms', [])]
        evidence = {'platform': platform, 'name': name, 'target': platform_target, 'actual_unique_comments': len(rows),
                    'comment_collection_enabled': enabled,
                    'archived_ecommerce_review_count': sum(r.get('platform') == platform for r in archived_comments),
                    'quota_passed': len(rows) >= platform_target if enabled else None, 'shortfall': max(0, platform_target - len(rows)),
                    'cleaning_covered': len(cleaned), 'cleaning_pending': len(rows) - len(cleaned) + sum(r.get('analysis_method') == 'pending' for r in cleaned),
                    'retained': len(valid), 'removed': sum(r.get('keep') is False for r in cleaned),
                    'parent_count': len(parents), 'source_states': sources, 'user_gap_decisions': decisions}
        dom_identity_count = sum(isinstance(r.get('raw'), dict) and 'native_comment_id' in r['raw'] and not r['raw']['native_comment_id'] for r in rows)
        evidence['dom_derived_identity_count'] = dom_identity_count
        evidence['identity_caveat'] = '数量为可区分的反馈记录；无原生ID的DOM记录按可见文本、日期、规格和同屏重数保守识别，不等于独立消费者人数。'
        platform_rows.append(evidence)
        human_rows = []
        for raw in rows:
            c = clean_map.get(raw.get('evidence_id'), {})
            parent = parents_by_platform_id.get((platform, str(raw.get('product_id', ''))), {})
            row = {'平台': name, '视频/帖子': parent.get('title') or parent.get('name') or raw.get('parent_title'),
                   '来源链接': sanitize(raw.get('source_url', '') or parent.get('source_url', '') or parent.get('url', '')),
                   '评论时间': raw.get('published_at'), '评论编号': raw.get('native_comment_id') or raw.get('id'),
                   '评论层级': raw.get('comment_level', 1), '回复对象编号': raw.get('parent_comment_id'),
                   '父对象编号': raw.get('product_id'),
                   '原文': raw.get('original_text_raw') or raw.get('original_text') or raw.get('text', ''),
                   '处理': '待清洗' if not c or c.get('analysis_method') == 'pending' else '保留' if c.get('keep') else '排除',
                   '理由': c.get('reason'), '主题': c.get('themes', []), '痛点': c.get('pain_points', []),
                   '消费者期望': c.get('consumer_expectations', []),
                   '情绪': c.get('sentiment'), '置信度': c.get('confidence'), '采集时间': raw.get('collected_at'),
                   '证据编号': raw.get('evidence_id'), '原始及清洗记录': sanitize({'raw': raw, 'cleaning': c})}
            human_rows.append(row)
        full_rows.extend(human_rows)
        json_out(destination / f'{name}_完整评论与来源.json', sanitize({'run_id': run_id, **evidence, 'parents': parents, 'comments': human_rows}))
        columns = ['平台', '评论编号', '父对象编号', '原文', '处理', '理由', '主题', '痛点', '消费者期望', '情绪', '置信度', '来源链接', '采集时间', '证据编号']
        with (destination / f'{name}_全部评论.csv').open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(columns)
            for row in human_rows:
                values = [json.dumps(row[k], ensure_ascii=False) if isinstance(row[k], (dict, list)) else row[k] for k in columns]
                writer.writerow(["'" + str(v) if isinstance(v, str) and v.startswith(('=', '+', '-', '@')) else v for v in values])
        doc = new_doc(name + ' 评论采集与清洗结果')
        doc.add_paragraph(f'研究品类：{state["category"]}。本次纳入反馈 {len(rows)} 条，目标 {platform_target} 条，差额 {max(0, platform_target-len(rows))} 条。')
        if not enabled:
            doc.add_paragraph('电商评价已按用户要求停用。本平台只分析商品类别、展示价格和销量口径；早期试采评价不进入当前清洗、痛点、期望或排名。')
        doc.add_paragraph(evidence['identity_caveat'])
        table(doc, ['对象数', '已清洗', '保留', '排除', '待清洗', '千条验收'],
              [[len(parents), len(cleaned), len(valid), evidence['removed'], evidence['cleaning_pending'], '不适用' if not enabled else '达到' if evidence['quota_passed'] else '未达到']], [2.4, 2.4, 2.4, 2.4, 2.4, 3.2])
        doc.add_heading('本次采集状态', 1)
        for decision in decisions:
            doc.add_paragraph('本轮处理决定：' + str(decision.get('reason', '用户要求暂缓该来源')))
        for source in sources[:8]:
            text = f'{source.get("kind", "内容检索")}：{source.get("status")}；记录数 {source.get("record_count", 0)}。{source.get("message", "")}'
            doc.add_paragraph(text[:650])
            bad = [s for s in source.get('item_states', []) if s.get('status') not in {'success', 'partial'}]
            if bad:
                doc.add_paragraph('对象状态：' + '；'.join(f'{s.get("id")} {s.get("status")} {s.get("reason", "")}' for s in bad[:4]))
        doc.add_paragraph('相同记录去重；可区分记录表达相同痛点仍保留。全部文本、判定和来源见同平台CSV/JSON，用户提及已脱敏。0条只表示本次未读到，不代表平台没有评论。')
        if human_rows:
            doc.add_page_break()
            doc.add_heading('代表评论与处理结果', 1)
            for index, row in enumerate(human_rows[:5], 1):
                doc.add_paragraph(f'{index}. [{row["处理"]}] {row["原文"][:360]}')
                doc.add_paragraph(f'判定：{row["理由"] or "尚未完成清洗"}\n证据：{row["证据编号"]}')
        doc.save(destination / f'{name}_评论审阅.docx')
    xlsx_rows = [{"平台": row.get("平台"), "视频/帖子": row.get("视频/帖子"), "来源链接": row.get("来源链接"),
                  "评论时间": row.get("评论时间"), "评论": row.get("原文"), "评论层级": row.get("评论层级"),
                  "回复对象编号": row.get("回复对象编号"), "评论编号": row.get("评论编号"),
                  "父内容编号": row.get("父对象编号"), "采集时间": row.get("采集时间"), "清洗状态": row.get("处理"),
                  "证据编号": row.get("证据编号")} for row in full_rows]
    write_comment_workbook(destination / '评论明细.xlsx', xlsx_rows)
    survey = state.get('results', {}).get('survey', {})
    manifest = {'run_id': run_id, 'category': state['category'], 'synthetic': False,
                'wave': 1, 'count_scope': 'canonical_current_and_historical_records',
                'selection_execution_note': selection_execution_note(state),
                'status': state['status'], 'waiting_reason': state.get('waiting_reason'),
                'platforms': platform_rows, 'target_total': sum(p['target'] for p in platform_rows),
                'actual_unique_total': len(comments), 'archived_ecommerce_review_total': len(archived_comments),
                'all_platforms_passed': all(p['quota_passed'] for p in platform_rows if p['comment_collection_enabled']),
                'feedback_policy': {'collect_ecommerce_reviews': reviews_enabled, 'retain_product_prices': True,
                                    'analyze_expectations': state.get('settings', {}).get('analyze_expectations', False)},
                'survey_sample_size': survey.get('sample_size'),
                'data_gap_decisions': state.get('data_gap_decisions', []),
                'selected': state.get('selected'), 'generated_at': store.utcnow(),
                'stage_statuses': [{k: s.get(k) for k in ('key', 'title', 'status', 'message')} for s in state['stages']],
                'count_policy': '按平台原生评论ID计入当前及历史真实记录；无原生ID时按平台及规范证据编号去重。不同原生ID的相同文本分别计数，合成回测排除。数量不等于独立用户数，也不代表有效痛点数。'}
    json_out(destination / '实际验收结果.json', sanitize(manifest))
    doc = new_doc('六平台数据与社交反馈 第一波实际验收报告')
    active_platforms = [p for p in platform_rows if p['comment_collection_enabled']]
    doc.add_paragraph(f'第一波纳入的反馈记录共 {len(comments)} 条，目标 {manifest["target_total"]} 条。达到评论目标的平台 {sum(bool(p["quota_passed"]) for p in active_platforms)}/{len(active_platforms)}。匹配问卷 {survey.get("sample_size", 0)} 份。第二波另见单品研究及对应采集报告，不与本表合并。')
    if not reviews_enabled:
        doc.add_paragraph(f'电商评价已停用，早期试采的{len(archived_comments)}条电商评价只在原始记录留档。电商继续保留品类、价格和销量；社交反馈另做痛点和消费者期望分析。')
    table(doc, ['平台', '目标', '实采', '保留', '差额', '达标'],
          [[p['name'], p['target'] if p['comment_collection_enabled'] else '不适用', p['actual_unique_comments'], p['retained'], p['shortfall'], '不适用' if not p['comment_collection_enabled'] else '是' if p['quota_passed'] else '否'] for p in platform_rows], [2.7, 2.4, 2.4, 2.4, 2.7, 2.6])
    doc.add_heading('流程到达位置', 1)
    doc.add_paragraph(f'实际状态：{state["status"]}。{state.get("waiting_reason") or ""}')
    doc.add_paragraph(manifest['selection_execution_note'])
    doc.add_heading('阶段交付与复核', 1)
    doc.add_paragraph('评论明细.xlsx 为跨平台统一人读格式；每个平台另有审阅文档、CSV和JSON。无评论的平台交付受阻状态。AI 分析使用内部证据格式，不直接读取此人读工作簿。')
    doc.add_paragraph(manifest['count_policy'])
    doc.save(destination / '六平台实测总报告.docx')
    heads = ['平台', '目标', '实采', '保留', '差额', '达标']
    cells = [[p['name'], p['target'] if p['comment_collection_enabled'] else '不适用', p['actual_unique_comments'], p['retained'], p['shortfall'], '不适用' if not p['comment_collection_enabled'] else '是' if p['quota_passed'] else '否'] for p in platform_rows]
    body = '<table><tr>' + ''.join('<th>'+x+'</th>' for x in heads) + '</tr>'
    body += ''.join('<tr>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in r)+'</tr>' for r in cells)+'</table>'
    body += '<h2>流程状态</h2><p>'+html.escape(state['status']+' '+(state.get('waiting_reason') or ''))+'</p>'
    body += '<p>'+html.escape(manifest['selection_execution_note'])+'</p><p>本表仅为第一波采集验收；第二波单品报告独立交付。</p>'
    body += '<h2>实际阶段</h2>' + ''.join('<p>'+html.escape(s['title']+'：'+s['status'])+'</p>' for s in state['stages'])
    (destination/'实测结果总览.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>六平台数据实测</title><style>body{font:16px/1.7 system-ui,Microsoft YaHei;max-width:1050px;margin:40px auto;padding:20px}table{border-collapse:collapse;width:100%}th,td{border:1px solid #ddd;padding:12px;text-align:left}th{background:#173c4b;color:white}</style><h1>六平台数据与社交反馈实测</h1><p>本次纳入 '+str(len(comments))+' / '+str(manifest['target_total'])+' 条；按当前口径保留真实反馈。电商评价是否启用以表格的不适用标记和JSON口径为准。</p>'+body+'</html>', encoding='utf-8')
    files = [{'file': str(p.relative_to(destination)), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'bytes': p.stat().st_size}
             for p in sorted(destination.iterdir()) if p.is_file() and p.name != '交付文件校验.json']
    json_out(destination/'交付文件校验.json', {'run_id': run_id, 'files': files})
    return manifest, destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_id')
    parser.add_argument('--target', type=int, default=1000)
    args = parser.parse_args()
    if args.target < 1:
        raise ValueError('target must be positive')
    result, directory = export(args.run_id, args.target)
    stage_count = export_stage_files(args.run_id, directory)
    print(json.dumps({'run_id': args.run_id, 'output': str(directory), 'status': result['status'],
                      'stage_file_count': stage_count,
                      'actual_unique_total': result['actual_unique_total'], 'platforms': [
                          {k: p[k] for k in ('name', 'actual_unique_comments', 'retained', 'shortfall')} for p in result['platforms']]}, ensure_ascii=False))


def export_stage_files(run_id, destination):
    """Package the software's existing verified stage artifacts, without new analysis."""
    state = store.get(run_id)
    if state['status'] == 'running':
        raise ValueError('Wait for the analysis to pause before packaging stage files')
    destination = Path(destination)
    folder = destination / '各阶段产物'
    folder.mkdir(exist_ok=True)
    grouped, count = {}, 0
    for item in state['artifacts']:
        if item.get('stage') == 'acceptance':
            continue
        source = Path(item['path']).resolve()
        if not source.is_relative_to(store.run_dir(run_id).resolve()):
            raise ValueError('Stage artifact escaped its research run')
        if hashlib.sha256(source.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Stage artifact changed: ' + source.name)
        shutil.copy2(source, folder/source.name)
        grouped.setdefault(item.get('stage', '其他'), []).append(source.name)
        count += 1
    wave = state.get('results', {}).get('wave1', {})
    expectations = state.get('results', {}).get('expectations_wave1', {}).get('summary', {})
    cleaning = state.get('results', {}).get('cleaning_wave1', {})
    labels = {'brief': '研究范围和任务书', 'survey': '主动调研 问卷', 'collection_wave1': '最初采集快照 包含后续已归档评价',
        'taxonomy_wave1': '产品形态归类', 'products_cleaning_wave1': '商品清洗和价格销量核验',
        'cleaning_wave1': '社交反馈清洗', 'expectations_wave1': '消费者期望及语义复核', 'wave1': '第一波完整排名和两张星云图',
        'videos_wave1': '社交内容汇总'}
    body = '<h1>文物文创第一波实测交付</h1>' if state['category'] == '文物文创' else '<h1>'+html.escape(state['category'])+' 第一波实测交付</h1>'
    body += '<p>当前停在人工选品确认。第二波单品研究尚未开始。</p>' if state['status'] == 'waiting_product_confirmation' else '<p>'+html.escape(state['status'])+'</p>'
    body += f'<p>社交反馈输入 {cleaning.get("input_count", "待完成")} 条，保留 {cleaning.get("retained_count", "待完成")} 条。复核确认消费者期望 {expectations.get("expectation_count", "待完成")} 条。</p>'
    body += '<p>电商保留品类、价格和销量，评价按当前要求停用。最初采集快照属于过程留档，当前清洗和结论以最终报告为准。评论数量不等于独立消费者人数。</p>'
    body += '<p><a href="六平台实测总报告.docx">先看六平台实测总报告 Word</a></p>'
    body += '<h2>统一评论明细</h2><p><a href="评论明细.xlsx">下载跨平台评论明细 Excel</a>，列为平台、父内容、来源链接、评论时间、评论原文及清洗状态。</p>'
    body += '<h2>各平台评论与全部明细</h2><ul>'
    for platform_name in PLATFORMS.values():
        links = []
        for suffix in ('评论审阅.docx', '全部评论.csv', '完整评论与来源.json'):
            name = platform_name + '_' + suffix
            links.append('<a href="'+html.escape(name, quote=True)+'">'+html.escape(suffix)+'</a>')
        body += '<li>' + platform_name + '：' + '　'.join(links) + '</li>'
    body += '</ul>'
    if wave.get('recommendation'):
        body += '<h2>本轮建议与限制</h2><p>'+html.escape(wave['recommendation'].get('rationale', ''))+'</p>'
    for stage, files in grouped.items():
        body += '<h2>'+html.escape(labels.get(stage, stage))+'</h2><ul>'
        for name in sorted(files, key=lambda n: (not n.endswith('.docx'), n)):
            body += '<li><a href="各阶段产物/'+html.escape(name, quote=True)+'">'+html.escape(name)+'</a></li>'
        body += '</ul>'
    (destination/'从这里看结果.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>第一波研究交付</title><style>body{max-width:1000px;margin:32px auto;padding:20px;font:16px/1.8 system-ui,Microsoft YaHei;color:#14262f}h1{font-size:28px}h2{margin-top:28px}a{color:#165d86}li{overflow-wrap:anywhere}</style>'+body+'</html>',encoding='utf-8')
    files = [{'file': str(p.relative_to(destination)), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'bytes': p.stat().st_size}
             for p in sorted(destination.rglob('*')) if p.is_file() and p.name != '交付文件校验.json']
    json_out(destination/'交付文件校验.json', {'run_id': run_id, 'files': files})
    return count


if __name__ == '__main__':
    main()
