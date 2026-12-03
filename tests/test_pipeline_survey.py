"""Questionnaire applicability cannot be changed by relabelling its codebook."""
import pytest
from openpyxl import Workbook

from mvp.pipeline import survey


def write_workbook(path, header, answers):
    workbook = Workbook()
    sheet = workbook.active
    for column, text in header.items():
        sheet[f"{column}1"] = text
    for index, row in enumerate(answers, 2):
        for column, value in row.items():
            sheet[f"{column}{index}"] = value
    workbook.save(path)
    workbook.close()
    return path


@pytest.fixture
def cultural_workbook(tmp_path):
    return write_workbook(tmp_path / "cultural_survey.xlsx",
        {"A": "日用型文创产品消费意愿调研", "H": "您的年龄", "I": "您的职业",
         "BK": "愿意为文创产品多支付多少溢价", "BP": "文具办公类"},
        [{"H": 2, "I": 3, "BK": 2, "BP": 1}, {"H": 3, "I": 3, "BK": 3, "BP": 0}])


@pytest.mark.parametrize("requested_category", ["文具", "文创"])
def test_recognized_cultural_schema_rejects_conflicting_codebook_theme(cultural_workbook, requested_category):
    result = survey.load_survey(cultural_workbook, requested_category,
                                codebook={"category": "文具", "age": {"2": "19–25岁"}})
    assert result["status"] == "not_applicable"
    assert result["available_category"] == "文创"
    assert result["declared_category"] == "文具"
    assert result["sample_size"] == 0 and result["rows"] == []
    assert "编码表" in result["message"] and "冲突" in result["message"]
    assert result["synthetic"] is False


def test_matching_cultural_codebook_preserves_explicit_age_and_occupation(cultural_workbook):
    result = survey.load_survey(cultural_workbook, "文创", codebook={
        "category": "文创", "age": {"2": "20–24岁", "3": "25–29岁"},
        "occupation": {"3": "设计师"}, "premium": {"2": "5%–10%", "3": "11%–15%"}})
    assert result["status"] == "ready" and result["sample_size"] == 2
    assert result["source"]["category"] == "文创"
    assert [row["age_range"] for row in result["rows"]] == ["20–24岁", "25–29岁"]
    assert all(row["occupation"] == "设计师" for row in result["rows"])
    assert [row["premium"] for row in result["rows"]] == ["5%–10%", "11%–15%"]
    assert {row["code"]: row["label"] for row in result["age_distribution"]} == {"2": "20–24岁", "3": "25–29岁"}


def test_age_only_codebook_does_not_disable_recognized_theme(cultural_workbook):
    result = survey.load_survey(cultural_workbook, "文创", codebook={"age": {"2": "20–24岁", "3": "25–29岁"}})
    assert result["status"] == "ready" and result["source"]["category"] == "文创"
    assert result["rows"][0]["age_range"] == "20–24岁"
    assert survey.load_survey(cultural_workbook, "文具", codebook={"age": {"2": "20–24岁"}})["status"] == "not_applicable"


def test_unknown_workbook_still_accepts_user_declared_theme_and_column_mapping(tmp_path):
    path = write_workbook(tmp_path / "stationery_survey.xlsx",
        {"A": "文具使用调查", "B": "年龄代码", "C": "职业代码", "D": "溢价代码"},
        [{"B": 2, "C": 3, "D": 2}])
    assert survey.load_survey(path, "文具")["status"] == "not_applicable"
    result = survey.load_survey(path, "文具", codebook={
        "category": "文具", "age": {"2": "20–24岁"}, "occupation": {"3": "设计师"},
        "columns": {"age": "B", "occupation": "C", "premium": "D"}})
    assert result["status"] == "ready" and result["sample_size"] == 1
    assert result["source"]["category"] == "文具"
    assert result["rows"][0]["age_range"] == "20–24岁"
    assert result["rows"][0]["occupation"] == "设计师"
    assert result["rows"][0]["premium_code"] == "2"
