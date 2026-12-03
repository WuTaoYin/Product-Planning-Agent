"""Public embedded-runtime readiness does not imply browser acceptance."""
import json

import pytest
from fastapi.testclient import TestClient

from mvp.app import app
from mvp.services import embedded_agent as runtime


def test_runtime_readiness_requires_actual_tool_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "ROOT", tmp_path)
    monkeypatch.setattr(runtime.llm_client, "get_llm_config", lambda: {"configured": True})
    package = tmp_path / ".local/dsh-npm-cache/_npx/test/node_modules/@deepseek-ai/dsh"
    (package / "lib").mkdir(parents=True)
    (package / "lib/bin.js").write_text("// fixture", encoding="utf-8")
    (package / "package.json").write_text(json.dumps({"name": "@deepseek-ai/dsh", "version": runtime.VERSION}), encoding="utf-8")
    assert not runtime.get_status()["ready"]
    verification = tmp_path / ".local/agent_runtime/verification.json"
    verification.parent.mkdir(parents=True)
    payload = {"ok": True, "agent_completed": True, "runtime": {"dsh_version": runtime.VERSION},
               "evidence": {"verified": True, "skill_loaded": True}}
    verification.write_text(json.dumps(payload), encoding="utf-8")
    state = runtime.get_status()
    assert state["ready"] and state["code_integration_verified"]
    assert state["all_platforms_verified"] is False
    assert state["browser_agent_verified"] is False
    assert state["dispatch_integration_verified"] is False
    assert state["workflow_execution"] == "embedded_dsh_dispatch_with_persistent_engine"
    dispatch_path = verification.with_name("dispatch_verification.json")
    dispatch_path.write_text(json.dumps({"ok": True, "runtime": {"dsh_version": runtime.VERSION}, "evidence": {"skill_loaded": True, "tool_accepted": True, "pause_before_selection": True}}), encoding="utf-8")
    assert runtime.get_status()["dispatch_integration_verified"] is True
    assert runtime.get_status()["all_platforms_verified"] is False
    payload["evidence"]["verified"] = False
    verification.write_text(json.dumps(payload), encoding="utf-8")
    assert not runtime.get_status()["ready"]


def test_settings_routes_reject_remote_changes_before_saving(monkeypatch):
    from mvp.services import model_settings
    monkeypatch.setattr(model_settings, "save_settings", lambda payload: pytest.fail("remote save"))
    client = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.5", 4000))
    assert client.put("/api/v1/llm/config", json={"api_key": "fixture"}).status_code == 403
    assert client.post("/api/v1/llm/test").status_code == 403


def test_settings_routes_reject_external_origin_and_keep_key_out(monkeypatch):
    from mvp.services import model_settings
    calls = []
    monkeypatch.setattr(model_settings, "save_settings", lambda payload: calls.append(payload) or {"configured": True})
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert client.put("/api/v1/llm/config", json={}, headers={"Origin": "https://external.invalid"}).status_code == 403
    assert calls == []
    response = client.put("/api/v1/llm/config", json={"model": "deepseek-chat"}, headers={"Origin": "http://127.0.0.1"})
    assert response.status_code == 200 and response.json()["ok"] is True
    assert calls == [{"model": "deepseek-chat"}]
