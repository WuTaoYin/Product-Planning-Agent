"""Bound galaxy evidence regressions; synthetic data, no network/model calls."""
import copy
import json

import pytest

from mvp.pipeline import analysis
from mvp.pipeline.galaxy_evidence import pending_feedback, sales_distribution
from mvp.pipeline.run_voc import _record
from _feedback_audit_fixture import reviewed_row
from test_run_voc import registered, publish_evidence_v2, rewrite_bound_comment, rewrite_report, url


def product(key, platform="taobao", **changes):
    return {"id": key, "evidence_id": "product:" + key, "sku": key, "platform": platform,
        "name": "博物馆冰箱贴", "category": "冰箱贴", "keep": True, "sales": 900,
        "sales_raw": "900+人付款", "sales_unit": "people", "sales_metric": "purchasers_display",
        "sales_window": "unspecified", "sales_is_lower_bound": True,
        "source_url": "https://example.test/products/" + key,
        "collected_at": "2026-11-10T01:00:00+08:00", **changes}


def test_sales_keep_raw_bounds_platform_and_missing_values_without_summing():
    bundle = {"products": [product("a"), product("b", "tmall", sales=0, sales_raw="0人付款",
        sales_is_lower_bound=False), product("c", "jd", sales=None, sales_raw=None,
        sales_unit=None, sales_is_lower_bound=False)]}
    before = copy.deepcopy(bundle)
    result = sales_distribution(bundle, 1, None)
    assert bundle == before
    by_platform = {row["platform"]: row for row in result["platforms"]}
    assert by_platform["jd"]["missing_count"] == 1 and by_platform["jd"]["observed_count"] == 0
    assert by_platform["taobao"]["lower_bound_count"] == 1
    observations = {row["platform"]: row for row in result["products"]}
    assert observations["jd"]["sales_value"] is None and observations["jd"]["sales_status"] == "missing"
    assert observations["tmall"]["sales_value"] == 0
    assert observations["taobao"]["sales_raw"] == "900+人付款"
    assert observations["taobao"]["sales_is_lower_bound"] is True
    assert observations["taobao"]["sales_unit"] == "people"
    assert observations["taobao"]["sales_window"] == "unspecified"
    assert observations["taobao"]["source_url"] == bundle["products"][0]["source_url"]
    assert observations["taobao"]["collected_at"] == bundle["products"][0]["collected_at"]
    assert all("total_sales" not in row and "monthly_sales" not in row for row in result["platforms"])


def test_history_conflict_does_not_erase_bound_display_or_certify_an_aggregate():
    row = product("a", observations=[{"evidence_id": "old:a", "sales": 1200,
        "sales_raw": "1200+人付款", "sales_unit": "people", "sales_metric": "purchasers_display",
        "sales_window": "unspecified", "collected_at": "2026-11-09T01:00:00+08:00"}])
    result = sales_distribution({"products": [row]}, 1, None)["products"][0]
    assert result["sales_value"] == 900 and result["sales_raw"] == "900+人付款"
    assert result["comparison_status"] == "historical_measurement_conflicts"
    assert "sales" in result["measurement_conflicts"]
    assert result["sales_observations"][0]["sales_raw"] == "1200+人付款"
    assert result["observation_basis"] == "current_bound_product_row_display"


def test_conflicting_raw_and_numeric_in_same_observation_stays_unknown():
    result = sales_distribution({"products": [product("a", sales=999)]}, 1, None)["products"][0]
    assert result["sales_value"] is None and result["sales_status"] == "conflicting"
    assert result["sales_raw"] == "900+人付款"


def test_sales_bands_do_not_mix_different_units_or_periods_and_wave2_filters_category():
    bundle = {"products": [product("a"), product("b", sales=99, sales_raw="99件", sales_unit="units",
        sales_metric="units_sold_display", sales_window="30d", sales_is_lower_bound=False),
        product("c", category="书签")]}
    result = sales_distribution(bundle, 2, "冰箱贴")
    assert len(result["products"]) == 2
    platform = result["platforms"][0]
    assert platform["bands"] == [] and len(platform["strata"]) == 2
    assert platform["band_status"] == "mixed_display_metadata_use_strata"


def test_pending_projection_preserves_uncertain_scope_and_never_uses_a_fabricated_quote():
    row = {"id": "a", "evidence_id": "comment:a", "platform": "douyin", "product_id": "v1",
        "text": "这个结构让我困扰", "original_text": "这个结构让我困扰", "category": "冰箱贴",
        "keep": False, "context_relevance": "uncertain", "pain_points_proposed": ["结构困扰"],
        "pain_claim_audit": [{"evidence_id": "comment:a", "pain": "结构困扰", "decision": "supported",
            "publishable": True, "evidence_quote": "评论里没有这个句子"}]}
    result = pending_feedback({"comments": [row]}, 2, "冰箱贴", set(), _record)
    topic = result["pending_pain_points"][0]
    assert topic["ratio"] is None and topic["denominator"] is None
    assert topic["reviews"][0]["text"] == row["text"]
    assert topic["reviews"][0]["scope_status"] == "uncertain"
    assert topic["reviews"][0]["evidence_quote"] is None
    assert topic["reviews"][0]["usable_as_research_finding"] is False
    assert result["semantic_review"]["published_claim_count"] == 0


def test_run_pending_topic_is_visible_and_independent_expectation_survives(registered):
    client, state, root, _ = registered
    publish_evidence_v2(state, root, pending_review=True)
    def add_expectation(row):
        row.update(consumer_expectations=[{"dimension": "功能实用", "desired_outcome": "结构更好用",
            "kind": "explicit", "evidence_quote": "这个结构让我困扰"}], consumer_expectation_audit_status="completed",
            consumer_expectation_audit=[{"desired_outcome": "结构更好用", "evidence_quote": "这个结构让我困扰",
                "audit_decision": "confirmed_expectation"}])
    rewrite_bound_comment(state, root, 2, add_expectation)
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    voc = response.json()["voc"]
    assert voc["review_count"] == 2
    assert "结构困扰" not in {topic["pain"] for topic in voc["core_pain_points"]}
    pending = next(topic for topic in voc["pending_pain_points"] if topic["pain"] == "结构困扰")
    assert pending["reviews"][0]["text"] == "这个结构让我困扰"
    assert pending["reviews"][0]["model_decision"] == "supported"
    assert pending["reviews"][0]["local_gate"]["status"] == "needs_review"
    requirement = next(topic for topic in voc["core_requirements"] if topic["category"] == "功能实用")
    assert requirement["count"] == 2 and requirement["denominator"] == 3
    assert "comment:neutral" in requirement["evidence_ids"]
    assert voc["semantic_review"]["pending_claim_count"] == 1


@pytest.mark.parametrize("legacy", [True, False])
def test_registered_mixed_claims_preserve_old_snapshot_or_use_explicit_new_policy(registered, monkeypatch, legacy):
    client, state, root, _ = registered
    publish_evidence_v2(state, root)
    def mixed(row):
        original = "这个玩偶开裂了，结构让我困扰"
        row.update(text=original, original_text=original, context_quote=original, pain_points=["耐用性", "结构困扰"])
        row.update(reviewed_row(row))
    rewrite_bound_comment(state, root, 2, mixed)
    snapshot = json.loads((root / "analysis_input_w2.json").read_text("utf-8"))
    original_reviewed = analysis._reviewed_pains
    if legacy:
        monkeypatch.setattr(analysis, "_reviewed_pains", lambda row, **_kwargs: original_reviewed(row, allow_mixed_review=False))
    result = analysis.analyze_wave2(snapshot["bundle"], snapshot["brief"], state["selected"],
        use_llm=False, evidence_only=True)
    monkeypatch.setattr(analysis, "_reviewed_pains", original_reviewed)
    if legacy:
        result.pop("pain_aggregation_policy", None)
    result.update(logic_version="evidence_v2.0", analysis_provider={"id": "evidence_v2",
        "input_snapshot_id": snapshot["input_snapshot_id"]})
    rewrite_report(state, root, "wave2", lambda report: report.update(payload=copy.deepcopy(result)))
    state["results"]["wave2"] = copy.deepcopy(result)
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    voc = response.json()["voc"]
    assert voc["review_count"] == (2 if legacy else 3)
    assert any(topic["pain"] == "结构困扰" for topic in voc["pending_pain_points"])
    if not legacy:
        assert any("comment:neutral" in topic["evidence_ids"] for topic in voc["core_pain_points"])
