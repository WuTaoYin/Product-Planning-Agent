"""Offline regressions for line-wrapped price and purchaser displays."""
from copy import deepcopy

from mvp.pipeline import evidence_analysis


POLICY = "adaptive_evidence_v1"


def product(key, **extra):
    return {"id": "import-" + key, "native_product_id": key, "evidence_id": "p:" + key,
            "name": "文物冰箱贴", "category": "冰箱贴", "platform": "taobao",
            "price": 89.5, "price_raw": "¥\n89\n.5", "currency": "CNY",
            "sales": 0, "sales_raw": "0人付款", "sales_metric": "purchasers_display",
            "sales_unit": "people", "sales_window": "unspecified",
            "collected_at": "2026-11-10T03:17:05+00:00", "keep": True, **extra}


def test_line_wrapped_decimal_is_normalized_for_validation_but_raw_is_retained():
    row = product("sku-1")
    result = evidence_analysis._products([row])[0]
    assert result["price"] == 89.5
    assert result["price_raw"] == "¥\n89\n.5"
    assert "price_raw" not in result["measurement_conflicts"]


def test_equal_duplicate_display_variants_do_not_create_false_price_conflict():
    rows = [product("sku-1", price_raw="¥\n89\n.5"),
            product("sku-1", id="other", evidence_id="p:other", price_raw="¥89.50")]
    result = evidence_analysis._products(rows)[0]
    assert result["price"] == 89.5
    assert "price_raw" not in result["measurement_conflicts"]
    assert set(result["evidence_refs"]) == {"p:sku-1", "p:other"}


def test_actual_distinct_prices_and_ambiguous_ranges_are_not_normalized_away():
    rows = [product("sku-1", price=89.5, price_raw="¥89.5"),
            product("sku-1", id="other", evidence_id="p:other", price=79.5, price_raw="¥79.5")]
    result = evidence_analysis._products(rows)[0]
    assert result["price"] is None
    assert set(result["measurement_conflicts"]["price"]) == {"89.5", "79.5"}
    assert evidence_analysis._parse_point_price("¥89-99") is None
    assert evidence_analysis._parse_point_price("¥89 / ¥59券后") is None


def test_conflicting_conditional_price_basis_is_not_collapsed_to_one_number():
    rows = [product("sku-1", price=89.5, price_raw="¥89.5", price_conditions=[]),
            product("sku-1", id="other", evidence_id="p:other", price=89.5,
                    price_raw="¥89.5", price_conditions=["券后价"], price_is_conditional=True)]
    result = evidence_analysis._products(rows)[0]
    assert result["price"] is None
    assert "price_conditions" in result["measurement_conflicts"]


def test_conditional_coupon_prices_are_separated_from_unconditional_strata():
    rows = [product("base", price_raw="¥89.5", price_is_conditional=False),
            product("coupon", price=79.5, price_raw="¥79.5", price_is_conditional=True,
                    price_conditions=["券后价"])]
    products = evidence_analysis._products(rows)
    strata = evidence_analysis._price_strata(products)
    assert len(strata) == 2
    conditional = next(row for row in strata if row["price_is_conditional"])
    unconditional = next(row for row in strata if not row["price_is_conditional"])
    assert conditional["price_conditions"] == ["券后价"]
    assert conditional["status"] == "conditional_listing_price_not_unconditional_comparable_price"
    assert unconditional["median"] == 89.5


def test_price_strata_group_by_collection_day_and_preserve_time_range_and_product_refs():
    rows = [
        product("morning", collected_at="2026-11-10T09:00:00+08:00"),
        product("afternoon", collected_at="2026-11-10T16:30:00+08:00"),
        product("next-day", collected_at="2026-11-11T00:05:00+08:00"),
    ]
    products = evidence_analysis._products(rows)

    strata = evidence_analysis._price_strata(products)

    same_day = next(row for row in strata if row["observation_date"] == "2026-11-10")
    assert same_day["product_count"] == 2
    assert same_day["median"] == 89.5
    assert same_day["observed_at_start"] == "2026-11-10T09:00:00+08:00"
    assert same_day["observed_at_end"] == "2026-11-10T16:30:00+08:00"
    assert same_day["observed_at"] is None
    assert set(same_day["native_product_ids"]) == {"morning", "afternoon"}
    assert set(same_day["evidence_ids"]) == {"p:morning", "p:afternoon"}
    assert {row["native_product_id"] for row in same_day["product_references"]} == {"morning", "afternoon"}
    assert len(strata) == 2


def test_price_strata_keep_platform_currency_and_condition_dimensions_with_daily_grouping():
    rows = [
        product("base", collected_at="2026-11-10T09:00:00+08:00"),
        product("other-platform", platform="jd", collected_at="2026-11-10T10:00:00+08:00"),
        product("other-currency", currency="USD", price_raw="89.5", collected_at="2026-11-10T11:00:00+08:00"),
        product("conditional", price_is_conditional=True, price_conditions=["券后价"],
                collected_at="2026-11-10T12:00:00+08:00"),
    ]

    strata = evidence_analysis._price_strata(evidence_analysis._products(rows))

    assert len(strata) == 4
    assert {(row["platform"], row["currency"], row["price_is_conditional"],
             tuple(row["price_conditions"])) for row in strata} == {
        ("taobao", "CNY", False, ()),
        ("jd", "CNY", False, ()),
        ("taobao", "USD", False, ()),
        ("taobao", "CNY", True, ("券后价",)),
    }


def test_displayed_purchasers_are_separate_evidence_not_period_sales_or_a_pass():
    products = evidence_analysis._products([
        product("zero"),
        product("positive", sales=900, sales_raw="900+人付款", sales_is_lower_bound=True),
        product("period", sales=12, sales_raw="12人付款", sales_window="30d"),
    ])
    signal = evidence_analysis._purchase_signal_evidence(products)
    assert signal["status"] == "observed_displayed_purchase_signals"
    assert signal["listing_observation_count"] == 3
    strata = {row["sales_window"]: row for row in signal["strata"]}
    assert strata["unspecified"]["positive_display_observation_count"] == 1
    assert strata["unspecified"]["zero_display_observation_count"] == 1
    assert strata["unspecified"]["lower_bound_count"] == 1
    assert strata["unspecified"]["time_window_status"] == "unknown_or_unspecified"
    assert strata["30d"]["positive_display_observation_count"] == 1
    assert strata["30d"]["time_window_status"] == "declared_window"
    assert len(signal["evidence_ids"]) == 3
    strata, unverified = evidence_analysis._sales_strata(products)
    assert [(row["sales_unit"], row["sales_window"], row["median"]) for row in strata] == [("purchasers", "30d", 12)]
    assert len(unverified) == 2
    assert signal["limitation"]
    assert signal["limitation"] != "unknown"


def test_people_unit_requires_an_explicit_purchaser_metric():
    product_row = product("unknown-metric", sales=7, sales_raw="7人付款", sales_metric="unspecified_sales_metric")
    item = evidence_analysis._products([product_row])[0]
    strata, unverified = evidence_analysis._sales_strata([item])
    assert strata == []
    assert "sales_unit_unknown_or_not_sales" in unverified[0]["reasons"]


def test_native_observation_metadata_inherits_merged_measurement_classification():
    row = product("observed-sku", observations=[{"evidence_id": "older:observed-sku",
        "sales_raw": "9人付款", "sales": 9, "collected_at": "2026-10-01T00:00:00+08:00"}])
    item = evidence_analysis._products([row])[0]
    signal = evidence_analysis._purchase_signal_evidence([item])
    assert signal["listing_observation_count"] == 1
    assert signal["strata"][0]["displayed_purchaser_count_median"] == 9
    assert set(signal["evidence_ids"]) == {"p:observed-sku", "older:observed-sku"}


def test_adaptive_wave1_exposes_purchase_signals_but_legacy_shape_is_unchanged():
    row = product("sku-1")
    adaptive = evidence_analysis.analyze_wave1({"products": [row], "comments": [], "videos": [],
        "sampling_policy": POLICY}, {"category": "文创", "categories": ["冰箱贴"]}, use_llm=True)
    candidate = adaptive["ranking"][0]
    assert candidate["purchase_signal_evidence"]["listing_observation_count"] == 1
    assert candidate["decision_evidence"]["demand"]["status"] == "pending"
    assert candidate["decision_evidence"]["demand"]["passed"] is None
    assert candidate["sales_strata"] == []
    assert adaptive["purchase_signal_evidence"]["evidence_ids"] == ["p:sku-1"]
    legacy = evidence_analysis.analyze_wave1({"products": [deepcopy(row)], "comments": [], "videos": []},
        {"category": "文创", "categories": ["冰箱贴"]}, use_llm=False)
    assert "purchase_signal_evidence" not in legacy
    assert "purchase_signal_evidence" not in legacy["ranking"][0]
