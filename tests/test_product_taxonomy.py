"""Product data preparation keeps evidence, ambiguity and review boundaries."""
from copy import deepcopy

from mvp.pipeline.product_taxonomy import (
    apply_reviewed_product_categories, discover_product_forms, form_evidence,
)


def test_discovery_surfaces_out_of_brief_products_and_preserves_input():
    products = [
        {"id": "1", "evidence_id": "p-1", "name": "故宫十二花神书灯小夜灯文创"},
        {"id": "2", "evidence_id": "p-2", "name": "河南博物院文创汝窑茶杯"},
        {"id": "3", "evidence_id": "p-3", "name": "苏博冰箱贴桌面摆件"},
        {"id": "4", "evidence_id": "p-4", "name": "神秘文创礼盒"},
    ]
    original = deepcopy(products)
    result = discover_product_forms(products, ["冰箱贴", "摆件"])
    assert set(result["suggested_categories"]) == {"小夜灯", "茶杯"}
    assert result["summary"]["unique_count"] == 2
    assert result["summary"]["ambiguous_count"] == 1
    assert result["summary"]["unclassified_count"] == 1
    assert result["records"][0]["matches"][0]["evidence_spans"] == ["小夜灯", "书灯"]
    assert products == original


def test_specific_phrase_does_not_double_classify_contained_alias():
    assert [r["category"] for r in form_evidence({"name": "博物馆毛绒公仔"})] == ["毛绒玩偶"]


def reviewed(name="博物馆冰箱贴桌面摆件", **changes):
    value = {"id": "1", "evidence_id": "p-1", "name": name, "category": None,
             "source_category": "文物文创", "original_category": None,
             "keep": True, "relevant": True, "analysis_method": "llm_product_semantic_cleaning",
             "suggested_category": "冰箱贴", "category_corrected": "冰箱贴",
             "category_correction_applied": False, "attribute_consistency": "consistent"}
    value.update(changes)
    return value


def test_adoption_requires_successful_review_and_literal_evidence():
    source = {"rows": [reviewed(), reviewed("文创礼盒", id="2"), reviewed(id="3", relevant=None),
                       reviewed(id="4", attribute_consistency="conflicting"),
                       reviewed(id="5", category="摆件")]}
    before = deepcopy(source)
    result = apply_reviewed_product_categories(source, {"categories": ["冰箱贴", "摆件"]})
    assert result["category_application"]["applied_count"] == 1
    assert result["rows"][0]["category"] == "冰箱贴"
    assert result["rows"][0]["source_category"] == "文物文创"
    assert result["rows"][0]["original_category"] is None
    assert result["rows"][0]["category_correction_applied"] is True
    assert [r["category_application_audit"]["status"] for r in result["rows"]] == [
        "applied", "no_literal_product_form_evidence", "not_successfully_reviewed",
        "attribute_conflict", "existing_assignment_conflict"]
    assert source == before
    assert apply_reviewed_product_categories(result, {"categories": ["冰箱贴", "摆件"]}) == result


def test_selected_scope_cannot_be_widened_by_reviewed_suggestion():
    result = apply_reviewed_product_categories({"rows": [reviewed()]},
                                               {"categories": ["冰箱贴", "摆件"], "selected": "摆件"})
    assert result["rows"][0]["category"] is None
    assert result["rows"][0]["category_application_audit"]["status"] == "missing_or_disallowed_suggestion"

