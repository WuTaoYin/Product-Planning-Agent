"""Synthetic, offline regression checks for Wave 2 evidence accounting.

These are software contract tests, not empirical validation of demand weights.
"""
from copy import deepcopy

import pytest

from mvp.pipeline import analysis
from mvp.services import llm_client
from _feedback_audit_fixture import reviewed_row


CATEGORY = "帆布包"
PAIN = "掉色"


@pytest.fixture(autouse=True)
def prohibit_model_calls(monkeypatch):
    def unexpected_call(*args, **kwargs):
        raise AssertionError("Offline evidence regression must not call an LLM")

    monkeypatch.setattr(llm_client, "chat_json", unexpected_call)
    monkeypatch.setattr(llm_client, "check_configured", unexpected_call)


def parent(raw_id, platform="bilibili"):
    return {"id": raw_id, "evidence_id": f"v:{platform}:{raw_id}",
            "platform": platform, "category": CATEGORY,
            "title": "合成帆布包展示文案", "synthetic": True,
            "context_relevance": "direct",
            "analysis_method": "synthetic_fixture"}


def feedback(key, source, *, pain=True, severity=3, **extra):
    return reviewed_row({"id": key, "evidence_id": f"c:{key}",
            "category": CATEGORY, "platform": source["platform"],
            "product_id": source["id"],
            "parent_evidence_id": source["evidence_id"],
            "text": "合成样本：使用后掉色" if pain else "合成样本：展示清楚",
            "synthetic": True, "keep": True,
            "analysis_method": "llm_semantic_cleaning",
            "context_relevance": "direct",
            "pain_points": [PAIN] if pain else [], "severity": severity, **extra})


def bundle(videos, comments):
    return {"products": [{"id": "sku-1", "evidence_id": "p:sku-1",
                          "category": CATEGORY, "name": "合成帆布包",
                          "platform": "jd", "price": 29.0, "sales": 100,
                          "sales_window": "30d", "synthetic": True,
                          "context_relevance": "direct",
                          "analysis_method": "synthetic_fixture"}],
            "videos": videos, "comments": comments, "survey": {}}


def analyze(data):
    return analysis.analyze_wave2(
        data, {"categories": [CATEGORY]}, CATEGORY, use_llm=False)


@pytest.mark.parametrize("repetitions", [1, 3, 8])
def test_same_parent_repetition_does_not_increase_content_frequency(repetitions):
    first, second = parent("one"), parent("two")
    comments = [feedback(f"pain-{i}", first) for i in range(repetitions)]
    comments.append(feedback("neutral", second, pain=False))
    result = analyze(bundle([first, second], comments))
    pain = result["pain_ranking"][0]

    assert pain["comment_count"] == repetitions
    assert pain["comment_denominator"] == repetitions + 1
    assert pain["content_count"] == 1
    assert pain["content_denominator"] == 2
    assert pain["share"] == .5
    assert pain["frequency_by_content_percent"] == 50
    assert result["comment_scope_audit"]["eligible_parent_content_count"] == 2


def test_same_raw_id_on_different_platforms_is_not_collapsed():
    first, second = parent("same", "bilibili"), parent("same", "xiaohongshu")
    result = analyze(bundle([first, second], [feedback("one", first), feedback("two", second)]))
    pain = result["pain_ranking"][0]

    assert pain["content_count"] == pain["content_denominator"] == 2
    assert pain["parent_content_ids"] == ["bilibili|same", "xiaohongshu|same"]
    assert {row["platform"] for row in pain["frequency_by_platform"]} == {"bilibili", "xiaohongshu"}
    assert pain["source_replication"]["status"] == "multi_platform_observation_independence_unverified"
    assert pain["source_replication"]["cross_platform_reproduced"] is None


def test_aliases_of_the_same_parent_do_not_create_extra_content():
    source = parent("one")
    by_evidence = feedback("evidence", source)
    by_raw = feedback("raw", source)
    by_raw.pop("parent_evidence_id")
    result = analyze(bundle([source], [by_evidence, by_raw]))
    pain = result["pain_ranking"][0]

    assert pain["comment_count"] == 2
    assert pain["content_count"] == pain["content_denominator"] == 1
    assert pain["parent_content_ids"] == ["bilibili|one"]


@pytest.mark.parametrize("platform_alias", ["B站", "哔哩哔哩", "BILIBILI", " bilibili "])
def test_platform_aliases_and_case_do_not_create_fake_distinct_sources(platform_alias):
    first, alias = parent("same", "bilibili"), parent("same", platform_alias)
    comments = [feedback("canonical", first), feedback("alias", alias)]
    result = analyze(bundle([first, alias], comments))
    pain = result["pain_ranking"][0]

    assert pain["comment_count"] == 2
    assert pain["content_count"] == pain["content_denominator"] == 1
    assert pain["parent_content_ids"] == ["bilibili|same"]
    assert pain["platforms"] == ["bilibili"]
    assert pain["source_replication"]["status"] == "single_source_observation"
    assert pain["source_replication"]["platform_count"] == 1
    assert pain["source_replication"]["cross_platform_reproduced"] is False
    assert result["comment_scope_audit"]["eligible_platforms"] == ["bilibili"]


@pytest.mark.parametrize("native_field", ["video_id", "post_id", "raw.bvid"])
def test_reimported_native_content_is_not_split_by_import_or_evidence_id(native_field):
    native_id = "BV-synthetic-native-one"
    first, second = parent("import-one"), parent("import-two")
    for source in (first, second):
        if native_field == "raw.bvid":
            source["raw"] = {"bvid": native_id}
        else:
            source[native_field] = native_id
    result = analyze(bundle([first, second], [feedback("first-import", first),
                                             feedback("second-import", second)]))
    pain = result["pain_ranking"][0]

    assert first["evidence_id"] != second["evidence_id"]
    assert first["id"] != second["id"]
    assert pain["comment_count"] == 2
    assert pain["content_count"] == pain["content_denominator"] == 1
    assert pain["parent_content_ids"] == [f"bilibili|{native_id}"]


def test_single_platform_cannot_become_validated_cross_platform_score_or_rank():
    first, second = parent("one"), parent("two")
    result = analyze(bundle([first, second], [feedback("one", first), feedback("two", second)]))
    pain = result["pain_ranking"][0]

    assert pain["metrics"]["cross_platform"] is None
    assert pain["score"] is None and pain["rank"] is None
    assert pain["ranking_status"] == "descriptive_only_unvalidated_weights"
    assert pain["source_replication"]["status"] == "single_source_observation"
    assert pain["source_replication"]["cross_platform_reproduced"] is False
    assert result["pain_scoring_status"] == "not_scored_unvalidated_weights"
    assert result["weight_status"]["pain"] == "legacy_heuristic_not_applied_without_validation"


def test_excluded_scope_and_nonexistent_context_parent_cannot_support_concept():
    source = parent("one")
    valid = feedback("valid", source)
    contextual = feedback("contextual-valid", source, context_relevance="contextual",
                          parent_product_relevance="selected_product", parent_quote=source["title"])
    excluded = [
        feedback("off-topic", source, context_relevance="off_topic"),
        feedback("uncertain", source, context_relevance="uncertain"),
        feedback("other-product", source, context_relevance="contextual",
                 parent_product_relevance="other_product", parent_quote=source["title"]),
        feedback("missing-parent", source, context_relevance="contextual",
                 parent_evidence_id="v:nonexistent", parent_product_relevance="selected_product",
                 parent_quote=source["title"]),
    ]
    result = analyze(bundle([source], [valid, contextual, *excluded]))
    excluded_ids = {row["evidence_id"] for row in excluded}
    expected_ids = {valid["evidence_id"], contextual["evidence_id"]}

    assert set(result["pain_ranking"][0]["evidence_ids"]) == expected_ids
    assert set(result["concept"]["evidence_ids"]) == {"p:sku-1", *expected_ids}
    assert excluded_ids.isdisjoint(result["evidence"])
    for requirement in result["concept"]["requirements"]:
        assert set(requirement["evidence_ids"]) == expected_ids
    assert result["comment_scope_audit"]["excluded_comment_counts"] == {
        "off_topic": 1, "uncertain": 1, "contextual_parent_unverified": 1,
        "contextual_parent_not_in_input": 1}


@pytest.mark.parametrize("quote", ["伪造的父文案摘录", "仅部分匹配：帆布包"])
def test_contextual_quote_must_be_verbatim_text_from_parent_content(quote):
    source = parent("one")
    contextual = feedback("fabricated-quote", source, context_relevance="contextual",
                          parent_product_relevance="selected_product", parent_quote=quote)
    result = analyze(bundle([source], [contextual]))

    assert result["pain_ranking"] == []
    assert contextual["evidence_id"] not in result["concept"]["evidence_ids"]
    assert result["comment_scope_audit"]["eligible_comment_count"] == 0


@pytest.mark.parametrize("parent_status", [{"keep": False}, {"relevant": False}])
def test_contextual_feedback_cannot_use_parent_explicitly_excluded_from_scope(parent_status):
    source = {**parent("one"), **parent_status}
    contextual = feedback("excluded-parent", source, context_relevance="contextual",
                          parent_product_relevance="selected_product", parent_quote=source["title"])
    result = analyze(bundle([source], [contextual]))

    assert result["pain_ranking"] == []
    assert contextual["evidence_id"] not in result["concept"]["evidence_ids"]
    assert result["comment_scope_audit"]["eligible_comment_count"] == 0


@pytest.mark.parametrize("severities", [(1, 4), (2, 3)])
@pytest.mark.parametrize("same_parent", [True, False])
def test_even_ordinal_severity_reports_observed_median_interval(severities, same_parent):
    first = parent("one")
    second = first if same_parent else parent("two")
    videos = [first] if same_parent else [first, second]
    result = analyze(bundle(videos, [feedback("low", first, severity=severities[0]),
                                     feedback("high", second, severity=severities[1])]))
    pain = result["pain_ranking"][0]

    assert pain["severity_median"] is None
    assert pain["severity_median_interval"] == list(severities)
    assert pain["metrics"]["severity"] is None
    assert pain["severity_content_count"] == (1 if same_parent else 2)
    assert pain["severity_comment_distribution"][str(severities[0])] == 1
    assert pain["severity_comment_distribution"][str(severities[1])] == 1
    assert "2.5" not in pain["severity_content_median_distribution"]


@pytest.mark.parametrize("platform", [None, "", "unknown", "unspecified"])
def test_unknown_platform_is_not_a_valid_parent_content(platform):
    source = parent("one")
    invalid = feedback("invalid-platform", source, platform=platform)
    result = analyze(bundle([source], [invalid]))

    assert result["pain_ranking"] == []
    assert result["comment_scope_audit"]["eligible_parent_content_count"] == 0
    assert result["comment_scope_audit"]["excluded_comment_counts"] == {"parent_content_id_missing": 1}
    assert invalid["evidence_id"] not in result["concept"]["evidence_ids"]


@pytest.mark.parametrize("parent_id", [None, "", "unknown", "unspecified", "null", "None"])
def test_missing_or_unknown_parent_id_cannot_become_valid_content(parent_id):
    source = parent("one")
    invalid = feedback("invalid-parent", source, parent_evidence_id=parent_id, product_id=parent_id)
    result = analyze(bundle([source], [invalid]))

    assert result["pain_ranking"] == []
    assert result["comment_scope_audit"]["eligible_parent_content_count"] == 0
    assert result["comment_scope_audit"]["excluded_comment_counts"] == {"parent_content_id_missing": 1}
    assert invalid["evidence_id"] not in result["concept"]["evidence_ids"]


def test_unreviewed_rule_based_fixture_cannot_become_real_product_evidence():
    source = parent("one")
    unreviewed = feedback("unreviewed", source, analysis_method="rule_based_backtest", context_relevance=None)
    result = analyze(bundle([source], [unreviewed]))

    assert result["pain_ranking"] == []
    assert result["comment_scope_audit"]["excluded_comment_counts"] == {
        "backtest_fixture_without_context_review": 1}
    assert unreviewed["evidence_id"] not in result["concept"]["evidence_ids"]
    assert result["synthetic"] is True
    assert result["usable_as_real_finding"] is False


def test_rule_based_comment_on_real_inputs_cannot_be_promoted_to_reviewed_pain():
    source = {**parent("one"), "synthetic": False}
    product_row = {"id": "sku-1", "evidence_id": "p:sku-1", "category": CATEGORY,
                   "name": "现场产品样本", "platform": "jd", "price": 29.0,
                   "sales": 100, "sales_window": "30d", "synthetic": False,
                   "context_relevance": "direct", "analysis_method": "observed_data"}
    rule_row = feedback("rule-real", source, analysis_method="rule_based_backtest",
                        context_relevance="direct", synthetic=False)
    result = analysis.analyze_wave2(
        {"products": [product_row], "videos": [source], "comments": [rule_row], "survey": {}},
        {"categories": [CATEGORY]}, CATEGORY, use_llm=False)

    assert result["pain_ranking"] == []
    assert rule_row["evidence_id"] not in result["concept"]["evidence_ids"]
    assert result["comment_scope_audit"]["eligible_comment_count"] == 0


def test_analysis_does_not_mutate_input_evidence():
    source = parent("one")
    data = bundle([source], [feedback("valid", source),
                             feedback("excluded", source, context_relevance="off_topic")])
    before = deepcopy(data)

    result = analyze(data)

    assert data == before
    assert "parent_content_id" not in data["comments"][0]
    assert result["pain_ranking"][0]["parent_content_ids"] == ["bilibili|one"]
