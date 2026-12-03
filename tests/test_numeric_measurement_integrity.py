"""Offline regressions for observed measurements, identity and denominators.

These tests are synthetic software contracts, never commercial calibration.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis, collectors, evidence_analysis as evidence, survey


def product(key="one", **changes):
    value = {"id": key, "evidence_id": "p:" + key, "sku": key, "name": "帆布包", "category": "帆布包",
             "platform": "jd", "price": 29, "currency": "CNY", "sales": 100, "sales_unit": "units",
             "sales_metric": "units_sold_display", "sales_window": "30d", "collected_at": "2026-10-01T00:00:00+08:00"}
    return {**value, **changes}


def normalize(row):
    return collectors._normalize(row, "product", "文创", {"categories": ["帆布包"]},
                                 {"source_id": "offline-fixture", "collected_at": "2026-10-01"}, 1)


@pytest.mark.parametrize("raw", ["¥19-¥29", "￥19.9–￥29.9", "19元至29元", "19—29元", "1万-2万",
                                 "满99减10", "19,29", "1亿2000万", "价格19/29"])
def test_ambiguous_or_multiple_numeric_values_never_become_first_number(raw):
    assert collectors._number(raw) is None
    result = normalize(product(price=raw, sales=raw))
    assert result["price"] is None and result["sales"] is None
    assert result["price_raw"] == result["sales_raw"] == raw


@pytest.mark.parametrize("raw,expected", [(0, 0), (29, 29), ("￥12.50", 12.5), ("1,234.50元", 1234.5),
    ("5万+人付款", 50000), ("已售 1.2万件", 12000), ("1亿", 100000000), ("1.5千件", 1500),
    ("1e3", 1000), ("2.5E+2", 250), (".50", .5), ("万圣节19元", 19)])
def test_single_numeric_formats_remain_supported(raw, expected):
    assert collectors._number(raw) == expected


@pytest.mark.parametrize("raw", ["¥19起", "¥19+", "约19元", "低于19元", "19元以上"])
def test_nonpoint_listing_price_is_unknown_instead_of_exact_price(raw):
    row = normalize(product(price=raw))
    assert row["price"] is None and row["price_raw"] == raw


@pytest.mark.parametrize("raw", ["8折", "CNY 40%", "CNY 35 onwards", "CNY 25 minimum", "29元包邮", "100千克"])
def test_discount_dimension_or_unexplained_remainder_is_not_an_amount(raw):
    assert collectors._point_price(raw) is None
    row = normalize(product(price=raw))
    assert row["price"] is None and row["price_raw"] == raw
    row.update(keep=True, content_relevance="relevant")
    output = analysis.analyze_wave2({"products": [row]}, {}, "帆布包", use_llm=False, evidence_only=True)
    assert output["price_statistics"] is None and output["price_bands"] == []


@pytest.mark.parametrize("raw,value", [("￥1,234.50", 1234.5), ("CNY 29", 29), ("29元", 29),
    ("人民币 20.5", 20.5), ("RMB1e3", 1000), ("券后价¥20.5", 20.5), ("+25", 25), ("¥25.5/件", 25.5)])
def test_complete_single_amount_grammar_retains_ordinary_legal_formats(raw, value):
    assert collectors._point_price(raw) == value


@pytest.mark.parametrize("raw", ["−5", "－8", "﹣9", "–7", "—7"])
def test_non_ascii_negative_sign_never_creates_positive_sales(raw):
    assert collectors._number(raw) is None
    row = normalize(product(sales=raw))
    assert row["sales"] is None and row["sales_raw"] == raw
    row.update(keep=True, content_relevance="relevant")
    assert evidence._sales_strata(evidence._products([row]))[0] == []


@pytest.mark.parametrize("raw", ["1.2千万件", "1万亿件", "1百万件", "1亿万件", "1 million", "1 kWh"])
def test_unsupported_or_compound_magnitude_is_not_partially_consumed(raw):
    assert collectors._number(raw) is None
    assert collectors._count_number(raw) is None


@pytest.mark.parametrize("raw,expected", [("1百件", 100), ("1.2K", 1200), ("1.5w", 15000),
    ("2M", 2000000), ("1,200件", 1200), ("100 units", 100), ("已售1.2万件", 12000),
    ("销量：80单", 80), ("1e3", 1000), ("2.5E+2", 250)])
def test_whole_ordinary_count_and_known_magnitudes_are_supported(raw, expected):
    assert collectors._count_number(raw) == expected
    display_units = collectors._sales_display_units(raw)
    unit = display_units[0] if len(display_units) == 1 else "units"
    row = normalize(product(sales=raw, sales_unit=unit, sales_metric=unit))
    assert row["sales"] == expected and not row["sales_is_lower_bound"] and not row["sales_is_upper_bound"]
    row.update(keep=True, content_relevance="relevant")
    assert evidence._sales_strata(evidence._products([row]))[1] == []


@pytest.mark.parametrize("raw", [">=80件", "≥80件", ">80件", "不少于1.5万件", "不低于80", "至少80件", "80以上", "80+件", "1.5w+", "over80"])
def test_lower_or_strict_lower_display_bound_is_preserved_and_not_exact(raw):
    row = normalize(product(sales=raw))
    assert row["sales_is_lower_bound"] is True and row["sales_is_upper_bound"] is False
    row.update(keep=True, content_relevance="relevant")
    strata, pending = evidence._sales_strata(evidence._products([row]))
    assert strata == [] and "display_lower_bound" in pending[0]["reasons"]


@pytest.mark.parametrize("raw", ["≤80", "<80", "<=80", "不足80", "不到80", "至多80", "80以下", "不超过80", "不高于80", "80maximum"])
def test_upper_or_strict_upper_display_bound_is_preserved_without_mislabeling_lower(raw):
    row = normalize(product(sales=raw))
    assert row["sales_is_upper_bound"] is True and row["sales_is_lower_bound"] is False
    row.update(keep=True, content_relevance="relevant")
    strata, pending = evidence._sales_strata(evidence._products([row]))
    assert strata == [] and "display_upper_bound" in pending[0]["reasons"]


@pytest.mark.parametrize("raw", ["40%", "8折", "100千克", "100views", "CNY 100", "100元"])
def test_other_dimensions_are_not_sales_counts_even_with_declared_units(raw):
    row = normalize(product(sales=raw))
    assert row["sales"] is None
    row.update(keep=True, content_relevance="relevant")
    assert evidence._sales_strata(evidence._products([row]))[0] == []


def test_declared_metadata_and_raw_values_survive_normalization_without_currency_guess():
    original = product(sales_period_start="2026-09-01", sales_period_end="2026-10-01",
                       sales_is_lower_bound=True, is_estimated=False, price_raw="券后¥29")
    before = deepcopy(original)
    row = normalize(original)
    assert original == before and row["raw"] == original
    for field in ("currency", "sales_unit", "sales_metric", "sales_window", "sales_period_start",
                  "sales_period_end", "sales_is_lower_bound", "is_estimated", "price_raw"):
        assert row[field] == original[field]
    unknown = normalize(product(currency=None, price="¥29"))
    assert unknown["currency"] is None
    unknown.update(keep=True, relevant=True, content_relevance="relevant")
    result = analysis.analyze_wave2({"products": [unknown]}, {}, "帆布包", use_llm=False, evidence_only=True)
    assert result["price_bands"] == [] and result["price_statistics"] is None


def test_raw_lower_bound_and_explicit_string_false_are_not_lost():
    row = normalize(product(sales=100, sales_raw="至少100件", sales_is_lower_bound="false", is_estimated="false"))
    assert row["sales_is_lower_bound"] is True and row["is_estimated"] is False
    row.update(keep=True, content_relevance="relevant")
    observed = evidence._products([row])[0]
    assert "display_lower_bound" in evidence._sales_descriptor(observed)[2]


@pytest.mark.parametrize("changes,reason", [
    ({"sales_metric": "purchasers"}, "sales_unit_metric_conflict"),
    ({"sales_metric": "views_display_not_sales"}, "sales_unit_metric_conflict"),
    ({"sales_period_start": "2026-10-02", "sales_period_end": "2026-10-01"}, "sales_period_not_positive"),
    ({"sales_period_start": "2026-10-01", "sales_period_end": "2026-10-01"}, "sales_period_not_positive"),
    ({"sales_period_start": "2026-09-01"}, "sales_period_incomplete_or_invalid"),
    ({"sales_period_start": "2026-09-01", "sales_period_end": "2026-10-01T00:00:00+08:00"}, "sales_period_timezone_inconsistent"),
    ({"sales_is_approximate": True}, "sales_is_approximate"),
])
def test_incoherent_or_nonexact_sales_stay_unverified(changes, reason):
    rows = evidence._products([product(**changes)])
    strata, rejected = evidence._sales_strata(rows)
    assert strata == [] and reason in rejected[0]["reasons"]
    assert rejected[0]["evidence_ids"] == ["p:one"]


def test_complete_explicit_period_is_usable_and_start_is_a_grouping_key():
    rows = [product("a", sales_window="custom", sales_period_start="2026-08-01", sales_period_end="2026-10-01"),
            product("b", sales=900, sales_window="custom", sales_period_start="2026-09-01", sales_period_end="2026-10-01")]
    strata, rejected = evidence._sales_strata(evidence._products(rows))
    assert not rejected and len(strata) == 2
    assert {s["sales_period_start"] for s in strata} == {"2026-08-01", "2026-09-01"}
    assert {s["median"] for s in strata} == {100, 900}
    rows[0]["sales_window"] = None
    assert not evidence._sales_descriptor(rows[0])[2]


def test_semantically_compatible_unit_and_metric_do_not_create_conflict():
    assert evidence._sales_descriptor(product(sales_unit="件", sales_metric="units_sold_display"))[2] == []
    assert evidence._sales_descriptor(product(sales_unit="buyers", sales_metric="purchasers_display"))[2] == []


def test_upstream_dedup_keeps_full_conflicting_snapshots_for_downstream_guard():
    first = product(source_url="https://item.jd.com/100.html", source_id="import", source_version=1)
    second = {**first, "evidence_id": "p:second", "sales": 900, "currency": "USD", "source_version": 2}
    data = {"products": [deepcopy(first), deepcopy(second)], "comments": [], "videos": []}
    collectors._deduplicate(data)
    assert len(data["products"]) == 1 and data["products"][0]["sales"] == 900
    snapshots = data["products"][0]["observations"]
    assert {s["sales"] for s in snapshots} == {100, 900}
    assert {s["currency"] for s in snapshots} == {"CNY", "USD"}
    projected = evidence._products(data["products"])[0]
    assert projected["sales"] is None and projected["currency"] is None
    assert {"sales", "currency"} <= set(projected["measurement_conflicts"])
    assert set(projected["evidence_refs"]) == {"p:one", "p:second"}
    assert evidence._sales_strata([projected])[0] == []
    # Repeated merge/projection cannot shed snapshots or recover a false point.
    collectors._deduplicate(data)
    again = evidence._products(data["products"])[0]
    assert again["sales"] is None and len(again["observations"]) == 2


def test_unverified_title_only_identity_is_not_merged_and_numeric_equivalents_are_not_conflicts():
    a = product("a", sku=None)
    b = product("b", sku=None)
    data = {"products": [a, b], "comments": [], "videos": []}
    collectors._deduplicate(data)
    assert len(data["products"]) == 2
    same = evidence._products([product(), product(evidence_id="p:repeat", price=29.0, sales="100", currency="RMB")])[0]
    assert same["measurement_conflicts"] == {} and same["import_record_count"] == 2


def test_consistent_import_category_can_be_refined_but_conflicting_imports_cannot_hide():
    data = {"products": [product(category="文创")], "comments": [], "videos": []}
    collectors._deduplicate(data)
    data["products"][0]["category"] = "帆布包"  # A later successful semantic classification.
    projected = evidence._products(data["products"])[0]
    assert projected["category"] == "帆布包" and "category" not in projected["measurement_conflicts"]
    data = {"products": [product(category="帆布包"), product(evidence_id="p:other", category="徽章")],
            "comments": [], "videos": []}
    collectors._deduplicate(data)
    assert evidence._products(data["products"])[0]["category"] is None


@pytest.mark.parametrize("field,raw", [("price", "¥19-¥29"), ("price", "¥19起"), ("sales", "1万-2万")])
def test_historical_parsed_point_cannot_bypass_raw_display_recheck(field, raw):
    row = product(**{field: 19 if field == "price" else 10000, field + "_raw": raw})
    result = evidence._products([row])[0]
    assert result[field] is None
    assert field + "_raw" in result["measurement_conflicts"]
    assert result[field + "_raw"] == raw


def load_answers(tmp_path, rows, **kwargs):
    path = tmp_path / "responses.json"
    path.write_text(json.dumps({"category": "文创", "rows": rows}), encoding="utf-8")
    return survey.load_survey(path, "文创", **kwargs)


def test_explicit_duplicate_responses_preserve_all_rows_but_count_one(tmp_path):
    answer = {"id": "respondent-1", "age_code": "2", "premium_code": "2", "category_preferences": ["帆布包"]}
    result = load_answers(tmp_path, [answer, answer])
    assert result["sample_size"] == 1 and result["input_row_count"] == len(result["rows"]) == 2
    assert result["category_preferences"][0]["count"] == result["category_preferences"][0]["denominator"] == 1
    assert result["age_distribution"][0]["denominator"] == 1
    assert result["respondent_identity_audit"]["duplicate_excluded_count"] == 1
    assert result["rows"][1]["duplicate_of"] == result["rows"][0]["evidence_id"]


def test_conflicting_same_id_is_pending_and_excluded_from_all_statistics(tmp_path):
    result = load_answers(tmp_path, [
        {"id": "conflict", "age_code": "2", "premium_code": "2", "category_preferences": ["帆布包"]},
        {"id": "conflict", "age_code": "3", "premium_code": "3", "category_preferences": ["徽章"]},
        {"id": "valid", "age_code": "4", "premium_code": "4", "category_preferences": ["帆布包"]}],
        codebook={"premium": {"2": "低", "3": "中", "4": "高"}})
    assert result["sample_size"] == 1 and len(result["rows"]) == 3
    assert result["respondent_identity_audit"]["status"] == "needs_review"
    assert result["respondent_identity_audit"]["conflicting_id_excluded_count"] == 2
    assert {r["code"] for r in result["age_distribution"]} == {"4"}
    assert {r["label"] for r in result["premium_distribution"]} == {"高"}
    assert result["category_preferences"] == [{"category": "帆布包", "label": "帆布包", "count": 1, "share": 1.0, "denominator": 1}]
    assert all(not r["statistical_inclusion"] for r in result["rows"][:2])


def test_all_conflicting_ids_do_not_become_empty_zero_preference_sample(tmp_path):
    result = load_answers(tmp_path, [{"id": "same", "age_code": "2"}, {"id": "same", "age_code": "3"}])
    assert result["status"] == "needs_review" and result["sample_size"] == 0
    assert result["age_distribution"] == result["category_preferences"] == []
    output = evidence.analyze_wave1({"survey": result}, {"categories": ["帆布包"]})
    assert output["ranking"][0]["survey_evidence"]["interest_percent"] is None


def test_equal_answers_from_different_or_missing_ids_are_not_deduplicated(tmp_path):
    answer = {"category_preferences": ["帆布包"]}
    result = load_answers(tmp_path, [{**answer, "id": "a"}, {**answer, "id": "b"}, answer, answer])
    assert result["sample_size"] == len(result["rows"]) == 4
    assert result["respondent_identity_audit"]["duplicate_excluded_count"] == 0
    assert result["respondent_identity_audit"]["identity_missing_count"] == 2


def test_missing_id_placeholders_are_not_a_shared_response_identity(tmp_path):
    result = load_answers(tmp_path, [{"id": "unknown"}, {"id": "unknown"}, {"id": None}, {"id": float("nan")}])
    assert result["sample_size"] == 4
    assert result["respondent_identity_audit"]["identity_missing_count"] == 4


def test_xlsx_explicit_response_column_supports_same_guard_without_dropping_original_rows(tmp_path):
    from openpyxl import Workbook
    workbook = Workbook(); sheet = workbook.active
    sheet.append(["答卷编号", "年龄代码"])
    sheet.append(["response-1", "2"]); sheet.append(["response-1", "2"])
    path = tmp_path / "responses.xlsx"; workbook.save(path); workbook.close()
    result = survey.load_survey(path, "文创", codebook={"category": "文创", "columns": {"age": "B"}})
    assert result["sample_size"] == 1 and len(result["rows"]) == 2
    assert result["respondent_identity_audit"]["duplicate_excluded_count"] == 1


@pytest.mark.parametrize("raw,unit,metric", [
    ("100人付款", "units", "units_sold"), ("100件", "purchasers", "purchasers"),
    ("100单", "units", "units_sold"), ("100笔", "units", "units_sold"),
    ("100orders", "purchasers", "purchasers_display"), ("100buyers", "orders", "orders_display"),
    ("付款人数100", "units", "units_sold"), ("订单数100", "units", "units_sold"),
    ("付款人数100件", "purchasers", "purchasers")])
def test_explicit_raw_count_noun_overrides_self_consistent_but_incompatible_declarations(raw, unit, metric):
    row = normalize(product(sales=raw, sales_unit=unit, sales_metric=metric))
    row.update(keep=True, content_relevance="relevant")
    strata, pending = evidence._sales_strata(evidence._products([row]))
    assert strata == [] and "sales_display_unit_conflict" in pending[0]["reasons"]
    assert pending[0]["sales_raw"] == raw
    assert pending[0]["display_sales_units"]


@pytest.mark.parametrize("raw,unit,metric,family", [
    ("100人付款", "purchasers", "purchasers_display", "purchasers"),
    ("100件", "件", "units_sold", "units"), ("100单", "orders", "orders_display", "orders"),
    ("100笔", "orders", "orders", "orders"), ("100buyers", "buyers", "purchasers", "purchasers"),
    ("付款人数100", "purchasers", "purchasers", "purchasers"),
    ("订单数100", "订单", "orders", "orders")])
def test_matching_raw_count_nouns_and_declarations_remain_usable(raw, unit, metric, family):
    row = normalize(product(sales=raw, sales_unit=unit, sales_metric=metric))
    row.update(keep=True, content_relevance="relevant")
    strata, pending = evidence._sales_strata(evidence._products([row]))
    assert pending == [] and len(strata) == 1
    assert strata[0]["observations"][0]["display_sales_units"] == [family]
    assert strata[0]["median"] == 100


def test_bare_sales_count_never_supplies_a_missing_unit():
    assert collectors._sales_display_units("100") == []
    row = normalize(product(sales="100", sales_unit=None, sales_metric=None))
    row.update(keep=True, content_relevance="relevant")
    strata, pending = evidence._sales_strata(evidence._products([row]))
    assert strata == [] and "sales_unit_unknown_or_not_sales" in pending[0]["reasons"]
    declared = normalize(product(sales="100", sales_unit="units", sales_metric="units_sold"))
    declared.update(keep=True, content_relevance="relevant")
    assert evidence._sales_strata(evidence._products([declared]))[1] == []


@pytest.mark.parametrize("raw", ["100views", "100 views", "100看过", "100浏览"])
def test_raw_view_counts_cannot_become_sales_even_if_both_metadata_fields_claim_units(raw):
    row = normalize(product(sales=raw, sales_unit="units", sales_metric="units_sold"))
    row.update(keep=True, content_relevance="relevant")
    assert evidence._sales_strata(evidence._products([row]))[0] == []


@pytest.mark.parametrize("raw,currency", [("USD 20", "CNY"), ("EUR 20", "RMB"),
    ("CNY 20", "USD"), ("人民币20", "EUR"), ("20元", "USD"), ("GBP 20", "人民币")])
def test_literal_price_currency_conflict_cannot_enter_renminbi_statistics(raw, currency):
    row = normalize(product(price=raw, currency=currency))
    assert row["price"] is None and row["price_raw"] == raw
    assert row["price_currency_audit"]["status"] == "conflicting"
    assert row["price_currency_audit"]["currency_inferred"] is False
    row.update(keep=True, content_relevance="relevant")
    output = analysis.analyze_wave2({"products": [row]}, {}, "帆布包", use_llm=False, evidence_only=True)
    assert output["price_statistics"] is None and output["price_bands"] == []
    assert output["competitors"][0]["measurement_conflicts"]["currency"]


@pytest.mark.parametrize("raw,currency", [("CNY 20", "RMB"), ("RMB20", "人民币"),
    ("人民币20", "CNY"), ("¥20", "RMB"), (20, "CNY"), ("20", "人民币")])
def test_same_currency_aliases_and_bare_amount_with_explicit_currency_remain_usable(raw, currency):
    row = normalize(product(price=raw, currency=currency))
    assert row["price"] == 20
    row.update(keep=True, content_relevance="relevant")
    output = analysis.analyze_wave2({"products": [row]}, {}, "帆布包", use_llm=False, evidence_only=True)
    assert output["price_statistics"]["n"] == 1 and output["price_statistics"]["median"] == 20


@pytest.mark.parametrize("currency", ["CNY", "USD", None])
def test_dollar_symbol_is_preserved_without_guessing_which_dollar(currency):
    row = normalize(product(price="$20", currency=currency))
    assert row["price"] is None and row["price_raw"] == "$20"
    assert row["price_currency_audit"]["status"] == "unresolved"
    assert row["price_currency_audit"]["display_currency_markers"] == ["$"]
    assert row["price_currency_audit"]["currency_inferred"] is False


def test_cached_point_and_secondary_currency_cannot_bypass_crosscheck():
    cached = product(price=20, price_raw="USD 20", currency="CNY")
    projected = evidence._products([cached])[0]
    assert projected["price"] is None and projected["currency"] is None
    second = normalize(product(price=20, currency="CNY", price_currency="USD"))
    assert second["price"] is None
    assert second["price_currency_audit"]["status"] == "conflicting"


def test_collector_legacy_helper_names_remain_compatible_aliases():
    from mvp.pipeline import measurement_semantics
    for name in ("_number", "_point_price", "_price_currency_audit", "_count_display_match",
                 "_count_number", "_sales_display_units", "_sales_display_constraints"):
        assert getattr(collectors, name) is getattr(measurement_semantics, name)


def test_fresh_evidence_works_with_cached_collector_missing_all_new_measurement_helpers(monkeypatch):
    # A long-lived worker can have an older collector module already cached.
    # Deleting aliases simulates that state without reloading globals or runs.
    for name in ("_number", "_point_price", "_price_currency_audit", "_count_display_match",
                 "_count_number", "_sales_display_units", "_sales_display_constraints"):
        monkeypatch.delattr(collectors, name)
    rows = [product("unitbad", sales=100, sales_raw="100人付款", sales_unit="units", sales_metric="units_sold"),
            product("currencybad", price=20, price_raw="USD 20", currency="CNY", sales=None)]
    first = evidence.analyze_wave1({"products": rows}, {"categories": ["帆布包"]})
    observations = first["ranking"][0]["unverified_sales_observations"]
    assert any("sales_display_unit_conflict" in row["reasons"] for row in observations)
    second = analysis.analyze_wave2({"products": rows}, {}, "帆布包", use_llm=False, evidence_only=True)
    assert second["price_statistics"]["n"] == 1 and second["price_statistics"]["median"] == 29
    bad = next(row for row in second["competitors"] if row["native_product_id"] == "currencybad")
    assert bad["price"] is None and bad["measurement_conflicts"]["currency"]

