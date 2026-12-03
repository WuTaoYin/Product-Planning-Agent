"""Offline regressions for research plans, selection streams and wave identity."""
from copy import deepcopy
import json

import pytest

from mvp.pipeline import sampling


def comment(text="磁力不足", parent="123", platform="jd", **extra):
    return {"evidence_id": "old-import", "platform": platform, "product_id": parent,
            "text": text, "source_id": "s1", **extra}


def bundle(*rows, **extra):
    return {"comments": list(rows), "products": [], "videos": [], "sources": [], **extra}


def test_new_policy_explicit_activation_and_version():
    assert not sampling.enabled({})
    assert sampling.enabled({"sampling_policy": sampling.POLICY_VERSION})
    assert sampling.policy_info()["weights"] is None


def test_default_plan_preserves_all_keywords_and_rotates_intents_in_first_checkpoint():
    words = [f"机构{i} 博物馆文创" for i in range(70)]
    plan = sampling.build_plan("文物文创", {"keywords": words, "categories": ["冰箱贴", "书签"]})
    assert len(plan["entries"]) > 70
    assert [x["keyword"] for x in plan["entries"][:70]] == words
    assert len(plan["active_entries"]) == 30 and plan["pending_entries"]
    assert plan["keyword_checkpoint"] == plan["keyword_batch_limit"] == 30
    assert plan["item_checkpoint"] == plan["comment_checkpoint"] == 30
    assert {e["keyword"] for e in plan["active_entries"] + plan["pending_entries"]} == {e["keyword"] for e in plan["entries"]}
    assert len({e["intent"] for e in plan["active_entries"]}) >= 25
    assert [e["intent"] for e in plan["active_entries"][:3]] == ["existing_keyword", "domain", "product_form"]
    assert plan["keyword_coverage"]["active_distinct_keyword_count"] == 30
    assert plan["keyword_coverage"]["semantic_distinctiveness_verified"] is False
    assert plan["global_count_cap"] is None and plan["no_global_count_cap"]
    assert all(x["sampling_stream"] == "general" for x in plan["active_entries"])
    assert plan["diagnostic_suggestions"] and not plan["diagnostic_suggestions_executed"]


def test_small_plan_reports_shortfall_instead_of_padding_synonyms():
    plan = sampling.build_plan("文创", {}, settings={"max_keywords": 35})
    assert len(plan["entries"]) < 35
    assert plan["active_entries"] and not plan["pending_entries"]
    assert plan["keyword_coverage"]["distinct_keyword_shortfall"] == 35 - len(plan["active_entries"])
    assert plan["keyword_coverage"]["status"] == "keyword_count_shortfall"
    assert plan["candidate_ranges"] == {"keywords_per_platform": [20, 30],
                                         "items_per_keyword": [20, 40], "comments_per_item": [20, 40]}
    generated = [e for e in plan["entries"] if e["origin"] == "generated_hypothesis"]
    assert generated and all(e["hypothesis_only"] for e in generated)
    assert all(e["semantic_distinctiveness_verified"] is False for e in plan["entries"])
    boundary = plan["cross_platform_stage_dependency"]
    assert boundary["status"] == "research_design_only"
    assert boundary["ecommerce_candidate_review_to_social_query_handoff_implemented"] is False


def test_wave_defaults_generate_about_thirty_queries_for_both_waves():
    wave1 = sampling.build_plan("文创", {})
    wave2 = sampling.build_plan("文创", {}, selected="书签")
    for plan in (wave1, wave2):
        assert plan["keyword_checkpoint"] == 30
        assert len(plan["active_entries"]) == 30
        assert len({row["keyword"] for row in plan["active_entries"]}) == 30
        assert plan["item_checkpoint"] == plan["comment_checkpoint"] == 30
    assert len({row["intent"] for row in wave1["active_entries"]}) >= 25
    assert len({row["intent"] for row in wave2["active_entries"]}) >= 25


def test_legacy_v1_hash_resumes_with_its_saved_checkpoint_defaults():
    legacy_hash = "f21d84ec39519c0a88820d090879cafe0c2f1ae57d581f99aaca2a6c0c021cbc"
    settings = {"sampling_policy": "adaptive_evidence_v1", "sampling_config_sha256": legacy_hash}
    plan = sampling.build_plan("文创", {}, settings=settings)
    assert sampling.enabled(settings)
    assert plan["version"] == "adaptive_evidence_v1"
    assert plan["config_sha256"] == legacy_hash
    assert plan["comment_checkpoint"] == 20
    assert plan["checkpoints"] == [20, 50, 100, 200]
    assert len([row for row in plan["entries"] if row["origin"] == "generated_hypothesis"]) == 5


def test_explicit_operation_batch_keeps_pending_plan_and_comment_override():
    plan = sampling.build_plan("文创", {"keywords": ["文创 冰箱贴", "文创 书签"]},
                               settings={"max_keywords": 1, "items_per_keyword": 40, "comments_per_item": 5000})
    assert len(plan["active_entries"]) == 1 and plan["pending_entries"]
    assert plan["comment_checkpoint"] == 5000 and plan["no_global_count_cap"]
    assert plan["item_checkpoint"] == 40


def test_confirmed_collection_keywords_are_the_exact_wave_queries():
    keywords = ["三星堆青铜面具冰箱贴挂件", "博物馆文创 冰箱贴", "三星堆青铜面具冰箱贴挂件"]
    for selected in (None, "冰箱贴"):
        plan = sampling.build_plan("文物文创", {"keywords": ["旧的自动关键词"]}, selected=selected,
                                   settings={"collection_keywords": keywords, "max_keywords": 3})
        assert [entry["keyword"] for entry in plan["active_entries"]] == keywords[:2]
        assert [entry["origin"] for entry in plan["active_entries"]] == ["user_confirmed"] * 2
        assert plan["pending_entries"] == []


def test_explicit_unbounded_operation_retains_all_entries():
    plan = sampling.build_plan("文创", {"keywords": [f"文创 机构{i}" for i in range(70)]},
                               settings={"max_keywords": None})
    assert plan["active_entries"] == plan["entries"] and not plan["pending_entries"]
    assert plan["keyword_batch_limit"] is None


def test_wave_two_queries_are_scoped_to_selected_candidate():
    plan = sampling.build_plan("文物文创", {"keywords": ["故宫博物院 文创", "文物文创 帆布包"],
                              "categories": ["帆布包", "冰箱贴"]}, selected="冰箱贴")
    assert plan["wave"] == 2
    assert all("冰箱贴" in x["keyword"] and "帆布包" not in x["keyword"] for x in plan["entries"])
    assert all(any(d in x["keyword"] for d in ("文物", "博物馆", "博物院")) for x in plan["entries"])
    intents = {e["intent"] for e in plan["entries"]}
    first_wave_intents = {e["intent"] for e in sampling.build_plan("文物文创", {})["entries"]}
    assert {"specification", "material", "direct_competitor", "durability"} <= intents
    assert {"audience_context", "purchase_motive", "category_comparison"} <= first_wave_intents
    assert "specification" not in first_wave_intents and "category_comparison" not in intents
    assert any("损坏" in query for query in plan["diagnostic_suggestions"])
    assert not plan["diagnostic_suggestions_executed"]


def test_new_general_intents_are_classified_without_overriding_diagnostic_or_unknown():
    for selected in (None, "冰箱贴"):
        for entry in sampling.build_plan("文创", {}, selected=selected)["entries"]:
            assert sampling.classify_stream(comment(query_intent=entry["intent"])) == "general"
            assert sampling.classify_stream(comment(query_intent=entry["intent"], rating_filter="差评")) == "diagnostic"
            assert sampling.classify_stream(comment(query_intent=entry["intent"], sampling_parent_bound=False)) == "unspecified"


def test_explicit_diagnostic_query_stays_separate_even_same_query_text():
    plan = sampling.build_plan("文创", {"keywords": ["文创 冰箱贴"]},
                               settings={"diagnostic_keywords": ["文创 冰箱贴", "不好用"]})
    entries = [e for e in plan["entries"] if e["keyword"] == "文创 冰箱贴"]
    assert {e["sampling_stream"] for e in entries} == {"general", "diagnostic"}
    assert sum(e["sampling_stream"] == "diagnostic" for e in plan["active_entries"]) == 2


@pytest.mark.parametrize("settings", [{"max_keywords": 0}, {"max_keywords": True},
                                      {"comments_per_item": False}, {"diagnostic_keywords": "差评"},
                                      {"items_per_keyword": 0}, {"items_per_keyword": True},
                                      {"items_per_keyword": 41}])
def test_invalid_plan_settings_are_rejected(settings):
    with pytest.raises(ValueError):
        sampling.build_plan("文创", {}, settings=settings)


def test_low_rating_or_negative_text_cannot_reconstruct_acquisition_stream():
    assert sampling.classify_stream(comment(rating=1, text="非常差，不好用")) == "unspecified"
    assert sampling.classify_stream(comment(sampling_stream="general", rating=1)) == "general"
    assert sampling.classify_stream(comment(rating_filter="1-2星")) == "diagnostic"
    assert sampling.classify_stream(comment(query_intent="follow_up")) == "diagnostic"


def test_source_targeting_wins_over_row_general_and_annotation_is_copy():
    data = bundle(comment(sampling_stream="general"), sources=[{"source_id": "s1", "sampling_stream": "diagnostic", "rating_filter": "差评"}])
    before = deepcopy(data)
    annotated = sampling.annotate_streams(data)
    assert data == before
    assert annotated["comments"][0]["sampling_stream"] == "diagnostic"
    assert annotated["comments"][0]["rating_filter"] == "差评"


@pytest.mark.parametrize("metadata", [
    {"sampling_stream": "mixed"},
    {"sampling_streams": ["general", "diagnostic"]},
    {"query_provenance": [{"sampling_stream": "general"}, {"sampling_stream": "diagnostic"}]},
])
def test_mixed_acquisition_cannot_be_laundered_into_a_general_denominator(metadata):
    data = bundle(comment(**metadata), sources=[{"source_id": "s1", "sampling_stream": "general"}])
    result = sampling.annotate_streams(data)
    assert result["comments"][0]["sampling_stream"] == "unspecified"
    if "sampling_streams" in metadata:
        assert result["comments"][0]["sampling_streams"] == ["general", "diagnostic"]


def test_same_text_new_import_ids_and_collection_dates_are_reused():
    old = bundle(comment(original_text_raw=" 磁力\n不足 ", collected_at="2026-01-01"))
    new = bundle(comment(original_text_raw="磁力 不足", evidence_id="new-id", collected_at="2026-11-10"))
    previous = sampling.wave_fingerprints(old)
    result = sampling.compare_waves(new, previous)
    assert result["status"] == "all_observed_comments_reused"
    assert result["overlap"] == 1 and result["new_parent"] == 0
    assert result["independent_validation_passed"] is False
    assert "磁力" not in json.dumps(previous, ensure_ascii=False)


def test_platforms_and_native_parent_identity_keep_observations_distinct():
    previous = sampling.wave_fingerprints(bundle(comment()))
    result = sampling.compare_waves(bundle(comment(platform="taobao"), comment(parent="456")), previous)
    assert result["new_parent"] == 2 and result["new_parent_count"] == 2 and result["overlap"] == 0


def test_verified_domain_keeps_ambiguous_platform_alias_from_becoming_novel():
    url = "https://detail.tmall.com/item.htm?id=123"
    old = bundle(comment(platform="淘宝天猫", source_url=url))
    new = bundle(comment(platform="tmall", source_url=url))
    result = sampling.compare_waves(new, sampling.wave_fingerprints(old))
    assert result["overlap"] == 1 and result["new_parent"] == 0
    assert sampling.sampling_assessment(old)["strata"][0]["platform"] == "tmall"
    unknown = sampling.wave_fingerprints(bundle(comment(platform="淘宝天猫")))
    assert unknown["unknown_comment_observation_count"] == 1


def test_new_text_on_existing_parent_is_not_a_new_parent():
    previous = sampling.wave_fingerprints(bundle(comment(native_comment_id="c1")))
    result = sampling.compare_waves(bundle(comment(text="更新后的原文", native_comment_id="c1")), previous)
    assert result["new_same_parent"] == 1 and result["new_parent"] == 0
    assert result["changed_text_same_native_comment"] == 1
    assert result["independent_validation_status"] == "pending"


def test_missing_identity_or_text_is_unknown_not_new_independent_evidence():
    data = bundle(comment(parent=""), comment(text=""), comment(platform="unknown"))
    result = sampling.compare_waves(data, sampling.wave_fingerprints(bundle(comment())))
    assert result["unknown"] == 3 and result["current_unique_comments"] == 0
    assert result["new_parent"] == 0 and result["status"] == "no_comparable_comments"


def test_evidence_parent_alias_requires_native_binding_and_platform_normalizes():
    data = bundle({"platform": "京东", "parent_evidence_id": "e:p", "text": "磁力不足"},
                  products=[{"platform": "jd", "id": "import-row", "evidence_id": "e:p", "sku": "123"}])
    baseline = sampling.wave_fingerprints(bundle(comment()))
    assert sampling.compare_waves(data, baseline)["overlap"] == 1
    data["products"][0].pop("sku")
    assert sampling.wave_fingerprints(data)["unknown_comment_observation_count"] == 1


def test_url_binding_is_domain_checked():
    good = comment(parent="", source_url="https://item.jd.com/123.html?tracking=1")
    bad = comment(parent="", source_url="https://evil.example/123.html")
    assert sampling.wave_fingerprints(bundle(good))["known_unique_comment_count"] == 1
    assert sampling.wave_fingerprints(bundle(bad))["unknown_comment_observation_count"] == 1


def test_ambiguous_parent_alias_is_not_treated_as_known_native_id():
    data = bundle({"platform": "jd", "parent_evidence_id": "same", "text": "x"},
                  products=[{"platform": "jd", "evidence_id": "same", "sku": "1"},
                            {"platform": "jd", "evidence_id": "same", "sku": "2"}])
    assert sampling.wave_fingerprints(data)["unknown_comment_observation_count"] == 1


def test_fingerprints_deduplicate_without_counting_evidence_ids_as_consumers():
    data = bundle(comment(), comment(evidence_id="other"))
    summary = sampling.wave_fingerprints(data)
    assert summary["raw_comment_count"] == 2 and summary["known_unique_comment_count"] == 1
    assert summary["duplicate_comment_observation_count"] == 1


def test_assessment_splits_platform_streams_and_keeps_pending_and_unknown():
    data = bundle(comment(sampling_stream="general", keep=True, analysis_method="llm_semantic_cleaning"),
                  comment(sampling_stream="diagnostic", keep=False),
                  comment(parent="", platform="douyin"))
    report = sampling.sampling_assessment(data)
    assert len(report["strata"]) == 3
    general = next(s for s in report["strata"] if s["sampling_stream"] == "general")
    diagnostic = next(s for s in report["strata"] if s["sampling_stream"] == "diagnostic")
    assert general["deduplicated_comment_count"] == 1 and general["reviewed_retained_count"] == 1
    assert diagnostic["excluded_count"] == 1
    assert report["cross_wave"]["status"] == "baseline_missing"
    assert report["population_saturation_established"] is False
    assert report["sample_size_optimum_validated"] is False
    assert any("未知流" in s for s in report["recommended_next_actions"])


def test_parent_depth_describes_deduplicated_breadth_and_never_claims_independent_sample_size():
    data = bundle(comment("甲", parent="1", sampling_stream="general"),
                  comment("甲", parent="1", sampling_stream="general"),
                  comment("乙", parent="1", sampling_stream="general"),
                  comment("丙", parent="2", sampling_stream="general"),
                  comment("未知", parent="", sampling_stream="general"),
                  comment("问题", parent="3", sampling_stream="diagnostic"))
    strata = sampling.sampling_assessment(data)["strata"]
    general = next(s for s in strata if s["sampling_stream"] == "general")
    assert general["parent_count"] == 2
    assert general["deduplicated_comment_count"] == 3
    assert general["duplicate_observation_count"] == general["unknown_identity_count"] == 1
    depth = general["parent_comment_depth"]
    assert (depth["minimum"], depth["median"], depth["maximum"]) == (1, 1.5, 2)
    assert depth["largest_parent_comment_share"] == 2 / 3
    assert depth["achieved_relevant_sample_size"] is None
    unknown = sampling.sampling_assessment(bundle(comment(parent="")))["strata"][0]["parent_comment_depth"]
    assert unknown["minimum"] is unknown["median"] is unknown["maximum"] is None


def test_assessment_retains_interrupted_platform_work_without_keyword_cap():
    plan = {"pending_entries": [], "platform_execution": {"douyin": {
        "pending_entries": [{"keyword": "文创 场景"}], "incomplete_queries": ["文创 体验"]}}}
    report = sampling.sampling_assessment(bundle(sources=[{"platform": "jd", "pending_parent_ids": ["123"]}]), plan)
    assert report["pending_keyword_count"] == 1
    assert report["platform_pending_work"]["douyin"]["incomplete_keywords"] == ["文创 体验"]
    assert report["platform_pending_work"]["jd"]["pending_parent_ids"] == ["123"]
    assert any("尚未执行" in item for item in report["recommended_next_actions"])


def test_successful_append_resolves_pending_work_without_rewriting_old_plan():
    plan = {"pending_entries": [{"keyword": "文创 场景"}], "platform_execution": {"douyin": {
        "pending_entries": [{"keyword": "文创 场景"}], "incomplete_queries": ["文创 体验"]}}}
    sources = [{"platform": "douyin", "pending_queries": ["文创 场景"],
                "query_states": [{"keyword": "文创 体验", "status": "blocked"}]},
               {"platform": "douyin", "query_states": [{"keyword": "文创 场景", "status": "success"},
                    {"keyword": "文创 体验", "status": "empty"}],
                "comment_batch_states": [{"parent_ids": ["v1"], "status": "partial"}]}]
    before = deepcopy(plan)
    report = sampling.sampling_assessment(bundle(sources=sources), plan)
    assert plan == before and report["pending_keyword_count"] == 0
    work = report["platform_pending_work"]["douyin"]
    assert work["pending_keywords"] == work["incomplete_keywords"] == []
    assert work["incomplete_parent_ids"] == ["v1"]
