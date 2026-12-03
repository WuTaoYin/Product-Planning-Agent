"""Read reviewed Xiaohongshu notes' rendered comments using the prepared session.

Visible selectors extend cn-scraper-mcp's pinned MIT comment DOM fallback. The
site handles its ordinary scrolling/loading; no signed request is constructed.
"""
from datetime import datetime, timezone
import re
import time
from urllib.parse import urlencode, urlparse

from .visible_paging import read_pages
from .collection_diagnostics import record

_SELECTOR = '.comment-item, [data-comment-id], [class*="commentItem"]'
_DOM = """(elements,limit)=>{
  const visible=e=>!!e&&e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0;
  const read=(e,selectors)=>{for(const s of selectors){const n=e.querySelector(s);if(visible(n))return(n.innerText||'').trim()}return ''};
  const rows=[];for(let i=0;i<elements.length&&rows.length<limit;i++){
    const e=elements[i];if(!visible(e))continue;
    let text=read(e,['.content .note-text','.comment-content','[class*="comment-content"]','[class*="commentContent"]','.content']);
    if(!text)continue;text=text.replace(/@[^\\s@]+/g,'[用户提及已脱敏]');
    rows.push({text,native_comment_id:e.getAttribute('data-comment-id')||null,
      published_at:read(e,['.date','.time','[class*="comment-time"]'])||null,
      source_position:i+1});
  }return rows;
}"""
_BLOCK = re.compile(r'请先登录|登录后查看|扫码登录|请完成验证|安全验证|拖动滑块|访问受限|IP存在风险')


def _note_matches(url, note_id):
    p = urlparse(url)
    return p.hostname in {'xiaohongshu.com', 'www.xiaohongshu.com'} and p.path.rstrip('/') == '/explore/' + note_id


def _blocked(page):
    for node in (page.locator('iframe[src*="captcha"],iframe[src*="verify"]'), page.get_by_text(_BLOCK)):
        for i in range(min(node.count(), 3)):
            if node.nth(i).is_visible():
                return True
    return urlparse(page.url).path.startswith(('/login', '/captcha'))


def read_xhs_comments(note_id, *, content_gate, port=9255, limit=100, timeout_seconds=30, xsec_token=None):
    if not isinstance(note_id, str) or not re.fullmatch(r'[a-fA-F0-9]{24}', note_id):
        raise ValueError('explicit XHS note id required')
    if type(port) is not int or not 1024 <= port <= 65535 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('invalid port or comment limit')
    if type(timeout_seconds) not in (float, int) or not 1 <= timeout_seconds <= 90:
        raise ValueError('invalid time budget')
    result = {'status': 'content_gate_blocked', 'comments': [], 'source_url': 'https://www.xiaohongshu.com/explore/' + note_id}
    gate = content_gate if isinstance(content_gate, dict) else {}
    if (gate.get('id') != note_id or gate.get('relevance') != 'relevant' or not gate.get('relevance_model')
            or not gate.get('summary') or gate.get('requires_heritage_evidence') and not gate.get('scope_evidence_valid')):
        return result
    deadline = time.monotonic() + timeout_seconds
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=max(1, int(timeout_seconds * 1000)))
            contexts = [c for c in browser.contexts if any(urlparse(p.url).hostname in {'xiaohongshu.com', 'www.xiaohongshu.com'} for p in c.pages)]
            if len(contexts) != 1:
                return {**result, 'status': 'action_required', 'reason': 'one_prepared_xhs_context_required'}
            page = next((p for p in contexts[0].pages if _note_matches(p.url, note_id)), None)
            owns_page = page is None
            if owns_page:
                page = contexts[0].new_page()
            try:
                if owns_page:
                    query = '?' + urlencode({'xsec_token': xsec_token, 'xsec_source': 'pc_search'}) if xsec_token else ''
                    page.goto(result['source_url'] + query, wait_until='domcontentloaded', timeout=max(1, int((deadline - time.monotonic()) * 1000)))
                observed = read_pages(page, _SELECTOR, _DOM, limit, deadline, blocked=_blocked, validate=lambda p: _note_matches(p.url, note_id))
                rows = observed.pop('rows')
                comments = [{**r, 'id': str(r.get('native_comment_id') or note_id + ':' + r['observation_key']),
                             'platform': 'xiaohongshu', 'product_id': note_id, 'source_url': result['source_url'],
                             'collected_at': datetime.now(timezone.utc).isoformat(), 'synthetic': False,
                             'acquisition': 'official_visible_note_comments_after_deepseek_relevance'} for r in rows]
                status = ('partial' if observed['stop_reason'] in {'action_required', 'unexpected_navigation'} else 'success') if comments else 'action_required' if observed['stop_reason'] == 'action_required' else 'no_visible_comments'
                output = {**result, **observed, 'status': status, 'comments': comments,
                        'diagnostics': {'page_path': urlparse(page.url).path,
                            'comment_card_count': page.locator(_SELECTOR).count(),
                            'state_labels': [label for label in ['笔记暂时无法浏览', '当前内容无法展示', '暂时没有评论', '还没有评论']
                                             if page.get_by_text(label, exact=False).count()]} if not comments else {}}
                record('xiaohongshu', note_id, output)
                return output
            finally:
                if owns_page:
                    page.close(run_before_unload=False)
    except Exception as error:
        return {**result, 'status': 'timeout' if 'timeout' in type(error).__name__.lower() else 'failed', 'error_type': type(error).__name__}
