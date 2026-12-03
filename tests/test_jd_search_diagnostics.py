"""JD diagnostics use fake existing tabs only, never local browser endpoints."""
from types import SimpleNamespace
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from mvp.pipeline import collectors as c, jd_search_diagnostics as d


def test_file_launched_worker_imports_real_diagnostic_in_actual_child_without_network():
    # The production launcher executes collectors.py as a file (__package__=''),
    # unlike normal pytest imports. Exercise the new JD branch in that context.
    program = textwrap.dedent('''
        import sys,json,runpy,socket,types
        from pathlib import Path
        from types import SimpleNamespace
        root=Path.cwd()
        sys.path.insert(0,str(root/'src'))
        upstream=types.ModuleType('cn_scraper_mcp.engines.jd')
        sys.modules[upstream.__name__]=upstream
        real_is_dir=Path.is_dir
        Path.is_dir=lambda path: path in {root/'third_party/cn-scraper-mcp/src',root/'third_party/runtime/curl_cffi'} or real_is_dir(path)
        import httpx
        from mvp.pipeline import jd_search_diagnostics as diagnostic
        space=runpy.run_path(str(root/'src/mvp/pipeline/collectors.py'),run_name='__main__')
        worker=space['_worker_execute']; g=worker.__globals__
        class Engine:
            def __init__(self,**kw): pass
            def search(self,keyword,limit): return {'items':[],'state':'empty'}
        upstream.JDEngine=Engine
        g['_config']=lambda:{'platforms':[{'id':'jd','engine':'jd.JDEngine','login_required':True}]}
        g['_session_options']=lambda platform:{'browser_ready':True,'port':9254,'profile_dir':'isolated-import-test'}
        httpx.get=lambda *a,**kw:SimpleNamespace(json=lambda:[{'url':'https://www.jd.com/'}])
        diagnostic.read_jd_search_diagnostics=lambda *a,**kw:{'status':'unknown','reason':'import_only_no_browser'}
        def forbidden(*a,**kw): raise AssertionError('network forbidden in import test')
        socket.socket.connect=forbidden
        result=worker({'action':'search','platform':{'id':'jd'},'keywords':['test'],'limit':1})
        print(json.dumps({'file_mode_package':g.get('__package__'),'status':result['status'],
            'diagnostic_reason':result.get('search_diagnostics',{}).get('visible_page',{}).get('reason')}))
    ''')
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", program],
                            cwd=str(Path(__file__).resolve().parents[1]),
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                            capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, "isolated file-mode import process failed"
    observed = json.loads(result.stdout)
    assert observed == {"file_mode_package": "", "status": "parse_error", "diagnostic_reason": "import_only_no_browser"}


@pytest.mark.parametrize("url,binding", [
    ("https://search.jd.com/Search?keyword=文创&enc=utf8", "expected_search"),
    ("https://search.jd.com/Search?keyword=其他", "other_official"),
    ("https://search.jd.com/Search?keyword=文创&keyword=其他", "other_official"),
    ("https://passport.jd.com/login?secret=PRIVATE", "official_login_url"),
    ("https://safe.jd.com/verify?secret=PRIVATE", "official_verification_url"),
    ("https://search.jd.com.evil.example/Search?keyword=文创", "outside_official"),
    ("https://user:PRIVATE@search.jd.com/Search?keyword=文创", "outside_official"),
    ("http://search.jd.com/Search?keyword=文创", "outside_official"),
])
def test_binding_requires_official_origin_and_exact_query(url, binding):
    assert d._page_binding(url, "文创") == binding


@pytest.mark.parametrize("binding,signals,status,reason", [
    ("official_login_url", {}, "action_required", "official_login_url"),
    ("official_verification_url", {}, "blocked", "official_verification_url"),
    ("expected_search", {"login_dialog_visible": True, "visible_sku_card_count": 10}, "action_required", "visible_login_dialog"),
    ("expected_search", {"verification_control_visible": True, "explicit_empty_visible": True}, "blocked", "visible_verification_control"),
    ("expected_search", {"verification_prompt_visible": True}, "blocked", "visible_verification_prompt"),
    ("expected_search", {"explicit_empty_visible": True}, "empty", "explicit_official_query_empty"),
    ("expected_search", {"visible_product_anchor_count": 5}, "parse_error", "visible_product_candidates_not_parsed"),
    ("expected_search", {"document_ready_state": "complete"}, "unknown", "search_dom_unrecognized_or_not_loaded"),
])
def test_classification_never_calls_zero_cards_a_verified_empty(binding, signals, status, reason):
    result = d._classify(binding, {**signals, "private_page_text": "PRIVATE", "cookies": "PRIVATE"})
    assert result["status"] == status and result["reason"] == reason
    assert "PRIVATE" not in str(result)
    assert result.get("empty_result_verified") is (True if status == "empty" else None)


def test_initialization_and_http_counters_are_sanitized_without_claiming_success():
    result = d._classify("expected_search", {"headless_user_agent": True, "document_ready_state": "complete",
        "initialization": {"navigation_http_status": 200, "script_element_count": 8,
                           "official_resource_unknown_status_count": 12, "body_text": "PRIVATE", "cookies": "PRIVATE"}})
    assert result["status"] == "unknown"
    assert result["initialization"] == {"script_element_count": 8, "navigation_http_status": 200, "official_resource_unknown_status_count": 12}
    assert result["runtime_requirement_warning"] == "headless_user_agent_conflicts_with_adapter_headful_requirement"
    assert "PRIVATE" not in str(result)


def test_non_div_visible_sku_candidates_expose_upstream_selector_mismatch():
    result = d._classify("expected_search", {"visible_sku_card_count": 0,
        "initialization": {"all_sku_attribute_count": 5, "visible_any_sku_count": 5}})
    assert result["status"] == "parse_error" and result["reason"] == "visible_product_candidates_not_parsed"
    assert result["initialization"]["visible_any_sku_count"] == 5


class Page:
    def __init__(self, url, signals=None):
        self.url, self.signals, self.reads = url, signals or {}, 0

    def set_default_timeout(self, milliseconds):
        assert 0 < milliseconds <= 10000

    def evaluate(self, script):
        assert script == d._PAGE_SIGNALS
        self.reads += 1
        return self.signals


def fake_browser(monkeypatch, pages):
    import playwright.sync_api as api
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=pages)])
    calls = []
    def connect(url, **kwargs):
        calls.append((url, kwargs))
        return browser
    class Runtime:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect))
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(api, "sync_playwright", Runtime)
    return calls


def test_reader_reads_exact_existing_page_without_navigation_or_private_output(monkeypatch):
    page = Page("https://search.jd.com/Search?keyword=文创&opaque=PRIVATE", {"visible_sku_card_count": 3, "document_ready_state": "complete", "account": "PRIVATE"})
    other = Page("https://search.jd.com/Search?keyword=其他")
    calls = fake_browser(monkeypatch, [other, page])
    result = d.read_jd_search_diagnostics("文创", port=9254)
    assert result["status"] == "parse_error" and result["visible_sku_card_count"] == 3
    assert page.reads == 1 and other.reads == 0
    assert result["navigation_performed"] is False and result["page_text_exported"] is False
    assert result["credentials_read"] is False and "PRIVATE" not in str(result)
    assert calls[0][0] == "http://127.0.0.1:9254"


def test_reader_does_not_read_ambiguous_or_unrelated_pages(monkeypatch):
    pages = [Page("https://search.jd.com/Search?keyword=文创") for _ in range(2)]
    fake_browser(monkeypatch, pages)
    result = d.read_jd_search_diagnostics("文创", port=9254)
    assert result["status"] == "unknown" and result["reason"] == "ambiguous_search_pages"
    assert all(p.reads == 0 for p in pages)


def test_one_prepared_official_login_page_is_classified_without_reading_contents(monkeypatch):
    page = Page("https://passport.jd.com/login?token=PRIVATE")
    fake_browser(monkeypatch, [page])
    result = d.read_jd_search_diagnostics("文创", port=9254)
    assert result["status"] == "action_required" and page.reads == 0 and "PRIVATE" not in str(result)


def test_reader_discards_signals_if_navigation_changes_during_read(monkeypatch):
    page = Page("https://search.jd.com/Search?keyword=文创")
    def changed(script):
        page.url = "https://outside.example/?private=PRIVATE"
        return {"visible_product_anchor_count": 99}
    page.evaluate = changed
    fake_browser(monkeypatch, [page])
    result = d.read_jd_search_diagnostics("文创", port=9254)
    assert result["status"] == "unknown" and result["reason"] == "search_page_changed_during_observation"
    assert "visible_product_anchor_count" not in result and "PRIVATE" not in str(result)


def initialization_page(monkeypatch, observations, *, change_url_after_wait=None):
    clock = [0.0]
    monkeypatch.setattr(d, "monotonic", lambda: clock[0])
    page = Page("https://search.jd.com/Search?keyword=文创&opaque=PRIVATE")
    page.delays = []
    def evaluate(script):
        assert script == d._PAGE_SIGNALS
        observed = observations[min(page.reads, len(observations) - 1)]
        page.reads += 1
        return observed
    def wait(milliseconds):
        page.delays.append(milliseconds)
        clock[0] += milliseconds / 1000.0
        if change_url_after_wait:
            page.url = change_url_after_wait
    page.evaluate = evaluate
    page.wait_for_timeout = wait
    fake_browser(monkeypatch, [page])
    return page


def test_reader_waits_for_same_initializing_page_and_observes_settled_cards(monkeypatch):
    page = initialization_page(monkeypatch, [
        {"document_ready_state": "loading", "initialization": {"observed_body_text_prefix_length": 0}},
        {"document_ready_state": "complete", "visible_sku_card_count": 4},
    ])
    result = d.read_jd_search_diagnostics("文创", port=9254, timeout_seconds=1)
    assert result["status"] == "parse_error" and result["visible_sku_card_count"] == 4
    assert result["initialization_wait_outcome"] == "settled"
    assert result["observation_attempts"] == page.reads == 2
    assert result["initialization_wait_ms"] == 250 and page.delays == [250]
    assert result["navigation_performed"] is False and "PRIVATE" not in str(result)


@pytest.mark.parametrize("budget", [0.5, 10.0])
def test_reader_bounds_initialization_wait_and_never_calls_unloaded_dom_empty(monkeypatch, budget):
    page = initialization_page(monkeypatch, [{"document_ready_state": "loading",
        "initialization": {"observed_body_text_prefix_length": 0}}])
    result = d.read_jd_search_diagnostics("文创", port=9254, timeout_seconds=budget)
    assert result["status"] == "unknown" and result["reason"] == "search_initialization_timeout"
    assert result["initialization_wait_outcome"] == "timed_out"
    assert result.get("empty_result_verified") is not True
    assert sum(page.delays) <= int(budget * 1000)
    assert result["observation_attempts"] == page.reads <= 41
    assert result["navigation_performed"] is False


def test_reader_stops_initialization_wait_immediately_on_verification(monkeypatch):
    page = initialization_page(monkeypatch, [
        {"document_ready_state": "loading"},
        {"document_ready_state": "loading", "verification_control_visible": True},
    ])
    result = d.read_jd_search_diagnostics("文创", port=9254, timeout_seconds=10)
    assert result["status"] == "blocked" and page.reads == 2 and page.delays == [250]


def test_reader_does_not_reobserve_page_that_changed_while_waiting(monkeypatch):
    page = initialization_page(monkeypatch, [{"document_ready_state": "loading"}],
        change_url_after_wait="https://passport.jd.com/login?secret=PRIVATE")
    result = d.read_jd_search_diagnostics("文创", port=9254)
    assert result["reason"] == "search_page_changed_before_observation" and page.reads == 1
    assert "visible_sku_card_count" not in result and "PRIVATE" not in str(result)


def test_reader_does_not_delay_complete_unrecognized_dom(monkeypatch):
    page = initialization_page(monkeypatch, [{"document_ready_state": "complete"}])
    result = d.read_jd_search_diagnostics("文创", port=9254)
    assert result["status"] == "unknown" and page.reads == 1 and page.delays == []
    assert result["initialization_wait_outcome"] == "not_needed"


def test_production_snapshot_does_not_repeat_search_adapter_initialization_wait(monkeypatch):
    page = initialization_page(monkeypatch, [{"document_ready_state": "loading"}])
    result = d.read_jd_search_diagnostics("文创", port=9254, timeout_seconds=10,
                                         wait_for_initialization=False)
    assert result["status"] == "unknown" and result["reason"] == "search_initialization_not_ready"
    assert result["initialization_wait_outcome"] == "owned_by_search_adapter"
    assert page.reads == 1 and page.delays == []


@pytest.mark.parametrize("diagnostic,expected", [
    ({"status": "unknown", "reason": "search_dom_unrecognized_or_not_loaded"}, "parse_error"),
    ({"status": "action_required", "reason": "visible_login_dialog"}, "action_required"),
    ({"status": "blocked", "reason": "visible_verification_control"}, "blocked"),
    ({"status": "parse_error", "reason": "visible_product_candidates_not_parsed", "visible_product_anchor_count": 12}, "parse_error"),
    ({"status": "empty", "reason": "explicit_official_query_empty", "empty_result_verified": True, "empty_result_basis": "visible_official_empty_state"}, "empty"),
])
def test_worker_uses_safe_diagnostics_without_importing_private_fields(monkeypatch, diagnostic, expected, collector_runtime_stub):
    import httpx
    class Engine:
        def __init__(self, **kwargs):
            pass
        def search(self, keyword, limit):
            return {"items": [], "state": "empty"}
    original_import = c.importlib.import_module
    monkeypatch.setattr(c.importlib, "import_module", lambda name: SimpleNamespace(JDEngine=Engine) if name == "cn_scraper_mcp.engines.jd" else original_import(name))
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "jd", "engine": "jd.JDEngine", "login_required": True}]})
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port": 9254, "profile_dir": "dedicated-test"})
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: SimpleNamespace(json=lambda: [{"url": "https://www.jd.com/"}]))
    monkeypatch.setattr(d, "read_jd_search_diagnostics", lambda *a, **kw: {**diagnostic, "cookies": "PRIVATE", "page_text": "PRIVATE"})
    result = c._worker_execute({"action": "search", "platform": {"id": "jd"}, "keywords": ["文创"], "limit": 3})
    assert result["status"] == expected and result["legacy_status"] == "empty"
    assert result["search_diagnostics"]["visible_page"]["reason"] == diagnostic["reason"]
    assert "PRIVATE" not in str(result) and result["search_diagnostics"]["verified_market_empty"] is False
