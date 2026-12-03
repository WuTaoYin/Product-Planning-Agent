"""Bounded visible XHS search readiness through an explicit local CDP session.

Search-card logic is adapted from cn-scraper-mcp (MIT), fixed commit
f878f78f844ea55b48bdc39166ce96a07c7b8939, engines/xiaohongshu.py.
Its LICENSE remains under third_party/cn-scraper-mcp. This adapter adds visible
card checks, a shared deadline, owned-page cleanup and explicit page states.
No detail body, AI summary, comments, account metadata or hidden state is read.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
import time
from urllib.parse import parse_qs, quote, urlparse


_HOSTS = {'xiaohongshu.com', 'www.xiaohongshu.com'}
_CARDS = 'section.note-item'
_BLOCK = re.compile(r'请通过验证|请完成验证|安全验证|拖动滑块|滑动验证|请输入验证码|IP存在风险|IP 存在风险|登录后查看|登录后搜索')
_NOTE_PATH = re.compile(r'^/(?:explore|search_result|discovery/item)/([0-9a-f]{16,32})/?$')
_SEARCH_DOM = """(elements,limit) => {
  const visible=el=>!!el&&el.getBoundingClientRect().width>0&&el.getBoundingClientRect().height>0
    &&getComputedStyle(el).visibility!=='hidden'&&getComputedStyle(el).display!=='none';
  const rows=[],counts={candidate_card_count:Math.min(elements.length,1000000),scanned_card_count:0,
    visible_card_count:0,matching_link_card_count:0,nonempty_title_card_count:0,extracted_row_count:0,
    document_ready_state:document.readyState,dom_rejection_counts:{hidden_card:0,missing_official_link:0,missing_title:0}};
  for(let position=0;position<elements.length&&rows.length<limit;position++){
    const card=elements[position];
    counts.scanned_card_count=Math.min(counts.scanned_card_count+1,1000000);
    if(!visible(card)){counts.dom_rejection_counts.hidden_card++;continue;}
    counts.visible_card_count++;
    const links=Array.from(card.querySelectorAll('a[href]'));
    let selected=null;
    for(const link of links){
      if(!visible(link))continue;
      try{
        const u=new URL(link.getAttribute('href')||'',document.location.origin);
        const match=u.pathname.match(/^\\/(?:explore|search_result|discovery\\/item)\\/([0-9a-f]{16,32})\\/?$/);
        if(u.protocol!=='https:'||!['xiaohongshu.com','www.xiaohongshu.com'].includes(u.hostname)||!match)continue;
        selected={link,url:u,id:match[1]};
        if(u.searchParams.get('xsec_token'))break;
      }catch{}
    }
    if(!selected){counts.dom_rejection_counts.missing_official_link++;continue;}
    counts.matching_link_card_count++;
    const titleNode=card.querySelector('.title,[class*="title"]');
    let title=visible(titleNode)?(titleNode.innerText||'').trim():'';
    if(!title)title=(selected.link.getAttribute('aria-label')||'').trim()||(selected.link.innerText||'').trim();
    if(!title){counts.dom_rejection_counts.missing_title++;continue;}
    counts.nonempty_title_card_count++;
    rows.push({noteId:selected.id,title,href:selected.url.href,
      xsec_token:selected.url.searchParams.get('xsec_token')||'',source_position:position+1,visible:true});
  }
  counts.extracted_row_count=rows.length;
  counts.scan_stopped_at_limit=rows.length>=limit&&counts.scanned_card_count<elements.length;
  return {rows,diagnostics:counts};
}"""


_COUNT_FIELDS = ('candidate_card_count', 'scanned_card_count', 'visible_card_count',
    'matching_link_card_count', 'nonempty_title_card_count', 'extracted_row_count',
    'validation_input_count', 'validation_examined_count', 'accepted_item_count',
    'rejected_item_count', 'returned_count', 'card_extraction_attempts')
_REJECTIONS = {'dom_rejection_counts': ('hidden_card', 'missing_official_link', 'missing_title'),
    'validation_rejection_counts': ('invalid_row', 'invalid_fields', 'invalid_link',
        'duplicate_note_id', 'access_token_mismatch')}
_DIAGNOSTIC_ENUMS = {
    'status': {'available', 'unavailable', 'needs_human'},
    'reason': {'not_started', 'timeout_before_page', 'timeout', 'reader_failed',
        'one_prepared_xhs_context_required', 'browser_error_page', 'navigation_pending',
        'official_ip_risk', 'official_login_or_verification_required',
        'unexpected_query_or_navigation', 'first_rendered_search_cards_only',
        'no_rendered_cards_before_deadline', 'no_rendered_search_cards'},
    'document_ready_state': {'loading', 'interactive', 'complete'},
    'page_host': _HOSTS | {'chromewebdata', 'none', 'other'},
    'page_path': {'/search_result', '/login', '/passport', '/404', '/explore', 'other'},
    'temporary_page_status': {'not_created', 'reused', 'closed', 'retained_for_human'},
    'card_diagnostics_basis': {'latest_visible_dom_observation'},
    'extraction_state': {'no_candidate_cards', 'no_visible_cards', 'visible_candidates_not_extracted',
        'extracted_rows_rejected', 'accepted_cards'},
}


def safe_search_diagnostics(observed: dict) -> dict:
    """Copy only bounded counts/enums; never page text, auth URLs or credentials."""
    result = {}
    for key, allowed in _DIAGNOSTIC_ENUMS.items():
        value = observed.get(key)
        if isinstance(value, str) and value in allowed:
            result[key] = value
    for key in ('error_type', 'navigation_error_type'):
        value = observed.get(key)
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', value):
            result[key] = value
    code = observed.get('navigation_error_code')
    if isinstance(code, str) and re.fullmatch(r'(?:net::ERR_[A-Z_]{1,70}|[A-Za-z][A-Za-z0-9_]{0,79})', code):
        result['navigation_error_code'] = code
    for key in ('existing_page_reused', 'sample_complete', 'query_matches',
                'scan_stopped_at_limit', 'verification_page_retained'):
        if isinstance(observed.get(key), bool):
            result[key] = observed[key]
    elapsed = observed.get('elapsed_seconds')
    if not isinstance(elapsed, bool) and isinstance(elapsed, (int, float)) and 0 <= elapsed <= 86400 and math.isfinite(elapsed):
        result['elapsed_seconds'] = elapsed
    at = observed.get('observed_at')
    if isinstance(at, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})', at):
        try:
            datetime.fromisoformat(at)
            result['observed_at'] = at
        except ValueError:
            pass
    for key in _COUNT_FIELDS:
        value = observed.get(key)
        if type(value) is int and 0 <= value <= 1000000:
            result[key] = value
    for key, names in _REJECTIONS.items():
        values = observed.get(key)
        if isinstance(values, dict):
            result[key] = {name: values[name] for name in names
                if type(values.get(name)) is int and 0 <= values[name] <= 1000000}
    states = observed.get('observed_page_states')
    if isinstance(states, list):
        allowed = {'navigation_error', 'browser_error_page', 'navigation_pending', 'official_ip_risk',
            'official_login_page', 'unexpected_query_or_navigation', 'official_login_or_verification',
            'official_search_loading', 'available'}
        result['observed_page_states'] = [state for state in states[:20] if isinstance(state, str) and state in allowed]
    return result


def _official_page(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return (parsed.scheme == 'https' and parsed.hostname in _HOSTS and parsed.username is None
                and parsed.password is None and parsed.port in {None, 443})
    except ValueError:
        return False


def _page_binding(page, keyword, result):
    parsed = urlparse(page.url)
    host, path = parsed.hostname, parsed.path.rstrip('/')
    result.update(page_host=host if host in _HOSTS | {'chromewebdata'} else 'none' if host is None else 'other',
        page_path=path if path in _DIAGNOSTIC_ENUMS['page_path'] else 'other',
        query_matches=_same_search(page.url, keyword))


def _same_search(url: str, keyword: str) -> bool:
    try:
        parsed = urlparse(url)
        return (parsed.scheme == 'https' and parsed.hostname in _HOSTS
                and parsed.username is None and parsed.password is None and parsed.port in {None, 443}
                and parsed.path.rstrip('/') == '/search_result'
                and parse_qs(parsed.query).get('keyword') == [keyword])
    except ValueError:
        return False


def _visible_node(locator):
    for index in range(min(locator.count(), 20)):
        node = locator.nth(index)
        if node.is_visible():
            return node
    return None


def _blocked(page) -> bool:
    return (_visible_node(page.locator('iframe[src*="captcha"],iframe[src*="verify"],.login-container,.login-modal')) is not None
            or _visible_node(page.get_by_text(_BLOCK)) is not None)


def _items(rows: list, keyword: str, search_url: str, limit: int, *, diagnostics=None) -> list[dict]:
    result, seen = [], set()
    rejected = dict.fromkeys(_REJECTIONS['validation_rejection_counts'], 0)
    examined = 0
    for row in rows:
        examined += 1
        if not isinstance(row, dict) or row.get('visible') is not True:
            rejected['invalid_row'] += 1
            continue
        identifier, title, href = row.get('noteId'), row.get('title'), row.get('href')
        if not (isinstance(identifier, str) and isinstance(title, str) and title.strip()
                and len(title) <= 2000 and isinstance(href, str)):
            rejected['invalid_fields'] += 1
            continue
        try:
            parsed = urlparse(href)
            match = _NOTE_PATH.fullmatch(parsed.path)
            if (parsed.scheme != 'https' or parsed.hostname not in _HOSTS or parsed.username is not None
                    or parsed.password is not None or parsed.port not in {None, 443}
                    or not match or match.group(1) != identifier):
                rejected['invalid_link'] += 1
                continue
        except ValueError:
            rejected['invalid_link'] += 1
            continue
        if identifier in seen:
            rejected['duplicate_note_id'] += 1
            continue
        token = parse_qs(parsed.query).get('xsec_token', [''])[0]
        # A token may be absent, but a conflicting token must never be rebound.
        if row.get('xsec_token', '') != token:
            rejected['access_token_mismatch'] += 1
            continue
        seen.add(identifier)
        canonical = f'https://www.xiaohongshu.com/explore/{identifier}'
        result.append({'id': identifier, 'noteId': identifier, 'title': title.strip(),
            'url': canonical, 'href': canonical, 'xsec_token': token,
            'detail_access_token_present': bool(token), 'likes': None,
            'search_keyword': keyword, 'search_url': search_url, 'search_rank': len(result)+1,
            'source_basis': 'official_rendered_search_card', 'content_basis': 'search_metadata_only',
            'summary': '', 'summary_origin': 'unavailable'})
        if len(result) >= limit:
            break
    if diagnostics is not None:
        diagnostics.update(validation_input_count=len(rows), validation_examined_count=examined,
            accepted_item_count=len(result), rejected_item_count=sum(rejected.values()),
            validation_rejection_counts=rejected)
    return result


def _trace(result: dict, state: str) -> None:
    if state not in result['observed_page_states']:
        result['observed_page_states'].append(state)


def _read_page(page, keyword: str, limit: int, deadline: float, result: dict) -> dict:
    last_state = 'no_rendered_search_cards'
    while time.monotonic() < deadline:
        _page_binding(page, keyword, result)
        parsed = urlparse(page.url)
        if parsed.scheme in {'chrome-error', 'edge-error'} or parsed.hostname == 'chromewebdata':
            last_state = 'browser_error_page'
            _trace(result, last_state)
        elif page.url in {'about:blank', ''}:
            last_state = 'navigation_pending'
            _trace(result, last_state)
        elif _official_page(page.url) and parse_qs(parsed.query).get('error_code') == ['300012']:
            _trace(result, 'official_ip_risk')
            result.update(status='needs_human', reason='official_ip_risk')
            return result
        elif _official_page(page.url) and ('login' in parsed.path or 'passport' in parsed.path):
            _trace(result, 'official_login_page')
            result.update(status='needs_human', reason='official_login_or_verification_required')
            return result
        elif not _same_search(page.url, keyword):
            _trace(result, 'unexpected_query_or_navigation')
            result.update(status='unavailable', reason='unexpected_query_or_navigation')
            return result
        elif _blocked(page):
            _trace(result, 'official_login_or_verification')
            result.update(status='needs_human', reason='official_login_or_verification_required')
            return result
        else:
            last_state = 'official_search_loading'
            _trace(result, last_state)
            snapshot = page.locator(_CARDS).evaluate_all(_SEARCH_DOM, limit)
            rows = snapshot['rows']
            result.update(safe_search_diagnostics(snapshot['diagnostics']))
            result['card_diagnostics_basis'] = 'latest_visible_dom_observation'
            result['card_extraction_attempts'] = result.get('card_extraction_attempts', 0) + 1
            items = _items(rows, keyword, page.url, limit, diagnostics=result)
            result['extraction_state'] = ('accepted_cards' if items else
                'no_candidate_cards' if result.get('candidate_card_count') == 0 else
                'no_visible_cards' if result.get('visible_card_count') == 0 else
                'extracted_rows_rejected' if rows else 'visible_candidates_not_extracted')
            if items:
                _trace(result, 'available')
                result.update(status='available', reason='first_rendered_search_cards_only', items=items,
                              returned_count=len(items), observed_search_url=page.url,
                              sample_complete=len(items) >= limit)
                return result
        remaining = deadline-time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(250, max(1, int(remaining*1000))))
    result.update(status='unavailable', reason='no_rendered_cards_before_deadline'
                  if last_state == 'official_search_loading' else last_state)
    return result


def read_xhs_search(keyword: str, port: int = 9255, limit: int = 5,
                    timeout_seconds: float = 30) -> dict:
    """Read same-keyword visible search cards; no fixed-sleep single extraction.

    Existing same-query pages are strictly read-only. Otherwise only our own
    temporary page is navigated and closed, except an explicit official
    login/verification page is retained for the human operator. Worker timeout remains the hard
    bound for a stalled CDP transport; navigation errors are preserved even if
    the same page subsequently finishes rendering.
    """
    if (not isinstance(keyword, str) or not 1 <= len(keyword.strip()) <= 100
            or re.search(r'[\x00-\x1f\x7f]', keyword)):
        raise ValueError('a bounded plain search keyword is required')
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError('invalid local CDP port')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError('search limit must be between 1 and 20')
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not 1 <= timeout_seconds <= 90):
        raise ValueError('timeout must be between 1 and 90 seconds')
    keyword = keyword.strip()
    started = time.monotonic()
    deadline = started+timeout_seconds
    result = {'status': 'unavailable', 'items': [], 'reason': 'not_started', 'returned_count': 0,
              'search_keyword': keyword,
              'search_url': f'https://www.xiaohongshu.com/search_result/?keyword={quote(keyword, safe="")}&source=web_explore_feed&type=51',
              'observed_at': datetime.now(timezone.utc).isoformat(), 'observed_page_states': [],
              'sample_scope': 'first_rendered_official_search_cards',
              'summary_or_comments_collected': False, 'sample_complete': False,
              'temporary_page_status': 'not_created', 'card_extraction_attempts': 0}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f'http://127.0.0.1:{port}',
                timeout=max(1, int((deadline-time.monotonic())*1000)))
            contexts = [context for context in browser.contexts if any(
                urlparse(tab.url).hostname in _HOSTS for tab in context.pages)]
            if len(contexts) != 1:
                result.update(status='needs_human', reason='one_prepared_xhs_context_required')
                return result
            page = next((page for page in contexts[0].pages if _same_search(page.url, keyword)), None)
            owns_page = page is None
            if time.monotonic() >= deadline:
                result['reason'] = 'timeout_before_page'
                return result
            if owns_page:
                page = contexts[0].new_page()
            retain_page = False
            try:
                result['existing_page_reused'] = not owns_page
                if not owns_page:
                    result['temporary_page_status'] = 'reused'
                if owns_page:
                    remaining = max(1, int((deadline-time.monotonic())*1000))
                    page.set_default_timeout(remaining)
                    try:
                        page.goto(result['search_url'], wait_until='domcontentloaded', timeout=min(10000, remaining))
                    except Exception as exc:
                        result['navigation_error_type'] = type(exc).__name__
                        code = re.search(r'net::ERR_[A-Z_]+', str(exc))
                        result['navigation_error_code'] = code.group(0) if code else type(exc).__name__
                        _trace(result, 'navigation_error')
                result = _read_page(page, keyword, limit, deadline, result)
                if (result.get('status') == 'needs_human' and result.get('reason') in
                        {'official_ip_risk', 'official_login_or_verification_required'} and _official_page(page.url)):
                    retain_page = True
                    result['verification_page_retained'] = True
                    if owns_page:
                        result['temporary_page_status'] = 'retained_for_human'
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                return result
            finally:
                if owns_page and not retain_page:
                    page.close(run_before_unload=False)
                    result['temporary_page_status'] = 'closed'
    except Exception as exc:
        result.update(status='unavailable', reason='timeout' if 'timeout' in type(exc).__name__.lower() else 'reader_failed',
                      error_type=type(exc).__name__)
        return result
    finally:
        result['elapsed_seconds'] = round(time.monotonic()-started, 3)
