"""Own workbench routes dispatch through the embedded Agent boundary."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.app import app
from mvp.pipeline import engine, store
from mvp.services import dsh_dispatch

PREFIX = "/api/v1/research/runs"


@pytest.fixture
def route_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'routes.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = db._SessionLocal = None
    monkeypatch.setattr(dsh_dispatch, "recover_interrupted", lambda: 0)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        run = store.create(db.get_active_project_id(), "文创", "backtest", {"use_llm": False}, None)
        yield client, run
    db.get_engine().dispose()
    db._engine = db._SessionLocal = None


def test_start_and_resume_use_embedded_dispatch_without_engine_fallback(route_env, monkeypatch):
    client, run = route_env
    calls = []
    monkeypatch.setattr(engine, "start", lambda *a: pytest.fail("public route bypassed Agent"))
    monkeypatch.setattr(dsh_dispatch, "get_dispatch", lambda rid: None)
    monkeypatch.setattr(dsh_dispatch, "submit", lambda rid, operation: calls.append((rid, operation)) or {"run": store.get(rid), "dispatch": {"status": "queued"}})
    for action in ("start", "resume"):
        response = client.post(f"{PREFIX}/{run['id']}/{action}")
        assert response.status_code == 200
        assert response.json()["dispatch"]["status"] == "queued"
    assert calls == [(run["id"], "start"), (run["id"], "resume")]


def test_confirm_records_human_choice_then_dispatches_second_wave(route_env, monkeypatch):
    client, run = route_env
    store.mutate(run["id"], lambda s: s.update(status="waiting_product_confirmation", results={"wave1": {"ranking": [{"category": "帆布包", "potential_score": 50, "eligible_for_selection": True}]}}))
    monkeypatch.setattr(engine, "start", lambda *a: pytest.fail("confirmation bypassed Agent"))
    def dispatch(rid, operation):
        chosen = store.get(rid)
        assert operation == "start" and chosen["status"] == "created"
        assert chosen["selected"] == "帆布包" and chosen["decision"]["actor"] == "user"
        assert "wave2" not in chosen["results"]
        return {"run": chosen, "dispatch": {"status": "queued"}}
    monkeypatch.setattr(dsh_dispatch, "submit", dispatch)
    response = client.post(f"{PREFIX}/{run['id']}/confirm", json={"selected": "帆布包"})
    assert response.status_code == 200 and response.json()["dispatch"]["status"] == "queued"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_active_dispatch_preserves_settings_and_rejects_input_replacement(route_env, monkeypatch, status):
    client, run = route_env
    monkeypatch.setattr(dsh_dispatch, "get_dispatch", lambda rid: {"status": status})
    monkeypatch.setattr(dsh_dispatch, "submit", lambda *a: pytest.fail("duplicate submission"))
    response = client.post(f"{PREFIX}/{run['id']}/resume", json={"allow_partial_sources": True})
    assert response.status_code == 200
    assert "allow_partial_sources" not in store.get(run["id"])["settings"]
    response = client.post(f"{PREFIX}/{run['id']}/inputs", data={"kind": "comment"}, files={"file": ("comments.csv", b"text\nhello\n", "text/csv")})
    assert response.status_code == 409
    assert store.get(run["id"])["inputs"] == []


def test_dispatch_failure_is_returned_without_direct_execution(route_env, monkeypatch):
    client, run = route_env
    monkeypatch.setattr(engine, "start", lambda *a: pytest.fail("silent fallback"))
    def fail(*args):
        raise ValueError("执行引擎未配置，请先测试模型接口")
    monkeypatch.setattr(dsh_dispatch, "submit", fail)
    response = client.post(f"{PREFIX}/{run['id']}/start")
    assert response.status_code == 400 and "执行引擎未配置" in response.json()["message"]
    assert store.get(run["id"])["status"] == "created"


def test_unknown_dispatch_cannot_change_policy_or_commit_product_choice(route_env, monkeypatch):
    client, run = route_env
    monkeypatch.setattr(dsh_dispatch, "get_dispatch", lambda rid: {"status": "unknown", "requires_reconciliation": True})
    monkeypatch.setattr(dsh_dispatch, "submit", lambda *a: pytest.fail("unknown outcome replay"))
    response = client.post(f"{PREFIX}/{run['id']}/resume", json={"allow_partial_sources": True})
    assert response.status_code == 409
    assert "allow_partial_sources" not in store.get(run["id"])["settings"]
    store.mutate(run["id"], lambda s: s.update(status="waiting_product_confirmation", results={"wave1": {"ranking": [{"category": "帆布包", "potential_score": 50}]}}))
    response = client.post(f"{PREFIX}/{run['id']}/confirm", json={"selected": "帆布包"})
    assert response.status_code == 409
    assert store.get(run["id"])["selected"] is None


def test_evidence_choice_without_score_can_retry_dispatch_after_failure(route_env, monkeypatch):
    client, run = route_env
    store.mutate(run["id"], lambda s: s.update(status="waiting_product_confirmation", waiting_reason="请选品",
        results={"wave1": {"selection_policy": "evidence_candidate_review", "logic_version": "evidence_v2.0",
            "ranking": [{"category": "冰箱贴", "potential_score": None, "eligible_for_selection": True,
                         "evidence_ids": ["product:1"]}]}}))
    reports, attempts = [], []
    monkeypatch.setattr(engine, "_report", lambda *args, **kwargs: reports.append(args[1]))
    monkeypatch.setattr(engine, "start", lambda *a: pytest.fail("confirmation bypassed Agent"))

    def dispatch(rid, operation):
        attempts.append((rid, operation))
        if len(attempts) == 1:
            raise ValueError("模型接口暂不可用")
        return {"run": store.get(rid), "dispatch": {"status": "queued"}}

    monkeypatch.setattr(dsh_dispatch, "submit", dispatch)
    endpoint = f"{PREFIX}/{run['id']}/confirm"
    failed = client.post(endpoint, json={"selected": "冰箱贴"})
    assert failed.status_code == 400 and "暂不可用" in failed.json()["message"]
    saved = store.get(run["id"])
    assert saved["status"] == "created" and saved["selected"] == "冰箱贴"
    assert "waiting_reason" not in saved and "wave2" not in saved["results"]
    decision = saved["decision"].copy()
    recovered = client.post(endpoint, json={"selected": "冰箱贴"})
    assert recovered.status_code == 200 and recovered.json()["dispatch"]["status"] == "queued"
    after = store.get(run["id"])
    assert after["decision"] == decision
    assert reports == ["selection"] and len(attempts) == 2
    assert sum(e["message"] == "选品确认：冰箱贴" for e in after["events"]) == 1
    assert client.post(endpoint, json={"selected": "书签"}).status_code == 400
    assert len(attempts) == 2 and store.get(run["id"])["selected"] == "冰箱贴"


@pytest.mark.parametrize("invalid", ["missing_evidence", "not_eligible", "wrong_version"])
def test_evidence_confirmation_never_bypasses_eligibility_on_dispatch_path(route_env, monkeypatch, invalid):
    client, run = route_env
    row = {"category": "冰箱贴", "potential_score": None, "eligible_for_selection": True,
           "evidence_ids": ["product:1"]}
    result = {"selection_policy": "evidence_candidate_review", "logic_version": "evidence_v2.0", "ranking": [row]}
    if invalid == "missing_evidence":
        row["evidence_ids"] = []
    elif invalid == "not_eligible":
        row["eligible_for_selection"] = False
    else:
        result["logic_version"] = "evidence_v1.0"
    store.mutate(run["id"], lambda s: s.update(status="waiting_product_confirmation", results={"wave1": result}))
    monkeypatch.setattr(dsh_dispatch, "submit", lambda *a: pytest.fail("ineligible candidate dispatched"))
    response = client.post(f"{PREFIX}/{run['id']}/confirm", json={"selected": "冰箱贴"})
    assert response.status_code == 400 and "已有" in response.json()["message"]
    assert store.get(run["id"])["selected"] is None
