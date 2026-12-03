"""A second service must not interrupt work owned by a live first service."""
import copy
import os

import pytest

from mvp import db
from mvp.pipeline import store


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'owners.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(store, "_host_name", lambda: "local-test-host")
    yield db.get_active_project_id()
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def create_running(pid, owner=None):
    run = store.create(pid, "文创", "live", {}, None)
    def begin(state):
        state["status"] = "running"
        if owner is not None:
            state["execution_owner"] = copy.deepcopy(owner)
        state["stages"][0]["status"] = "running"
    return store.mutate(run["id"], begin)


def owner(**overrides):
    return {"schema_version": 1, "host": "local-test-host", "pid": 456789, "instance_id": "service-one",
            "process_start_token": "old-start", "state": "running", **overrides}


def test_process_probe_can_inspect_current_process_without_terminating_it():
    info = store._process_info(os.getpid())
    assert info["alive"] is True


def test_second_app_startup_preserves_alive_first_service(isolated, monkeypatch):
    run = create_running(isolated, owner())
    monkeypatch.setattr(store, "_process_info", lambda pid: {"alive": True, "start_token": "old-start"})
    # Invoke the actual startup recovery hook using only the isolated DB.
    from mvp import app as app_module
    from mvp.services import dsh_dispatch
    monkeypatch.setattr(dsh_dispatch, "recover_interrupted", lambda: 0)
    monkeypatch.setattr(db, "add_execution_log", lambda *a, **kw: None)
    before = store.get(run["id"])
    app_module._startup()
    assert store.get(run["id"]) == before


@pytest.mark.parametrize("info", [{"alive": False, "start_token": None}, {"alive": True, "start_token": "new-start"}])
def test_dead_owner_or_reused_pid_is_recovered(isolated, monkeypatch, info):
    run = create_running(isolated, owner())
    monkeypatch.setattr(store, "_process_info", lambda pid: info)
    assert store.recover_interrupted() == 1
    state = store.get(run["id"])
    assert state["status"] == "interrupted"
    assert state["stages"][0]["status"] == "pending"
    assert state["execution_owner"]["state"] == "dead_recovered"


def test_remote_owner_is_not_probed_or_recovered(isolated, monkeypatch):
    run = create_running(isolated, owner(host="other-host"))
    monkeypatch.setattr(store, "_process_info", lambda _: pytest.fail("must not probe remote PID locally"))
    assert store.recover_interrupted() == 0
    assert store.get(run["id"])["status"] == "running"


@pytest.mark.parametrize("info", [{"alive": None, "start_token": None}, {"alive": True, "start_token": None}])
def test_unknown_or_inaccessible_identity_is_not_assumed_dead(isolated, monkeypatch, info):
    run = create_running(isolated, owner())
    monkeypatch.setattr(store, "_process_info", lambda _: info)
    assert store.recover_interrupted() == 0
    assert store.get(run["id"])["status"] == "running"


def test_legacy_ownerless_is_not_automatically_reset_but_has_scoped_recovery(isolated):
    first, second = create_running(isolated), create_running(isolated)
    assert store.recover_interrupted() == 0
    with pytest.raises(ValueError):
        store.recover_interrupted(recover_legacy=True, recovery_reason="已确认旧执行器结束")
    with pytest.raises(ValueError):
        store.recover_interrupted(run_id=first["id"], recover_legacy=True)
    assert store.recover_interrupted(run_id=first["id"], recover_legacy=True,
                                     recovery_reason="已确认旧执行器结束且无该任务运行线程") == 1
    state = store.get(first["id"])
    assert state["status"] == "interrupted" and state["legacy_recovery"]["actor"] == "operator"
    assert store.get(second["id"])["status"] == "running"


def test_legacy_override_never_forces_alive_owned_task(isolated, monkeypatch):
    run = create_running(isolated, owner())
    monkeypatch.setattr(store, "_process_info", lambda _: {"alive": True, "start_token": "old-start"})
    assert store.recover_interrupted(run_id=run["id"], recover_legacy=True,
                                     recovery_reason="操作员尝试恢复，但不能覆盖活owner") == 0
    assert store.get(run["id"])["status"] == "running"


def test_claim_assigns_owner_heartbeat_and_releases_at_waiting(isolated, monkeypatch):
    monkeypatch.setattr(store, "_process_info", lambda _: {"alive": True, "start_token": "current-start"})
    run = store.create(isolated, "文创", "live", {}, None)
    def begin(state):
        store.claim_execution(state)
        state["status"] = "running"
    running = store.mutate(run["id"], begin)
    assert running["execution_owner"]["pid"] == os.getpid()
    assert running["execution_owner"]["process_start_token"] == "current-start"
    assert running["execution_owner"]["heartbeat_at"]
    waiting = store.mutate(run["id"], lambda state: state.update(status="waiting_sources"))
    assert waiting["execution_owner"]["state"] == "released"
    assert waiting["execution_owner"]["released_at"]


def test_competing_atomic_start_cannot_steal_live_owner(isolated, monkeypatch):
    run = create_running(isolated, owner())
    monkeypatch.setattr(store, "_process_info", lambda _: {"alive": True, "start_token": "old-start"})
    with pytest.raises(ValueError, match="执行器"):
        store.mutate(run["id"], store.claim_execution)
    assert store.get(run["id"])["execution_owner"]["instance_id"] == "service-one"
