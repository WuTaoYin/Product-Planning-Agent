"""Manual login helper only selects official domains and exports after markers."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts/collector_login.py"
_SPEC = importlib.util.spec_from_file_location("collector_login_helper", _PATH)
login = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(login)


class Page:
    def __init__(self, url):
        self.url = url


class Context:
    def __init__(self, urls, cookies):
        self.pages = [Page(url) for url in urls]
        self._cookies = cookies

    def cookies(self):
        return self._cookies

    def storage_state(self):
        return {"cookies": self._cookies, "origins": [{"origin": "https://passport.bilibili.com", "localStorage": []},
                                                        {"origin": "https://example.com", "localStorage": []}]}


def test_official_page_selected_after_extension_welcome_page():
    context = Context(["chrome-extension://extension/welcome.html", "https://passport.bilibili.com/login", "https://bilibili.com.evil.test/login"], [])
    browser = type("Browser", (), {"contexts": [context]})()
    selected = login.official_pages(browser, login.PLATFORMS["bilibili"])
    assert [page.url for _, page in selected] == ["https://passport.bilibili.com/login"]


def test_cookie_domain_filter_and_marker_pairs():
    spec = login.PLATFORMS["bilibili"]
    cookies = [{"name": "SESSDATA", "value": "fixture", "domain": ".bilibili.com"},
               {"name": "DedeUserID", "value": "fixture", "domain": ".bilibili.com"},
               {"name": "unrelated", "value": "fixture", "domain": ".example.com"},
               {"name": "lookalike", "value": "fixture", "domain": ".bilibili.com.evil.test"}]
    context = Context([], cookies)
    selected = login.platform_cookies(context, spec)
    assert {item["name"] for item in selected} == {"SESSDATA", "DedeUserID"}
    assert login.markers_present(selected, spec)
    assert not login.markers_present(selected[:1], spec)


@pytest.mark.parametrize('platform,names,domain', [
    ('jd', ('thor', 'TrackID'), '.jd.com'),
    ('xiaohongshu', ('web_session', 'a1'), '.xiaohongshu.com'),
])
def test_added_platforms_require_platform_only_marker_groups(platform, names, domain):
    spec=login.PLATFORMS[platform]
    cookies=[{'name':name,'value':'fixture','domain':domain} for name in names]
    assert login.markers_present(login.platform_cookies(Context([],cookies),spec),spec)
    assert not login.markers_present(cookies[:1],spec)
    assert not login.official_url('https://'+domain.lstrip('.')+'.evil.test/login',spec)
    assert login.official_url(spec['url'],spec)


def test_export_without_markers_does_not_write_files(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    result = login.export_session(Context([], []), [], "taobao", 9252, login.PLATFORMS["taobao"])
    assert result == {"exported": False, "auth_marker_present": False}
    assert list(tmp_path.iterdir()) == []


def test_export_preserves_only_platform_state_and_updates_local_config(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    spec = login.PLATFORMS["bilibili"]
    cookies = [{"name": "SESSDATA", "value": "fixture", "domain": ".bilibili.com", "path": "/", "secure": True},
               {"name": "DedeUserID", "value": "fixture", "domain": ".bilibili.com", "path": "/", "httpOnly": True}]
    context = Context([], cookies)
    result = login.export_session(context, cookies, "bilibili", 9253, spec)
    assert result["exported"] is True
    assert "fixture" not in json.dumps(result)
    cookie_map = json.loads((tmp_path / ".local/cookies/bilibili.json").read_text(encoding="utf-8"))
    assert isinstance(cookie_map, dict) and set(cookie_map) == {"SESSDATA", "DedeUserID"}
    state = json.loads((tmp_path / ".local/cookies/bilibili_storage_state.json").read_text(encoding="utf-8"))
    assert state["cookies"] == cookies
    assert [origin["origin"] for origin in state["origins"]] == ["https://passport.bilibili.com"]
    config = json.loads((tmp_path / ".local/collector_sessions.json").read_text(encoding="utf-8"))
    assert config["platforms"]["bilibili"]["browser_ready"] is True
    assert config["platforms"]["bilibili"]["port"] == 9253


def test_workspace_paths_cannot_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    with pytest.raises(ValueError):
        login.workspace_path("../outside.json")


@pytest.mark.parametrize("platform,visible,headless", [
    ("jd", False, False),
    ("taobao", False, True),
    ("douyin", False, True),
    ("bilibili", False, True),
    ("xiaohongshu", False, True),
    ("taobao", True, False),
])
def test_new_browser_jd_requires_headful_other_defaults_unchanged(tmp_path, monkeypatch, platform, visible, headless):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "programs"))
    edge = tmp_path / "programs/Microsoft/Edge/Application/msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.write_bytes(b"fixture executable; never launched")
    ready = iter([False, True])
    monkeypatch.setattr(login, "_endpoint_ready", lambda port: next(ready))
    calls = []
    monkeypatch.setattr(login.subprocess, "Popen", lambda command, **kwargs: calls.append((command, kwargs)))
    assert login._open_edge(platform, login.PLATFORMS[platform]["port"], login.PLATFORMS[platform], visible=visible)
    command, options = calls[0]
    assert ("--headless=new" in command) is headless
    assert command[-1] == login.PLATFORMS[platform]["url"]
    assert options["cwd"] == str(tmp_path)
    assert "--remote-debugging-address=127.0.0.1" in command
    assert "--user-data-dir=" + str(tmp_path / f".local/browser_profiles/{platform}") in command


def test_visible_switch_rejects_other_profile_and_renderer(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    expected = str(tmp_path / ".local/browser_profiles/taobao")
    executable = str(tmp_path / "msedge.exe")
    good = {"ExecutablePath": executable, "CommandLine": f'"{executable}" --headless=new --remote-debugging-port=9252 "--user-data-dir={expected}"'}
    assert login._verify_dedicated_owner("taobao", 9252, good)
    with pytest.raises(RuntimeError):
        login._verify_dedicated_owner("bilibili", 9252, good)
    with pytest.raises(RuntimeError):
        login._verify_dedicated_owner("taobao", 9253, good)
    with pytest.raises(RuntimeError):
        login._verify_dedicated_owner("taobao", 9252, {**good, "CommandLine": good["CommandLine"] + " --type=renderer"})


def test_visible_switch_closes_only_verified_browser_and_keeps_official_security_url(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    profile = str(tmp_path / ".local/browser_profiles/taobao")
    process = {"ExecutablePath": str(tmp_path / "msedge.exe"), "CommandLine": f'edge --headless=new --remote-debugging-port=9252 --user-data-dir="{profile}"'}
    monkeypatch.setattr(login, "_port_process", lambda port: process)
    endpoints = iter([True, False])
    monkeypatch.setattr(login, "_endpoint_ready", lambda port: next(endpoints))
    calls = []
    pending = "https://login.taobao.com/member/login.jhtml?fixture=safe-security-path"
    context = Context(["chrome-extension://welcome", pending], [])
    session = type("Session", (), {"send": lambda self, command: calls.append(command)})()
    browser = type("Browser", (), {"contexts": [context], "new_browser_cdp_session": lambda self: session})()
    chromium = type("Chromium", (), {"connect_over_cdp": lambda self, url: browser})()
    manager = type("Manager", (), {"__enter__": lambda self: type("PW", (), {"chromium": chromium})(), "__exit__": lambda *args: None})()
    monkeypatch.setattr(login, "_open_edge", lambda *args, **kwargs: calls.append(kwargs) or True)
    assert login.switch_visible("taobao", 9252, login.PLATFORMS["taobao"], lambda: manager)
    assert calls[0] == "Browser.close"
    assert calls[1] == {"visible": True, "target_url": pending}


def test_visible_switch_never_closes_unverified_process(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    monkeypatch.setattr(login, "_endpoint_ready", lambda port: True)
    monkeypatch.setattr(login, "_port_process", lambda port: {"ExecutablePath": "other.exe", "CommandLine": "unrelated"})
    with pytest.raises(RuntimeError):
        login.switch_visible("taobao", 9252, login.PLATFORMS["taobao"], lambda: pytest.fail("must not connect or close"))


def test_export_cookie_map_loads_in_actual_pinned_upstream(tmp_path, monkeypatch):
    source = _PATH.parents[1] / "third_party/cn-scraper-mcp/src"
    if not source.is_dir():
        pytest.skip("pinned optional collector source is not installed")
    monkeypatch.syspath_prepend(str(source))
    from cn_scraper_mcp.auth import CookieFileManager
    monkeypatch.setattr(login, "ROOT", tmp_path)
    cookies = [{"name": "unb", "value": "fixture-unb", "domain": ".taobao.com", "path": "/", "httpOnly": True},
               {"name": "cookie2", "value": "fixture-cookie2", "domain": ".taobao.com", "path": "/", "secure": True},
               {"name": "_m_h5_tk", "value": "fixture-token", "domain": ".taobao.com", "path": "/"}]
    login.export_session(Context([], cookies), cookies, "taobao", 9252, login.PLATFORMS["taobao"])
    loaded = CookieFileManager("taobao", cookies_path=str(tmp_path / ".local/cookies/taobao.json")).load()
    assert loaded["unb"] == "fixture-unb" and loaded["cookie2"] == "fixture-cookie2"
    state = json.loads((tmp_path / ".local/cookies/taobao_storage_state.json").read_text(encoding="utf-8"))
    assert state["cookies"] == cookies


def test_session_lock_releases_and_retains_other_platform_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "ROOT", tmp_path)
    first = [{"name": "SESSDATA", "value": "fixture", "domain": ".bilibili.com"}, {"name": "DedeUserID", "value": "fixture", "domain": ".bilibili.com"}]
    second = [{"name": "unb", "value": "fixture", "domain": ".taobao.com"}, {"name": "cookie2", "value": "fixture", "domain": ".taobao.com"}]
    login.export_session(Context([], first), first, "bilibili", 9253, login.PLATFORMS["bilibili"])
    login.export_session(Context([], second), second, "taobao", 9252, login.PLATFORMS["taobao"])
    config = json.loads((tmp_path / ".local/collector_sessions.json").read_text(encoding="utf-8"))
    assert set(config["platforms"]) == {"taobao", "bilibili"}
    with login.session_lock(timeout=0.2):
        pass
