"""Generated question text and real returned answers share a versioned codebook."""
import csv
import json
from pathlib import Path

import pytest
from openpyxl import Workbook

from mvp import db
from mvp.pipeline import questionnaire, store, survey


@pytest.fixture
def run_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'questionnaires.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    state = store.create(db.get_active_project_id(), "冰箱贴", "existing",
                         {"use_llm": False, "survey_enabled": True}, None)
    yield state
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def test_generation_caches_scope_and_versions_new_scope_without_answers(run_env):
    rid = run_env["id"]
    first = questionnaire.generate(rid)
    assert first["enabled"] and first["status"] == "awaiting_responses"
    assert first["generation_method"] == "template_based"
    content = Path(first["txt_path"]).read_bytes()
    assert "冰箱贴".encode() in content and b"\r\n\r\n" in content
    assert b"\n" not in content.replace(b"\r\n", b"")
    assert {question["type"] for question in first["questions"]} == set(questionnaire.TYPES)
    assert questionnaire.generate(rid)["txt_path"] == first["txt_path"]
    assert "survey" not in store.get(rid)["results"]
    store.mutate(rid, lambda value: value.update(category="保温杯"))
    second = questionnaire.generate(rid)
    assert second["version"] == 2 and second["scope_hash"] != first["scope_hash"]
    assert Path(first["txt_path"]).is_file()
    assert "保温杯" in Path(second["txt_path"]).read_text("utf-8")
    assert len(store.get(rid)["questionnaire_history"]) == 1


def test_disabled_and_unconfirmed_scopes_do_not_generate(run_env):
    rid = run_env["id"]
    store.mutate(rid, lambda value: value["settings"].update(survey_enabled=False))
    assert questionnaire.status(rid) == {"enabled": False, "status": "disabled"}
    with pytest.raises(ValueError, match="开启"):
        questionnaire.generate(rid)
    assert not (store.run_dir(rid) / "questionnaire").exists()
    def pending(value):
        value["settings"]["survey_enabled"] = True
        value["category_scope"] = {"status": "pending"}
    store.mutate(rid, pending)
    with pytest.raises(ValueError, match="确认"):
        questionnaire.generate(rid)


def test_invalid_model_structure_falls_back_and_marks_method(run_env, monkeypatch):
    from mvp.services import llm_client
    rid = run_env["id"]
    store.mutate(rid, lambda value: value["settings"].update(use_llm=True))
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: {"questions": []})
    result = questionnaire.generate(rid)
    assert result["generation_method"] == "template_based"
    assert "暂不可用" in result["notice"]


def test_txt_rejects_newlines_and_matrix_has_columns_then_rows():
    structure = {"questions": [
        {"id": "q1", "title": "评价杯子的体验", "type": "matrix", "field": "other",
         "options": ["不满意", "满意"], "rows": ["保温效果", "清洗便利"]},
        {"id": "q2", "title": "改进建议", "type": "text", "field": "suggestion"},
        {"id": "q3", "title": "预算", "type": "fill", "field": "absolute_price"},
    ]}
    text = questionnaire.render_txt(structure)
    assert "[矩阵题]\r\n不满意 满意\r\n保温效果\r\n清洗便利\r\n\r\n2." in text
    assert text.endswith("3.预算[填空题]\r\n")
    structure["questions"][1]["title"] = "建议\n第二行"
    with pytest.raises(ValueError, match="一行"):
        questionnaire.render_txt(structure)


def test_generated_workbook_uses_chosen_sheet_and_retains_matrix_ranking_text(run_env, tmp_path):
    rid = run_env["id"]
    generated = questionnaire.generate(rid)
    book = questionnaire.codebook(rid)
    workbook = Workbook()
    workbook.active.title = "说明"
    workbook.active.append(["不是答卷", "不要读取"])
    workbook.active.append(["说明", "说明"])
    answers = workbook.create_sheet("回收结果")
    answers.append(["答卷编号"] + [f"{index}.{q['title']}[{questionnaire.TYPES[q['type']]}]" for index, q in enumerate(book["questions"], 1)] + ["IP地址"])
    values = ["购买并使用过", "个人日常使用┋礼物赠送", "产品品质┋价格", "不够耐用", "满意",
              "功能表现：满意；使用便利：一般", "品质与耐用性>功能效果>价格", "10%以内", "20-50", "19–25岁", "专业技术人员", "希望磁力稳定"]
    answers.append(["response-1"] + values + ["192.0.2.1"])
    answers.append(["response-2"] + values[:-3] + ["不愿透露", "其他", "没有更多建议"] + ["192.0.2.2"])
    path = tmp_path / "returned.xlsx"
    workbook.save(path)
    workbook.close()
    book["sheet_name"] = "回收结果"
    result = survey.load_survey(path, "冰箱贴", codebook=book)
    assert result["status"] == "ready" and result["sample_size"] == 2
    assert result["source"]["sheet_name"] == "回收结果"
    assert result["rows"][0]["age_range"] == "19–25岁"
    assert result["rows"][0]["occupation"] == "专业技术人员"
    assert result["rows"][0]["pain_points"] == ["不够耐用"]
    assert result["rows"][0]["answers"]["q6"] == values[5]
    assert result["rows"][0]["answer_values"]["q7"] == values[6]
    assert result["questionnaire_version"] == generated["version"]
    assert "IP地址" not in json.dumps(result, ensure_ascii=False)
    assert "192.0.2" not in json.dumps(result, ensure_ascii=False)


def test_csv_numeric_codes_and_explicit_mapping_keep_correct_question_denominators(run_env, tmp_path):
    rid = run_env["id"]
    questionnaire.generate(rid)
    book = questionnaire.codebook(rid)
    path = tmp_path / "answers.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["id", "age_answer", "factors", "pain"])
        writer.writeheader()
        writer.writerows([{"id": "a", "age_answer": "2", "factors": "1|3", "pain": "9"},
                         {"id": "b", "age_answer": "3", "factors": "", "pain": "2"},
                         {"id": "c", "age_answer": "invalid", "factors": "", "pain": ""}])
    book["columns"] = {"id": "id", "q10": "age_answer", "q3": "factors", "q4": "pain"}
    result = survey.load_survey(path, "冰箱贴", codebook=book)
    assert result["sample_size"] == 3
    assert all(item["denominator"] == 2 for item in result["age_distribution"])
    assert all(item["denominator"] == 1 for item in result["purchase_factors"])
    assert "未使用过，不适用" not in [item["label"] for item in result["pain_points"]]
    assert result["rows"][2]["unmapped_answers"]["q10"] == ["invalid"]


def test_duplicate_and_conflicting_returned_ids_use_existing_identity_policy(run_env, tmp_path):
    rid = run_env["id"]
    questionnaire.generate(rid)
    book = questionnaire.codebook(rid)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps({"category": "冰箱贴", "rows": [
        {"id": "a", "q10": "2"}, {"id": "a", "q10": "2"},
        {"id": "b", "q10": "2"}, {"id": "b", "q10": "3"}]}), "utf-8")
    result = survey.load_survey(path, "冰箱贴", codebook=book)
    assert result["sample_size"] == 1
    assert len(result["rows"]) == 4
    assert result["respondent_identity_audit"]["duplicate_excluded_count"] == 1
    assert result["respondent_identity_audit"]["conflicting_id_excluded_count"] == 2
