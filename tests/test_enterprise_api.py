import base64
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mvp import access, enterprise_api


def framework_client(host="localhost", peer="127.0.0.1"):
    app = FastAPI()
    app.include_router(enterprise_api.router)
    app.middleware("http")(access.enforce_access)
    return TestClient(app, base_url=f"http://{host}", client=(peer, 42000))


def test_access_accepts_only_local_and_respects_origin(monkeypatch):
    monkeypatch.delenv("MVP_ENTERPRISE_TOKEN", raising=False)
    assert framework_client().get("/api/v1/integrations").status_code == 200
    assert framework_client("untrusted.example").get("/api/v1/integrations").status_code == 400
    assert framework_client(peer="192.0.2.4").get("/api/v1/integrations").status_code == 403
    response = framework_client().post("/api/v1/integrations/research/run/scoring/1/result",
                                       headers={"Origin": "https://untrusted.example"})
    assert response.status_code == 403


def test_remote_access_with_browser_and_machine_credentials(monkeypatch):
    token = "fixture-access-value"
    monkeypatch.setenv("MVP_ENTERPRISE_TOKEN", token)
    monkeypatch.setenv("MVP_ENTERPRISE_TRUSTED_HOSTS", "workbench.example")
    client = framework_client("workbench.example", "192.0.2.4")
    assert client.get("/api/v1/integrations").status_code == 401
    assert client.get("/api/v1/integrations", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    credential = base64.b64encode(f"admin:{token}".encode()).decode()
    assert client.get("/api/v1/integrations", headers={"Authorization": f"Basic {credential}"}).status_code == 200


def test_standalone_brief_export_removes_server_paths(monkeypatch):
    monkeypatch.delenv("MVP_ENTERPRISE_TOKEN", raising=False)
    brief = {"schema_version": "design_handoff_v1", "run_id": "test-run", "synthetic": True,
             "input_footprints": [{"id": "input-1", "kind": "design_direction", "path": "/private/input.json"}]}
    monkeypatch.setattr(enterprise_api.design_handoff, "get_design_brief", lambda run: brief)
    client = framework_client()
    path = "/api/v1/integrations/design-briefs/test-run"
    response = client.get(path)
    assert response.json() == {"design_brief": {**brief, "input_footprints": [{"id": "input-1", "kind": "design_direction"}]}}
    assert "attachment" in response.headers["Content-Disposition"]
    assert client.post(path + "/deliver").status_code == 404
    assert client.get("/creator/").status_code == 404


def test_external_scoring_validates_run_stage_snapshot_and_evidence(monkeypatch, tmp_path):
    monkeypatch.delenv("MVP_ENTERPRISE_TOKEN", raising=False)
    snapshot = enterprise_api.analysis_gateway.input_snapshot(
        {"products": [{"evidence_id": "item-1"}]}, {"categories": ["笔记本"]}, 1,
    )
    state = {"id": "run", "status": "waiting_scoring", "settings": {"analysis_provider": "external"},
             "stages": [{"key": "scoring_wave1", "status": "waiting"}]}
    path = tmp_path / "analysis_input_w1.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(enterprise_api.store, "get", lambda run: state)
    monkeypatch.setattr(enterprise_api.store, "mutate", lambda run, callback: callback(state))
    monkeypatch.setattr(enterprise_api.store, "run_dir", lambda run: tmp_path)
    client = framework_client()
    api = "/api/v1/integrations/research/run/scoring/1"
    assert client.get(api + "/input").json() == snapshot
    answer = {"input_snapshot_id": snapshot["input_snapshot_id"], "provider_version": "fixture-v1",
              "evidence_refs": ["item-1"], "result_payload": {"ranking": [{"category": "笔记本", "potential_score": 75}]}}
    assert client.put(api + "/result", json={**answer, "evidence_refs": ["wrong-item"]}).status_code == 422
    assert not (tmp_path / "external_result_w1.json").exists()
    assert client.put(api + "/result", json=answer).json()["status"] == "ready_to_resume"
    assert enterprise_api.analysis_gateway.analyze("external", snapshot, external_path=tmp_path / "external_result_w1.json")["analysis_provider"]["id"] == "external"
    state["status"] = "running"
    assert client.put(api + "/result", json=answer).status_code == 409
