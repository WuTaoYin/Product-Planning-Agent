"""Safe, read-only diagnostics of the exact JD search page already opened.

No navigation, new pages, credentials, network interception, hidden app state,
product extraction or challenge interaction is performed. Rendered page text
is reduced inside the browser to booleans; only bounded counts leave it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from time import monotonic
from urllib.parse import parse_qs, urlparse


_LOGIN_HOSTS = {"passport.jd.com", "plogin.m.jd.com", "reg.jd.com", "login.jd.com"}
_VERIFY_HOSTS = {"safe.jd.com", "captcha.jd.com"}
_PAGE_SIGNALS = r"""() => {
  const visible = e => !!e && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0
    && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden';
  const count = selector => Array.from(document.querySelectorAll(selector)).filter(visible).length;
  const login = /请(?:先)?登录|扫码登录|验证码登录|账户登录|账号登录/;
  const dialogLogin = Array.from(document.querySelectorAll('[role="dialog"],dialog[open],[aria-modal="true"]'))
    .some(e => visible(e) && login.test((e.innerText || '').slice(0, 1000)));
  const statusNodes = Array.from(document.querySelectorAll('[role="status"],[role="alert"],h1,h2,[class*="empty"],[class*="no-result"],[class*="noResult"]'));
  const empty = /(?:没有找到|未找到|没有搜索到).{0,40}(?:相关商品|商品)|暂无相关商品|暂无商品|无相关商品|搜索结果为空/;
  const explicitEmpty = statusNodes.some(e => visible(e) && (e.innerText || '').length < 500 && empty.test(e.innerText || ''));
  const body = (document.body && document.body.innerText || '').slice(0, 5000);
  const challenge = /系统检测到当前访问存在异常|请完成安全验证|请完成验证|(?:拖动|滑动).{0,15}(?:滑块|验证)|访问受限|访问被拒绝/;
  const anchors = Array.from(document.querySelectorAll('a[href*="item.jd.com/"]')).filter(e => {
    if (!visible(e)) return false;
    try { const u = new URL(e.href); return u.protocol === 'https:' && u.hostname === 'item.jd.com'
      && !u.username && !u.password && /^\/[0-9]+\.html$/.test(u.pathname); } catch (_) { return false; }
  });
  const resources = performance.getEntriesByType('resource').filter(e => {
    try { const h = new URL(e.name).hostname; return h === 'jd.com' || h.endsWith('.jd.com'); } catch (_) { return false; }
  });
  const status = e => typeof e.responseStatus === 'number' ? e.responseStatus : 0;
  const scripts = resources.filter(e => e.initiatorType === 'script');
  const requests = resources.filter(e => e.initiatorType === 'fetch' || e.initiatorType === 'xmlhttprequest');
  const navigation = performance.getEntriesByType('navigation')[0];
  const roots = Array.from(document.querySelectorAll('#app,#root,#J_goodsList'));
  return {
    login_dialog_visible: dialogLogin,
    verification_control_visible: count('iframe[src*="captcha"],iframe[src*="verify"],[class*="JDJRV"],[id*="captcha"]') > 0,
    verification_prompt_visible: challenge.test(body),
    explicit_empty_visible: explicitEmpty,
    visible_sku_card_count: count('div[data-sku]'),
    visible_legacy_card_count: count('div.gl-item'),
    visible_product_anchor_count: anchors.length,
    document_ready_state: document.readyState,
    headless_user_agent: /HeadlessChrome/i.test(navigator.userAgent || ''),
    initialization: {
      observed_body_text_prefix_length: body.length,
      all_sku_attribute_count: document.querySelectorAll('[data-sku]').length,
      visible_any_sku_count: count('[data-sku]'),
      all_product_anchor_count: document.querySelectorAll('a[href*="item.jd.com/"]').length,
      script_element_count: document.scripts.length,
      application_root_count: roots.length,
      application_root_child_count: roots.reduce((n,e) => n + e.childElementCount, 0),
      navigation_http_status: navigation ? status(navigation) : 0,
      official_resource_count: resources.length,
      official_resource_http_error_count: resources.filter(e => status(e) >= 400).length,
      official_resource_unknown_status_count: resources.filter(e => status(e) === 0).length,
      official_script_resource_count: scripts.length,
      official_script_http_error_count: scripts.filter(e => status(e) >= 400).length,
      official_fetch_xhr_count: requests.length,
      official_fetch_xhr_http_error_count: requests.filter(e => status(e) >= 400).length
    }
  };
}"""


def _page_binding(url: str, keyword: str) -> str:
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
                or parsed.port not in {None, 443} or not (host == "jd.com" or host.endswith(".jd.com"))):
            return "outside_official"
        if host in _LOGIN_HOSTS:
            return "official_login_url"
        if host in _VERIFY_HOSTS:
            return "official_verification_url"
        if host == "search.jd.com" and parsed.path == "/Search" and parse_qs(parsed.query).get("keyword") == [keyword]:
            return "expected_search"
        return "other_official"
    except (TypeError, ValueError):
        return "outside_official"


def _classify(binding: str, signals: dict) -> dict:
    safe = {key: signals.get(key) is True for key in ("login_dialog_visible", "verification_control_visible", "verification_prompt_visible", "explicit_empty_visible", "headless_user_agent")}
    for key in ("visible_sku_card_count", "visible_legacy_card_count", "visible_product_anchor_count"):
        value = signals.get(key)
        safe[key] = max(0, min(value, 100000)) if type(value) is int else 0
    ready = signals.get("document_ready_state")
    safe["document_ready_state"] = ready if ready in {"loading", "interactive", "complete"} else "unknown"
    safe["page_binding"] = binding
    initialization = signals.get("initialization") if isinstance(signals.get("initialization"), dict) else {}
    safe["initialization"] = {}
    for key in ("observed_body_text_prefix_length", "all_sku_attribute_count", "visible_any_sku_count", "all_product_anchor_count", "script_element_count", "application_root_count", "application_root_child_count", "navigation_http_status", "official_resource_count", "official_resource_http_error_count", "official_resource_unknown_status_count", "official_script_resource_count", "official_script_http_error_count", "official_fetch_xhr_count", "official_fetch_xhr_http_error_count"):
        value = initialization.get(key)
        if type(value) is int:
            safe["initialization"][key] = max(0, min(value, 100000))
    if safe["headless_user_agent"]:
        safe["runtime_requirement_warning"] = "headless_user_agent_conflicts_with_adapter_headful_requirement"
    if binding == "official_login_url" or safe["login_dialog_visible"]:
        return {"status": "action_required", "reason": binding if binding == "official_login_url" else "visible_login_dialog", **safe}
    if binding == "official_verification_url" or safe["verification_control_visible"] or safe["verification_prompt_visible"]:
        reason = binding if binding == "official_verification_url" else "visible_verification_control" if safe["verification_control_visible"] else "visible_verification_prompt"
        return {"status": "blocked", "reason": reason, **safe}
    if binding != "expected_search":
        return {"status": "unknown", "reason": "exact_search_page_not_verified", **safe}
    if any(safe[key] > 0 for key in ("visible_sku_card_count", "visible_legacy_card_count", "visible_product_anchor_count")) or safe["initialization"].get("visible_any_sku_count", 0) > 0:
        return {"status": "parse_error", "reason": "visible_product_candidates_not_parsed", **safe}
    if safe["explicit_empty_visible"]:
        return {"status": "empty", "reason": "explicit_official_query_empty", "empty_result_verified": True,
                "empty_result_basis": "visible_official_empty_state", **safe}
    return {"status": "unknown", "reason": "search_dom_unrecognized_or_not_loaded", **safe}


def read_jd_search_diagnostics(keyword: str, *, port: int, timeout_seconds: float = 5.0,
                               wait_for_initialization: bool = True) -> dict:
    """Observe an exact existing page, with one bounded initialization wait.

    A still-loading DOM may be observed again on the same page for at most the
    supplied budget. Production collection disables this extra wait because
    the search adapter already owns the single ten-second load budget.
    This never navigates, interacts, or retries a search.
    """
    if not isinstance(keyword, str) or not 1 <= len(keyword.strip()) <= 100:
        raise ValueError("bounded search keyword required")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("valid dedicated JD port required")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0.5 <= timeout_seconds <= 10:
        raise ValueError("diagnostics timeout must be between 0.5 and 10 seconds")
    if type(wait_for_initialization) is not bool:
        raise ValueError("wait_for_initialization must be a boolean")
    base = {"status": "unknown", "reason": "not_observed", "diagnostic_adapter": "official_existing_search_page_readonly",
            "observed_at": datetime.now(timezone.utc).isoformat(), "navigation_performed": False,
            "page_text_exported": False, "credentials_read": False}
    deadline = monotonic() + timeout_seconds
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=int(timeout_seconds * 1000))
            pages = [(page, _page_binding(page.url, keyword)) for context in browser.contexts for page in context.pages]
            exact = [(page, binding) for page, binding in pages if binding == "expected_search"]
            official = [(page, binding) for page, binding in pages if binding != "outside_official"]
            if len(exact) == 1:
                page, binding = exact[0]
            elif not exact and len(official) == 1 and official[0][1] in {"official_login_url", "official_verification_url"}:
                page, binding = official[0]
            else:
                return {**base, "reason": "ambiguous_search_pages" if len(exact) > 1 else "exact_search_page_missing"}
            if binding in {"official_login_url", "official_verification_url"}:
                return {**base, **_classify(binding, {})}
            if _page_binding(page.url, keyword) != "expected_search":
                return {**base, "reason": "search_page_changed_before_observation"}
            page.set_default_timeout(int(timeout_seconds * 1000))
            wait_started = monotonic()
            attempts = 0
            waited_ms = 0
            while True:
                if _page_binding(page.url, keyword) != "expected_search":
                    return {**base, "reason": "search_page_changed_before_observation"}
                observed = page.evaluate(_PAGE_SIGNALS)
                attempts += 1
                if _page_binding(page.url, keyword) != "expected_search":
                    return {**base, "reason": "search_page_changed_during_observation"}
                classified = _classify(binding, observed if isinstance(observed, dict) else {})
                initializing = classified["status"] == "unknown" and classified["document_ready_state"] == "loading"
                observation = {"observation_attempts": attempts,
                               "initialization_wait_ms": min(10000, max(waited_ms, int((monotonic() - wait_started) * 1000)))}
                if not initializing:
                    return {**base, **classified, **observation,
                            "initialization_wait_outcome": "settled" if waited_ms else "not_needed"}
                if not wait_for_initialization:
                    return {**base, **classified, **observation, "reason": "search_initialization_not_ready",
                            "initialization_wait_outcome": "owned_by_search_adapter"}
                remaining_ms = int(max(0.0, deadline - monotonic()) * 1000)
                if remaining_ms < 1 or attempts >= 41:
                    return {**base, **classified, **observation, "reason": "search_initialization_timeout",
                            "initialization_wait_outcome": "timed_out"}
                delay_ms = min(250, remaining_ms)
                page.wait_for_timeout(delay_ms)
                waited_ms += delay_ms
    except Exception as exc:
        return {**base, "reason": "diagnostic_reader_failed", "error_type": type(exc).__name__}
