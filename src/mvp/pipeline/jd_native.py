"""Bounded official JD review DOM reader, after trusted product relevance.

DOM selectors are adapted from yxforever666gh/jingdong-scraper (MIT), fixed
commit e0c606d1f4d44d37c69152e7e0943336f72c0ccb, playwright/passive_probe.js.
Its pure parsing.py supplies canonical URLs and content fingerprints. Original
copyright and MIT license remain in third_party/evaluation/jingdong-scraper.
No signed API, network capture, account profile, CAPTCHA or installer is used.
"""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import importlib.util
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlparse


_UPSTREAM = 'yxforever666gh/jingdong-scraper@e0c606d1f4d44d37c69152e7e0943336f72c0ccb'
_CARD_SELECTOR = '.jdc-pc-rate-card'
_BLOCK = re.compile(r'访问频繁|安全验证|拖动滑块|请输入验证码|请完成验证|403 Forbidden')
_REVIEW_CONTROL = re.compile(r'^(?:商品评价|全部评价|查看全部评价|评价)\s*(?:[（(]?\s*[\d.万亿+＋]+\s*[）)]?)?$')

# Adapt only the upstream DOM-card portion, omitting nickname/account data,
# replies, network listeners and hidden application state. Missing fields stay
# empty here and become null in the normalized result.
_CARDS_DOM = """(elements,limit) => {
  const visible=el=>!!el&&el.getBoundingClientRect().width>0&&el.getBoundingClientRect().height>0
    &&getComputedStyle(el).visibility!=='hidden'&&getComputedStyle(el).display!=='none';
  const read=(card,selector)=>{
    const el=card.querySelector(selector);return visible(el)?(el.innerText||'').trim():'';
  };
  const rows=[];
  for(let index=0;index<elements.length&&rows.length<limit;index++){
    const card=elements[index];
    if(!visible(card))continue;
    let content=read(card,'.jdc-pc-rate-card-main-desc');
    if(!content)continue;
    let redacted=false;
    content=content.replace(/@[^\\s@]+/g,()=>{redacted=true;return '[用户提及已脱敏]'});
    rows.push({content,date:read(card,'.date.list'),
      spec:read(card,'.jdc-pc-rate-card-info .info'),source_position:index+1,
      privacy_redactions:redacted?['in_comment_user_mentions']:[]});
  }
  return rows;
}"""


@lru_cache(maxsize=1)
def _parser():
    folder = Path(__file__).resolve().parents[3]/'third_party/evaluation/jingdong-scraper'
    path = folder/'jd_scraper/parsing.py'
    if not path.is_file() or not (folder/'LICENSE').is_file():
        raise FileNotFoundError('pinned JD parser and license are required')
    name = '_mvp_pinned_jd_parsing'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def _official_item_url(url: str, sku: str) -> bool:
    try:
        parsed = urlparse(url)
        return (parsed.scheme == 'https' and parsed.hostname == 'item.jd.com'
                and parsed.username is None and parsed.password is None
                and parsed.port in {None, 443} and parsed.path == f'/{sku}.html')
    except ValueError:
        return False


def _gate_passed(sku: str, gate: dict) -> bool:
    if not isinstance(gate, dict) or str(gate.get('id', gate.get('sku', ''))) != sku:
        return False
    text, model = gate.get('content_text'), gate.get('content_relevance_model')
    source = gate.get('content_source_url') or gate.get('source_url') or gate.get('url')
    return (gate.get('platform') == 'jd' and isinstance(text, str) and bool(text.strip())
            and gate.get('content_relevance') == 'relevant' and isinstance(model, str) and bool(model.strip())
            and isinstance(source, str) and _official_item_url(source, sku))


def _visible_node(locator):
    for index in range(min(locator.count(), 20)):
        node = locator.nth(index)
        if node.is_visible():
            return node
    return None


def _blocked(page) -> bool:
    if (urlparse(page.url).hostname or '') in {'passport.jd.com', 'plogin.m.jd.com', 'safe.jd.com'}:
        return True
    return (_visible_node(page.locator('iframe[src*="captcha"],iframe[src*="verify"],[class*="JDJRV"]')) is not None
            or _visible_node(page.get_by_text(_BLOCK)) is not None)


def _review_control(page):
    for role in ('tab', 'button', 'link'):
        node = _visible_node(page.get_by_role(role, name=_REVIEW_CONTROL))
        if node is not None:
            return node
    return _visible_node(page.get_by_text(_REVIEW_CONTROL))


def _normalize_rows(rows: list, sku: str, source_url: str, limit: int) -> list[dict]:
    parser = _parser()
    comments = []
    now = datetime.now(timezone.utc).isoformat()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('content'), str) or not row['content'].strip():
            continue
        text, changed = re.subn(r'@[^\s@]+', '[用户提及已脱敏]', row['content'].strip())
        date = row.get('date') if isinstance(row.get('date'), str) and row['date'].strip() else None
        variant = row.get('spec') if isinstance(row.get('spec'), str) and row['spec'].strip() else None
        position = row.get('source_position')
        if isinstance(position, bool) or not isinstance(position, int) or position < 1:
            continue
        fingerprint = parser.dom_comment_fingerprint(sku, {'content': text, 'date': date, 'spec': variant})
        comments.append({'id': f'{sku}:ui-row-{position}:{fingerprint[:16]}',
            'native_comment_id': None, 'id_basis': 'visible_row_position_and_deidentified_content_fingerprint',
            'text': text, 'original_text': text, 'product_id': sku, 'platform': 'jd',
            'source_url': parser.canonical_page_url(source_url), 'source_position': position,
            'published_at': date, 'product_variant': variant, 'likes': None, 'rating': None,
            'collected_at': now, 'acquisition': 'official_visible_review_dom_after_deepseek_relevance',
            'upstream_reference': _UPSTREAM, 'synthetic': False,
            'privacy_redactions': ['in_comment_user_mentions'] if changed or row.get('privacy_redactions') else [],
            'original_text_scope': 'deidentified_visible_comment_text'})
        if len(comments) >= limit:
            break
    return comments


def _read_page(page, sku: str, limit: int, deadline: float, result: dict, allow_open_reviews: bool) -> dict:
    clicked = False
    while time.monotonic() < deadline:
        if (urlparse(page.url).hostname or '') in {'passport.jd.com', 'plogin.m.jd.com', 'safe.jd.com'}:
            result.update(status='action_required', reason='official_login_or_verification_required')
            return result
        if not _official_item_url(page.url, sku):
            result.update(status='unexpected_navigation', reason='left_explicit_sku_page')
            return result
        if _blocked(page):
            result.update(status='action_required', reason='official_login_or_verification_required')
            return result
        rows = page.locator(_CARD_SELECTOR).evaluate_all(_CARDS_DOM, limit)
        comments = _normalize_rows(rows, sku, page.url, limit)
        if comments:
            if limit > 20:
                from .visible_paging import read_pages
                observed = read_pages(page, _CARD_SELECTOR, _CARDS_DOM, limit, deadline,
                                      blocked=_blocked, validate=lambda p: _official_item_url(p.url, sku))
                paged = observed.pop('rows')
                comments = _normalize_rows(paged, sku, page.url, limit) if paged else comments
                result.update(observed)
                result.update(status='partial' if observed['stop_reason'] == 'action_required' else 'success',
                              comments=comments, reason=observed['stop_reason'], review_control_clicked=clicked)
                return result
            result.update(status='success', comments=comments, reason='first_rendered_review_cards_only',
                          review_control_clicked=clicked)
            return result
        if allow_open_reviews and not clicked:
            control = _review_control(page)
            if control is not None:
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    break
                # One ordinary visible review-control click, never a buy/login action.
                control.click(timeout=max(1, int(remaining*1000)))
                clicked = True
                result['review_control_clicked'] = True
        remaining = deadline-time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(250, max(1, int(remaining*1000))))
    result.update(status='no_visible_comments', reason='no_readable_cards_within_budget')
    return result


def read_jd_comments(sku: str, url: str | None = None, port: int = 9254, limit: int = 5,
                     timeout_seconds: float = 20, *, content_gate: dict,
                     allow_open_reviews: bool = True) -> dict:
    """Read bounded visible reviews for one explicitly reviewed official SKU.

    Reuse an exact matching item page without navigating/closing it. Otherwise
    create and close only our temporary item page. At most one visible review
    control is clicked. The worker must enforce a hard timeout for stalled CDP.
    """
    if not isinstance(sku, str) or not re.fullmatch(r'[0-9]{5,20}', sku):
        raise ValueError('an explicit numeric JD sku is required')
    target = url or f'https://item.jd.com/{sku}.html'
    if not isinstance(target, str) or not _official_item_url(target, sku):
        raise ValueError('the official item URL must match the explicit SKU')
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError('invalid local CDP port')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError('comment limit must be between 1 and 100')
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not 1 <= timeout_seconds <= 90):
        raise ValueError('timeout must be between 1 and 90 seconds')
    if not isinstance(allow_open_reviews, bool):
        raise ValueError('allow_open_reviews must be boolean')
    result = {'status': 'no_visible_comments', 'comments': [], 'source_url': f'https://item.jd.com/{sku}.html',
              'product_id': sku, 'review_control_clicked': False,
              'sample_scope': 'first_rendered_visible_review_cards',
              'message': '仅代表本次可见界面读取结果，不证明该商品没有评论。',
              'upstream_reference': _UPSTREAM}
    if not _gate_passed(sku, content_gate):
        result.update(status='content_gate_blocked', reason='matching_product_copy_needs_deepseek_relevance')
        return result
    started = time.monotonic()
    deadline = started+timeout_seconds
    try:
        _parser()  # Reviewed pure parsing module; no upstream browser or CLI code.
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f'http://127.0.0.1:{port}',
                timeout=max(1, int((deadline-time.monotonic())*1000)))
            contexts = [context for context in browser.contexts if any(
                (urlparse(tab.url).hostname or '') in {'jd.com', 'www.jd.com', 'item.jd.com', 'search.jd.com'}
                for tab in context.pages)]
            if len(contexts) != 1:
                result.update(status='action_required', reason='one_prepared_jd_context_required')
                return result
            page = next((page for page in contexts[0].pages if _official_item_url(page.url, sku)), None)
            owns_page = page is None
            if time.monotonic() >= deadline:
                result.update(status='timeout', reason='budget_exhausted_before_page')
                return result
            if owns_page:
                page = contexts[0].new_page()
            try:
                if owns_page:
                    remaining = max(1, int((deadline-time.monotonic())*1000))
                    page.set_default_timeout(remaining)
                    page.goto(result['source_url'], wait_until='domcontentloaded', timeout=remaining)
                result['existing_page_reused'] = not owns_page
                return _read_page(page, sku, limit, deadline, result, allow_open_reviews)
            finally:
                if owns_page:
                    page.close(run_before_unload=False)
    except Exception as exc:
        result.update(status='timeout' if 'timeout' in type(exc).__name__.lower() else 'failed',
                      reason='reader_error', error_type=type(exc).__name__)
        return result
    finally:
        result['elapsed_seconds'] = round(time.monotonic()-started, 3)
