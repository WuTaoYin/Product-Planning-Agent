"""Read-only presentation of bound, unconfirmed feedback and sales observations.

These projections never promote a cleaning decision or create a new claim.  A
pending topic is an index into the original comments, and sales retain their
source's displayed unit, period and bounds.
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict

from .analysis import _wave2_parent_aliases, _wave2_parent_content_id, _wave2_platform
from .evidence_analysis import _products, _sales_descriptor
from .measurement_semantics import _count_number, _sales_display_constraints


SALES_NOTE = ("展示本波商品页面采集到的原始销售口径，付款人数不等于销量；未注明周期的记录不能换算月销量。"
              "带 + 的数值为展示下限，未知不补零。区间仅表示页面数值所在位置，不跨平台或不同单位、周期加总销售量。")


def _identity(prefix, value):
    return prefix + hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _original(row):
    text = row.get("original_text", row.get("text"))
    return text if isinstance(text, str) and text.strip() and text == row.get("text") else None


def _bands(rows):
    counts = Counter()
    for row in rows:
        value = row["sales_value"]
        if value is None:
            continue
        label = "0" if value == 0 else "1–9" if value < 10 else "10–49" if value < 50 else "50–99" if value < 100 else "100+"
        counts[label] += 1
    return [{"label": label, "count": counts[label]} for label in ("0", "1–9", "10–49", "50–99", "100+")]


def pending_feedback(bundle, wave, selected, formal_ids, record_factory):
    """Keep source-bound candidates visible without changing formal pain counts."""
    groups, signals, counts = defaultdict(dict), [], Counter()
    aliases = _wave2_parent_aliases(bundle.get("videos", []))
    for row in bundle.get("comments", []):
        original = _original(row)
        platform = _wave2_platform(row.get("platform"))
        if not original or not row.get("evidence_id") or not platform:
            continue
        if wave == 2 and row.get("category") != selected:
            continue
        proposed = row.get("pain_points_proposed", row.get("pain_points_raw", []))
        if not isinstance(proposed, list):
            continue
        audits = row.get("pain_claim_audit")
        audits = audits if isinstance(audits, list) else []
        by_pain = {a.get("pain"): a for a in audits if isinstance(a, dict)
                   and a.get("evidence_id") == row["evidence_id"]}
        parent_id = _wave2_parent_content_id({**row, "platform": platform}, aliases)
        for label in dict.fromkeys(p for p in proposed if isinstance(p, str) and p.strip()):
            counts["proposed_claim_count"] += 1
            audit = by_pain.get(label, {})
            quote = audit.get("evidence_quote", audit.get("support_quote"))
            quote_valid = isinstance(quote, str) and bool(quote.strip()) and quote in original
            decision = audit.get("decision") if quote_valid else "needs_review"
            if (decision == "supported" and audit.get("publishable") is True
                    and row["evidence_id"] in formal_ids):
                counts["published_claim_count"] += 1
                continue
            record = {**record_factory(row, platform, wave), "parent_content_id": parent_id,
                      "proposed_pain": label, "audit_decision": decision,
                      "model_decision": audit.get("model_decision"), "statement_type": audit.get("statement_type"),
                      "target": audit.get("target"), "evidence_quote": quote if quote_valid else None,
                      "local_gate": audit.get("local_gate") if isinstance(audit.get("local_gate"), dict) else {},
                      "scope_status": row.get("context_relevance", "unverified"),
                      "cleaning_keep": row.get("keep"), "review_status": "needs_review",
                      "usable_as_research_finding": False,
                      "reason": audit.get("reason") if quote_valid else "痛点提议未保存可核对的逐条复核引文，保留原文待核。"}
            if decision == "not_supported":
                counts["rejected_claim_count"] += 1
                signals.append({**record, "review_status": "not_supported"})
                continue
            # An explicitly out-of-scope comment is visible in feedback details,
            # not a candidate product pain merely because it contains a label.
            if row.get("context_relevance") == "off_topic":
                counts["out_of_scope_claim_count"] += 1
                signals.append({**record, "review_status": "out_of_scope"})
                continue
            counts["pending_claim_count"] += 1
            if decision == "supported":
                record["reason"] = (str(record.get("reason") or "") +
                    "；该评论未通过本波正式痛点范围，当前只作为待核候选。")
            record["audit_decision"] = "needs_review"
            groups[label][row["evidence_id"]] = record
    topics = []
    for label, members in groups.items():
        reviews = list(members.values())
        parents = {r["parent_content_id"] for r in reviews if r.get("parent_content_id")}
        topics.append({"id": _identity("pending:", label), "pain": label,
            "count": len(reviews), "comment_count": len(reviews), "parent_content_count": len(parents),
            "parent_content_ids": sorted(parents), "evidence_ids": list(members), "reviews": reviews,
            "statistical_unit": "comment", "ratio": None, "denominator": None,
            "review_status": "needs_review", "usable_as_research_finding": False,
            "reason": "此处展示待核原文和归类提议，不计入已确认痛点及其占比。"})
    topics.sort(key=lambda item: (-item["comment_count"], item["pain"]))
    summary = {key: counts[key] for key in ("proposed_claim_count", "published_claim_count",
        "pending_claim_count", "rejected_claim_count", "out_of_scope_claim_count")}
    summary.update(status="needs_review" if topics else "completed", scope="current_bound_analysis_comments",
        pending_comment_count=len({r["evidence_id"] for topic in topics for r in topic["reviews"]}),
        note="候选项按评论原文保留；同条评论可有多个提议。待核包含范围或语义尚未确认的记录，不表示问题已经发生。")
    return {"pending_pain_points": topics, "feedback_signals": signals, "semantic_review": summary}


def sales_distribution(bundle, wave, selected):
    """Describe one deduplicated product at a time; never sum sales values."""
    products, platforms = [], defaultdict(list)
    bound_rows = {row.get("evidence_id"): row for row in bundle.get("products", []) if isinstance(row, dict)}
    for row in _products(bundle.get("products", [])):
        if wave == 2 and row.get("category") != selected:
            continue
        platform = row.get("platform", "unknown")
        if platform not in {"taobao", "tmall", "jd"}:
            continue
        # Identity resolution records conflicts among historical observations.
        # That invalidates an aggregate, but must not erase the raw display and
        # unit in the current bound row. Present that observation explicitly.
        observed = bound_rows.get(row.get("evidence_id"), row)
        _, value, reasons = _sales_descriptor({**observed, "platform": platform})
        raw = observed.get("sales_raw")
        constraints = _sales_display_constraints(raw)
        # A raw display may be present even if its count is ambiguous. Preserve
        # it for humans but do not put it in a numeric band.
        present = raw not in (None, "") or value is not None
        conflict = bool(set(row.get("measurement_conflicts") or {}).intersection({
            "sales", "sales_raw", "sales_unit", "sales_metric", "sales_window",
            "sales_is_lower_bound", "sales_is_upper_bound", "sales_is_approximate"}))
        display_value = _count_number(raw) if raw not in (None, "") else value
        display_conflict = display_value is not None and value is not None and display_value != value
        if display_conflict:
            display_value = None
        item = {"id": row.get("evidence_id") or _identity("product:", str(row.get("id"))),
            "evidence_id": row.get("evidence_id"), "evidence_ids": row.get("evidence_refs", []),
            "native_product_id": row.get("native_product_id"), "title": row.get("name", row.get("title", "")),
            "platform": platform, "category": row.get("category"), "source_url": row.get("source_url"),
            "collected_at": observed.get("collected_at"), "sales_raw": raw, "sales_value": display_value,
            "sales_unit": observed.get("sales_unit"), "sales_metric": observed.get("sales_metric"),
            "sales_window": observed.get("sales_window") or "unspecified",
            "sales_period_start": observed.get("sales_period_start"), "sales_period_end": observed.get("sales_period_end"),
            "sales_is_lower_bound": observed.get("sales_is_lower_bound") is True or constraints["lower_bound"],
            "sales_is_upper_bound": observed.get("sales_is_upper_bound") is True or constraints["upper_bound"],
            "sales_is_approximate": observed.get("sales_is_approximate") is True or constraints["approximate"],
            "is_estimated": observed.get("is_estimated"),
            "sales_status": "conflicting" if display_conflict else "observed_display" if present else "missing",
            "comparison_status": "historical_measurement_conflicts" if conflict else "comparable_metadata_only" if not reasons else "raw_display_only",
            "comparison_reasons": list(dict.fromkeys([*reasons, *(["historical_measurement_conflicts"] if conflict else [])])),
            "measurement_conflicts": row.get("measurement_conflicts") or {},
            "observation_basis": "current_bound_product_row_display",
            "sales_observations": [{key: observation.get(key) for key in ("evidence_id", "source_url", "collected_at",
                "sales", "sales_raw", "sales_unit", "sales_metric", "sales_window", "sales_is_lower_bound",
                "sales_is_upper_bound", "sales_is_approximate")} for observation in row.get("observations", [])
                if isinstance(observation, dict)],
            "synthetic": bool(row.get("synthetic")), "historical": bool(row.get("historical"))}
        products.append(item)
        platforms[platform].append(item)
    summaries = []
    for platform, rows in sorted(platforms.items()):
        strata = defaultdict(list)
        for row in rows:
            if row["sales_status"] != "missing":
                strata[(row["sales_unit"], row["sales_metric"], row["sales_window"])].append(row)
        grouped = [{"sales_unit": unit, "sales_metric": metric, "sales_window": window,
            "observed_count": len(members), "bands": _bands(members)}
            for (unit, metric, window), members in strata.items()]
        observed = sum(row["sales_status"] != "missing" for row in rows)
        summaries.append({"platform": platform, "product_count": len(rows), "observed_count": observed,
            "missing_count": len(rows) - observed, "numeric_display_count": sum(row["sales_value"] is not None for row in rows),
            "lower_bound_count": sum(row["sales_is_lower_bound"] for row in rows),
            "conflicting_count": sum(row["sales_status"] == "conflicting" for row in rows),
            "sales_units": sorted({str(row["sales_unit"]) for row in rows if row["sales_unit"]}),
            "sales_windows": sorted({row["sales_window"] for row in rows}),
            "bands": _bands(rows) if len(strata) <= 1 else [], "strata": grouped,
            "band_status": "single_display_metadata_stratum" if len(strata) <= 1 else "mixed_display_metadata_use_strata",
            "band_meaning": "商品页面数值分布；+、上下限及近似值保持原标记，不是精确销量区间。"})
    return {"platforms": summaries, "products": products, "note": SALES_NOTE,
            "statistical_unit": "deduplicated_product", "scope": "current_bound_analysis_products"}
