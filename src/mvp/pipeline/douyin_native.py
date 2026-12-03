"""Read Douyin's visible native AI summary through normal browser controls.

The existing authenticated CDP context is reused, but only a temporary official
video tab is navigated. No captions, media downloads, hidden app state, chat
prompts, cookies, or account details are collected here. The platform's generated
text remains an unverified interpretation, including when it uses web sources.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
import time
from urllib.parse import quote, unquote, urlparse

_DISCLAIMER = "平台原生AI文本，未核验生成依据；不证明已理解画面，不能将其中商品、价格或全网内容直接视为视频事实。"
_BLOCK = re.compile(r"验证码登录|扫码登录|请完成验证|安全验证|拖动滑块")
_OFFICIAL_AI_HOST = "so-landing.douyin.com"

# Only rendered DOM text near the two observed official labels is inspected.
_CHAPTER_DOM = """el => {
  let node=el;
  for(let i=0;i<6&&node;i++,node=node.parentElement){
    const text=(node.innerText||'').trim();
    if(text.includes('章节要点')&&text.includes('内容由AI生成')&&text.length<20000)
      return text;
  }
  return '';
}"""

# Observed official search UI, 2026-11-09. The numbered card DOM id was
# independently checked against the modal_id produced by an ordinary title click.
# Read rendered card metadata only: no React stores, network interception, author
# links, or unbounded scroll. The hashed title class is deliberately explicit;
# if it drifts, return no result rather than guess unrelated page text.
_SEARCH_CARD_SELECTOR = '#waterFallScrollContainer [id^="waterfall_item_"]'
_SEARCH_CARDS_DOM = """(elements,limit) => {
  const visible=el=>!!el&&el.getBoundingClientRect().width>0&&el.getBoundingClientRect().height>0
    &&getComputedStyle(el).visibility!=='hidden'&&getComputedStyle(el).display!=='none';
  const rows=[];
  for(const el of elements){
    if(rows.length>=limit)break;
    const card=el.querySelector('.search-result-card');
    const title=card&&card.querySelector('.BjLsdJMi');
    if(!visible(el)||!visible(card)||!visible(title))continue;
    const text=(title.innerText||'').trim();
    if(!/^waterfall_item_[0-9]{10,24}$/.test(el.id)||!text)continue;
    rows.push({dom_id:el.id,title:text,visible:true,source_position:rows.length+1});
  }
  return rows;
}"""


def _search_url_matches(url: str, keyword: str) -> bool:
    parsed = urlparse(url)
    return (parsed.scheme == 'https' and parsed.hostname in {'douyin.com', 'www.douyin.com'}
            and unquote(parsed.path) in {f'/search/{keyword}', f'/jingxuan/search/{keyword}'})


def _search_items(rows: list, keyword: str, search_url: str, limit: int) -> list[dict]:
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get('visible') is not True:
            continue
        match = re.fullmatch(r'waterfall_item_([0-9]{10,24})', str(row.get('dom_id', '')))
        title = row.get('title')
        if not match or not isinstance(title, str) or not 1 <= len(title.strip()) <= 2000:
            continue
        video_id = match.group(1)
        if video_id in seen:
            continue
        seen.add(video_id)
        items.append({'id': video_id, 'title': title.strip(),
                      'url': f'https://www.douyin.com/video/{video_id}',
                      'search_keyword': keyword, 'search_url': search_url,
                      'search_rank': len(items)+1, 'source_dom_id': row['dom_id'],
                      'source_basis': 'official_rendered_search_card',
                      'content_basis': 'metadata_only',
                      'url_basis': 'canonical_video_url_from_visible_card_dom_id'})
        if len(items) >= limit:
            break
    return items


def _read_search_page(page, keyword: str, limit: int, deadline: float, result: dict) -> dict:
    while time.monotonic() < deadline:
        if not _search_url_matches(page.url, keyword):
            result.update(status='unavailable', reason='unexpected_navigation')
            return result
        if _blocked(page):
            result.update(status='needs_human', reason='official_page_login_or_verification')
            return result
        rows = page.locator(_SEARCH_CARD_SELECTOR).evaluate_all(_SEARCH_CARDS_DOM, limit)
        items = _search_items(rows, keyword, page.url, limit)
        if items:
            result.update(items=items, status='available' if len(items) >= limit else 'partial',
                          reason='first_rendered_cards_only', observed_search_url=page.url)
            return result
        remaining = deadline-time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(250, max(1, int(remaining*1000))))
    result.update(status='unavailable', reason='timeout_no_rendered_cards')
    return result


def read_douyin_search(keyword: str, port: int = 9222, limit: int = 5,
                       timeout_seconds: float = 30) -> dict:
    """Read a bounded convenience sample from the official rendered search UI.

    A dedicated authenticated context must already exist. Only this function's
    temporary search page is navigated/closed. A single deadline covers CDP,
    navigation and card polling; the caller's worker timeout is the hard bound
    for a stalled CDP transport. No native summary, comments or LLM are called.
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
    result = {'status': 'unavailable', 'items': [], 'reason': 'not_started',
              'search_keyword': keyword,
              'search_url': f'https://www.douyin.com/search/{quote(keyword, safe="")}?type=general',
              'observed_at': datetime.now(timezone.utc).isoformat(),
              'sample_scope': 'first_rendered_official_search_cards',
              'summary_or_comments_collected': False}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            remaining_ms = max(1, int((deadline-time.monotonic())*1000))
            browser = runtime.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=remaining_ms)
            contexts = [context for context in browser.contexts if any(
                urlparse(tab.url).hostname in {'douyin.com', 'www.douyin.com'} for tab in context.pages)]
            if len(contexts) != 1:
                result.update(status='needs_human' if not contexts else 'configuration_error',
                              reason='one_prepared_douyin_context_required')
                return result
            if time.monotonic() >= deadline:
                result['reason'] = 'timeout_before_navigation'
                return result
            page = contexts[0].new_page()
            try:
                remaining_ms = max(1, int((deadline-time.monotonic())*1000))
                page.set_default_timeout(remaining_ms)
                page.goto(result['search_url'], wait_until='domcontentloaded', timeout=remaining_ms)
                return _read_search_page(page, keyword, limit, deadline, result)
            finally:
                page.close(run_before_unload=False)
            # Playwright disconnects on exit; never close the user's browser.
    except Exception as exc:
        result.update(status='partial' if result['items'] else 'unavailable',
                      reason='timeout' if 'timeout' in type(exc).__name__.lower() else 'reader_failed',
                      error_type=type(exc).__name__)
        return result
    finally:
        result['elapsed_seconds'] = round(time.monotonic()-started, 3)


def _base(video_id: str) -> dict:
    return {"summary": "", "summary_origin": "unavailable", "content_basis": "metadata_only",
            "native_summary_status": "normal_ui_not_available", "summary_source_url": f"https://www.douyin.com/video/{video_id}",
            "collected_at": datetime.now(timezone.utc).isoformat(), "native_summary_control_path": "",
            "native_summary_disclaimer": _DISCLAIMER}


def _accepted_chapters(text: str) -> bool:
    return (40 <= len(text) < 20000 and text.startswith("章节要点") and "内容由AI生成" in text
            and bool(re.search(r"\d{1,2}:\d{2}", text)) and not _BLOCK.search(text)
            and "留下你的精彩评论" not in text and "全部评论" not in text)


def _summary_text(text: str) -> str:
    """Reject generic chat and suggestions; retain the native disclaimer verbatim."""
    text = str(text or "").strip()
    marker = "以上结果由问问AI及全网内容生成，请结合专业知识审阅判断。"
    if not text.startswith("视频总结\n") or marker not in text or _BLOCK.search(text):
        return ""
    text = text[:text.index(marker) + len(marker)]
    body = text[len("视频总结\n"):]
    if not 60 <= len(body) < 20000 or not re.search(r"视频作者|本视频|这[是个条].{0,40}视频|视频中", body):
        return ""
    # A greeting/chat screen is not a generated video summary.
    if "你好，" in body or "问AI、找答案" in body:
        return ""
    return text


def _visible_node(locator):
    try:
        for index in range(min(locator.count(), 20)):
            node = locator.nth(index)
            if node.is_visible():
                return node
    except Exception:
        pass
    return None


def _visible(locator) -> bool:
    return _visible_node(locator) is not None


def _comment_gate(video_id: str, gate: dict, video_fallback: str = 'native_only') -> bool:
    if not (isinstance(gate, dict) and str(gate.get('id', '')) == video_id and gate.get('summary')
            and gate.get('relevance') == 'relevant' and gate.get('relevance_model')):
        return False
    origin, basis = gate.get('summary_origin'), gate.get('content_basis')
    if video_fallback == 'caption':
        return origin == 'video_caption' and basis == 'video_caption_text_only'
    if origin in {'douyin_native_ai_summary', 'douyin_native_ai_chapters'}:
        return True
    if video_fallback == 'transcript':
        return origin in {'transcript', 'video_transcript', 'user_transcript', 'subtitle', 'subtitles', 'asr_transcript'} or basis in {'transcript_text_only', 'subtitle_text_only', 'asr_text_only'}
    if video_fallback == 'manual_summary':
        return origin in {'manual_summary', 'manual_video_summary', 'human_summary', 'user_import_unspecified'} or basis in {'manual_video_summary', 'human_summary', 'user_supplied_text'}
    return False


_COMMENTS_DOM = """(elements,limit) => elements.slice(0,limit).map((item,index)=>{
  const content=item.querySelector('.FduGc_lz');
  if(!content||!content.getBoundingClientRect().width)return null;
  // Keep visible emoji labels, while never reading author links or account data.
  const clone=content.cloneNode(true);
  for(const img of clone.querySelectorAll('img'))img.replaceWith(document.createTextNode(img.alt||''));
  let text=(clone.textContent||'').trim();
  let redacted=false;
  text=text.replace(/@[^\\s@]+/g,()=>{redacted=true;return '[用户提及已脱敏]'});
  return {text,source_position:index+1,native_comment_id:null,likes:null,published_at:null,
    privacy_redactions:redacted?['in_comment_user_mentions']:[]};
}).filter(row=>row&&row.text)"""


ORIGINAL_COMMENTS_DOM = r"""(elements,limit)=>elements.slice(0,limit).map((item,index)=>{
  const content=item.querySelector('.FduGc_lz');
  if(!content||!content.getBoundingClientRect().width)return null;
  const clone=content.cloneNode(true);
  for(const img of clone.querySelectorAll('img'))img.replaceWith(document.createTextNode(img.alt||''));
  const text=(clone.textContent||'').trim();
  return {text,source_position:index+1,native_comment_id:null,likes:null,published_at:null,
    privacy_redactions:[],original_text_basis:'visible_comment_text_mentions_retained'};
}).filter(row=>row&&row.text)"""


def _read_comments_page(page, video_id: str, limit: int, deadline: float, *, preserve_original_text: bool = False) -> dict:
    comment_dom = ORIGINAL_COMMENTS_DOM if preserve_original_text else _COMMENTS_DOM
    result = {'status': 'no_visible_comments', 'comments': [], 'source_url': f'https://www.douyin.com/video/{video_id}',
              'sample_scope': 'first_rendered_comment_items', 'native_comment_ids_available': False,
              'message': '仅代表本次界面未能读取评论，不证明视频没有评论。'}
    while time.monotonic() < deadline:
        parsed = urlparse(page.url)
        if parsed.hostname not in {'douyin.com', 'www.douyin.com'} or parsed.path != f'/video/{video_id}':
            result['status'] = 'unexpected_navigation'
            return result
        if _blocked(page):
            result['status'] = 'action_required'
            return result
        rows = page.locator('[data-e2e="comment-item"]').evaluate_all(comment_dom, limit)
        if rows:
            if limit > 20:
                from .visible_paging import read_pages
                observed = read_pages(page, '[data-e2e="comment-item"]', comment_dom, limit, deadline,
                    blocked=_blocked, validate=lambda p: urlparse(p.url).hostname in {'douyin.com', 'www.douyin.com'} and urlparse(p.url).path == f'/video/{video_id}')
                rows = observed.pop('rows') or rows
                result.update(observed)
            now = datetime.now(timezone.utc).isoformat()
            result['comments'] = [dict(row, id=f'{video_id}:ui-row-{row["source_position"]}', product_id=video_id,
                source_url=result['source_url'], platform='douyin', collected_at=now,
                acquisition='normal_official_video_ui_after_deepseek_relevance') for row in rows[:limit]]
            result.update(status='success', message='已读取有界界面评论便利样本；未获取评论者账号资料。')
            if result.get('stop_reason') in {'action_required', 'unexpected_navigation'}:
                result['status'] = 'partial'
            return result
        remaining = deadline-time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(250, int(remaining*1000)))
    return result


def _blocked(page) -> bool:
    if _visible(page.locator('iframe[src*="captcha"],iframe[src*="verify"],[data-testid*="captcha"]')):
        return True
    return _visible(page.get_by_text(_BLOCK))


def _existing_video_page(context, video_id: str):
    for page in context.pages:
        parsed = urlparse(page.url)
        if parsed.hostname in {'douyin.com','www.douyin.com'} and parsed.path == f'/video/{video_id}':
            return page
    return None


def _read_page(page, video_id: str, deadline: float, allow_clicks: bool = True) -> dict:
    result = _base(video_id)
    ai_clicked = summary_clicked = False
    while time.monotonic() < deadline:
        if urlparse(page.url).hostname not in {"douyin.com", "www.douyin.com"} or urlparse(page.url).path != f"/video/{video_id}":
            result["native_summary_status"] = "unexpected_navigation"
            return result
        if _blocked(page):
            result["native_summary_status"] = "action_required"
            return result
        heading = _visible_node(page.get_by_text("章节要点", exact=True))
        if heading is not None:
            text = heading.evaluate(_CHAPTER_DOM)
            if _accepted_chapters(text):
                result.update(summary=text, summary_origin="douyin_native_ai_chapters",
                              content_basis="platform_native_summary_basis_unverified", native_summary_status="available",
                              native_summary_control_path="official_video_page > 章节要点 > 内容由AI生成")
                return result
        # This tab exists on the observed official video modal. Never navigate
        # to generic AI search or submit an arbitrary chat prompt.
        ai_tab = _visible_node(page.get_by_role("tab", name="AI抖音", exact=True))
        if allow_clicks and not ai_clicked and ai_tab is not None:
            ai_tab.click(timeout=max(1, int((deadline-time.monotonic())*1000)))
            ai_clicked = True
        if ai_clicked or not allow_clicks:
            for frame in page.frames:
                if urlparse(frame.url).hostname != _OFFICIAL_AI_HOST:
                    continue
                # Require the platform's DOM iframe to be bound to this video.
                if video_id not in frame.url:
                    continue
                text = frame.locator("body").inner_text(timeout=max(1, int((deadline-time.monotonic())*1000)))
                summary = _summary_text(text)
                if summary:
                    result.update(summary=summary, summary_origin="douyin_native_ai_summary",
                                  content_basis="platform_native_summary_basis_unverified", native_summary_status="available",
                                  native_summary_control_path="official_video_page > AI抖音 > 视频总结",
                                  native_summary_disclaimer="以上结果由问问AI及全网内容生成，请结合专业知识审阅判断。 " + _DISCLAIMER)
                    return result
                control = _visible_node(frame.get_by_text("视频总结", exact=True))
                if allow_clicks and not summary_clicked and control is not None:
                    control.click(timeout=max(1, int((deadline-time.monotonic())*1000)))
                    summary_clicked = True
        remaining = deadline-time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(250, int(remaining*1000)))
    return result


def read_douyin_native_summary(video_id: str, port: int = 9222, timeout_seconds: float = 30,
                               *, preserve_verification_page: bool = False) -> dict:
    """Return only native summary evidence, with bounded status on every failure."""
    if not isinstance(video_id, str) or not re.fullmatch(r"[0-9]{10,24}", video_id):
        raise ValueError("an explicit numeric Douyin video id is required")
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("invalid local CDP port")
    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 90:
        raise ValueError("timeout must be between 1 and 90 seconds")
    result = _base(video_id)
    deadline = time.monotonic() + timeout_seconds
    page = None
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=int(timeout_seconds*1000))
            contexts = [context for context in browser.contexts if any(
                urlparse(tab.url).hostname in {"douyin.com", "www.douyin.com"} for tab in context.pages)]
            if len(contexts) != 1:
                result["native_summary_status"] = "action_required"
                return result
            page = _existing_video_page(contexts[0],video_id)
            owns_page = page is None
            if owns_page:
                page = contexts[0].new_page()
            try:
                if owns_page:
                    page.goto(result["summary_source_url"], wait_until="domcontentloaded",
                              timeout=max(1, int((deadline-time.monotonic())*1000)))
                result = _read_page(page, video_id, deadline,allow_clicks=owns_page)
                result['native_summary_page_reused'] = not owns_page
                if preserve_verification_page and result.get('native_summary_status') == 'action_required':
                    result['verification_page_retained'] = True
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                return result
            finally:
                if owns_page and not (preserve_verification_page and result.get('native_summary_status') == 'action_required'):
                    page.close(run_before_unload=False)
                page = None
            # Exiting Playwright disconnects; never close the user's browser.
    except Exception as exc:
        result["native_summary_status"] = "timeout" if "timeout" in type(exc).__name__.lower() else "failed"
        result["native_summary_error_type"] = type(exc).__name__
        return result


def read_douyin_comments(video_id: str, port: int = 9222, limit: int = 5, timeout_seconds: float = 15,
                        *, content_gate: dict, video_fallback: str = 'native_only',
                        preserve_verification_page: bool = False, preserve_original_text: bool = False) -> dict:
    """Read bounded public comment text only after native content and AI relevance."""
    if not isinstance(video_id, str) or not re.fullmatch(r'[0-9]{10,24}', video_id):
        raise ValueError('an explicit numeric Douyin video id is required')
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError('invalid local CDP port')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError('comment limit must be between 1 and 100')
    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 90:
        raise ValueError('timeout must be between 1 and 90 seconds')
    if not _comment_gate(video_id, content_gate, video_fallback):
        return {'status':'content_gate_blocked','comments':[], 'message':'先取得原生视频内容并通过AI相关性判断，再读取评论。'}
    result = {'status':'failed','comments':[]}
    deadline = time.monotonic()+timeout_seconds
    stage = 'connect_browser'
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=int(timeout_seconds*1000))
            stage = 'select_context'
            contexts = [context for context in browser.contexts if any(
                urlparse(tab.url).hostname in {'douyin.com','www.douyin.com'} for tab in context.pages)]
            if len(contexts) != 1:
                return {'status':'action_required','comments':[],'message':'需要已准备的抖音专用登录页面。'}
            page = _existing_video_page(contexts[0],video_id)
            owns_page = page is None
            if owns_page:
                stage = 'create_page'
                page = contexts[0].new_page()
            retain_verification_page = False
            try:
                if owns_page:
                    stage = 'navigate_video'
                    page.goto(f'https://www.douyin.com/video/{video_id}',wait_until='domcontentloaded',
                              timeout=max(1,int((deadline-time.monotonic())*1000)))
                stage = 'read_visible_comments'
                result = (_read_comments_page(page,video_id,limit,deadline, preserve_original_text=True)
                          if preserve_original_text else _read_comments_page(page,video_id,limit,deadline))
                verification = (result.get('status') == 'action_required' or
                    (result.get('status') == 'partial' and result.get('stop_reason') == 'action_required'))
                if preserve_verification_page and verification:
                    retain_verification_page = True
                    result['verification_page_retained'] = True
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                return result
            finally:
                if owns_page and not retain_verification_page:
                    page.close(run_before_unload=False)
    except Exception as exc:
        result['status'] = 'timeout' if 'timeout' in type(exc).__name__.lower() else 'failed'
        result['error_type'] = type(exc).__name__
        result['error_stage'] = stage
        message = str(exc).lower()
        result['error_reason'] = ('navigation_interrupted' if any(value in message for value in
            ('execution context was destroyed', 'cannot find context with specified id', 'interrupted by another navigation'))
            else 'target_closed' if 'has been closed' in message else 'reader_error')
        return result
