"""Pinned JD adapter waits for initialization before parsing; no real browser."""
import asyncio
from contextlib import nullcontext
import importlib
from pathlib import Path

import pytest


@pytest.fixture
def jd(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "third_party/cn-scraper-mcp/src"
    if not path.is_dir():
        pytest.skip("The pinned optional local collector runtime is not installed")
    monkeypatch.syspath_prepend(str(path))
    return importlib.import_module("cn_scraper_mcp.engines.jd")


READY = {"exact_search": True, "ready_state": "complete", "login": False, "verification": False}


def test_gate_waits_for_loading_then_complete_without_navigation(jd, monkeypatch):
    states = iter([dict(READY, ready_state="loading"), dict(READY, ready_state="interactive"), READY])
    calls, delays = [], []
    class CDP:
        async def evaluate(self, expression):
            calls.append(expression)
            return next(states)
    async def sleep(delay):
        delays.append(delay)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    result = asyncio.run(jd.JDEngine._wait_for_search_initialization(CDP(), "文创"))
    assert result == {"status": "ready", "ready_state": "complete", "attempts": 3}
    assert len(delays) == 2 and all(0 < delay <= 0.25 for delay in delays)
    assert all("__EXPECTED_KEYWORD__" not in script for script in calls)


@pytest.mark.parametrize("signals,expected", [
    (dict(READY, login=True, ready_state="loading"), "login_required"),
    (dict(READY, verification=True, ready_state="loading"), "verification_required"),
    (dict(READY, exact_search=False), "unexpected_page"),
    (dict(READY, ready_state="fixture-invalid", page_text="PRIVATE"), "unrecognized"),
])
def test_gate_stops_on_challenge_or_page_change_without_product_parsing(jd, signals, expected):
    class CDP:
        async def evaluate(self, expression):
            return signals
    result = asyncio.run(jd.JDEngine._wait_for_search_initialization(CDP(), "文创"))
    assert result["status"] == expected and result["attempts"] == 1
    assert "PRIVATE" not in str(result)


def test_gate_limits_even_a_slow_cdp_evaluation(jd):
    class CDP:
        async def evaluate(self, expression):
            await asyncio.sleep(1)
            raise AssertionError("bounded evaluation should have been cancelled")
    result = asyncio.run(jd.JDEngine._wait_for_search_initialization(CDP(), "文创", timeout_seconds=0.01))
    assert result == {"status": "timed_out", "ready_state": "unknown", "attempts": 0}


def test_search_does_not_extract_or_renavigate_when_page_remains_uninitialized(jd, monkeypatch):
    calls = []
    class CDP:
        def __init__(self, port): pass
        async def connect(self): calls.append("connect")
        async def enable(self): calls.append("enable")
        async def add_script_on_new_document(self, script): return "fixture-script"
        async def navigate(self, url, **kwargs): calls.append("navigate")
        async def evaluate(self, expression, **kwargs): raise AssertionError("must not parse an uninitialized DOM")
        async def remove_script_on_new_document(self, script): calls.append("remove_script")
        async def close(self): calls.append("close")
    async def uninitialized(cdp, keyword, *, timeout_seconds):
        assert 0 < timeout_seconds <= 10
        calls.append("initialization_gate")
        return {"status": "timed_out", "ready_state": "loading", "attempts": 3}
    monkeypatch.setattr(jd, "CDPClient", CDP)
    monkeypatch.setattr(jd, "get_browser_lock", lambda port: nullcontext())
    engine = jd.JDEngine.__new__(jd.JDEngine)
    engine.port = 9254
    monkeypatch.setattr(engine, "ensure_chrome", lambda: True)
    monkeypatch.setattr(engine, "_wait_for_search_initialization", uninitialized)
    result = engine.search("文创")
    assert result["state"] == "uninitialized" and result["items"] == []
    assert result["initialization"]["ready_state"] == "loading"
    assert calls == ["connect", "enable", "navigate", "initialization_gate", "remove_script", "close"]
