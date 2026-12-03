"""New-method price bins must never run hidden legacy sales comparisons."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis, analysis_gateway


def product(key, price=20, **changes):
    return {"id": key, "evidence_id": "p:" + key, "category": "帆布包", "platform": "jd",
            "sku": key, "price": price, "currency": "CNY", "sales": 10, "sales_unit": "units", "sales_window": "30d",
            "collected_at": "2026-10-01T00:00:00+08:00", **changes}


def analyze(products):
    snapshot = analysis_gateway.input_snapshot({"products": products, "comments": [], "videos": [], "survey": {}},
                                               {"category": "文创", "categories": ["帆布包"]}, 2, "帆布包")
    return analysis_gateway.analyze("evidence_v2", snapshot, use_llm=False)


@pytest.fixture
def no_legacy_comparison(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("New evidence price bins cannot compute legacy sales signals or weights")
    monkeypatch.setattr(analysis, "_platform_signal", fail)
    monkeypatch.setattr(analysis, "_weighted", fail)


def test_evidence_gateway_does_not_compute_or_expose_legacy_sales_percentiles(no_legacy_comparison):
    result = analyze([product("a", sales=1, sales_window="unspecified"),
                      product("b", sales=100000, sales_unit="purchasers", sales_window="unspecified"),
                      product("c", price=100, sales=7, sales_unit="orders", sales_window="cumulative")])
    assert result["logic_version"] == result["price_scoring_version"] == "evidence_v2.0"
    assert result["recommended_band"] is None
    assert all(band["score"] is None and band["coverage"] is None and band["contributions"] == {}
               and band["metrics"] == {"sales_signal": None} and "sales_by_platform" not in band
               for band in result["price_bands"])
    observations = [row for band in result["price_bands"] for row in band["sales_observations"]]
    assert [row["sales"] for row in observations] == [1, 100000, 7]
    assert [row["sales_unit"] for row in observations] == ["units", "purchasers", "orders"]
    assert [row["sales_window"] for row in observations] == ["unspecified", "unspecified", "cumulative"]
    assert all(band["sales_comparison_status"] == "raw_observations_only_no_cross_record_comparison"
               for band in result["price_bands"])


def test_raw_sales_observations_preserve_lower_bounds_missingness_and_evidence(no_legacy_comparison):
    products = [product("a", sales=100, sales_raw="100+人付款", sales_unit=None,
                        sales_is_lower_bound=True, evidence_refs=["older:a"]),
                product("b", sales=None, sales_unit=None, sales_window=None, collected_at=None)]
    result = analyze(products)
    observed = {r["evidence_ids"][0]: r for band in result["price_bands"] for r in band["sales_observations"]}
    assert observed["p:a"]["sales_raw"] == "100+人付款"
    assert observed["p:a"]["sales_is_lower_bound"] is True
    assert observed["p:a"]["evidence_ids"] == ["p:a", "older:a"]
    assert observed["p:b"]["sales"] is None and observed["p:b"]["sales_window"] is None
    assert observed["p:b"]["collected_at"] is None and observed["p:b"]["sales_unit"] is None


def test_evidence_price_histogram_retains_price_counts_without_mutating_input(no_legacy_comparison):
    products = [product("a", price=20), product("b", price=40), product("c", price=None)]
    before = deepcopy(products)
    result = analyze(products)
    assert products == before
    assert result["price_statistics"]["n"] == 2
    assert result["price_distribution_scope"]["unbinned_product_count"] == 1
    assert result["unbinned_price_observations"][0]["evidence_ids"] == ["p:c"]
    assert sum(band["product_count"] for band in result["price_bands"]) == 2
    assert {value for band in result["price_bands"] for value in band["evidence_ids"]} == {"p:a", "p:b"}


@pytest.mark.parametrize("raw,flag", [("≤80件", "sales_is_upper_bound"), ("约80件", "sales_is_approximate")])
def test_raw_sales_projection_keeps_upper_bound_and_approximation_qualifiers(no_legacy_comparison, raw, flag):
    products = [product("qualified", sales=80, sales_raw=raw, **{flag: True})]
    before = deepcopy(products)
    result = analyze(products)
    observation = result["price_bands"][0]["sales_observations"][0]
    assert observation["sales_raw"] == raw and observation[flag] is True
    assert observation["sales"] == 80
    assert result["price_bands"][0]["sales_comparison_status"] == "raw_observations_only_no_cross_record_comparison"
    assert result["price_bands"][0]["metrics"]["sales_signal"] is None
    assert products == before


def test_legacy_price_branch_keeps_its_explicit_historical_signal_contract():
    bins, _ = analysis._price_bands([product("a", price=20, sales=10), product("b", price=100, sales=1000)],
                                  {"sales_signal": 1})
    assert any(band["score"] is not None for band in bins)
    assert any("jd|window=30d" in band["sales_by_platform"] for band in bins)
    assert all("sales_observations" not in band for band in bins)


def test_native_sku_duplicates_count_once_and_keep_all_references(no_legacy_comparison):
    first = product("a", evidence_refs=["older:a"])
    repeated = {**first, "id": "repeat", "evidence_id": "p:repeat"}
    result = analyze([first, repeated])
    assert len(result["competitors"]) == result["price_statistics"]["n"] == 1
    assert sum(band["product_count"] for band in result["price_bands"]) == 1
    assert set(result["price_bands"][0]["evidence_ids"]) == {"p:a", "p:repeat", "older:a"}
    assert set(result["evidence"]) == {"p:a", "p:repeat", "older:a"}


def test_conflicting_duplicate_category_is_not_silently_assigned(no_legacy_comparison):
    first = product("a")
    other = {**first, "id": "repeat", "evidence_id": "p:repeat", "category": "毛绒玩偶"}
    result = analyze([first, other])
    assert result["competitors"] == result["price_bands"] == []
    assert result["price_statistics"] is None
    unassigned = result["product_evidence_audit"]["unassigned_product_evidence"]
    assert len(unassigned) == 1 and unassigned[0]["category"] is None
    assert set(unassigned[0]["evidence_ids"]) == {"p:a", "p:repeat"}
    assert "category" in unassigned[0]["measurement_conflicts"]


def test_explicit_cny_equivalents_only_enter_yuan_bins_other_currencies_stay_separate(no_legacy_comparison):
    products = [product("a", price=20, currency="CNY"), product("b", price=30, currency="RMB"),
                product("c", price=40, currency="人民币"), product("usd", price=1000, currency="USD"),
                product("unknown", price=2000, currency=None)]
    before = deepcopy(products)
    result = analyze(products)
    assert products == before
    assert result["price_statistics"]["n"] == 3 and result["price_statistics"]["max"] == 40
    assert sum(band["product_count"] for band in result["price_bands"]) == 3
    assert all(band["currency"] == "CNY" for band in result["price_bands"])
    assert {row["currency"] for row in result["price_strata"]} == {"CNY", "RMB", "人民币", "USD", "unspecified"}
    unbinned = {row["evidence_ids"][0]: row for row in result["unbinned_price_observations"]}
    assert unbinned["p:usd"]["currency"] == "USD" and unbinned["p:usd"]["price"] == 1000
    assert unbinned["p:usd"]["reasons"] == ["currency_not_explicit_cny"]
    assert unbinned["p:unknown"]["reasons"] == ["currency_unknown_or_conflicting"]


def test_unknown_currency_never_gets_an_implicit_yuan_default(no_legacy_comparison):
    result = analyze([product("a", currency=None), product("b", currency="unknown")])
    assert result["price_bands"] == [] and result["price_statistics"] is None
    assert result["recommended_band"] is None
    assert result["price_distribution_scope"]["included_product_count"] == 0
    assert len(result["unbinned_price_observations"]) == 2


def test_conflicting_price_or_currency_duplicates_remain_for_review(no_legacy_comparison):
    first = product("a", price=20, currency="CNY")
    repeated = {**first, "id": "repeat", "evidence_id": "p:repeat", "price": 30, "currency": "USD"}
    result = analyze([first, repeated])
    assert len(result["competitors"]) == 1 and result["price_bands"] == []
    observation = result["unbinned_price_observations"][0]
    assert observation["price"] is None and observation["currency"] is None
    assert set(observation["evidence_ids"]) == {"p:a", "p:repeat"}
    assert set(result["product_evidence_audit"]["measurement_conflicts"][0]["fields"]) == {"price", "currency"}
