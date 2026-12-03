"""Bounded Taobao/Tmall product search from ordinary visible official anchors.

Reuse exactly one prepared local Alibaba browser context and navigate only a new
temporary tab. No hidden application state, response interception, signing,
scrolling, comments, or account data are read. Displayed prices and purchaser
labels are observations, not verified checkout prices or time-bounded sales.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import re
import time
from urllib.parse import parse_qs, urlencode, urlparse


_PRODUCT_HOSTS = {"taobao": "item.taobao.com", "tmall": "detail.tmall.com"}
_ANCHOR_SELECTORS = {
    platform: f'a[href*="{host}/item.htm"]'
    for platform, host in _PRODUCT_HOSTS.items()
}
_LOGIN_HOSTS = {"login.taobao.com", "login.tmall.com", "passport.taobao.com"}
_LOGIN_TEXT = re.compile(r"请(?:先)?登录|登录后查看|扫码登录|验证码登录|账号登录|账户登录")
_VERIFICATION_TEXT = re.compile(r"^(?:请完成验证|请完成安全验证|安全验证|(?:请)?(?:拖动|滑动).*(?:滑块|验证).*|访问受限|访问被拒绝|访问异常)$")
_VERIFICATION_CONTROLS = 'iframe[src*="captcha"],iframe[src*="verify"],[id*="captcha"]'
_LOGIN_DIALOGS = '[role="dialog"],dialog[open],[aria-modal="true"]'
_ANCHORS_DOM = """(elements,limit) => {
  const rows=[];
  for(let index=0;index<elements.length&&rows.length<limit;index++){
    const el=elements[index],rect=el.getBoundingClientRect(),style=getComputedStyle(el);
    if(rect.width<=0||rect.height<=0||style.visibility==='hidden'||style.display==='none')continue;
    rows.push({href:el.href,title_attribute:el.getAttribute('title')||'',
      card_text:(el.innerText||'').trim(),visible:true,source_position:index+1});
  }
  return rows;
}"""
_AMOUNT = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[0-9]+)(?:\s*\.\s*[0-9]{1,2})?"
_PRICE = re.compile(r"[¥￥]\s*(" + _AMOUNT + r")(?![0-9.,])")
_PURCHASERS = re.compile(r"(?<![0-9.,])([0-9]+(?:\.[0-9]+)?)\s*([万亿]?)\s*([+＋]?)\s*人付款")
_PRICE_CONDITIONS = (
    "预估到手价", "首单价", "券后价", "到手价", "新人价", "新客价", "会员价",
    "补贴价", "巅峰价", "活动价", "折后价", "专享价", "需用券", "淘金币",
)


def _plain_official_url(url: str):
    """Reject credentials, non-HTTPS links and unusual ports before host use."""
    try:
        parsed = urlparse(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.port not in {None, 443}):
            return None
        return parsed
    except (TypeError, ValueError):
        return None


def _canonical_product_url(url: str, platform: str) -> tuple[str, str] | None:
    parsed = _plain_official_url(url)
    if (parsed is None or parsed.hostname != _PRODUCT_HOSTS[platform]
            or parsed.path != "/item.htm"):
        return None
    ids = parse_qs(parsed.query, keep_blank_values=True).get("id", [])
    if len(ids) != 1 or not re.fullmatch(r"[0-9]{1,24}", ids[0]):
        return None
    return ids[0], f"https://{_PRODUCT_HOSTS[platform]}/item.htm?id={ids[0]}"


def _search_url(keyword: str, platform: str) -> str:
    origin = "https://list.tmall.com/search_product.htm" if platform == "tmall" else "https://s.taobao.com/search"
    return f"{origin}?{urlencode({'q': keyword})}"


def _search_url_matches(url: str, keyword: str, platform: str) -> bool:
    parsed = _plain_official_url(url)
    if parsed is None:
        return False
    allowed = {("s.taobao.com", "/search")}
    if platform == "tmall":
        allowed.add(("list.tmall.com", "/search_product.htm"))
    query = parse_qs(parsed.query, keep_blank_values=True).get("q")
    # Taobao re-encodes search-word spaces as literal plus signs in its
    # official redirect. Accept only that exact transformation of this query.
    expected_queries = ([keyword], [keyword.replace(" ", "+")])
    return ((parsed.hostname, parsed.path) in allowed and query in expected_queries)


def _safe_observed_search_url(url: str, keyword: str) -> str:
    parsed = urlparse(url)
    return f"https://{parsed.hostname}{parsed.path}?{urlencode({'q': keyword})}"


def _price_fields(text: str) -> dict:
    fields = {"price": None, "price_raw": None, "price_currency": None,
              "price_basis": "no_unambiguous_explicit_yuan_amount",
              "price_conditions": [], "price_is_conditional": False,
              "price_checkout_verified": False}
    matches = list(_PRICE.finditer(text))
    # Each explicit currency marker must produce one entire amount. Never infer
    # a missing decimal point, an original price, or which of two prices applies.
    if not matches:
        return fields
    fields["price_raw"] = " | ".join(match.group(0) for match in matches)
    fields["price_currency"] = "CNY"
    if len(matches) != 1 or len(re.findall(r"[¥￥]", text)) != 1:
        fields["price_basis"] = "ambiguous_multiple_or_malformed_amounts"
        return fields
    match = matches[0]
    suffix = text[match.end():]
    if (re.match(r"\s*(?:[-~～—至]|起|/)", suffix)
            or re.match(r"\s*\n\s*[0-9]+(?:\s|$)", suffix)):
        fields["price_basis"] = "ambiguous_range_unit_or_split_amount"
        return fields
    amount = re.sub(r"\s|,", "", match.group(1))
    if len(amount) > 20:
        fields["price_basis"] = "ambiguous_oversized_amount"
        return fields
    fields["price"] = float(Decimal(amount))
    fields["price_basis"] = "explicit_visible_yuan_amount"
    nearby = text[max(0, match.start()-20):match.end()+30]
    # Prefer the most specific overlapping label, e.g. 预估到手价 over 到手价.
    conditions = []
    for label in _PRICE_CONDITIONS:
        if label in nearby and not any(label in existing for existing in conditions):
            conditions.append(label)
    fields["price_conditions"] = conditions
    fields["price_is_conditional"] = bool(conditions)
    return fields


def _sales_fields(text: str) -> dict:
    fields = {"sales": None, "sales_raw": None, "sales_count": None,
              "sales_lower_bound": None, "sales_is_lower_bound": False,
              "sales_is_approximate": False, "sales_metric": "unavailable",
              "sales_window": "unspecified"}
    matches = list(_PURCHASERS.finditer(text))
    if len(matches) != 1:
        if matches:
            fields["sales_metric"] = "ambiguous_multiple_purchaser_labels"
        return fields
    match = matches[0]
    if len(match.group(1)) > 20:
        return fields
    # Decimals without a magnitude (e.g. 1.2人付款) cannot be a count of people.
    if "." in match.group(1) and not match.group(2):
        return fields
    count = Decimal(match.group(1)) * {"": 1, "万": 10000, "亿": 100000000}[match.group(2)]
    if count != count.to_integral_value():
        return fields
    lower_bound = bool(match.group(3))
    fields.update(sales=match.group(0), sales_raw=match.group(0), sales_count=int(count),
                  sales_lower_bound=int(count) if lower_bound else None,
                  sales_is_lower_bound=lower_bound, sales_is_approximate=bool(match.group(2)),
                  sales_metric="purchasers_display")
    return fields


def _search_items(rows: list, keyword: str, search_url: str, platform: str, limit: int) -> list[dict]:
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get("visible") is not True or not isinstance(row.get("href"), str):
            continue
        identity = _canonical_product_url(row["href"], platform)
        card_text = row.get("card_text")
        title_attribute = row.get("title_attribute", "")
        if (identity is None or not isinstance(card_text, str) or len(card_text) > 20000
                or not isinstance(title_attribute, str)):
            continue
        raw_title = title_attribute.strip() or card_text.strip()
        title = raw_title.splitlines()[0].strip() if raw_title else ""
        if not 1 <= len(title) <= 2000 or identity[0] in seen:
            continue
        seen.add(identity[0])
        position = row.get("source_position")
        item = {"id": identity[0], "platform": platform, "title": title,
                "url": identity[1], "card_text": card_text.strip(),
                "title_basis": "visible_anchor_title_attribute" if title_attribute.strip() else "first_line_of_visible_anchor_text",
                "search_keyword": keyword, "search_url": search_url, "search_rank": len(items)+1,
                "source_position": position if type(position) is int and position > 0 else None,
                "source_basis": "official_rendered_product_anchor",
                "content_basis": "product_listing_copy_only", "synthetic": False}
        item.update(_price_fields(card_text))
        item.update(_sales_fields(card_text))
        items.append(item)
        if len(items) >= limit:
            break
    return items


def _visible(locator) -> bool:
    for index in range(min(locator.count(), 20)):
        if locator.nth(index).is_visible():
            return True
    return False


def _blocking_reason(page) -> str | None:
    """Navigation sign-in links are not authentication walls.

    Never dismiss controls or proceed through a visible login dialog/challenge.
    Only inspect rendered verification signals and explicit dialog semantics.
    """
    if _visible(page.locator(_VERIFICATION_CONTROLS)):
        return "visible_verification_control"
    if _visible(page.get_by_text(_VERIFICATION_TEXT)):
        return "visible_verification_prompt"
    dialogs = page.locator(_LOGIN_DIALOGS)
    for index in range(min(dialogs.count(), 20)):
        dialog = dialogs.nth(index)
        if dialog.is_visible() and _visible(dialog.get_by_text(_LOGIN_TEXT)):
            return "visible_login_dialog"
    return None


def _blocked(page) -> bool:
    return _blocking_reason(page) is not None


def _read_search_page(page, keyword: str, platform: str, limit: int, deadline: float, result: dict) -> dict:
    while time.monotonic() < deadline:
        parsed = _plain_official_url(page.url)
        if parsed is not None and parsed.hostname in _LOGIN_HOSTS:
            result.update(status="needs_human", reason="official_page_login_or_verification", block_signal="official_login_url")
            return result
        if not _search_url_matches(page.url, keyword, platform):
            result.update(status="unavailable", reason="unexpected_navigation")
            return result
        block_signal = _blocking_reason(page)
        if block_signal:
            result.update(status="needs_human", reason="official_page_login_or_verification", block_signal=block_signal)
            return result
        rows = page.locator(_ANCHOR_SELECTORS[platform]).evaluate_all(_ANCHORS_DOM, min(limit*5, 100))
        search_url = _safe_observed_search_url(page.url, keyword)
        items = _search_items(rows, keyword, search_url, platform, limit)
        if items:
            result.update(items=items, status="available" if len(items) >= limit else "partial",
                          reason="first_rendered_cards_only", observed_search_url=search_url)
            return result
        remaining = deadline-time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(250, max(1, int(remaining*1000))))
    result.update(status="unavailable", reason="timeout_no_rendered_cards")
    return result


def read_ecommerce_search(keyword: str, platform: str = "taobao", port: int = 9252,
                          limit: int = 5, timeout_seconds: float = 30) -> dict:
    """Read a bounded sample, preserving only a blocked page for human review.

    One deadline covers CDP connection, navigation and visible-anchor polling.
    The worker must additionally hard-cap a stalled CDP transport. A short result
    is returned as partial immediately; no unbounded scrolling fills the sample.
    Login and verification pages remain open and are brought forward for the user.
    """
    if (not isinstance(keyword, str) or not 1 <= len(keyword.strip()) <= 100
            or re.search(r"[\x00-\x1f\x7f]", keyword)):
        raise ValueError("a bounded plain search keyword is required")
    if not isinstance(platform, str) or platform not in _PRODUCT_HOSTS:
        raise ValueError("platform must be taobao or tmall")
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("invalid local CDP port")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 40:
        raise ValueError("search limit must be between 1 and 40")
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not 1 <= timeout_seconds <= 90):
        raise ValueError("timeout must be between 1 and 90 seconds")
    keyword = keyword.strip()
    started = time.monotonic()
    deadline = started+timeout_seconds
    result = {"status": "unavailable", "items": [], "reason": "not_started",
              "platform": platform, "search_keyword": keyword, "search_url": _search_url(keyword, platform),
              "observed_at": datetime.now(timezone.utc).isoformat(), "synthetic": False,
              "sample_scope": "first_rendered_official_search_cards", "summary_or_comments_collected": False,
              "temporary_page_status": "not_created"}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f"http://127.0.0.1:{port}",
                timeout=max(1, int((deadline-time.monotonic())*1000)))
            contexts = [context for context in browser.contexts if any(
                (parsed := _plain_official_url(tab.url)) is not None
                and (parsed.hostname in {"taobao.com", "tmall.com"}
                     or parsed.hostname.endswith((".taobao.com", ".tmall.com")))
                for tab in context.pages)]
            if len(contexts) != 1:
                result.update(status="needs_human" if not contexts else "configuration_error",
                              reason="one_prepared_alibaba_context_required")
                return result
            if time.monotonic() >= deadline:
                result["reason"] = "timeout_before_navigation"
                return result
            page = contexts[0].new_page()
            result["temporary_page_status"] = "created"
            try:
                if time.monotonic() >= deadline:
                    result["reason"] = "timeout_before_navigation"
                    return result
                remaining_ms = max(1, int((deadline-time.monotonic())*1000))
                page.set_default_timeout(remaining_ms)
                page.goto(result["search_url"], wait_until="domcontentloaded", timeout=remaining_ms)
                return _read_search_page(page, keyword, platform, limit, deadline, result)
            finally:
                if result.get("status") == "needs_human":
                    try:
                        page.bring_to_front()
                        result["temporary_page_status"] = "retained_for_human"
                    except Exception:
                        result["temporary_page_status"] = "retained_bring_to_front_failed"
                else:
                    try:
                        page.close(run_before_unload=False)
                        result["temporary_page_status"] = "closed"
                    except Exception:
                        result["temporary_page_status"] = "close_failed"
            # Exiting Playwright disconnects; never close the user's browser.
    except Exception as exc:
        result.update(status="partial" if result["items"] else "unavailable",
                      reason="timeout" if "timeout" in type(exc).__name__.lower() else "reader_failed",
                      error_type=type(exc).__name__)
        return result
    finally:
        result["elapsed_seconds"] = round(time.monotonic()-started, 3)
