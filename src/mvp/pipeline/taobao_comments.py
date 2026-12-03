"""Extend pinned taobao-review-playwright's MIT selectors using the live session.

The prepared Taobao/Tmall browser performs normal product/review navigation.
No cookies are copied into a different browser and no account fields are read.
"""
from datetime import datetime, timezone
import re
import time
from urllib.parse import urlparse

from .taobao_visible import _canonical_product_url
from .visible_paging import read_pages
from .collection_diagnostics import record, product_panel_snapshot

_CARDS = 'div[class^="Comment--"], [data-comment-id], [class*="commentItem"], [class*="RateItem"]'
_DOM = """(elements,limit)=>{
  const visible=e=>!!e&&e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0;
  const read=(e,selectors)=>{for(const s of selectors){const n=e.querySelector(s);if(visible(n))return(n.innerText||'').trim()}return ''};
  const rows=[];for(let i=0;i<elements.length&&rows.length<limit;i++){
    const e=elements[i];if(!visible(e))continue;
    let text=read(e,['div[class^="contentWrapper--"] div[class^="content--"]','[class*="comment-content"]','[class*="rateContent"]','[class*="reviewContent"]']);
    if(!text)continue;text=text.replace(/@[^\\s@]+/g,'[用户提及已脱敏]');
    rows.push({text,native_comment_id:e.getAttribute('data-comment-id')||null,
      published_at:read(e,['div[class^="meta--"]','[class*="rateDate"]','[class*="reviewDate"]'])||null,
      source_position:i+1});
  }return rows;
}"""
_ABNORMAL = re.compile(r'访问异常提示|当前访问存在异常|恢复正常访问方式')
_BLOCK = re.compile(r'请(?:先)?登录|登录后查看|扫码登录|请完成验证|安全验证|拖动滑块|访问受限|访问被拒绝|验证码登录|访问异常提示|当前访问存在异常|恢复正常访问方式')
_CONTROLS = [re.compile(r'^(?:用户评价|宝贝评价|商品评价|累计评价|评价)(?:[\s·:：（(0-9.万亿+＋]|$)'),
             re.compile(r'^(?:查看全部评价|查看全部评论|全部评价|展开全部评价)(?:[\s·:：（(0-9.万亿+＋]|$)')]


def _diagnostics(page):
    """Keep structural diagnostics only; no account fields, cookies or tokens."""
    selectors = ['div[class^="Comment--"]', '[class*="commentItem"]', '[class*="RateItem"]',
                 '[class*="contentWrapper"]', '[class*="rateContent"]', '[class*="reviewContent"]',
                 '[class*="Comment"]', '[class*="comment"]', '[class*="evaluate"]', 'iframe']
    return {"page_path": urlparse(page.url).path, "page_title": page.title(),
            "frames": page.locator('iframe').evaluate_all("nodes=>nodes.map(e=>{try{let u=new URL(e.src,location.href);return{host:u.hostname,path:u.pathname,visible:e.getBoundingClientRect().width>0}}catch{return{host:'',path:'',visible:false}}})"),
            "document_state": page.evaluate("()=>({ready:document.readyState,body_text_length:(document.body?.innerText||'').length})"),
            "selector_counts": {s: page.locator(s).count() for s in selectors},
            "review_labels": page.get_by_text(re.compile('评价')).evaluate_all(
                "nodes=>nodes.filter(e=>e.getBoundingClientRect().width>0).map(e=>(e.innerText||'').trim()).filter(t=>t&&t.length<70).slice(0,16)"),
            "state_labels": [label for label in ['请登录', '宝贝不存在', '商品已下架', '页面不存在', '暂无评价', '该商品已失效', '访问页面出错', '页面加载失败']
                             if page.get_by_text(label, exact=False).count()]}


def _matches(url, item_id, platform):
    found = _canonical_product_url(url, platform)
    return bool(found and found[0] == item_id)


def _blocked(page):
    if (urlparse(page.url).hostname or '') in {'login.taobao.com', 'login.tmall.com', 'passport.taobao.com'}:
        return True
    for node in (page.locator('iframe[src*="captcha"],iframe[src*="verify"]'), page.get_by_text(_BLOCK)):
        for i in range(min(node.count(), 3)):
            if node.nth(i).is_visible():
                return True
    return False


def _blocked_reason(page):
    nodes = page.get_by_text(_ABNORMAL)
    if any(nodes.nth(i).is_visible() for i in range(min(nodes.count(), 3))):
        return 'official_abnormal_access_notice'
    return 'official_login_or_verification_required'


def read_taobao_comments(item_id, *, platform, content_gate, port=9252, limit=100, timeout_seconds=30):
    if platform not in {'taobao', 'tmall'} or not isinstance(item_id, str) or not re.fullmatch(r'[0-9]{1,24}', item_id):
        raise ValueError('explicit official Alibaba product required')
    if type(port) is not int or not 1024 <= port <= 65535 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('invalid port or comment limit')
    if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 90:
        raise ValueError('invalid time budget')
    gate = content_gate if isinstance(content_gate, dict) else {}
    target = gate.get('source_url', '')
    result = {'status': 'content_gate_blocked', 'comments': [], 'item_id': item_id, 'platform': platform,
              'source_url': target, 'review_control_clicks': 0}
    if (not _matches(target, item_id, platform) or str(gate.get('id')) != item_id or gate.get('platform') != platform
            or gate.get('content_relevance') != 'relevant' or not gate.get('content_relevance_model') or not gate.get('content_text')
            or gate.get('requires_heritage_evidence') and not gate.get('scope_evidence_valid')):
        return result
    deadline = time.monotonic() + timeout_seconds
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=max(1, int(timeout_seconds * 1000)))
            contexts = [c for c in browser.contexts if any((urlparse(p.url).hostname or '') in {'www.taobao.com', 's.taobao.com', 'item.taobao.com', 'www.tmall.com', 'list.tmall.com', 'detail.tmall.com'} for p in c.pages)]
            if len(contexts) != 1:
                return {**result, 'status': 'action_required', 'reason': 'one_prepared_alibaba_context_required'}
            page = next((p for p in contexts[0].pages if _matches(p.url, item_id, platform)), None)
            owns_page = page is None
            if owns_page:
                page = contexts[0].new_page()
            try:
                if owns_page:
                    page.goto(target, wait_until='domcontentloaded', timeout=max(1, int((deadline - time.monotonic()) * 1000)))
                if _blocked(page):
                    output = {**result, 'status': 'action_required', 'reason': _blocked_reason(page)}
                    record(platform, item_id, output)
                    return output
                if not _matches(page.url, item_id, platform):
                    return {**result, 'status': 'unexpected_navigation', 'reason': 'left_reviewed_product'}
                for pattern in _CONTROLS:
                    control_deadline = min(deadline, time.monotonic() + 4.0)
                    while time.monotonic() < control_deadline and not _blocked(page):
                        nodes = page.get_by_text(pattern)
                        control = next((nodes.nth(i) for i in range(min(nodes.count(), 6)) if nodes.nth(i).is_visible()), None)
                        if control is not None:
                            control.click(timeout=max(1, int((deadline - time.monotonic()) * 1000)))
                            result['review_control_clicks'] += 1
                            page.wait_for_timeout(500)
                            break
                        if page.locator(_CARDS).count():
                            break
                        page.wait_for_timeout(250)
                observed = read_pages(page, _CARDS, _DOM, limit, deadline, blocked=_blocked,
                                      validate=lambda p: _matches(p.url, item_id, platform))
                rows = observed.pop('rows')
                comments = [{**r, 'id': str(r.get('native_comment_id') or item_id + ':' + r['observation_key']),
                             'product_id': item_id, 'platform': platform, 'source_url': target,
                             'product_name': gate.get('name'), 'synthetic': False,
                             'collected_at': datetime.now(timezone.utc).isoformat(),
                             'acquisition': 'official_visible_reviews_live_session_after_deepseek_relevance'} for r in rows]
                status = ('partial' if observed['stop_reason'] in {'action_required', 'unexpected_navigation'} else 'success') if comments else 'action_required' if observed['stop_reason'] == 'action_required' else 'no_visible_comments'
                output = {**result, **observed, 'status': status, 'comments': comments,
                          'diagnostics': _diagnostics(page) if not comments else {}}
                if not comments:
                    output['diagnostics']['developer_panel_snapshot'] = product_panel_snapshot(page, platform)
                    if observed['stop_reason'] == 'action_required':
                        output['reason'] = _blocked_reason(page)
                record(platform, item_id, output)
                return output
            finally:
                if owns_page:
                    page.close(run_before_unload=False)
    except Exception as error:
        return {**result, 'status': 'timeout' if 'timeout' in type(error).__name__.lower() else 'failed', 'error_type': type(error).__name__}
