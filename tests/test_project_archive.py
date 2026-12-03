"""Project/run file ownership and complete process archive integration."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mvp import db
from mvp.pipeline import archive, store
from mvp.services import project, research_chat_store


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'archive.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv("PROJECT_ARCHIVE_DIR", raising=False)
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    pid = db.get_active_project_id()
    yield pid, tmp_path
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def make_run(pid, category="新品类"):
    return store.create(pid, category, "existing", {"use_llm": False}, None)


def test_project_and_each_research_have_stable_isolated_folders(archive_env):
    pid, temporary = archive_env
    created = project.create_project("一个新品企划")
    folder = archive.project_dir(created["id"])
    assert folder.is_dir() and folder.is_relative_to(temporary)
    first = make_run(created["id"])
    second = make_run(created["id"])
    assert store.run_dir(first["id"]) != store.run_dir(second["id"])
    assert store.run_dir(first["id"]).is_relative_to(folder)
    with db.get_session() as session:
        record = session.get(db.Project, created["id"])
        record.name = "改名后的企划"
        session.commit()
    assert archive.project_dir(created["id"]) == folder
    assert store.run_dir(first["id"]).is_relative_to(folder)
    assert research_chat_store.root(first["id"]).parent == store.run_dir(first["id"])


def test_registered_old_run_survives_default_archive_root_change(archive_env, monkeypatch):
    pid, temporary = archive_env
    monkeypatch.setattr(db, "DATA_DIR", str(temporary))
    monkeypatch.setenv("MVP_DATA_DIR", str(temporary))
    monkeypatch.delenv("PIPELINE_RUNS_DIR")
    run = make_run(pid)
    previous = store.run_dir(run["id"])
    report = previous / "artifacts" / "report.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text("{}", encoding="utf-8")
    registered = store.mutate(run["id"], lambda s: s["artifacts"].append({
        "path": str(report), "snapshot_id": "a" * 32,
    }))

    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(temporary / "runs"))
    current = archive.root_dir() / run["storage_relative_path"]
    current.mkdir(parents=True, exist_ok=True)
    assert archive.resolve_run_path(registered) == previous
    assert archive.resolve_run_path(run) == current


def test_index_contains_originals_history_chat_and_current_documents(archive_env):
    pid, _ = archive_env
    run = make_run(pid)
    root = store.run_dir(run["id"])
    examples = {
        "inputs/实际回收.xlsx": b"original workbook",
        "artifacts/survey_old/旧问卷.csv": b"old",
        "artifacts/survey_current/当前问卷.csv": b"current",
        "history/早期快照.json": b"{}",
        "chat/derived/chart.json": b'{"type":"chart"}',
        "questionnaire/新品类问卷.txt": "1.您是否购买过？[单选题]\n是\n否".encode(),
    }
    for relative, content in examples.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    store.mutate(run["id"], lambda state: state["artifacts"].append({
        "id": "current", "path": str(root / "artifacts/survey_current/当前问卷.csv"), "stage": "survey"}))
    value = archive.run_files(run["id"])
    by_path = {item["relative_path"]: item for item in value["files"]}
    assert set(examples).issubset(by_path)
    assert by_path["artifacts/survey_old/旧问卷.csv"]["group"] == "历史版本"
    assert by_path["artifacts/survey_current/当前问卷.csv"]["current"] is True
    assert all(item["sha256"] and item["download_href"] for item in by_path.values())
    assert (root / "文件目录.html").is_file()
    assert (Path(value["project_directory"]) / "项目索引.html").is_file()
    assert not any(item["name"] in {"文件清单.json", "文件目录.html", ".archive.lock"} for item in value["files"])
    repeated = archive.run_files(run["id"])
    assert {item["id"] for item in repeated["files"]} == {item["id"] for item in value["files"]}


def test_export_is_saved_before_download_and_scoped_to_own_run(archive_env):
    pid, _ = archive_env
    first, second = make_run(pid), make_run(pid)
    saved = archive.save_export(first["id"], "聊天图表.csv", "痛点,数量\n掉色,3", "text/csv")
    file = archive.file_record(first["id"], saved["id"])
    assert Path(file["path"]).read_text("utf-8") == "痛点,数量\n掉色,3"
    assert Path(file["path"]).is_relative_to(store.run_dir(first["id"]) / "exports")
    assert file["mime_type"] == "text/csv"
    with pytest.raises(KeyError):
        archive.file_record(second["id"], saved["id"])
    with pytest.raises(KeyError):
        archive.file_record(first["id"], "../../anything")


def test_legacy_directory_is_kept_and_indexed_in_place(archive_env):
    pid, _ = archive_env
    run = make_run(pid)
    new_path = store.run_dir(run["id"])
    def legacy(state):
        state.pop("storage_layout_version")
        state.pop("storage_relative_path")
    store.mutate(run["id"], legacy)
    expected = store.root_dir() / run["id"]
    expected.mkdir(parents=True, exist_ok=True)
    (expected / "原有研究.csv").write_text("旧资料", encoding="utf-8")
    assert store.run_dir(run["id"]) == expected
    assert new_path.is_dir()  # Nothing is moved or deleted during resolution.
    assert any(item["name"] == "原有研究.csv" for item in archive.run_files(run["id"])["files"])


def test_parallel_registrations_keep_every_file(archive_env):
    pid, _ = archive_env
    run = make_run(pid)
    root = store.run_dir(run["id"])
    paths = []
    for index in range(8):
        path = root / f"过程表_{index}.csv"
        path.write_text(str(index), encoding="utf-8")
        paths.append(path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda path: archive.register_file(run["id"], path), paths))
    indexed = json.loads((root / "文件清单.json").read_text("utf-8"))
    assert {item["name"] for item in indexed["files"]} == {path.name for path in paths}


def test_persisted_run_path_cannot_escape_or_claim_other_project(archive_env):
    pid, _ = archive_env
    run = make_run(pid)
    store.mutate(run["id"], lambda state: state.update(storage_relative_path="../outside"))
    with pytest.raises(ValueError):
        store.run_dir(run["id"])

