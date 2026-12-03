"""Optional survey HTTP workflow uses real isolated storage and mocked native UI."""
import csv
import io
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from mvp import db
from mvp.app import app
from mvp.pipeline import engine, questionnaire, store, survey_sources, survey_workflow

PREFIX = "/api/v1/research/runs"


class InlinePool:
    def submit(self, callback, *args, **kwargs):
        future = Future()
        try:
            future.set_result(callback(*args, **kwargs))
        except BaseException as error:
            future.set_exception(error)
        return future


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'optional-survey.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    from mvp.pipeline import reports
    monkeypatch.setattr(reports, "generate_report", lambda *args, **kwargs: [])
    monkeypatch.setattr(survey_workflow, "_pool", InlinePool())
    survey_workflow._jobs.clear()
    survey_workflow._job_ids.clear()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 55001)) as client:
        yield client, db.get_active_project_id(), tmp_path
    engine._running.clear()
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def create(client, pid, enabled=None, confirm=True):
    settings = {"use_llm": False}
    if enabled is not None:
        settings["survey_enabled"] = enabled
    response = client.post(PREFIX, json={"project_id": pid, "category": "保温杯", "mode": "existing", "settings": settings})
    assert response.status_code == 201, response.text
    run = response.json()["run"]
    if confirm:
        confirmed = client.post(f"{PREFIX}/{run['id']}/scope", json={"category": "保温杯", "description": "日常饮水使用的保温杯", "geography": "全国", "exclusions": []})
        assert confirmed.status_code == 200, confirmed.text
        run = confirmed.json()["run"]
    return run


def qurl(run):
    return f"{PREFIX}/{run['id']}/questionnaire"


def write_csv(path, answers):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=["id", "q10", "q4"])
    writer.writeheader()
    writer.writerows(answers)
    path.write_bytes(stream.getvalue().encode("utf-8-sig"))


def test_new_api_default_off_and_explicit_enable_waits_for_scope_then_generates(api_env):
    client, pid, _ = api_env
    run = create(client, pid, confirm=False)
    assert run["settings"]["survey_enabled"] is False
    assert client.get(qurl(run)).json()["questionnaire"]["status"] == "disabled"
    assert client.post(qurl(run) + "/generate").status_code == 400
    enabled = client.patch(qurl(run) + "/enabled", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    assert client.get(qurl(run)).json()["questionnaire"]["status"] == "awaiting_scope"
    confirmed = client.post(f"{PREFIX}/{run['id']}/scope", json={"category": "保温杯", "description": "保温饮水杯", "geography": "全国", "exclusions": []})
    assert confirmed.status_code == 200, confirmed.text
    result = client.get(qurl(run)).json()
    assert result["job"]["status"] == "completed"
    assert result["questionnaire"]["version"] == 1
    downloaded = client.get(qurl(run) + "/download")
    assert downloaded.status_code == 200
    assert "保温杯" in downloaded.content.decode("utf-8")
    assert b"\r\n\r\n" in downloaded.content
    assert "attachment" in downloaded.headers["content-disposition"]
    assert client.post(qurl(run) + "/generate").status_code == 202
    assert client.get(qurl(run)).json()["questionnaire"]["version"] == 1


def test_disabled_survey_skips_loading_and_keeps_disabled_after_restart_state(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid)
    from mvp.pipeline import survey
    monkeypatch.setattr(survey, "load_survey", lambda *args, **kwargs: pytest.fail("Disabled questionnaire was read"))
    result = engine._survey(run["id"])
    assert result["status"] == "disabled" and result["sample_size"] == 0
    saved = store.get(run["id"])
    assert next(stage for stage in saved["stages"] if stage["key"] == "survey")["status"] == "skipped"
    assert client.get(qurl(run)).json()["questionnaire"]["enabled"] is False


def test_native_selection_import_tracking_history_and_refresh_protection(api_env, monkeypatch):
    client, pid, root = api_env
    run = create(client, pid, enabled=True)
    path = root / "实际问卷结果.csv"
    write_csv(path, [{"id": "a", "q10": "2", "q4": "2"}])
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: str(path))
    selection = client.post(qurl(run) + "/select-file")
    assert selection.status_code == 200, selection.text
    selected = selection.json()
    assert selected["source_path"] == str(path.resolve())
    imported = client.post(qurl(run) + "/import", json={"selection_id": selected["selection_id"], "mapping": selected["suggested_mapping"]})
    assert imported.status_code == 200, imported.text
    source = imported.json()["source"]
    snapshot = Path(source["snapshot_path"])
    assert source["valid_row_count"] == 1 and snapshot.read_bytes() == path.read_bytes()
    current_questionnaire = store.get(run["id"])["questionnaire"]
    refresh = client.post(qurl(run) + "/generate?refresh=true")
    assert refresh.status_code == 400 and "已采用" in refresh.text
    assert store.get(run["id"])["questionnaire"] == current_questionnaire
    write_csv(path, [{"id": "a", "q10": "2", "q4": "2"}, {"id": "b", "q10": "3", "q4": "1"}])
    changed = client.get(qurl(run) + "/source?check=true")
    assert changed.json()["source"]["source_status"] == "source_changed"
    assert Path(source["snapshot_path"]).read_bytes() != path.read_bytes()
    updated = client.post(qurl(run) + "/source/reimport")
    assert updated.status_code == 200, updated.text
    assert updated.json()["source"]["answer_version"] == 2
    assert updated.json()["history_count"] == 1
    assert updated.json()["source"]["valid_row_count"] == 2
    assert snapshot.is_file()
    reused = client.post(qurl(run) + "/source/reimport")
    assert reused.status_code == 200 and reused.json()["reused"] is True
    assert reused.json()["source"]["answer_version"] == 2
    source_off = client.patch(qurl(run) + "/source/tracking", json={"enabled": False})
    assert source_off.status_code == 200 and source_off.json()["source"]["track_source_changes"] is False
    assert client.patch(qurl(run) + "/enabled", json={"enabled": False}).status_code == 200
    assert client.patch(qurl(run) + "/enabled", json={"enabled": True}).status_code == 200
    assert store.get(run["id"])["survey_source"]["answer_version"] == 2


def test_native_workbook_accepts_selected_sheet_and_nested_matrix_columns(api_env, monkeypatch):
    client, pid, root = api_env
    run = create(client, pid, enabled=True)
    path = root / "回收答卷.xlsx"
    workbook = Workbook()
    workbook.active.title = "说明"
    workbook.active.append(["说明"])
    answers = workbook.create_sheet("真实答卷")
    answers.append(["答卷编号", "q10", "功能表现", "使用便利", "品质与耐用性", "外观设计"])
    answers.append(["one", "2", "满意", "一般", "满意", "很满意"])
    workbook.save(path)
    workbook.close()
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: str(path))
    first = client.post(qurl(run) + "/select-file")
    assert first.status_code == 200, first.text
    selection = first.json()
    preview = client.get(qurl(run) + f"/selections/{selection['selection_id']}?sheet_name=真实答卷")
    assert preview.status_code == 200, preview.text
    assert preview.json()["sheet_name"] == "真实答卷"
    mapping = {"id": "A", "q10": "B", "q6": {"功能表现": "C", "使用便利": "D", "品质与耐用性": "E", "外观设计": "F"}}
    response = client.post(qurl(run) + "/import", json={"selection_id": selection["selection_id"], "sheet_name": "真实答卷", "mapping": mapping})
    assert response.status_code == 200, response.text
    saved = store.get(run["id"])
    from mvp.pipeline.survey import load_survey
    parsed = load_survey(saved["survey_path"], saved["category"], codebook=saved["settings"]["survey_codebook"])
    assert parsed["rows"][0]["answers"]["q6"] == {"功能表现": "满意", "使用便利": "一般", "品质与耐用性": "满意", "外观设计": "很满意"}


@pytest.mark.parametrize("operation,payload", [("/enabled", {"enabled": True}), ("/select-file", None), ("/generate", None)])
def test_cross_origin_mutation_is_rejected_before_model_or_picker(api_env, monkeypatch, operation, payload):
    client, pid, _ = api_env
    run = create(client, pid)
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: pytest.fail("Cross-origin file picker opened"))
    method = client.patch if operation == "/enabled" else client.post
    response = method(qurl(run) + operation, json=payload, headers={"origin": "https://unrelated.example"})
    assert response.status_code == 403


def test_legacy_record_without_switch_preserves_enabled_behavior(api_env):
    client, pid, _ = api_env
    legacy = store.create(pid, "保温杯", "existing", {"use_llm": False}, None)
    assert client.get(qurl(legacy)).json()["questionnaire"]["enabled"] is True
    response = client.post(qurl(legacy) + "/generate")
    assert response.status_code == 202, response.text
    assert client.get(qurl(legacy)).json()["questionnaire"]["version"] == 1


def test_wave2_questionnaire_is_independently_optional_product_scoped_and_imported_separately(api_env, monkeypatch):
    client, pid, root = api_env
    run = create(client, pid, enabled=False)
    first_wave_result = {"status": "disabled", "reason": "user_disabled", "rows": [], "sample_size": 0}
    store.mutate(run["id"], lambda state: (
        state.update(selected="保温杯", status="waiting_survey"),
        state["results"].update(survey=first_wave_result),
    ))

    first_wave = client.get(qurl(run))
    assert first_wave.status_code == 200
    assert first_wave.json()["questionnaire"] == {"enabled": False, "status": "disabled"}

    second_url = qurl(run) + "?wave=2"
    second_wave = client.get(second_url)
    assert second_wave.status_code == 200, second_wave.text
    assert second_wave.json()["questionnaire"]["enabled"] is True
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: pytest.fail("An answer file must not be selected before the wave 2 questionnaire exists"))
    not_ready = client.post(qurl(run) + "/select-file?wave=2")
    assert not_ready.status_code == 400
    assert "尚未生成" in not_ready.json()["detail"]
    assert client.post(qurl(run) + "/generate?wave=2").status_code == 202
    generated = client.get(second_url).json()["questionnaire"]
    assert generated["enabled"] is True
    assert generated["status"] == "awaiting_responses"
    assert generated["selected_product"] == "保温杯"
    assert "保温杯" in Path(generated["txt_path"]).read_text("utf-8")
    assert store.get(run["id"])["settings"]["survey_enabled_wave2"] is True

    from mvp.pipeline import questionnaire
    path = root / "保温杯第二波答卷.csv"
    questions = generated["questions"]
    headings = ["答卷编号"] + [
        f"{number}.{question['title']}[{questionnaire.TYPES[question['type']]}]"
        for number, question in enumerate(questions, 1)
    ]
    answers = ["response-1"] + [
        question.get("options", [{"label": "真实回答"}])[0]["label"]
        if question.get("options") else "真实使用反馈"
        for question in questions
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headings)
        writer.writerow(answers)
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: str(path))
    selection = client.post(qurl(run) + "/select-file?wave=2")
    assert selection.status_code == 200, selection.text
    preview = client.get(qurl(run) + f"/selections/{selection.json()['selection_id']}?wave=2")
    assert preview.status_code == 200, preview.text
    assert preview.json()["questions"]
    imported = client.post(qurl(run) + "/import?wave=2", json={
        "selection_id": selection.json()["selection_id"],
        "mapping": preview.json()["suggested_mapping"],
    })
    assert imported.status_code == 200, imported.text

    # Closing wave 2 hides its questionnaire state and prevents all new answer
    # work, while preserving the already-adopted answer snapshot.
    answer_source = imported.json()["source"]
    toggle_off = client.patch(qurl(run) + "/enabled?wave=2", json={"enabled": False})
    assert toggle_off.status_code == 200, toggle_off.text
    assert toggle_off.json()["run"]["settings"]["survey_enabled_wave2"] is False
    assert client.get(second_url).json()["questionnaire"] == {
        "enabled": False, "status": "disabled", "wave": 2, "selected_product": "保温杯"}
    assert client.post(qurl(run) + "/generate?wave=2").status_code == 400
    blocked_selection = client.post(qurl(run) + "/select-file?wave=2")
    assert blocked_selection.status_code == 400
    assert "已关闭" in blocked_selection.json()["detail"]
    blocked_import = client.post(qurl(run) + "/import?wave=2", json={
        "selection_id": selection.json()["selection_id"],
        "mapping": preview.json()["suggested_mapping"],
    })
    assert blocked_import.status_code == 400
    assert "已关闭" in blocked_import.json()["detail"]
    assert client.post(qurl(run) + "/source/reimport?wave=2").status_code == 400
    assert client.patch(qurl(run) + "/enabled?wave=2", json={"enabled": True}).status_code == 200
    reenabled = client.get(second_url).json()["questionnaire"]
    assert reenabled["enabled"] is True
    assert reenabled["version"] == generated["version"]

    saved = store.get(run["id"])
    assert saved["selected"] == "保温杯"
    assert saved["results"]["survey"] == first_wave_result
    assert "survey_source" not in saved
    assert saved["survey_source_wave2"]["valid_row_count"] == 1
    assert saved["survey_source_wave2"]["snapshot_path"] == answer_source["snapshot_path"]
    assert saved["survey_path_wave2"] == saved["survey_source_wave2"]["snapshot_path"]
    assert saved["survey_path"] is None
    assert not any(item["kind"] == "survey" for item in saved["inputs"])
    assert any(item["kind"] == "survey_wave2" for item in saved["inputs"])
    assert client.get(qurl(run)).json()["questionnaire"]["enabled"] is False
    assert client.get(qurl(run) + "/source?wave=2").json()["source"]["valid_row_count"] == 1


@pytest.mark.parametrize("run_status", ["waiting_survey", "interrupted"])
def test_disabling_wave2_at_answer_gate_resumes_the_selected_run(api_env, monkeypatch, run_status):
    client, pid, _ = api_env
    run = create(client, pid, enabled=False)
    def prepare(state):
        state.update(selected="保温杯", status=run_status)
        next(stage for stage in state["stages"] if stage["key"] == "survey_wave2").update(
            status="waiting", message="等待第二波单品答卷")
        state["results"]["survey_wave2"] = {"status": "awaiting_responses", "wave": 2}
    store.mutate(run["id"], prepare)
    started = []
    def resume(run_id):
        state = store.get(run_id)
        started.append((run_id, state["status"], state["selected"], state["settings"]["survey_enabled_wave2"]))
        return state
    monkeypatch.setattr(engine, "start", resume)
    response = client.patch(qurl(run) + "/enabled?wave=2", json={"enabled": False})
    assert response.status_code == 200, response.text
    assert started == [(run["id"], "created" if run_status == "waiting_survey" else "interrupted", "保温杯", False)]


@pytest.mark.parametrize("wave", [1, 2])
def test_old_generation_job_cannot_overwrite_disabled_or_new_job(api_env, monkeypatch, wave):
    client, pid, _ = api_env
    run = create(client, pid, enabled=True)
    if wave == 2:
        store.mutate(run["id"], lambda value: value.update(selected="保温杯"))
    wave_query = "?wave=2" if wave == 2 else ""
    job_field = "questionnaire_job" if wave == 1 else "questionnaire_job_wave2"
    class DeferredPool:
        def __init__(self): self.pending = []
        def submit(self, callback):
            future = Future()
            self.pending.append((callback, future))
            return future
        def finish(self, index):
            callback, future = self.pending[index]
            callback()
            future.set_result(None)
    pool = DeferredPool()
    monkeypatch.setattr(survey_workflow, "_pool", pool)
    # A forced regeneration is queued, then the user disables the questionnaire.
    assert client.post(qurl(run) + "/generate" + ("?refresh=true&wave=2" if wave == 2 else "?refresh=true")).status_code == 202
    assert client.patch(qurl(run) + "/enabled" + wave_query, json={"enabled": False}).status_code == 200
    pool.finish(0)
    assert store.get(run["id"])[job_field]["status"] == "disabled"
    # With no reusable questionnaire, a new enable must queue a new job even
    # if a stale generation future has not finished yet.
    questionnaire_field = "questionnaire" if wave == 1 else "questionnaire_wave2"
    store.mutate(run["id"], lambda value: value.pop(questionnaire_field, None))
    assert client.patch(qurl(run) + "/enabled" + wave_query, json={"enabled": True}).status_code == 200
    new_job = store.get(run["id"])[job_field]["id"]
    assert client.patch(qurl(run) + "/enabled" + wave_query, json={"enabled": False}).status_code == 200
    assert client.patch(qurl(run) + "/enabled" + wave_query, json={"enabled": True}).status_code == 200
    assert store.get(run["id"])[job_field]["id"] != new_job
    pool.finish(1)
    assert store.get(run["id"])[job_field]["status"] == "queued"
    pool.finish(2)
    assert store.get(run["id"])[job_field]["status"] == "completed"


def test_running_generation_finishes_without_reenabling_disabled_job(api_env, monkeypatch):
    _, pid, _ = api_env
    run = store.create(pid, "保温杯", "existing", {"use_llm": False, "survey_enabled": True}, None)
    started, release = threading.Event(), threading.Event()
    def slow_generate(*args, **kwargs):
        started.set()
        assert release.wait(5), "Test generation was not released"
        return {}
    monkeypatch.setattr(questionnaire, "generate", slow_generate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        monkeypatch.setattr(survey_workflow, "_pool", pool)
        future = survey_workflow.schedule_generation(run["id"])
        try:
            assert started.wait(3), "Generation never started"
            assert store.get(run["id"])["questionnaire_job"]["status"] == "running"
            first_id = store.get(run["id"])["questionnaire_job"]["id"]
            survey_workflow.set_enabled(run["id"], False)
            second = survey_workflow.set_enabled(run["id"], True)
            assert second["questionnaire_job"]["id"] != first_id
            survey_workflow.set_enabled(run["id"], False)
        finally:
            release.set()
        future.result(timeout=5)
        survey_workflow._jobs[run["id"]].result(timeout=5)
    state = store.get(run["id"])
    assert state["settings"]["survey_enabled"] is False
    assert state["questionnaire_job"]["status"] == "disabled"


@pytest.mark.parametrize("previous_status", ["queued", "running"])
def test_dead_generation_owner_is_recovered_and_can_retry_after_restart(api_env, monkeypatch, previous_status):
    client, pid, _ = api_env
    run = store.create(pid, "保温杯", "existing", {"use_llm": False, "survey_enabled": True}, None)
    owner = store._current_execution_owner()
    dead_pid = owner["pid"] + 100000
    old_job = {"id": "old-process-job", "status": previous_status,
               "scope_hash": questionnaire.scope_hash(run),
               "owner": {**owner, "pid": dead_pid, "process_start_token": "old-process-start"}}
    store.mutate(run["id"], lambda value: value.update(questionnaire_job=old_job))
    actual_process_info = store._process_info
    monkeypatch.setattr(store, "_process_info", lambda checked_pid: {"alive": False, "start_token": None}
                        if checked_pid == dead_pid else actual_process_info(checked_pid))
    assert run["id"] not in survey_workflow._jobs  # The old process's Futures did not survive restart.
    response = client.get(qurl(run))
    assert response.status_code == 200, response.text
    recovered = response.json()["job"]
    assert recovered["id"] == old_job["id"] and recovered["status"] == "interrupted"
    assert recovered["owner"] == old_job["owner"]
    assert recovered["interrupted_at"] and "重新尝试" in recovered["message"]
    assert store.get(run["id"])["questionnaire_job"] == recovered
    unchanged = store.get(run["id"])
    assert client.get(qurl(run)).json()["job"] == recovered
    assert store.get(run["id"]) == unchanged
    retried = client.post(qurl(run) + "/generate")
    assert retried.status_code == 202, retried.text
    new_job = retried.json()["job"]
    assert new_job["status"] == "completed" and new_job["id"] != old_job["id"]
    assert new_job["owner"]["host"] == owner["host"] and new_job["owner"]["pid"] == owner["pid"]
    assert new_job["owner"]["instance_id"] == owner["instance_id"]
    assert client.get(qurl(run) + "/download").status_code == 200


@pytest.mark.parametrize("owner_state", ["alive", "unknown", "remote", "missing"])
def test_reading_status_cannot_interrupt_or_replace_an_unconfirmed_generation_owner(api_env, monkeypatch, owner_state):
    client, pid, _ = api_env
    run = store.create(pid, "保温杯", "existing", {"use_llm": False, "survey_enabled": True}, None)
    owner = {**store._current_execution_owner(), "instance_id": "another-service-instance"}
    job = {"id": "another-instance-job", "status": "running", "scope_hash": questionnaire.scope_hash(run)}
    if owner_state == "remote":
        owner["host"] = "another-computer"
    elif owner_state == "unknown":
        owner["pid"] += 100000
        actual_process_info = store._process_info
        monkeypatch.setattr(store, "_process_info", lambda checked_pid: {"alive": None, "start_token": None}
                            if checked_pid == owner["pid"] else actual_process_info(checked_pid))
    if owner_state != "missing":
        job["owner"] = owner
    store.mutate(run["id"], lambda value: value.update(questionnaire_job=job))
    monkeypatch.setattr(questionnaire, "generate", lambda *args, **kwargs: pytest.fail("An active or unknown owner was replaced"))
    before = store.get(run["id"])
    response = client.get(qurl(run))
    assert response.status_code == 200 and response.json()["job"] == job
    assert store.get(run["id"]) == before
    duplicate = client.post(qurl(run) + "/generate")
    assert duplicate.status_code == 202 and duplicate.json()["job"] == job
    assert store.get(run["id"]) == before and run["id"] not in survey_workflow._jobs
    pending = engine._survey(run["id"], defer_wait=True)
    assert pending["status"] == "awaiting_responses"
    assert store.get(run["id"])["questionnaire_job"] == job


def test_legacy_ownerless_job_keeps_its_matching_live_local_future(api_env, monkeypatch):
    client, pid, _ = api_env
    run = store.create(pid, "保温杯", "existing", {"use_llm": False, "survey_enabled": True}, None)
    job = {"id": "legacy-local-job", "status": "queued", "scope_hash": questionnaire.scope_hash(run)}
    store.mutate(run["id"], lambda value: value.update(questionnaire_job=job))
    future = Future()
    survey_workflow._jobs[run["id"]] = future
    survey_workflow._job_ids[run["id"]] = job["id"]
    monkeypatch.setattr(store, "execution_owner_status", lambda *_: pytest.fail("A matching live local job needs no death inference"))
    before = store.get(run["id"])
    try:
        response = client.get(qurl(run))
        assert response.status_code == 200 and response.json()["job"] == job
        retry = client.post(qurl(run) + "/generate")
        assert retry.status_code == 202 and retry.json()["job"] == job
        assert survey_workflow._jobs[run["id"]] is future and not future.done()
        assert store.get(run["id"]) == before
    finally:
        future.set_result(None)
