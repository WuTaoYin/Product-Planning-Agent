"""Offline shared-deadline and hard-timeout evidence regression tests."""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from mvp.pipeline import collectors as c, xhs_native as x

IDS = ["66ab1234567890123456789" + str(i) for i in range(3)]


@pytest.fixture
def worker(monkeypatch, collector_runtime_stub):
    import httpx
    class Engine:
        def __init__(self, **kwargs):
            pass
        def get_note(self, identifier, **kwargs):
            return {"id": identifier, "type": "normal", "desc": "良渚博物院文创书签正文"}
    original = c.importlib.import_module
    monkeypatch.setattr(c.importlib, "import_module", lambda name: SimpleNamespace(XiaohongshuEngine=Engine)
        if name == "cn_scraper_mcp.engines.xiaohongshu" else original(name))
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "xiaohongshu",
        "engine": "xiaohongshu.XiaohongshuEngine", "login_required": True}]})
    monkeypatch.setattr(c, "_session_options", lambda *a: {"browser_ready": True, "port": 9255})
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: SimpleNamespace(json=lambda: [{"url": "https://www.xiaohongshu.com/"}]))
    return lambda **kw: c._worker_execute({"action": "search", "platform": {"id": "xiaohongshu"},
        "keywords": ["良渚博物院 文创"], "limit": 3, "timeout_seconds": 87, **kw})


def observed():
    return {"status": "available", "reason": "first_rendered_search_cards_only",
        "candidate_card_count": 22, "returned_count": 3, "elapsed_seconds": 2.88,
        "items": [{"id": identifier, "title": "搜索标题不能代替正文", "type": "video",
            "url": "https://www.xiaohongshu.com/explore/" + identifier} for identifier in IDS]}


def test_three_slow_details_share_remaining_budget_keep_search_diagnostics(monkeypatch, worker):
    clock = [0.0]
    calls = []
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])
    def search(*a, **kw):
        clock[0] += 2.88
        return observed()
    monkeypatch.setattr(x, "read_xhs_search", search)
    def child(request, timeout):
        assert request["action"] == "xhs_note_detail"
        calls.append(timeout)
        clock[0] += timeout
        return {"status": "timeout"}
    monkeypatch.setattr(c, "_worker_request", child)
    result = worker(video_fallback="caption")
    assert calls == pytest.approx([30, 30, 23.12])
    assert clock[0] == pytest.approx(86)
    assert result["status"] == "partial" and result["budget_exhausted"] is True
    assert result["search_diagnostics"]["candidate_card_count"] == 22
    assert len(result["detail_states"]) == 3
    assert all(row["status"] == "timeout" for row in result["detail_states"])
    assert all(row["summary"] == "" and row["relevance"] == "pending_content" for row in result["items"])
    assert all(not c._content_gate_passed(row, "caption") for row in result["items"])


def test_exhausted_budget_never_starts_detail_or_title_fallback(monkeypatch, worker):
    clock = [0.0]
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])
    def search(*a, **kw):
        clock[0] = 86.5
        return observed()
    monkeypatch.setattr(x, "read_xhs_search", search)
    monkeypatch.setattr(c, "_worker_request", lambda *a, **kw: pytest.fail("no detail budget"))
    result = worker(video_fallback="caption")
    assert all(row["status"] == "not_attempted_budget" for row in result["detail_states"])
    assert all(row["summary"] == "" for row in result["items"])


def test_successful_detail_keeps_real_body_and_pending_model_gate(monkeypatch, worker):
    monkeypatch.setattr(x, "read_xhs_search", lambda *a, **kw: observed())
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: {"status": "success",
        "detail": {"id": request["items"][0]["id"], "type": "normal", "desc": "良渚博物院文创书签正文"}})
    result = worker(video_fallback="caption")
    assert result["status"] == "success"
    assert all(row["summary"] == "良渚博物院文创书签正文" for row in result["items"])
    assert all(row["relevance"] == "pending_ai_screening" for row in result["items"])
    assert all(not c._content_gate_passed(row, "caption") for row in result["items"])


def test_wrong_detail_identity_never_becomes_content(monkeypatch):
    monkeypatch.setattr(c, "_worker_request", lambda *a, **kw: {"status": "success",
        "detail": {"id": IDS[1], "desc": "PRIVATE"}})
    detail, state = c._xhs_detail_request({"id": IDS[0]}, c.time.monotonic() + 10)
    assert detail == {}
    assert state["status"] == "failed"


def test_matching_video_detail_without_publication_text_cannot_reuse_search_title(monkeypatch, worker):
    monkeypatch.setattr(x, "read_xhs_search", lambda *a, **kw: observed())
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: {"status": "success",
        "detail": {"id": request["items"][0]["id"], "type": "video"}})
    result = worker(video_fallback="caption")
    assert all(row["summary"] == "" for row in result["items"])
    assert all(not c._content_gate_passed(row, "caption") for row in result["items"])


def test_early_real_detail_survives_later_timeout(monkeypatch, worker):
    monkeypatch.setattr(x, "read_xhs_search", lambda *a, **kw: observed())
    def child(request, timeout):
        identifier = request["items"][0]["id"]
        return ({"status": "success", "detail": {"id": identifier, "type": "normal", "desc": "实际详情正文"}}
            if identifier == IDS[0] else {"status": "timeout"})
    monkeypatch.setattr(c, "_worker_request", child)
    result = worker(video_fallback="caption")
    assert result["status"] == "partial"
    assert result["items"][0]["summary"] == "实际详情正文"
    assert all(row["summary"] == "" for row in result["items"][1:])
    assert all(not c._content_gate_passed(row, "caption") for row in result["items"])


def test_real_child_process_timeout_is_bounded_without_network(monkeypatch, tmp_path):
    helper = tmp_path / "offline_sleep_worker.py"
    helper.write_text("import time; time.sleep(10)", encoding="utf-8")
    actual_run = c.subprocess.run
    def sleeping_worker(command, **kwargs):
        assert command[1:] == ["-m", "mvp.pipeline.collectors", "--worker"]
        return actual_run([command[0], str(helper)], **kwargs)
    monkeypatch.setattr(c.subprocess, "run", sleeping_worker)
    started = c.time.monotonic()
    result = c._worker_request({"action": "xhs_note_detail", "platform": {"id": "xiaohongshu"}}, .15)
    assert result["status"] == "timeout"
    assert c.time.monotonic() - started < 3


def test_internal_detail_action_returns_only_matching_detail(worker):
    result = worker(action="xhs_note_detail", items=[{"id": IDS[0]}])
    assert result["status"] == "success" and result["detail"]["id"] == IDS[0]


def test_hard_timeout_keeps_only_safe_checkpoint_and_cleans_temp(monkeypatch, tmp_path, collector_runtime_stub):
    monkeypatch.setattr(c, "ROOT", tmp_path)
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    seen = []
    def run(*a, **kw):
        request = json.loads(kw["input"])
        path = Path(request["_xhs_progress_path"])
        seen.append(path)
        c._checkpoint_xhs_worker(request, {"search_diagnostics": {"status": "available",
            "reason": "first_rendered_search_cards_only", "candidate_card_count": 22,
            "page_text": "PRIVATE", "returned_count": 3},
            "detail_states": [{"id": IDS[0], "status": "running", "budget_seconds": 30,
                "xsec_token": "PRIVATE"}], "items": [{"secret": "PRIVATE"}]}, "details")
        raise subprocess.TimeoutExpired(a[0], kw["timeout"])
    monkeypatch.setattr(c.subprocess, "run", run)
    result = c._worker_request({"action": "search", "platform": {"id": "xiaohongshu"}}, 90)
    assert result["status"] == "timeout" and result["worker_phase"] == "details"
    assert result["search_diagnostics"]["candidate_card_count"] == 22
    assert result["detail_states"][0]["status"] == "running"
    assert "PRIVATE" not in json.dumps(result) and "items" not in result
    assert not seen[0].parent.exists()
