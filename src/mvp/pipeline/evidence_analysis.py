"""Evidence-first candidate review, without uncalibrated commercial scores.

This module is deliberately offline.  It describes the three evidence sources
separately and leaves selection to the workflow's explicit decision gate.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import re
import statistics
from urllib.parse import parse_qs, urlparse

from . import analysis
from .feedback_policy import SOCIAL, is_social_feedback
from .measurement_semantics import (
    _count_number, _point_price, _price_currency_audit,
    _sales_display_constraints, _sales_display_units,
)


LOGIC_VERSION = "evidence_v2.0"
SELECTION_POLICY = "evidence_candidate_review"
_UNKNOWN = {"", "unknown", "unspecified", "none", "null", "nan", "n/a", "not_provided", "missing", "未知", "未注明"}


def _adaptive_sampling(bundle):
    plan = bundle.get("sampling_plan")
    from .sampling import supports_policy
    return supports_policy(bundle.get("sampling_policy") or (plan or {}).get("version"))


def _is_social_stratum(row, platform):
    if is_social_feedback(row):
        return True
    # Legacy analytical fixtures exercise platform strata without claiming
    # a publication URL. Their result is still scoped as synthetic by _scope.
    return (row.get("synthetic") is True and not row.get("source_url") and not row.get("url")
            and platform in SOCIAL)


def _feedback_stratum_key(row, sources=()):
    """Keep known sampling streams separate; missing provenance stays unknown."""
    from .sampling import classify_stream
    platform = _platform(row)
    platform = {"微博": "weibo"}.get(platform, platform)
    kind = ("ecommerce" if platform in {"taobao", "tmall", "jd"} else
            "social" if _is_social_stratum(row, platform) else "unknown")
    return platform, kind, classify_stream(row, sources=sources)


def _feedback_strata(rows, sources=()):
    groups = defaultdict(list)
    for row in rows:
        groups[_feedback_stratum_key(row, sources)].append(row)
    return [{"platform": platform, "source_kind": kind, "sampling_stream": stream,
             "reviewed_comment_count": len(records),
             "observed_parent_count": len({r["parent_content_id"] for r in records}),
             "evidence_ids": _refs(records),
             "denominator_scope": "observed_eligible_parents_within_platform_and_sampling_stream",
             "status": ("synthetic_backtest_feedback_not_market_evidence" if platform == "synthetic_fixture" and kind == "social"
                        else "descriptive_only_not_buyer_prevalence")}
            for (platform, kind, stream), records in sorted(groups.items())]


def _decision_evidence(items, records, sales_strata):
    """Observation receipts, never automatic commercial pass/fail gates."""
    positive_sales_refs = list(dict.fromkeys(
        evidence_id for stratum in sales_strata for observation in stratum["observations"]
        if (_number(observation.get("sales")) or 0) > 0
        for evidence_id in observation.get("evidence_ids", [])))
    supported = []
    for row in records:
        labels, problem = analysis._reviewed_pains(row)
        if labels and problem is None:
            supported.append({"evidence_id": row["evidence_id"], "pain_points": labels,
                              "parent_content_id": row["parent_content_id"]})
    return {
        "demand": {"status": "observed" if positive_sales_refs else "pending",
                   "evidence_ids": positive_sales_refs, "passed": None,
                   "basis": "positive_sales_observations_with_comparable_metadata",
                   "limitation": "存在销售观察不等于销量不低、稳定需求或未来销量已验证。"},
        "unmet_need": {"status": "observed" if supported else "pending", "passed": None,
                       "evidence_ids": [r["evidence_id"] for r in supported],
                       "observations": supported,
                       "limitation": "已核语义的痛点观察仍需用户重要性、现有方案缺口和独立来源验证；诊断流不代表发生率。"},
        "differentiation": {"status": "pending", "passed": None,
                            "observed_product_evidence_ids": _refs(items),
                            "feedback_evidence_ids": _refs(records),
                            "evidence_ids": [],
                            "limitation": "尚未验证同人群、场景和价位的直接替代品覆盖及改进可行性；少商品样本不是低竞争。"},
    }


def _known(value):
    return str(value or "").strip().casefold() not in _UNKNOWN


def _number(value):
    return analysis._number(value) if not isinstance(value, bool) else None


def _retained(row):
    return (row.get("keep") is not False and row.get("relevant") is not False
            and row.get("content_relevance") not in {"irrelevant", "off_topic", "uncertain"})


def _platform(row):
    parsed = urlparse(str(row.get("source_url") or row.get("url") or ""))
    host = (parsed.hostname or "").casefold()
    for domain, name in (("jd.com", "jd"), ("tmall.com", "tmall"), ("taobao.com", "taobao")):
        if host == domain or host.endswith("." + domain):
            return name
    return analysis._wave2_platform(row.get("platform")) or "unknown"


def _native_product(row):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    for container in (row, raw):
        for key in ("native_product_id", "product_id", "sku", "item_id"):
            if _known(container.get(key)):
                return str(container[key]).strip()
    parsed = urlparse(str(row.get("source_url") or row.get("url") or ""))
    if parsed.scheme in {"http", "https"}:
        identifier = parse_qs(parsed.query).get("id", [None])[0]
        if identifier and _platform(row) in {"taobao", "tmall"}:
            return identifier
        if _platform(row) == "jd" and parsed.path.endswith(".html"):
            identifier = parsed.path.rsplit("/", 1)[-1][:-5]
            if identifier.isdigit():
                return identifier
    # Imported row IDs are not necessarily native SKU IDs.
    return None


def _refs(rows):
    result = []
    for row in rows:
        result.extend([row.get("evidence_id"), *(row.get("evidence_refs") or [])])
    return list(dict.fromkeys(str(value) for value in result if value))


def _purchase_signal_evidence(items):
    """Describe displayed payer counts without treating them as period sales."""
    groups = defaultdict(list)
    for item in items:
        measurements = item.get("observations") or [{}]
        for measurement in measurements:
            row = {**item, **measurement}
            raw = row.get("sales_raw")
            metric = str(row.get("sales_metric") or "").strip().casefold()
            unit = str(row.get("sales_unit") or "").strip().casefold()
            if metric not in {"purchasers_display", "purchasers"} or unit not in {"people", "purchasers", "买家", "付款人数"}:
                continue
            displayed = _count_number(raw) if raw not in (None, "") else _number(row.get("sales"))
            if displayed is None:
                continue
            observation = {"native_product_id": item.get("native_product_id"),
                           "displayed_purchaser_count": displayed, "sales_raw": raw,
                           "sales_is_lower_bound": row.get("sales_is_lower_bound") is True,
                           "sales_is_approximate": row.get("sales_is_approximate") is True,
                           "evidence_ids": item.get("evidence_refs", []) or _refs([row])}
            key = (str(row.get("platform") or "unknown"), str(row.get("sales_window") or "unspecified"))
            groups[key].append(observation)
    strata = []
    for (platform, window), rows in sorted(groups.items()):
        counts = [row["displayed_purchaser_count"] for row in rows]
        strata.append({"platform": platform, "sales_window": window,
                       "time_window_status": "declared_window" if _sales_window_known(window) else "unknown_or_unspecified",
                       "listing_observation_count": len(rows),
                       "positive_display_observation_count": sum(value > 0 for value in counts),
                       "zero_display_observation_count": sum(value == 0 for value in counts),
                       "lower_bound_count": sum(row["sales_is_lower_bound"] for row in rows),
                       "approximate_count": sum(row["sales_is_approximate"] for row in rows),
                       "displayed_purchaser_count_min": min(counts),
                       "displayed_purchaser_count_median": statistics.median(counts),
                       "displayed_purchaser_count_max": max(counts),
                       "evidence_ids": list(dict.fromkeys(e for row in rows for e in row["evidence_ids"])),
                       "status": "descriptive_displayed_counts_not_period_sales_or_buyer_prevalence"})
    observations = sum(row["listing_observation_count"] for row in strata)
    refs = list(dict.fromkeys(e for row in strata for e in row["evidence_ids"]))
    return {"status": "observed_displayed_purchase_signals" if observations else "unknown",
            "display_metric": "platform_displayed_purchaser_count_not_period_sales",
            "listing_observation_count": observations,
            "strata": strata,
            "evidence_ids": refs,
            "limitation": "平台展示的付款人数是商品页观察信号；统计周期、独立买家及页面口径未充分验证，不得换算月销量、市场需求门槛或未来销量。"}


def _products(rows):
    grouped = defaultdict(list)
    for row in rows:
        if not _retained(row):
            continue
        native = _native_product(row)
        key = (_platform(row), native) if native else ("unverified_observation", row["evidence_id"])
        grouped[key].append(row)
    result = []
    for values in grouped.values():
        item = deepcopy(values[0])
        snapshots = []
        for value in values:
            for observation in value.get("observations") or []:
                if isinstance(observation, dict) and observation not in snapshots:
                    snapshots.append(deepcopy(observation))
        measurements = [*values, *snapshots]
        item["platform"] = _platform(item)
        item["native_product_id"] = _native_product(item)
        item["identity_status"] = "native_identity" if item["native_product_id"] else "identity_unverified"
        item["evidence_refs"] = _refs(measurements)
        item["import_record_count"] = len({v.get("evidence_id") for v in measurements if v.get("evidence_id")}) or len(values)
        if snapshots:
            item["observations"] = snapshots
        item["measurement_conflicts"] = {}
        # Conflicting duplicate imports are not extra products and must not
        # silently become a selected observation or a fabricated average.
        for field in ("category", "price", "currency", "price_is_conditional", "price_conditions", "price_basis",
                      "sales", "sales_unit", "sales_metric", "sales_window",
                      "sales_is_lower_bound", "sales_is_upper_bound", "sales_is_approximate", "sales_period_start", "sales_period_end", "collected_at", "is_estimated"):
            field_rows = measurements
            if field == "category":
                # Classification legitimately changes during later semantic
                # cleaning.  One consistent source category is a prior label,
                # not a measurement contradicting that cleaning result.  But
                # mutually inconsistent source categories may not be hidden by
                # selecting one merged import row.
                source_categories = {str(v[field]) for v in snapshots if field in v}
                field_rows = measurements if len(source_categories) > 1 else values
            observed = list(dict.fromkeys(str(v[field]) for v in field_rows if field in v))
            def comparable(value):
                if field in {"price", "sales"} and _number(value) is not None:
                    return ("number", _number(value))
                if field == "currency" and str(value).strip().casefold() in {"cny", "rmb", "人民币"}:
                    return "CNY"
                if field == "price_conditions" and isinstance(value, list):
                    return tuple(sorted(str(item) for item in value))
                return str(value)
            if len({comparable(value) for value in observed}) > 1:
                item["measurement_conflicts"][field] = observed
                item[field] = None
        if any(field in item["measurement_conflicts"] for field in
               ("price_is_conditional", "price_conditions", "price_basis")):
            item["price"] = None
        # Historical cached imports may already contain a point produced by an
        # older permissive parser.  Recheck the unchanged raw display instead of
        # certifying that stale point merely because it is a valid float.
        for field, parser in (("price", _parse_point_price), ("sales", _count_number)):
            raw_field = field + "_raw"
            invalid = [value for value in measurements if value.get(raw_field) not in (None, "")
                       and (parser(value[raw_field]) is None or
                            (_number(value.get(field)) is not None and parser(value[raw_field]) != _number(value[field])))]
            if invalid:
                item["measurement_conflicts"][raw_field] = list(dict.fromkeys(str(value[raw_field]) for value in invalid))
                item[field] = None
        currency_reviews = [_price_currency_audit(value.get("price_raw"), value.get("currency"), value.get("price_currency"))
                            for value in measurements]
        currency_problems = [review for review in currency_reviews if review["reasons"]]
        if currency_problems:
            item["price_currency_audit"] = {"status": "needs_review", "currency_inferred": False, "observations": currency_problems}
            item["measurement_conflicts"]["currency"] = list(dict.fromkeys(str(value) for review in currency_problems for value in
                [review["declared_currency"], review["secondary_declared_currency"], *review["display_currency_markers"]] if value is not None))
        if "currency" in item["measurement_conflicts"]:
            item["price"], item["currency"] = None, None
        result.append(item)
    return result


def _timestamp(value):
    if not _known(value):
        return False
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _sales_unit(value, sales_metric=None):
    unit = str(value or "unknown").strip().casefold()
    declared_metric = str(sales_metric or "unknown").strip().casefold()
    if unit == "people" and declared_metric in {"purchasers_display", "purchasers"}:
        return "purchasers"
    return {"件": "units", "件数": "units", "pieces": "units", "units_sold": "units",
            "付款人数": "purchasers", "buyers": "purchasers",
            "订单": "orders", "订单数": "orders"}.get(unit, unit)
    return {"件": "units", "件数": "units", "pieces": "units", "units_sold": "units",
            "付款人数": "purchasers", "buyers": "purchasers", "people": "purchasers",
            "订单": "orders", "订单数": "orders"}.get(metric, metric)


def _parse_point_price(value):
    """Join only a line break that splits a decimal point from its digits."""
    if not isinstance(value, str):
        return _point_price(value)
    display = re.sub(r"(?<=\d)\s*\n\s*(?=\.\d)", "", value.replace("\r\n", "\n").replace("\r", "\n"))
    return _point_price(display)


def _sales_window_known(value):
    window = str(value or "").strip().casefold()
    return bool(re.fullmatch(r"[1-9]\d*\s*(?:d|h|w|mo|days?|hours?|weeks?|months?|天|日|小时|周|月)", window))


def _sales_descriptor(row):
    declared_unit = _sales_unit(row.get("sales_unit"), row.get("sales_metric"))
    declared_metric = _sales_unit(row.get("sales_metric"))
    unit = declared_unit if _known(row.get("sales_unit")) else declared_metric
    families = {"units": "units", "units_sold_display": "units", "purchasers": "purchasers",
                "purchasers_display": "purchasers", "orders": "orders", "orders_display": "orders"}
    window = str(row.get("sales_window") or "unspecified").strip().casefold()
    start, period_end = row.get("sales_period_start"), row.get("sales_period_end")
    end = period_end or row.get("collected_at")
    reasons = []
    if not _known(row.get("platform")):
        reasons.append("platform_unknown")
    if unit not in families:
        reasons.append("sales_unit_unknown_or_not_sales")
    if ((declared_unit in families and declared_metric in families and families[declared_unit] != families[declared_metric])
            or (declared_unit in families and declared_metric in {"views", "views_display_not_sales", "gmv", "revenue"})):
        reasons.append("sales_unit_metric_conflict")
    display_units = _sales_display_units(row.get("sales_raw"))
    if (len(display_units) > 1 or (display_units and any(
            families[declaration] not in display_units for declaration in (declared_unit, declared_metric)
            if declaration in families))):
        reasons.append("sales_display_unit_conflict")
    finite_window = bool(re.fullmatch(r"[1-9]\d*\s*(?:d|h|w|mo|days?|hours?|weeks?|months?|天|日|小时|周|月)", window))
    explicit_period = _timestamp(start) and _timestamp(period_end)
    if _known(start) or _known(period_end):
        if not explicit_period:
            reasons.append("sales_period_incomplete_or_invalid")
        else:
            try:
                first = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
                last = datetime.fromisoformat(str(period_end).replace("Z", "+00:00"))
                if first >= last:
                    reasons.append("sales_period_not_positive")
            except TypeError:
                reasons.append("sales_period_timezone_inconsistent")
    if ((not finite_window and not explicit_period)
            or any(v in window for v in ("累计", "cumulative", "lifetime", "all_time", "all time", "total"))):
        reasons.append("sales_window_unknown_or_cumulative")
    if explicit_period and window in _UNKNOWN:
        window = "explicit_period"
    constraints = _sales_display_constraints(row.get("sales_raw"))
    if row.get("sales_is_lower_bound") is True or constraints["lower_bound"]:
        reasons.append("display_lower_bound")
    if row.get("sales_is_upper_bound") is True or constraints["upper_bound"]:
        reasons.append("display_upper_bound")
    if row.get("sales_is_approximate") is True or constraints["approximate"]:
        reasons.append("sales_is_approximate")
    if row.get("sales_raw") not in (None, "") and _count_number(row["sales_raw"]) is None:
        reasons.append("sales_display_not_single_count")
    sales_fields = {"sales", "sales_unit", "sales_metric", "sales_window", "sales_is_lower_bound",
                    "sales_is_upper_bound", "sales_is_approximate", "sales_period_start", "sales_period_end", "collected_at", "is_estimated"}
    if sales_fields.intersection(row.get("measurement_conflicts") or {}):
        reasons.append("sales_measurement_conflicting")
    if not _timestamp(end):
        reasons.append("observation_time_unknown")
    value = _number(row.get("sales"))
    if value is None:
        reasons.append("sales_missing_or_conflicting")
    return (row["platform"], unit, window, str(start or "unknown"), str(end or "unknown")), value, reasons


def _sales_strata(products):
    groups = defaultdict(list)
    unverified = []
    for row in products:
        key, value, reasons = _sales_descriptor(row)
        observation = {"native_product_id": row["native_product_id"], "sales": value,
                       "sales_raw": row.get("sales_raw"), "evidence_ids": row["evidence_refs"],
                       "display_sales_units": _sales_display_units(row.get("sales_raw")),
                       "sales_period_start": row.get("sales_period_start"), "sales_period_end": row.get("sales_period_end"),
                       "sales_is_lower_bound": row.get("sales_is_lower_bound"), "sales_is_upper_bound": row.get("sales_is_upper_bound"),
                       "reasons": reasons, "is_estimated": row.get("is_estimated")}
        if reasons:
            unverified.append({"platform": key[0], "sales_unit": key[1], "sales_window": key[2],
                               "observed_at": key[4], **observation})
        else:
            groups[key].append(observation)
    strata = [{"platform": p, "sales_unit": unit, "sales_window": window,
               "sales_period_start": None if start == "unknown" else start, "observed_at": end,
               "product_count": len(rows), "median": statistics.median(r["sales"] for r in rows),
               "observations": rows, "status": "same_metadata_stratum_descriptive_only",
               "comparison_limitation": "同元数据不证明直接替代或来源真实性；不跨层合并、不据此判销量不低。"}
              for (p, unit, window, start, end), rows in groups.items()]
    return strata, unverified


def _price_strata(products):
    groups = defaultdict(list)
    for row in products:
        value = _number(row.get("price"))
        if value is not None and value > 0:
            conditions = tuple(sorted(str(v) for v in row.get("price_conditions", []) if v))
            conditional = row.get("price_is_conditional") is True or bool(conditions)
            observed_at = str(row.get("collected_at") or "unknown")
            observation_date = "unknown"
            if _timestamp(observed_at):
                observation_date = datetime.fromisoformat(observed_at.replace("Z", "+00:00")).date().isoformat()
            groups[(row["platform"], str(row.get("currency") or "unspecified"), conditional,
                    conditions, observation_date)].append((value, row, observed_at))

    def timestamp_order(value):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    strata = []
    for (platform, currency, conditional, conditions, observation_date), rows in groups.items():
        timestamps = sorted({observed_at for _, _, observed_at in rows if _timestamp(observed_at)},
                            key=timestamp_order)
        start = timestamps[0] if timestamps else None
        end = timestamps[-1] if timestamps else None
        product_references = []
        seen_references = set()
        for _, row, _ in rows:
            reference = (row.get("native_product_id"), tuple(_refs([row])))
            if reference in seen_references:
                continue
            seen_references.add(reference)
            product_references.append({"native_product_id": row.get("native_product_id"),
                                       "evidence_ids": _refs([row])})
        strata.append({"platform": platform, "currency": currency,
                       "observation_date": observation_date,
                       "observed_at": end if start == end else None,
                       "observed_at_start": start, "observed_at_end": end,
                       "product_count": len(rows),
                       "price_is_conditional": conditional, "price_conditions": list(conditions),
                       "median": statistics.median(value for value, _, _ in rows),
                       "min": min(value for value, _, _ in rows),
                       "max": max(value for value, _, _ in rows),
                       "native_product_ids": list(dict.fromkeys(row.get("native_product_id") for _, row, _ in rows
                                                                   if row.get("native_product_id"))),
                       "product_references": product_references,
                       "evidence_ids": _refs([row for _, row, _ in rows]),
                       "status": "conditional_listing_price_not_unconditional_comparable_price" if conditional else
                                 "observed_listing_prices_not_purchase_willingness_or_optimal_price"})
    return strata


def _feedback(rows, videos):
    aliases = analysis._wave2_parent_aliases(videos)
    parents = defaultdict(list)
    for video in videos:
        for identifier in analysis._wave2_parent_identifiers(video):
            parents[(analysis._wave2_platform(video.get("platform")), identifier)].append(video)
    eligible, exclusions = [], Counter()
    for row in rows:
        reason = None
        if not _retained(row):
            reason = "not_retained"
        elif row.get("analysis_method") != "llm_semantic_cleaning":
            reason = "semantic_or_scope_review_missing"
        elif row.get("context_relevance") == "contextual":
            candidates = parents.get((analysis._wave2_platform(row.get("platform")), str(row.get("parent_evidence_id") or "")), [])
            quote = str(row.get("parent_quote") or "").strip()
            if (row.get("parent_product_relevance") not in {"in_scope_product", "selected_product"}
                    or not quote or not any(_retained(p) and p.get("relevance") not in {"irrelevant", "uncertain", "off_topic"}
                        and quote in str(p.get("title") or "") + "\n" + str(p.get("summary") or "") for p in candidates)):
                reason = "contextual_parent_unverified"
        elif row.get("context_relevance") != "direct":
            reason = "comment_scope_unverified"
        parent = analysis._wave2_parent_content_id(row, aliases)
        if not reason and parent is None:
            reason = "parent_content_missing"
        if reason:
            exclusions[reason] += 1
        else:
            eligible.append({**row, "parent_content_id": parent})
    return eligible, dict(exclusions)


def analyze_wave1(bundle, brief, use_llm=True):
    """Return review candidates; use_llm is accepted but never initiates a call."""
    categories = list(dict.fromkeys(str(v) for v in brief.get("categories", []) if v))
    products = _products(analysis._metadata(bundle.get("products", []), "product"))
    videos = [r for r in analysis._metadata(bundle.get("videos", []), "video") if _retained(r)]
    comments = analysis._metadata(bundle.get("comments", []), "comment")
    adaptive = _adaptive_sampling(bundle)
    sampling_policy = bundle.get("sampling_policy") or (bundle.get("sampling_plan") or {}).get("version")
    if adaptive:
        for row in comments + videos:
            row["platform"] = _feedback_stratum_key(row)[0]
    feedback, excluded = _feedback(comments, videos)
    survey = bundle.get("survey") or {}
    ranking = []
    for category in categories:
        items = [r for r in products if r.get("category") == category]
        records = [r for r in feedback if r.get("category") == category]
        category_videos = [r for r in videos if r.get("category") == category]
        social_records = [r for r in records if _is_social_stratum(r, analysis._wave2_platform(r.get("platform")))]
        social_status = ("synthetic_backtest_feedback_not_market_evidence"
                         if any(r.get("synthetic") is True for r in social_records + category_videos)
                         else "observed_review_labels_not_market_prevalence" if social_records or category_videos else "unknown")
        strata, unknown_sales = _sales_strata(items)
        interest, basis = analysis._survey_interest(survey, category) if survey.get("status") != "not_applicable" else (None, None)
        survey_evidence = {"status": "disabled" if survey.get("status") == "disabled" else "broad_category_prior_only" if basis and basis["inherited"] else "direct_candidate_preference" if basis else "unknown",
                           "interest_percent": interest, "basis": basis, "sample_size": survey.get("sample_size", 0),
                           "prediction_status": "not_collected_by_choice" if survey.get("status") == "disabled" else "pending_linked_forward_outcomes"}
        evidence_ids = _refs(items + records + category_videos)
        if basis and basis.get("evidence_id"):
            evidence_ids.append(basis["evidence_id"])
        sampling_evidence = {}
        if adaptive:
            strata_feedback = _feedback_strata(records, bundle.get("sources", []))
            commerce_feedback = [r for r in records if _feedback_stratum_key(r, bundle.get("sources", []))[1] == "ecommerce"]
            sampling_evidence = {
                "feedback_strata": strata_feedback,
                "commerce_feedback_evidence": {
                    "reviewed_comment_count": len(commerce_feedback),
                    "observed_product_parent_count": len({r["parent_content_id"] for r in commerce_feedback}),
                    "evidence_ids": _refs(commerce_feedback),
                    "status": "observed_review_labels_not_buyer_prevalence" if commerce_feedback else "unknown",
                    "strata": [r for r in strata_feedback if r["source_kind"] == "ecommerce"]},
                "purchase_signal_evidence": _purchase_signal_evidence(items),
                "decision_evidence": _decision_evidence(items, records, strata),
            }
        ranking.append({"category": category, "hot_score": None, "potential_score": None, "rank": None,
                        "ranking_status": "descriptive_evidence_no_composite", "score_scope": "unscored_research_candidate",
                        "eligible_for_selection": bool(items) and category != brief.get("category"),
                        "selection_limitation": "仅可选作第二波研究对象，不代表销量不低、低竞争或盈利已通过。" if items else "没有保留的具体商品证据，不能进入第二波。",
                        "evidence_ids": list(dict.fromkeys(evidence_ids)),
                        "raw_metrics": {"product_count": len(items), "comment_count": len(records),
                                        "video_count": len(category_videos), "semantic_comment_count": len(records),
                                        "product_identity_unverified_count": sum(r["identity_status"] == "identity_unverified" for r in items)},
                        "sales_strata": strata, "unverified_sales_observations": unknown_sales,
                        "price_strata": _price_strata(items), "survey_evidence": survey_evidence,
                        "social_evidence": {"reviewed_comment_count": len(social_records),
                                            "observed_parent_content_count": len({r["parent_content_id"] for r in social_records}),
                                            "video_count": len(category_videos), "pain_statistics": None,
                                            "evidence_ids": _refs(social_records + category_videos),
                                            "status": social_status},
                        "source_status": {"commerce": "observed" if items else "unknown",
                                          "social": "synthetic_backtest" if social_status == "synthetic_backtest_feedback_not_market_evidence"
                                          else "observed" if social_records or category_videos else "unknown",
                                          "survey": survey_evidence["status"]},
                        "gates": {"sales": {"status": "unknown", "reason": "可比描述不等于销量门槛或未来需求验证。"},
                                  "competition": {"status": "unknown", "reason": "采集商品数不是市场竞争密度。"},
                                  "profitability": {"status": "unknown", "reason": "无成本、转化与后续毛利验证。"}},
                        "measurement_conflicts": [{"evidence_ids": r["evidence_refs"], "fields": r["measurement_conflicts"]}
                                                  for r in items if r["measurement_conflicts"]],
                         **sampling_evidence})
    expectations = bundle.get("consumer_expectations") or {}
    return {"logic_version": LOGIC_VERSION, "scoring_version": LOGIC_VERSION,
            "pain_aggregation_policy": analysis.PAIN_AGGREGATION_POLICY,
            "method": "evidence_first_candidate_review", "selection_policy": SELECTION_POLICY,
            "score_status": "not_scored_unvalidated_weights", "ranking": ranking,
            "ranking_status": "brief_order_not_commercial_rank", "weights": {},
            "signal_validation": {"status": "pending_linked_forward_outcomes", "empirical_weights": None,
                                  "predictive_backtest_completed": False},
            "recommendation": {"category": None, "classification": "HYPOTHESIS", "method": SELECTION_POLICY,
                               "llm_status": "not_required", "requires_confirmation": True, "evidence_ids": [],
                               "rationale": "三源经验权重未校准；请按分开呈现的证据确认第二波研究对象，不自动签发商业推荐。"},
            "comment_scope_audit": {"input_comment_count": len(comments), "eligible_comment_count": len(feedback),
                                    "excluded_comment_counts": excluded},
            "product_evidence_audit": {"retained_import_record_count": sum(_retained(r) for r in bundle.get("products", [])),
                                       "deduplicated_or_unresolved_observation_count": len(products),
                                       "native_product_count": sum(r["native_product_id"] is not None for r in products),
                                       "identity_unverified_observation_count": sum(r["native_product_id"] is None for r in products),
                                       "unassigned_product_evidence": [{"evidence_ids": r["evidence_refs"], "measurement_conflicts": r["measurement_conflicts"]}
                                                                       for r in products if r.get("category") not in categories]},
            "consumer_expectations": {k: expectations[k] for k in ("summary", "ranking", "limitations") if k in expectations},
            "caveats": [*bundle.get("limitations", []), "电商、社媒和问卷分别描述，不相加成潜力分；候选按任务书顺序展示。",
                        "父内容去重不证明独立用户或来源独立；本次不新增语义判断，不把旧清洗标签认证为真值。",
                        "未知销量窗口、单位、观察时间与累计下限展示保留原记录，不能作为可比成交量。",
                        "商品价格和问卷年龄/溢价意向没有个体成交联结，不构造年龄×价格购买关系。",
                        "数据缺口和商业门槛不能由其他来源的高曝光或兴趣补偿。"],
             **({"sampling_policy": sampling_policy,
                 "feedback_strata": _feedback_strata(feedback, bundle.get("sources", [])),
                 "purchase_signal_evidence": _purchase_signal_evidence(products),
                 "cross_wave_evidence_audit": deepcopy(bundle.get("cross_wave_evidence_audit") or
                                                       {"status": "not_assessed"})} if adaptive else {}),
             **analysis._scope(bundle)}
