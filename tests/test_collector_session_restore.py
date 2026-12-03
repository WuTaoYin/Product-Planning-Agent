"""Saved-session restoration uses fixture state and fake contexts, never browsers."""
import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts/collector_login.py"
_SPEC = importlib.util.spec_from_file_location("collector_session_restore_helper", _PATH)
login = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(login)


class Page:
    def __init__(self, url="https://login.taobao.com/"):
        self.url = url
        self.closed = False
        self.writes = []

    def goto(self, url, **kwargs):
        self.url = url

    def evaluate(self, script, data):
        self.writes.append(data)
        return True

    def close(self, **kwargs):
        self.closed = True


class Context:
    def __init__(self, cookies=None, urls=None):
        self._cookies = cookies or []
        self.pages = [Page(url) for url in (urls or ["https://login.taobao.com/"])]
        self.added = []
        self.temporary = []

    def cookies(self):
        return self._cookies

    def add_cookies(self, cookies):
        self.added.extend(cookies)
        self._cookies.extend(cookies)

    def new_page(self):
        page = Page("about:blank")
        self.temporary.append(page)
        return page


def browser(*contexts):
    return type("Browser", (), {"contexts": list(contexts)})()


def cookie(name="unb", value="fixture-private-value", domain=".taobao.com", expires=2000, **extra):
    return {"name": name, "value": value, "domain": domain, "path": "/", "expires": expires,
            "secure": True, "httpOnly": True, "sameSite": "Lax", **extra}


def write_state(tmp_path, cookies, origins=None):
    path = tmp_path / ".local/cookies/taobao_storage_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {"cookies": cookies, "origins": origins or []}
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    return tmp_path, login.PLATFORMS["taobao"]


def test_restores_original_scoped_cookie_attributes_without_extending_expiry(setup):
    root, spec = setup
    cookies = [cookie(), cookie(name="cookie2", expires=-1)]
    path = write_state(root, cookies)
    original = path.read_bytes()
    context = Context()
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert result["restore_status"] == "restored"
    assert result["auth_marker_present"] is True
    assert result["server_auth_verified"] is False
    assert context.added == cookies
    assert path.read_bytes() == original
    assert "fixture-private-value" not in json.dumps(result)
    assert "unb" not in json.dumps(result)


def test_existing_authenticated_context_is_untouched_even_without_saved_file(setup):
    root, spec = setup
    context = Context([cookie(), cookie(name="cookie2")])
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert result["restore_status"] == "skipped_existing_authenticated_context"
    assert context.added == [] and context.temporary == []
    assert not (root / ".local").exists()


@pytest.mark.parametrize("urls", [[], ["https://example.com/"], ["https://taobao.com.evil.test/"]])
def test_never_restores_without_one_official_context(setup, urls):
    root, spec = setup
    context = Context(urls=urls or ["about:blank"])
    write_state(root, [cookie()])
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert result["restore_status"] == "no_unique_official_context"
    assert not context.added


def test_two_official_contexts_are_rejected_but_two_pages_in_one_are_allowed(setup):
    root, spec = setup
    write_state(root, [cookie()])
    left, right = Context(), Context(urls=["https://list.tmall.com/"])
    result = login.restore_session(browser(left, right), "taobao", spec, now=1000)
    assert result["restore_status"] == "no_unique_official_context"
    assert not left.added and not right.added
    same = Context(urls=["https://s.taobao.com/", "https://list.tmall.com/"])
    assert login.restore_session(browser(same), "taobao", spec, now=1000)["session_restored"]


def test_filters_expired_cross_domain_and_invalid_cookie_data(setup):
    root, spec = setup
    valid = cookie(name="valid", domain=".tmall.com", expires=-1)
    write_state(root, [valid, cookie(expires=999), cookie(expires=1000),
                       cookie(domain=".taobao.com.evil.test"), cookie(domain=".example.com"),
                       cookie(expires=True), cookie(expires=-2), cookie(expires=float("nan")),
                       cookie(sameSite="Invalid"), cookie(partitionKey="https://example.com")])
    context = Context()
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert context.added == [valid]
    assert result["restore_expired_cookie_count"] == 2
    assert result["restore_rejected_entry_count"] == 7


def test_local_storage_is_written_only_on_validated_exact_origin_temporary_page(setup):
    root, spec = setup
    state = [{"origin": "https://www.taobao.com/", "localStorage": [{"name": "session", "value": "fixture-origin-value"}]},
             {"origin": "https://www.taobao.com.evil.test", "localStorage": [{"name": "x", "value": "evil"}]},
             {"origin": "https://user@www.taobao.com", "localStorage": [{"name": "x", "value": "evil"}]},
             {"origin": "http://www.taobao.com", "localStorage": []}]
    write_state(root, [], state)
    context = Context()
    original_page = context.pages[0]
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert result["restore_origin_count"] == 1
    assert context.temporary[0].url == "https://www.taobao.com"
    assert context.temporary[0].closed
    assert original_page.url == "https://login.taobao.com/"
    assert "fixture-origin-value" not in json.dumps(result)


def test_redirected_origin_does_not_receive_local_storage(setup, monkeypatch):
    root, spec = setup
    write_state(root, [], [{"origin": "https://www.taobao.com", "localStorage": [{"name": "session", "value": "fixture"}]}])
    context = Context()
    page = Page()
    monkeypatch.setattr(page, "evaluate", lambda script, data: False)
    monkeypatch.setattr(context, "new_page", lambda: page)
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert result["session_restored"] is False
    assert result["restore_status"] == "restore_failed"
    assert result["restore_origin_failure_count"] == 1
    assert page.closed


def test_missing_and_malformed_state_do_not_leak_content_or_modify_context(setup):
    root, spec = setup
    context = Context()
    assert login.restore_session(browser(context), "taobao", spec, now=1000)["restore_status"] == "state_unavailable"
    path = write_state(root, [])
    path.write_text("{fixture-private-value", encoding="utf-8")
    result = login.restore_session(browser(context), "taobao", spec, now=1000)
    assert result["restore_status"] == "restore_failed"
    assert result["restore_error_type"] == "JSONDecodeError"
    assert "fixture-private-value" not in json.dumps(result)
    assert not context.added


def test_restore_operation_never_creates_browser_contexts(setup):
    root, spec = setup
    write_state(root, [cookie()])
    target = browser(Context())
    target.new_context = lambda *a, **kw: pytest.fail("must not create a second official context")
    assert login.restore_session(target, "taobao", spec, now=1000)["session_restored"]

