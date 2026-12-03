"""Questionnaire file selection is run-bound and imported bytes stay reproducible."""
import copy

import pytest
from openpyxl import Workbook

from mvp import db
from mvp.pipeline import engine, store, survey_sources as sources


@pytest.fixture
def source_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'sources.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    with sources._guard:
        sources._selections.clear()
    run = store.create(db.get_active_project_id(), "文具", "existing", {
        "survey_enabled": True, "use_llm": False,
        "survey_codebook": {"category": "文具", "age": {"2": "19–25岁"}}}, None)
    yield run["id"], tmp_path
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def select(monkeypatch, run_id, path):
    monkeypatch.setattr(sources, "_pick_file", lambda: str(path))
    return sources.choose_file(run_id)


def answer_csv(path, second=False):
    path.write_text("id,age_code,occupation_code,category_preferences\n1,2,3,笔记本\n" +
                    ("2,2,4,中性笔\n" if second else ""), encoding="utf-8-sig")
    return path


def test_picker_cancel_keeps_current_binding_and_tokens_bound_to_run(source_env, monkeypatch):
    rid, tmp = source_env
    chosen = select(monkeypatch, rid, answer_csv(tmp / "问卷答卷.csv"))
    assert chosen["source_path"] == str((tmp / "问卷答卷.csv").resolve())
    assert chosen["columns"][1] == {"key": "age_code", "label": "age_code"}
    other = store.create(db.get_active_project_id(), "文具", "existing", {"survey_enabled": True}, None)
    with pytest.raises(ValueError, match="失效"):
        sources.preview_selection(other["id"], chosen["selection_id"])
    monkeypatch.setattr(sources, "_pick_file", lambda: None)
    assert sources.choose_file(rid) == {"cancelled": True, "source": None}
    assert store.get(rid).get("survey_source") is None


def test_import_keeps_snapshot_tracks_new_bytes_and_deduplicates(source_env, monkeypatch):
    rid, tmp = source_env
    path = answer_csv(tmp / "真实答卷.csv")
    chosen = select(monkeypatch, rid, path)
    first = sources.import_selection(rid, chosen["selection_id"])
    assert first["source"]["valid_row_count"] == 1 and first["reused"] is False
    source = first["source"]
    assert source["source_kind"] == "local_file" and source["source_path"] == str(path.resolve())
    assert store.get(rid)["survey_path"] == source["snapshot_path"]
    from pathlib import Path
    snapshot = Path(source["snapshot_path"])
    original = snapshot.read_bytes()
    assert original == path.read_bytes()
    duplicate = sources.import_selection(rid, chosen["selection_id"])
    assert duplicate["reused"] and duplicate["source"]["answer_version"] == 1
    assert len(store.get(rid)["inputs"]) == 1
    answer_csv(path, second=True)
    assert sources.status(rid, check=True)["source"]["source_status"] == "source_changed"
    assert snapshot.read_bytes() == original
    assert len(store.get(rid)["inputs"]) == 1
    second = sources.reimport(rid)
    assert second["source"]["answer_version"] == 2
    assert second["source"]["valid_row_count"] == 2
    assert second["history_count"] == 1
    assert snapshot.read_bytes() == original
    assert len(store.get(rid)["inputs"]) == 2
    path.unlink()
    assert sources.status(rid, check=True)["source"]["source_status"] == "source_missing"
    assert snapshot.is_file()


def test_invalid_replacement_preserves_prior_source_and_input(source_env, monkeypatch):
    rid, tmp = source_env
    good = select(monkeypatch, rid, answer_csv(tmp / "有效.csv"))
    sources.import_selection(rid, good["selection_id"])
    old = copy.deepcopy(store.get(rid))
    bad_path = tmp / "空表.csv"
    bad_path.write_text("id,age_code\n", encoding="utf-8")
    bad = select(monkeypatch, rid, bad_path)
    with pytest.raises(ValueError, match="有效答卷"):
        sources.import_selection(rid, bad["selection_id"])
    current = store.get(rid)
    assert current["survey_source"] == old["survey_source"]
    assert current["inputs"] == old["inputs"]


def test_disabled_running_and_terminal_cannot_pick_or_import(source_env, monkeypatch):
    rid, tmp = source_env
    chosen = select(monkeypatch, rid, answer_csv(tmp / "答卷.csv"))
    store.mutate(rid, lambda value: value["settings"].update(survey_enabled=False))
    with pytest.raises(ValueError, match="开启"):
        sources.import_selection(rid, chosen["selection_id"])
    store.mutate(rid, lambda value: value["settings"].update(survey_enabled=True))
    for state in ("running", "completed"):
        store.mutate(rid, lambda value: value.update(status=state))
        with pytest.raises(ValueError):
            sources.choose_file(rid)
        with pytest.raises(ValueError):
            sources.import_selection(rid, chosen["selection_id"])


def test_workbook_sheet_preview_and_explicit_mapping(source_env, monkeypatch):
    rid, tmp = source_env
    from mvp.pipeline import questionnaire
    generated = questionnaire.generate(rid)
    question = generated["questions"][0]
    book = Workbook()
    book.active.title = "说明"
    book.active.append(["填写说明"])
    sheet = book.create_sheet("回收答卷")
    sheet.append(["答卷编号", question["title"]])
    options = question.get("options", [])
    sheet.append(["respondent-1", options[0]["label"] if options else "一次真实回答"])
    path = tmp / "多表问卷.xlsx"
    book.save(path)
    book.close()
    chosen = select(monkeypatch, rid, path)
    assert chosen["sheets"] == ["说明", "回收答卷"]
    preview = sources.preview_selection(rid, chosen["selection_id"], "回收答卷")
    assert preview["suggested_mapping"] == {question["id"]: "B"}
    result = sources.import_selection(rid, chosen["selection_id"], "回收答卷", preview["suggested_mapping"])
    assert result["source"]["sheet_name"] == "回收答卷"
    assert result["source"]["valid_row_count"] == 1
    assert store.get(rid)["settings"]["survey_codebook"]["columns"][question["id"]] == "B"


def test_selection_tokens_expire_and_tracking_can_be_disabled(source_env, monkeypatch):
    rid, tmp = source_env
    chosen = select(monkeypatch, rid, answer_csv(tmp / "结果.csv"))
    with sources._guard:
        sources._selections[chosen["selection_id"]]["created"] -= sources._TTL + 1
    with pytest.raises(ValueError, match="失效"):
        sources.import_selection(rid, chosen["selection_id"])
    chosen = select(monkeypatch, rid, tmp / "结果.csv")
    sources.import_selection(rid, chosen["selection_id"])
    value = sources.set_tracking(rid, False)
    assert value["source"]["track_source_changes"] is False
    monkeypatch.setattr(sources, "_read", lambda *_: pytest.fail("Disabled tracking read its external source"))
    assert sources.status(rid, check=True)["source"]["track_source_changes"] is False


def test_upload_metadata_never_invents_an_original_absolute_path(source_env):
    rid, _ = source_env
    path = answer_csv(store.run_dir(rid) / "uploaded.csv")
    item = sources.prepare_upload(rid, path, "回收结果.csv")
    assert item["survey_source"]["source_kind"] == "upload"
    assert item["survey_source"]["source_path"] is None
    engine.invalidate_for_input(rid, "survey", input_item=item)
    assert sources.status(rid, check=True)["source"]["source_status"] == "upload_snapshot"
    with pytest.raises(ValueError, match="没有可追踪"):
        sources.reimport(rid)
    with pytest.raises(ValueError, match="没有可追踪"):
        sources.set_tracking(rid, True)


def test_generated_questionnaire_stale_scope_cannot_adopt_old_answers(source_env, monkeypatch):
    rid, tmp = source_env
    from mvp.pipeline import questionnaire
    questionnaire.generate(rid)
    store.mutate(rid, lambda value: value.update(category="家居"))
    path = answer_csv(tmp / "旧范围答卷.csv")
    monkeypatch.setattr(sources, "_pick_file", lambda: str(path))
    with pytest.raises(ValueError, match="范围已改变"):
        sources.choose_file(rid)
    assert store.get(rid).get("survey_source") is None


def test_selection_preview_cannot_be_reinterpreted_by_new_questionnaire(source_env, monkeypatch):
    rid, tmp = source_env
    from mvp.pipeline import questionnaire
    questionnaire.generate(rid)
    selected = select(monkeypatch, rid, answer_csv(tmp / "答卷.csv"))
    questionnaire.generate(rid, refresh=True)
    before = copy.deepcopy(store.get(rid))
    for action in (sources.preview_selection, sources.import_selection):
        with pytest.raises(ValueError, match="版本.*改变"):
            action(rid, selected["selection_id"])
    assert store.get(rid) == before


def test_source_modified_during_preview_requires_a_new_selection(source_env, monkeypatch):
    rid, tmp = source_env
    path = answer_csv(tmp / "答卷.csv")
    selected = select(monkeypatch, rid, path)
    answer_csv(path, second=True)
    with pytest.raises(ValueError, match="结果表已修改"):
        sources.import_selection(rid, selected["selection_id"])
    assert not store.get(rid).get("survey_source")
    selected = select(monkeypatch, rid, path)
    assert sources.import_selection(rid, selected["selection_id"])["source"]["valid_row_count"] == 2


def test_explicit_unbound_question_stays_excluded_on_reimport(source_env, monkeypatch):
    from mvp.pipeline import questionnaire, survey
    rid, tmp = source_env
    questionnaire.generate(rid)
    path = tmp / "部分题目.csv"
    path.write_text("q10,q11\n2,1\n", encoding="utf-8-sig")
    selected = select(monkeypatch, rid, path)
    sources.import_selection(rid, selected["selection_id"], mapping={"q10": "q10"})
    book = store.get(rid)["settings"]["survey_codebook"]
    result = survey.load_survey(store.get(rid)["survey_path"], "文具", book)
    assert result["sample_size"] == 1
    assert "q10" in result["rows"][0]["answers"] and "q11" not in result["rows"][0]["answers"]
    assert sources.reimport(rid)["reused"] is True
