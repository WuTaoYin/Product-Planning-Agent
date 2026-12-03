"""Execute the actual extraction JS with offline DOM-shaped fixture nodes.

This covers the extraction/validation algorithm without launching a browser;
it does not claim a live platform DOM layout has been verified.
"""
import json
import shutil
import subprocess

import pytest

from mvp.pipeline import xhs_native as x

NODE = shutil.which('node')
pytestmark = pytest.mark.skipif(NODE is None, reason='Node is needed for offline extraction JavaScript')
ID = '66ab12345678901234567890'
URL = 'https://www.xiaohongshu.com/explore/' + ID
HARNESS = r'''
const fs=require('node:fs');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
global.document={location:{origin:'https://www.xiaohongshu.com'},readyState:'complete'};
global.getComputedStyle=el=>({visibility:el.visibility||'visible',display:el.display||'block'});
const element=data=>({...data,innerText:data.text||'',getBoundingClientRect(){return {width:data.hidden?0:100,height:data.hidden?0:30};},
  getAttribute(name){return (data.attrs||{})[name]||null;}});
const cards=input.cards.map(card=>({...element(card),
  querySelectorAll(selector){if(selector!=='a[href]')throw Error('unexpected link selector');return (card.links||[]).map(element);},
  querySelector(selector){if(selector!=='.title,[class*="title"]')throw Error('unexpected title selector');return card.title?element(card.title):null;}}));
const extract=eval('('+input.script+')');
process.stdout.write(JSON.stringify(extract(cards,input.limit)));
'''


def extract(cards, limit=5):
    completed = subprocess.run([NODE, '-e', HARNESS], input=json.dumps({
        'script': x._SEARCH_DOM, 'cards': cards, 'limit': limit}), capture_output=True,
        text=True, encoding='utf-8', timeout=5, check=True)
    return json.loads(completed.stdout)


def card(href=URL, title='文创', **changes):
    return {'links': [{'attrs': {'href': href}}], 'title': {'text': title}, **changes}


def test_actual_extractor_counts_visible_link_and_title_rejections():
    snapshot = extract([card(hidden=True), card(href='https://evil.example/explore/' + ID),
        card(title=''), card(), card(visibility='hidden')])
    assert len(snapshot['rows']) == 1 and snapshot['rows'][0]['noteId'] == ID
    assert snapshot['diagnostics'] == {'candidate_card_count': 5, 'scanned_card_count': 5,
        'visible_card_count': 3, 'matching_link_card_count': 2, 'nonempty_title_card_count': 1,
        'extracted_row_count': 1, 'document_ready_state': 'complete',
        'dom_rejection_counts': {'hidden_card': 2, 'missing_official_link': 1, 'missing_title': 1},
        'scan_stopped_at_limit': False}


def test_actual_extractor_does_not_fill_empty_cards_and_obeys_bound():
    assert extract([])['diagnostics']['candidate_card_count'] == 0
    snapshot = extract([card(), card(), card()], limit=1)
    assert len(snapshot['rows']) == 1
    assert snapshot['diagnostics']['candidate_card_count'] == 3
    assert snapshot['diagnostics']['scanned_card_count'] == 1
    assert snapshot['diagnostics']['scan_stopped_at_limit'] is True


def test_extractor_rows_and_python_validator_report_duplicate_ids_and_conflicting_tokens():
    snapshot = extract([card(href=URL+'?xsec_token=first'), card(href=URL+'?xsec_token=second')])
    diagnostics = {}
    items = x._items(snapshot['rows'], '文创', 'search', 5, diagnostics=diagnostics)
    assert len(items) == 1 and items[0]['xsec_token'] == 'first'
    assert diagnostics['validation_rejection_counts']['duplicate_note_id'] == 1
    snapshot['rows'][0]['xsec_token'] = 'different'
    diagnostics = {}
    items = x._items(snapshot['rows'][:1], '文创', 'search', 5, diagnostics=diagnostics)
    assert items == [] and diagnostics['validation_rejection_counts']['access_token_mismatch'] == 1


def test_extractor_prefers_original_visible_token_link_and_retains_text():
    source = card()
    source['links'].append({'attrs': {'href': URL+'?xsec_token=bound'}})
    source['title']['text'] = '  文创[陶瓷]😍\n原文  '
    row, = extract([source])['rows']
    assert row['xsec_token'] == 'bound' and row['title'] == '文创[陶瓷]😍\n原文'
    assert row['href'] == URL+'?xsec_token=bound'
