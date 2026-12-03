"""Bounded canvas-bag title evidence is shared by discovery and classification."""
from copy import deepcopy

import pytest

from mvp.pipeline.product_taxonomy import apply_reviewed_product_categories, discover_product_forms, form_evidence
from mvp.pipeline.taxonomy import canvas_bag_evidence, classify_bundle


@pytest.mark.parametrize("title,span", [
    ("陕西历史博物馆 守护牛尊 帆布单肩包女西安文创", "帆布单肩包"),
    ("敦煌博物馆九色鹿帆布流苏袋包国风礼物", "帆布流苏袋包"),
    ("敦煌博物馆便当帆布收纳包饭盒包", "帆布收纳包"),
    ("故宫帆布环保手提袋", "帆布环保手提袋"),
    ("博物馆帆布 单肩包", "帆布 单肩包"),
    ("博物馆帆布环保便携手提袋", "帆布环保便携手提袋"),
    ("博物馆帆布包", "帆布包"), ("博物馆帆布袋", "帆布袋"),
])
def test_bounded_title_modifier_spans_are_real_source_evidence(title, span):
    assert span in canvas_bag_evidence(title)
    evidence = form_evidence({"name": title}, ["帆布包"])
    assert evidence == [{"category": "帆布包", "source_field": "name_or_title", "evidence_spans": [span]}]
    bundle = {"products": [{"id": "p1", "name": title, "category": "文物文创"}], "comments": [], "videos": []}
    result = classify_bundle(bundle, {"category": "文物文创", "categories": ["帆布包"]})
    assert result["products"][0]["category"] == "帆布包"
    assert bundle["products"][0]["category"] == "文物文创"


@pytest.mark.parametrize("title", [
    "故宫非帆布单肩包", "故宫不是帆布单肩包", "博物馆并非纯帆布手提袋", "仿帆布流苏袋",
    "不含帆布单肩包", "不是帆布包", "非帆布托特包", "不要帆布收纳包",
    "故宫杜邦纸帆布手提袋", "故宫帆布手提杜邦纸袋", "博物馆针织帆布包", "博物馆针织托特包",
    "博物馆绒布帆布单肩包", "博物馆尼龙帆布袋", "博物馆涤纶帆布包",
    "湖南省博物馆针织包", "辽宁省博物馆水桶包", "故宫文创手提袋礼品袋", "中国国家博物馆杜邦纸包",
    "故宫帆布风格单肩包", "帆布" + "修饰" * 20 + "包", "帆布环保便携通勤大容量单肩包",
])
def test_negated_conflicting_generic_or_unbounded_titles_are_not_canvas_evidence(title):
    assert canvas_bag_evidence(title) == []
    assert form_evidence({"name": title}, ["帆布包"]) == []
    # A historical label cannot defeat an explicit source-evidence safeguard.
    result = classify_bundle({"products": [{"id": "p", "name": title, "category": "帆布包"}], "comments": [], "videos": []}, {"categories": ["帆布包"]})
    assert result["products"][0]["category"] is None


def test_discovery_preserves_distinct_forms_and_real_ambiguity():
    result = discover_product_forms([
        {"id": "1", "name": "故宫帆布单肩包"},
        {"id": "2", "name": "博物馆帆布收纳包和钥匙扣"},
        {"id": "3", "name": "博物馆针织包"},
    ], ["帆布包", "钥匙扣"])
    assert [row["status"] for row in result["records"]] == ["unique", "ambiguous", "unclassified"]
    assert result["categories"] == ["帆布包", "钥匙扣"]


def reviewed(title, **changes):
    return {"id": "p", "evidence_id": "p1", "name": title, "category": None,
            "keep": True, "relevant": True, "analysis_method": "llm_product_semantic_cleaning",
            "suggested_category": "帆布包", "attribute_consistency": "consistent", **changes}


@pytest.mark.parametrize("title", ["敦煌博物馆九色鹿帆布流苏袋包", "陕西历史博物馆守护牛尊帆布单肩包"])
def test_successful_reviewed_suggestion_can_use_bounded_source_span(title):
    source = {"rows": [reviewed(title)], "summary": {}}
    before = deepcopy(source)
    result = apply_reviewed_product_categories(source, {"categories": ["帆布包"]})
    assert result["category_application"]["applied_count"] == 1
    assert result["rows"][0]["category"] == "帆布包"
    assert result["rows"][0]["category_application_audit"]["evidence"]["evidence_spans"][0] in title
    assert source == before
    assert apply_reviewed_product_categories(result, {"categories": ["帆布包"]}) == result


def test_new_form_evidence_cannot_bypass_review_conflict_or_selected_scope():
    conflict = apply_reviewed_product_categories({"rows": [reviewed("博物馆帆布单肩包", attribute_consistency="conflicting")]}, {"categories": ["帆布包"]})
    assert conflict["rows"][0]["category"] is None
    assert conflict["rows"][0]["category_application_audit"]["status"] == "attribute_conflict"
    selected = apply_reviewed_product_categories({"rows": [reviewed("博物馆帆布单肩包")]}, {"categories": ["帆布包", "毛绒玩偶"], "selected": "毛绒玩偶"})
    assert selected["rows"][0]["category"] is None
    assert selected["rows"][0]["category_application_audit"]["status"] == "missing_or_disallowed_suggestion"
