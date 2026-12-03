"""HTTP contracts for the action-capable chat, without model or browser calls."""
import io
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import research_chat_api as api

PREFIX = "/api/v1/research/runs/test-run/chat"


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client


def test_chat_is_local_and_rejects_cross_origin_mutation(client, monkeypatch):
    calls = []
    monkeypatch.setattr(api.service, "create_conversation", lambda *a: calls.append(a) or {"conversation": {"id": "c1"}})
    for headers in ({"origin": "https://other.example"}, {"sec-fetch-site": "cross-site"}, {"origin": "null"}):
        assert client.post(PREFIX + "/conversations", json={}, headers=headers).status_code == 403
    assert not calls
    assert client.post(PREFIX + "/conversations", json={}, headers={"origin": "http://127.0.0.1"}).status_code == 201
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("203.0.113.2", 50000)) as remote:
        assert remote.get(PREFIX + "/conversations").status_code == 403


def test_conversation_and_message_contract_passes_bound_identifiers(client, monkeypatch):
    calls = []
    monkeypatch.setattr(api.service, "create_conversation", lambda rid, title, mode: {"conversation": {"id": "c1", "run_id": rid, "title": title, "permission_mode": mode}})
    monkeypatch.setattr(api.service, "get_conversation", lambda rid, cid: {"conversation": {"id": cid}, "messages": [], "active_turn": None})
    monkeypatch.setattr(api.service, "send_message", lambda *args: calls.append(args) or {"turn_id": "t1", "message_id": "m1", "status": "queued", "events_href": "events"})
    created = client.post(PREFIX + "/conversations", json={"title": "价格比较"})
    assert created.status_code == 201 and created.json()["conversation"]["run_id"] == "test-run"
    assert created.json()["conversation"]["permission_mode"] == "research_full"
    assert client.get(PREFIX + "/conversations/c1").json()["messages"] == []
    sent = client.post(PREFIX + "/conversations/c1/messages", json={"content": "画出价格分布", "client_message_id": "request1", "attachment_ids": ["a1"]})
    assert sent.status_code == 202 and sent.json()["turn_id"] == "t1"
    assert calls == [("test-run", "c1", "画出价格分布", "request1", ["a1"])]
    assert client.post(PREFIX + "/conversations/c1/messages", json={"content": "x"}).status_code == 422
    assert client.post(PREFIX + "/conversations/c1/messages", json={"content": "x", "client_message_id": "r", "shell": "x"}).status_code == 422


def test_delete_conversation_route_is_local_and_passes_bound_identifiers(client, monkeypatch):
    calls = []
    monkeypatch.setattr(api.service, "delete_conversation", lambda rid, cid: calls.append((rid, cid)) or {"id": cid, "deleted": True})
    assert client.delete(PREFIX + "/conversations/c1", headers={"origin": "http://127.0.0.1"}).json() == {"id": "c1", "deleted": True}
    assert client.delete(PREFIX + "/conversations/c1", headers={"origin": "https://other.example"}).status_code == 403
    assert calls == [("test-run", "c1")]
    def busy(*_args):
        raise api.service.ChatError("当前对话仍在回复", 409, "CHAT_CONVERSATION_BUSY")
    monkeypatch.setattr(api.service, "delete_conversation", busy)
    assert client.delete(PREFIX + "/conversations/c1").status_code == 409


def test_delete_turn_and_clear_history_routes(client, monkeypatch):
    calls = []
    monkeypatch.setattr(api.service, "delete_turn", lambda *args: calls.append(("turn", args)) or {"deleted": True})
    monkeypatch.setattr(api.service, "clear_conversation", lambda *args: calls.append(("clear", args)) or {"cleared": True})
    assert client.delete(PREFIX + "/conversations/c1/turns/" + "a" * 32).json() == {"deleted": True}
    assert client.delete(PREFIX + "/conversations/c1/messages").json() == {"cleared": True}
    assert calls == [("turn", ("test-run", "c1", "a" * 32)), ("clear", ("test-run", "c1"))]


def test_permission_selection_is_validated_and_bound_to_conversation(client, monkeypatch):
    calls = []
    monkeypatch.setattr(api.service, "create_conversation", lambda *args: calls.append(("create", args)) or {"conversation": {"permission_mode": args[2]}})
    monkeypatch.setattr(api.service, "update_permissions", lambda *args: calls.append(("update", args)) or {"conversation": {"permission_mode": args[2]}})
    created = client.post(PREFIX + "/conversations", json={"permission_mode": "read_only"})
    assert created.status_code == 201 and created.json()["conversation"]["permission_mode"] == "read_only"
    updated = client.patch(PREFIX + "/conversations/c1/permissions", json={"permission_mode": "research_full"})
    assert updated.status_code == 200 and updated.json()["conversation"]["permission_mode"] == "research_full"
    assert calls == [("create", ("test-run", "", "read_only")), ("update", ("test-run", "c1", "research_full"))]
    for payload in ({}, {"permission_mode": "full-access"}, {"permission_mode": None},
                    {"permission_mode": "read_only", "approval_policy": "never"}):
        assert client.patch(PREFIX + "/conversations/c1/permissions", json=payload).status_code == 422
    assert client.post(PREFIX + "/conversations", json={"permission_mode": "root"}).status_code == 422
    assert client.patch(PREFIX + "/conversations/c1/permissions", json={"permission_mode": "research_full"},
                        headers={"origin": "https://other.example"}).status_code == 403
    assert len(calls) == 2
    def busy(*args):
        raise api.service.ChatError("当前回答仍在执行", 409, "CHAT_CONVERSATION_BUSY")
    monkeypatch.setattr(api.service, "update_permissions", busy)
    assert client.patch(PREFIX + "/conversations/c1/permissions", json={"permission_mode": "read_only"}).status_code == 409


def test_events_are_resumable_ndjson_and_stop_targets_only_turn(client, monkeypatch):
    seen = []
    monkeypatch.setattr(api.service, "events", lambda *a: seen.append(a) or [])
    monkeypatch.setattr(api.service, "stream_events", lambda rid, tid, after: iter([
        {"sequence": after + 1, "type": "text_delta", "turn_id": tid, "data": {"text": "基于本次样本"}},
        {"sequence": after + 2, "type": "done", "turn_id": tid, "data": {"status": "completed", "message_id": "m"}},
    ]))
    monkeypatch.setattr(api.service, "stop_turn", lambda rid, tid: {"turn_id": tid, "status": "cancelling"})
    response = client.get(PREFIX + "/turns/t1/events?after=5")
    assert response.status_code == 200 and "application/x-ndjson" in response.headers["content-type"]
    rows = [json.loads(line) for line in response.text.splitlines()]
    assert [r["sequence"] for r in rows] == [6, 7] and rows[0]["data"]["text"] == "基于本次样本"
    assert seen == [("test-run", "t1", 5)]
    assert client.post(PREFIX + "/turns/t1/stop").json()["turn_id"] == "t1"
    assert client.get(PREFIX + "/turns/t1/events?after=-1").status_code == 422


def test_events_accept_already_serialized_service_lines(client, monkeypatch):
    monkeypatch.setattr(api.service, "events", lambda *a: {"events": [], "terminal": True})
    event = {"sequence": 1, "type": "text_delta", "turn_id": "t1", "data": {"text": "图表已完成"}}
    monkeypatch.setattr(api.service, "stream_events", lambda *a: iter([json.dumps(event, ensure_ascii=False) + "\n"]))
    response = client.get(PREFIX + "/turns/t1/events")
    assert response.status_code == 200
    assert [json.loads(line) for line in response.text.splitlines()] == [event]


def test_upload_is_bounded_and_closes_file(client, monkeypatch):
    saved = []
    monkeypatch.setattr(api.service, "MAX_ATTACHMENT_BYTES", 10, raising=False)
    monkeypatch.setattr(api.service, "upload_attachment", lambda *a: saved.append(a) or {"attachment": {"id": "a1"}})
    response = client.post(PREFIX + "/attachments", files={"file": ("notes.txt", io.BytesIO(b"hello"), "text/plain")})
    assert response.status_code == 201 and saved[0] == ("test-run", "notes.txt", b"hello", "text/plain")
    assert client.post(PREFIX + "/attachments", files={"file": ("large.txt", b"01234567890", "text/plain")}).status_code == 413
    assert len(saved) == 1


def test_html_preview_is_sandboxed_and_never_executes_in_workbench_origin(client, monkeypatch, tmp_path):
    file = tmp_path / "chart.html"
    file.write_text("<script>window.parent.injected=true</script><h1>图表</h1>", encoding="utf-8")
    monkeypatch.setattr(api.service, "get_attachment", lambda *a, **kw: {"path": str(file), "name": "chart.html", "mime_type": "text/html"})
    preview = client.get(PREFIX + "/attachments/a1/preview")
    assert preview.status_code == 200 and "图表" in preview.text
    csp = preview.headers["content-security-policy"]
    assert "sandbox allow-scripts;" in csp and "allow-same-origin" not in csp
    assert "connect-src 'none'" in csp and "form-action 'none'" in csp
    assert preview.headers["x-content-type-options"] == "nosniff"
    download = client.get(PREFIX + "/attachments/a1")
    assert "attachment" in download.headers["content-disposition"]


def test_unknown_run_or_attachment_fails_before_starting_stream(client, monkeypatch):
    def missing(*args):
        raise KeyError("任务不存在")
    monkeypatch.setattr(api.service, "events", missing)
    assert client.get(PREFIX + "/turns/missing/events").status_code == 404
