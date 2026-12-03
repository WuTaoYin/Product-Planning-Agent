"""Offline contracts for the unscored evidence-first candidate panel."""
from copy import deepcopy

import pytest

from mvp.pipeline import evidence_analysis as evidence
from mvp.services import llm_client


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("Evidence review must remain offline")
    monkeypatch.setattr(llm_client, "chat_json", fail)
    monkeypatch.setattr(llm_client, "check_configured", fail)


def product(key, category="帆布包", **extra):
    return {"id": "import-" + key, "evidence_id": "p:" + key, "sku": key, "name": category,
            "category": category, "platform": "jd", "keep": True, "relevant": True,
            "price": 29, "sales": 100, "sales_unit": "units", "sales_window": "30d",
            "collected_at": "2026-10-01T00:00:00+08:00", **extra}


def analyze(products=None, comments=None, videos=None, survey=None, categories=None):
    return evidence.analyze_wave1({"products": products or [], "comments": comments or [],
                                   "videos": videos or [], "survey": survey or {}},
                                  {"category": "文创", "categories": categories or ["帆布包", "毛绒玩偶"]})


def test_brief_order_is_not_a_composite_rank_and_does_not_call_a_model():
    result = analyze([product("a", sales=1), product("b", "毛绒玩偶", sales=100000)])
    assert [r["category"] for r in result["ranking"]] == ["帆布包", "毛绒玩偶"]
    assert all(r["hot_score"] is None and r["potential_score"] is None and r["rank"] is None for r in result["ranking"])
    assert result["selection_policy"] == "evidence_candidate_review"
    assert result["recommendation"]["category"] is None
    assert result["recommendation"]["llm_status"] == "not_required"
    assert result["weights"] == {}
    assert result["signal_validation"]["empirical_weights"] is None
    assert result["signal_validation"]["predictive_backtest_completed"] is False


@pytest.mark.parametrize("changes,reason", [
    ({"sales_unit": None, "sales_metric": "unspecified_sales_metric"}, "sales_unit_unknown_or_not_sales"),
    ({"sales_window": "unspecified"}, "sales_window_unknown_or_cumulative"),
    ({"sales_window": "cumulative"}, "sales_window_unknown_or_cumulative"),
    ({"sales_window": "some reporting window"}, "sales_window_unknown_or_cumulative"),
    ({"sales_unit": "arbitrary unit"}, "sales_unit_unknown_or_not_sales"),
    ({"sales_is_lower_bound": True}, "display_lower_bound"),
    ({"sales_raw": "100+件"}, "display_lower_bound"),
    ({"collected_at": "unknown"}, "observation_time_unknown"),
])
def test_unknown_sales_are_preserved_but_not_mixed_into_comparable_strata(changes, reason):
    row = analyze([product("a", **changes)])["ranking"][0]
    assert row["sales_strata"] == []
    assert reason in row["unverified_sales_observations"][0]["reasons"]
    assert row["unverified_sales_observations"][0]["sales"] == 100
    assert row["eligible_for_selection"] is True
    assert row["gates"]["sales"]["status"] == "unknown"


def test_sales_units_platforms_windows_and_period_end_stay_separate():
    products = [product("a"), product("b", sales_unit="purchasers"), product("c", platform="taobao"),
                product("d", sales_window="7d"), product("e", collected_at="2026-10-02T00:00:00+08:00")]
    strata = analyze(products)["ranking"][0]["sales_strata"]
    assert len(strata) == 5
    assert all(r["product_count"] == 1 and r["median"] == 100 for r in strata)


def test_listing_prices_are_not_merged_across_platform_currency_or_observation_time():
    products = [product("a", currency="CNY"), product("b", platform="taobao", currency="CNY"),
                product("c", currency="USD"), product("d", currency="CNY", collected_at="2026-10-02T00:00:00+08:00")]
    assert len(analyze(products)["ranking"][0]["price_strata"]) == 4


def test_small_collected_sample_cannot_become_low_competition_bonus():
    result = analyze([product("a")] + [product(str(i), "毛绒玩偶") for i in range(10)])
    assert [r["raw_metrics"]["product_count"] for r in result["ranking"]] == [1, 10]
    for row in result["ranking"]:
        assert row["gates"]["competition"]["status"] == "unknown"
        assert row["potential_score"] is None
        assert "sample_supply_gap" not in row


def test_native_sku_dedup_keeps_every_import_reference():
    first = product("a", evidence_refs=["older:a"])
    second = {**first, "id": "other-import", "evidence_id": "p:other", "platform": "京东"}
    row = analyze([first, second])["ranking"][0]
    assert row["raw_metrics"]["product_count"] == 1
    assert set(row["evidence_ids"]) == {"p:a", "p:other", "older:a"}
    assert row["sales_strata"][0]["product_count"] == 1


def test_url_native_identity_beats_import_row_ids_and_tracking_parameters():
    first = product("a", sku=None, platform="淘宝天猫", source_url="https://detail.tmall.com/item.htm?id=123&x=1")
    second = product("b", sku=None, platform="tmall", source_url="https://detail.tmall.com/item.htm?id=123&x=2")
    row = analyze([first, second])["ranking"][0]
    assert row["raw_metrics"]["product_count"] == 1
    assert row["sales_strata"][0]["platform"] == "tmall"


def test_conflicting_duplicate_measurements_are_not_averaged_or_double_counted():
    row = analyze([product("a", price=20, sales=10), product("a", evidence_id="p:other", price=30, sales=20)])["ranking"][0]
    assert row["raw_metrics"]["product_count"] == 1
    assert row["price_strata"] == [] and row["sales_strata"] == []
    assert set(row["measurement_conflicts"][0]["fields"]) == {"price", "sales"}


def test_import_ids_without_native_identity_do_not_prove_duplicate_products():
    a, b = product("a", sku=None, id="123"), product("b", sku=None, id="123")
    result = analyze([a, b])
    assert result["ranking"][0]["raw_metrics"]["product_count"] == 2
    assert result["product_evidence_audit"]["identity_unverified_observation_count"] == 2


def test_conflicting_category_imports_are_retained_for_review_not_assigned_twice():
    result = analyze([product("a"), product("a", "毛绒玩偶", evidence_id="p:conflict")])
    assert all(not row["eligible_for_selection"] for row in result["ranking"])
    pending = result["product_evidence_audit"]["unassigned_product_evidence"]
    assert len(pending) == 1
    assert set(pending[0]["evidence_ids"]) == {"p:a", "p:conflict"}


def test_excluded_products_and_broad_category_are_not_selectable():
    result = analyze([product("a", keep=False), product("b", relevant=False), product("c", "文创")], categories=["帆布包", "文创"])
    assert all(r["eligible_for_selection"] is False for r in result["ranking"])
    assert result["ranking"][0]["evidence_ids"] == []


def parent():
    return {"id": "video-1", "evidence_id": "v:one", "platform": "bilibili", "category": "帆布包",
            "title": "博物馆文创帆布包展示", "keep": True}


def comment(key, **changes):
    return {"id": key, "evidence_id": "c:" + key, "platform": "bilibili", "category": "帆布包",
            "product_id": "video-1", "text": "合成测试：帆布包好看", "keep": True,
            "analysis_method": "llm_semantic_cleaning", "context_relevance": "direct", **changes}


def test_in_scope_contextual_is_supported_but_forged_or_unreviewed_feedback_is_not():
    source = parent()
    valid = comment("ok", context_relevance="contextual", parent_evidence_id="v:one",
                    parent_product_relevance="in_scope_product", parent_quote=source["title"])
    forged = {**valid, "id": "forged", "evidence_id": "c:forged", "parent_quote": "伪造的商品证据"}
    rows = [valid, forged, comment("uncertain", context_relevance="uncertain"),
            comment("rule", analysis_method="rule_based_backtest")]
    result = analyze([product("a")], rows, [source])
    row = result["ranking"][0]
    assert row["raw_metrics"]["comment_count"] == 1
    assert row["social_evidence"]["observed_parent_content_count"] == 1
    assert row["social_evidence"]["pain_statistics"] is None
    assert "c:ok" in row["evidence_ids"]
    assert {"c:forged", "c:uncertain", "c:rule"}.isdisjoint(row["evidence_ids"])
    assert sum(result["comment_scope_audit"]["excluded_comment_counts"].values()) == 3


def test_many_comments_from_one_parent_do_not_become_many_observed_contents():
    row = analyze([product("a")], [comment(str(i)) for i in range(8)], [parent()])["ranking"][0]
    assert row["social_evidence"]["reviewed_comment_count"] == 8
    assert row["social_evidence"]["observed_parent_content_count"] == 1


@pytest.mark.parametrize("platform", ["weibo", "微博"])
def test_weibo_evidence_is_included_without_adaptive_sampling(platform):
    post = {**parent(), "platform": platform, "is_video": False,
            "content_basis": "platform_text_post"}
    feedback = comment("weibo", platform=platform)
    result = analyze([product("a")], [feedback], [post])
    row = result["ranking"][0]
    assert row["social_evidence"]["reviewed_comment_count"] == 1
    assert row["social_evidence"]["observed_parent_content_count"] == 1
    assert "c:weibo" in row["evidence_ids"]


def test_direct_and_broad_survey_mapping_are_explicit_and_not_a_score():
    survey = {"sample_size": 10, "category_preferences": [{"category": "帆布包", "count": 3},
               {"category": "玩偶/IP衍生类", "count": 7}], "source": {"evidence_id": "survey:one"}}
    rows = analyze([product("a"), product("b", "毛绒玩偶")], survey=survey)["ranking"]
    assert rows[0]["survey_evidence"]["status"] == "direct_candidate_preference"
    assert rows[0]["survey_evidence"]["interest_percent"] == 30
    assert rows[1]["survey_evidence"]["status"] == "broad_category_prior_only"
    assert rows[1]["survey_evidence"]["basis"]["inherited"] is True
    assert all(r["potential_score"] is None for r in rows)


def test_inputs_and_original_comments_are_unchanged_and_synthetic_protection_survives():
    data = {"products": [product("a", synthetic=False)], "comments": [comment("one", synthetic=True)],
            "videos": [parent()], "survey": {}}
    before = deepcopy(data)
    result = evidence.analyze_wave1(data, {"category": "文创", "categories": ["帆布包"]})
    assert data == before
    assert result["synthetic"] is True and result["mixed_synthetic_inputs"] is True
    assert result["usable_as_real_finding"] is False
    assert "age_price_transactions" not in result
