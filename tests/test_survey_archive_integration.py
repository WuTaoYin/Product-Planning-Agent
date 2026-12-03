"""Questionnaire, chat forks and archive routers share isolated project/run ownership."""
import copy
import csv
import hashlib
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from mvp import db
from mvp.app import app
from mvp.pipeline import archive, engine, questionnaire, store, survey, survey_sources
from mvp.services import llm_client, project, research_chat_tools


PREFIX = "/api/v1/research"


@pytest.fixture
def integration_env(tmp_path, monkeypatch):
    """Keep SQLite, legacy run storage and the external archive outside live data."""
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'survey-archive.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "legacy-runs"))
    monkeypatch.setenv("PROJECT_ARCHIVE_DIR", str(tmp_path / "external-project-archive"))
    previous_engine, previous_session = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: pytest.fail("Unexpected model call"))
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: pytest.fail("Unexpected native file picker"))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 55002)) as client:
        yield client, db.get_active_project_id(), tmp_path
    db.get_engine().dispose()
    db._engine, db._SessionLocal = previous_engine, previous_session


def make_run(project_id, *, enabled=True, category="保温杯"):
    state = store.create(project_id, category, "existing", {"use_llm": False, "survey_enabled": enabled}, None)
    def confirm(value):
        value["category_scope"] = {"status": "confirmed", "category": category,
                                   "description": f"日常使用的{category}", "geography": "全国", "exclusions": []}
    state = store.mutate(state["id"], confirm)
    if enabled:
        questionnaire.generate(state["id"])
    return store.get(state["id"])


def returned_file(extension, *, valid=True, with_answers=True):
    header = ["id", "q10", "q4"] if valid else ["id", "不属于本问卷的字段"]
    rows = [["answer-1", "2", "2"], ["answer-2", "3", "1"]] if valid else [["bad-answer", "无法匹配"]]
    if not with_answers:
        rows = []
    stream = io.BytesIO()
    if extension == ".xlsx":
        workbook = Workbook()
        workbook.active.title = "答卷结果"
        workbook.active.append(header)
        for row in rows:
            workbook.active.append(row)
        workbook.save(stream)
        workbook.close()
        return stream.getvalue()
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(header)
    writer.writerows(rows)
    return text.getvalue().encode("utf-8-sig")


def adopt_answers(client, state, extension=".csv"):
    content = returned_file(extension)
    response = client.post(f"{PREFIX}/runs/{state['id']}/inputs", data={"kind": "survey"},
                           files={"file": ("消费者答卷" + extension, content, "application/octet-stream")})
    assert response.status_code == 201, response.text
    return store.get(state["id"]), response.json()["input"], content


def test_completed_product_adopts_and_analyses_answers_without_reopening_research(integration_env, monkeypatch):
    client, pid, root = integration_env
    product = "毛绒玩偶"
    run_id = store.create(pid, product, "existing", {
        "research_track": "product", "use_llm": False, "survey_enabled_wave2": False,
    }, None)["id"]
    base = f"{PREFIX}/runs/{run_id}"
    questionnaire_url = base + "/questionnaire"
    results = {"collection_wave2": {"comment_count": 28}, "wave2": {"pain_ranking": ["清洗"]},
               "planning": {"concept": "工作台已有方案"}}
    old_artifact = {"stage": "wave2", "id": "existing product analysis"}

    def finish(state):
        state.update(status="completed_with_gaps", selected=product,
                     category_scope={"status": "confirmed", "description": "文创毛绒玩偶", "geography": "全国"},
                     results=copy.deepcopy(results), artifacts=[old_artifact])
    store.mutate(run_id, finish)
    monkeypatch.setattr(engine, "start", lambda *_a, **_k: pytest.fail("Supplement reopened the research"))

    enabled = client.patch(questionnaire_url + "/enabled?wave=2", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    from mvp.pipeline import survey_workflow
    survey_workflow._jobs[f"{run_id}:wave2"].result(timeout=10)
    generated = client.get(questionnaire_url + "?wave=2").json()
    assert generated["job"]["status"] == "completed"
    assert generated["questionnaire"]["question_count"] > 0
    assert generated["analysis"] is None
    assert client.post(questionnaire_url + "/generate?wave=2").status_code == 202
    downloaded = client.get(questionnaire_url + "/download?wave=2")
    assert downloaded.status_code == 200
    assert product in downloaded.text

    answers = returned_file(".csv")
    upload = client.post(base + "/inputs", data={"kind": "survey_wave2"},
                         files={"file": ("消费者答卷.csv", answers, "text/csv")})
    assert upload.status_code == 201, upload.text
    analyzed = client.get(questionnaire_url + "?wave=2").json()
    assert analyzed["source"]["valid_row_count"] == analyzed["analysis"]["sample_size"] == 2
    assert analyzed["analysis"]["status"] == "ready"
    assert analyzed["analysis"]["answer_version"] == 1
    assert any(question["answered_count"] == 2 for question in analyzed["analysis"]["question_statistics"])
    assert client.get(analyzed["analysis"]["preview_href"]).status_code == 200
    saved = store.get(run_id)
    assert saved["status"] == "completed_with_gaps"
    assert {key: saved["results"][key] for key in results} == results
    assert old_artifact in saved["artifacts"]
    assert next(stage for stage in saved["stages"] if stage["key"] == "survey_wave2")["status"] == "completed"

    path = root / "本机答卷.csv"
    path.write_bytes(answers + b"answer-3,2,1\r\n")
    monkeypatch.setattr(survey_sources, "_pick_file", lambda: str(path))
    selected = client.post(questionnaire_url + "/select-file?wave=2")
    assert selected.status_code == 200, selected.text
    preview = selected.json()
    imported = client.post(questionnaire_url + "/import?wave=2",
                           json={"selection_id": preview["selection_id"], "mapping": preview["suggested_mapping"]})
    assert imported.status_code == 200, imported.text
    assert imported.json()["analysis"]["sample_size"] == 3
    assert imported.json()["analysis"]["answer_version"] == 2
    assert imported.json()["history_count"] == 1
    assert client.post(questionnaire_url + "/generate?wave=2&refresh=true").status_code == 400


def test_export_router_saves_lists_and_downloads_with_run_isolation(integration_env):
    client, pid, _ = integration_env
    first, second = make_run(pid, enabled=False), make_run(pid, enabled=False)
    other_pid = project.create_project("另一独立项目")["id"]
    other = make_run(other_pid, enabled=False)
    content = "痛点,数量\r\n清洗困难,3\r\n".encode("utf-8-sig")
    response = client.post(f"{PREFIX}/runs/{first['id']}/exports",
                           files={"file": ("聊天补充图表.csv", content, "text/csv")})
    assert response.status_code == 201, response.text
    saved = response.json()["file"]
    path = store.run_dir(first["id"]) / saved["relative_path"]
    assert path.is_relative_to(store.run_dir(first["id"]) / "exports")
    assert path.read_bytes() == content
    assert saved["sha256"] == hashlib.sha256(content).hexdigest()
    listed = client.get(f"{PREFIX}/runs/{first['id']}/files")
    assert listed.status_code == 200, listed.text
    record = next(item for item in listed.json()["files"] if item["id"] == saved["id"])
    assert record["relative_path"] == saved["relative_path"] and record["group"] == "导出文件"
    downloaded = client.get(record["download_href"])
    assert downloaded.status_code == 200 and downloaded.content == content
    assert downloaded.headers["content-type"].startswith("text/csv")
    assert "attachment" in downloaded.headers["content-disposition"]
    for isolated in (second, other):
        assert client.get(f"{PREFIX}/runs/{isolated['id']}/files/{saved['id']}").status_code == 404
        files = client.get(f"{PREFIX}/runs/{isolated['id']}/files").json()["files"]
        assert saved["id"] not in {item["id"] for item in files}
    project_listing = client.get(f"{PREFIX}/projects/{pid}/files")
    assert project_listing.status_code == 200, project_listing.text
    assert {item["run_id"] for item in project_listing.json()["runs"]} == {first["id"], second["id"]}


def test_project_file_router_lists_downloads_and_preserves_project_boundary(integration_env):
    client, pid, _ = integration_env
    other_pid = project.create_project("项目资料隔离")["id"]
    path = archive.project_dir(pid) / "uploads" / "research-materials" / "原始问卷说明.txt"
    path.parent.mkdir(parents=True)
    content = "本项目问卷原始说明，仅属于当前项目。".encode("utf-8")
    path.write_bytes(content)
    response = client.get(f"{PREFIX}/projects/{pid}/files")
    assert response.status_code == 200, response.text
    record = next(item for item in response.json()["files"] if item["name"] == path.name)
    assert record["project_id"] == pid and "run_id" not in record
    assert record["relative_path"] == path.relative_to(archive.project_dir(pid)).as_posix()
    assert record["sha256"] == hashlib.sha256(content).hexdigest()
    assert record["download_href"] == f"{PREFIX}/projects/{pid}/files/{record['id']}"
    downloaded = client.get(record["download_href"])
    assert downloaded.status_code == 200 and downloaded.content == content
    assert "attachment" in downloaded.headers["content-disposition"]
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{PREFIX}/projects/{other_pid}/files/{record['id']}").status_code == 404
    other = client.get(f"{PREFIX}/projects/{other_pid}/files")
    assert other.status_code == 200 and other.json()["files"] == []
    assert record["id"] in {item["id"] for item in client.get(response.request.url).json()["files"]}


@pytest.mark.parametrize("mismatch", ["questionnaire_id", "questionnaire_version", "scope_hash", "current_scope"])
def test_input_invalidation_rejects_questionnaire_conflicts_atomically(integration_env, mismatch):
    client, pid, _ = integration_env
    state, item, _ = adopt_answers(client, make_run(pid))
    def existing_analysis(value):
        value["settings"]["survey_enabled"] = False
        value["status"] = "waiting_product_confirmation"
        value["selected"] = "已选候选"
        value["decision"] = {"selected": "已选候选", "reason": "用户已审核"}
        value["results"] = {"survey": {"status": "ready", "sample_size": 2}, "wave1": {"marker": "保留原分析"}}
        value["artifacts"] = [{"id": "old-survey", "stage": "survey", "path": item["path"]}]
        for stage in value["stages"]:
            stage.update(status="completed", message="旧节点", started_at="old-start", finished_at="old-finish")
        if mismatch == "current_scope":
            value["category_scope"]["description"] = "研究范围在准备导入之后已调整"
    store.mutate(state["id"], existing_analysis)
    incoming = copy.deepcopy(item)
    if mismatch == "questionnaire_version":
        incoming["survey_source"][mismatch] += 1
    elif mismatch != "current_scope":
        incoming["survey_source"][mismatch] = "conflicting-identity"
    before = store.get(state["id"])
    message = "研究范围已改变" if mismatch == "current_scope" else "问卷版本已改变"
    with pytest.raises(ValueError, match=message):
        engine.invalidate_for_input(state["id"], "survey", input_item=incoming, survey_enabled=True)
    assert store.get(state["id"]) == before


def test_same_scope_chat_fork_copies_current_questionnaire_and_answer_snapshot(integration_env):
    client, pid, _ = integration_env
    original, _, content = adopt_answers(client, make_run(pid))
    store.mutate(original["id"], lambda value: value.update(status="completed_with_gaps", results={"survey": {"sample_size": 2}}))
    before = store.get(original["id"])
    parent_root = store.run_dir(original["id"]).resolve()
    assert not parent_root.is_relative_to(research_chat_tools.ROOT.resolve())
    child = research_chat_tools._fork(original["id"], "复用同范围答卷进行后续研究", {})
    child_root = store.run_dir(child["id"]).resolve()
    assert child_root != parent_root and not child_root.is_relative_to(research_chat_tools.ROOT.resolve())
    assert store.get(original["id"]) == before
    assert child["category_scope"]["status"] == "confirmed"
    assert questionnaire.scope_hash(child) == questionnaire.scope_hash(before)
    for key in ("txt_path", "structure_path", "codebook_path"):
        inherited, source = Path(child["questionnaire"][key]), Path(before["questionnaire"][key])
        assert inherited != source and inherited.is_relative_to(child_root)
        assert inherited.relative_to(child_root) == source.relative_to(parent_root)
        assert inherited.read_bytes() == source.read_bytes()
    for key in ("id", "version", "scope_hash", "txt_sha256"):
        assert child["questionnaire"][key] == before["questionnaire"][key]
    assert child["questionnaire"]["inherited_from_run_id"] == original["id"]
    assert questionnaire.codebook(child["id"]) == questionnaire.codebook(original["id"])
    inherited_source = child["survey_source"]
    assert inherited_source["run_id"] == child["id"] and inherited_source["project_id"] == pid
    assert inherited_source["inherited_from_run_id"] == original["id"]
    assert Path(inherited_source["snapshot_path"]).is_relative_to(child_root)
    assert Path(inherited_source["snapshot_path"]).read_bytes() == content
    assert Path(inherited_source["snapshot_path"]) != Path(before["survey_source"]["snapshot_path"])
    assert child["survey_path"] == inherited_source["snapshot_path"]
    inherited_input = next(item for item in child["inputs"] if item["kind"] == "survey")
    assert inherited_input["path"] == child["survey_path"]
    assert inherited_input["survey_source"]["run_id"] == child["id"]
    assert inherited_input["survey_source"]["snapshot_path"] == child["survey_path"]
    parsed = survey.load_survey(child["survey_path"], child["category"], codebook=child["settings"]["survey_codebook"])
    assert parsed["status"] == "ready" and parsed["sample_size"] == 2
    downloaded = client.get(child["questionnaire"]["txt_download_href"])
    assert downloaded.status_code == 200
    assert downloaded.content == Path(before["questionnaire"]["txt_path"]).read_bytes()
    assert store.get(original["id"]) == before


def test_changed_category_chat_fork_starts_without_parent_questionnaire_or_answers(integration_env):
    client, pid, _ = integration_env
    original, _, _ = adopt_answers(client, make_run(pid))
    before = store.get(original["id"])
    child = research_chat_tools._fork(original["id"], "改为研究另一新品类", {"category": "旅行背包"})
    assert child["category"] == "旅行背包" and child["category_scope"]["status"] == "pending"
    assert child["status"] == "waiting_category_confirmation"
    assert not child.get("questionnaire") and not child.get("survey_source")
    assert not child.get("survey_path") and child["inputs"] == []
    assert "survey_codebook" not in child["settings"]
    assert not (store.run_dir(child["id"]) / "questionnaire").exists()
    assert store.get(original["id"]) == before


@pytest.mark.parametrize("extension", [".csv", ".xlsx"])
def test_survey_upload_validates_before_registering_and_bad_table_preserves_source(integration_env, monkeypatch, extension):
    client, pid, _ = integration_env
    state = make_run(pid)
    actual_prepare = survey_sources.prepare_upload
    calls = []
    def prepare_and_check(run_id, path, filename, *args, **kwargs):
        calls.append(filename)
        before = store.get(run_id)
        try:
            return actual_prepare(run_id, path, filename, *args, **kwargs)
        finally:
            assert store.get(run_id) == before, "Validation must finish before input registration"
    monkeypatch.setattr(survey_sources, "prepare_upload", prepare_and_check)
    adopted, item, content = adopt_answers(client, state, extension)
    source = adopted["survey_source"]
    assert calls == ["消费者答卷" + extension]
    assert source["source_kind"] == "upload" and source["source_path"] is None
    assert source["track_source_changes"] is False and source["valid_row_count"] == 2
    assert source["questionnaire_id"] == state["questionnaire"]["id"]
    assert source["questionnaire_version"] == state["questionnaire"]["version"]
    assert source["scope_hash"] == questionnaire.scope_hash(adopted)
    assert adopted["survey_path"] == item["path"] == source["snapshot_path"]
    assert adopted["inputs"][-1] == item and Path(item["path"]).read_bytes() == content
    parsed = survey.load_survey(item["path"], adopted["category"], codebook=adopted["settings"]["survey_codebook"])
    assert parsed["status"] == "ready" and parsed["sample_size"] == 2
    files_before = {path.relative_to(store.run_dir(state["id"])).as_posix()
                    for path in (store.run_dir(state["id"]) / "inputs").rglob("*") if path.is_file()}
    before = store.get(state["id"])
    for filename, invalid_content in [
        ("不匹配的答卷" + extension, returned_file(extension, valid=False)),
        ("无有效回答的空表" + extension, returned_file(extension, with_answers=False)),
    ]:
        bad = client.post(f"{PREFIX}/runs/{state['id']}/inputs", data={"kind": "survey"},
                          files={"file": (filename, invalid_content, "application/octet-stream")})
        assert bad.status_code == 400, bad.text
        assert store.get(state["id"]) == before
        assert Path(source["snapshot_path"]).read_bytes() == content
    assert calls == ["消费者答卷" + extension, "不匹配的答卷" + extension, "无有效回答的空表" + extension]
    files_after = {path.relative_to(store.run_dir(state["id"])).as_posix()
                   for path in (store.run_dir(state["id"]) / "inputs").rglob("*") if path.is_file()}
    assert files_after == files_before
