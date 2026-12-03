"""Evidence-bound product-form discovery and explicit adoption of reviewed labels.

This module supplies data preparation, not scoring. Sources and model suggestions
remain intact. Discovery happens before ranking; adopting a suggestion requires
both a successful semantic review and an exact product-form span in source text.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

from .taxonomy import FORMS, canvas_bag_evidence

VERSION = "product_form_evidence_v2"

# Literal product forms only: cultural motifs and gift/marketing words are not
# classes. Keep genuine multiple-form products ambiguous rather than guessing.
FORM_ALIASES = {
    **FORMS,
    "小夜灯": ["小夜灯", "书灯", "床头灯"],
    "茶杯": ["茶杯", "主人杯", "对杯"],
    "随身镜": ["随身镜", "化妆镜", "折叠镜", "小镜子"],
    "考古盲盒": ["考古盲盒", "考古挖掘", "考古挖宝", "文物挖掘"],
    "台历": ["台历", "摇摇历"],
    "折扇": ["折扇"],
    "卷轴画": ["卷轴画"],
    "香薰": ["香薰"],
    "手机壳": ["手机壳"],
    "雨伞": ["雨伞", "晴雨伞"],
}


def _source_text(row):
    return str(row.get("name") or row.get("product_name") or row.get("title") or "")


def form_evidence(row, allowed_categories=None):
    """Return literal source spans; no AI suggestion is used as source evidence."""
    text = _source_text(row)
    allowed = None if allowed_categories is None else set(allowed_categories)
    aliases = dict(FORM_ALIASES)
    if allowed is not None:
        aliases.update({name: aliases.get(name, [name]) for name in allowed})
    hits = [(form, alias) for form, names in aliases.items()
            if form != "帆布包" and (allowed is None or form in allowed)
            for alias in names if alias and alias in text]
    if allowed is None or "帆布包" in allowed:
        hits.extend(("帆布包", span) for span in canvas_bag_evidence(text))
    # E.g. "毛绒公仔" is one form, not both 毛绒玩偶 and 手办.
    hits = [(form, alias) for form, alias in hits
            if not any(alias != other and alias in other for _, other in hits)]
    grouped = {}
    for form, alias in hits:
        grouped.setdefault(form, []).append(alias)
    return [{"category": form, "source_field": "name_or_title",
             "evidence_spans": list(dict.fromkeys(spans))}
            for form, spans in grouped.items()]


def discover_product_forms(products, existing_categories=None):
    """Publish all observed forms before scoring, with ambiguity and evidence.

    Counts describe observed records, never sales, independent shops or market
    share. A record with several literal forms is not assigned to one by order.
    """
    existing = list(dict.fromkeys(existing_categories or []))
    counts, unique_counts, rows = Counter(), Counter(), []
    for row in products:
        matches = form_evidence(row)
        for match in matches:
            counts[match["category"]] += 1
        if len(matches) == 1:
            unique_counts[matches[0]["category"]] += 1
        rows.append({"evidence_id": row.get("evidence_id"), "id": row.get("id"),
                     "platform": row.get("platform"), "name": _source_text(row),
                     "matches": matches,
                     "status": "unique" if len(matches) == 1 else "ambiguous" if matches else "unclassified"})
    observed = sorted(counts)
    return {"version": VERSION, "observed_categories": observed,
            "suggested_categories": [name for name in observed if name not in existing],
            "categories": existing + [name for name in observed if name not in existing],
            "records": rows,
            "summary": {"input_count": len(rows), "unique_count": sum(r["status"] == "unique" for r in rows),
                        "ambiguous_count": sum(r["status"] == "ambiguous" for r in rows),
                        "unclassified_count": sum(r["status"] == "unclassified" for r in rows),
                        "form_record_counts": dict(counts), "unique_form_record_counts": dict(unique_counts)},
            "note": "标题中明确出现的产品形态发现；多形态不强归类，数量为采样记录数，不代表销量或市场份额。"}


def apply_reviewed_product_categories(cleaned, brief):
    """Explicit, audited adoption AFTER clean_products and classify_bundle.

    Only retainable, successfully AI-reviewed records with a literal form span
    can adopt an allowed model suggestion. Existing evidence-based assignments
    are preserved; a conflicting suggestion is recorded, not applied.
    """
    result = deepcopy(cleaned)
    allowed = set(brief.get("categories") or [])
    selected = brief.get("selected") or brief.get("selected_product")
    if selected:
        allowed = {selected}
    audit = []
    for row in result.get("rows", []):
        old = row.get("category")
        suggestion = row.get("suggested_category")
        matches = form_evidence(row, allowed)
        matched = {match["category"]: match for match in matches}
        previous = row.get("category_application_audit") or {}
        if (row.get("category_correction_applied") is True and old == suggestion and suggestion in matched
                and previous.get("method") == VERSION and previous.get("status") == "applied"):
            audit.append(previous)
            continue
        status = "not_requested"
        if not row.get("keep") or row.get("relevant") is not True or row.get("analysis_method") != "llm_product_semantic_cleaning":
            status = "not_successfully_reviewed"
        elif row.get("attribute_consistency") == "conflicting":
            status = "attribute_conflict"
        elif suggestion not in allowed:
            status = "missing_or_disallowed_suggestion"
        elif suggestion not in matched:
            status = "no_literal_product_form_evidence"
        elif old in allowed and old != suggestion:
            status = "existing_assignment_conflict"
        elif old == suggestion:
            status = "already_assigned"
        else:
            status = "applied"
            row.setdefault("source_category", old)
            row.setdefault("original_category", old)
            row["category"] = suggestion
            row["category_corrected"] = suggestion
            row["category_correction_applied"] = True
        decision = {"method": VERSION, "status": status, "original_analysis_category": old,
                    "suggested_category": suggestion, "evidence_id": row.get("evidence_id"),
                    "evidence": matched.get(suggestion), "selected_scope": selected}
        row["category_application_audit"] = decision
        audit.append(decision)
    applied = sum(item["status"] == "applied" for item in audit)
    result["category_application"] = {"version": VERSION, "applied_count": applied, "decisions": audit}
    result["category_changes_applied"] = bool(applied) or bool(result.get("category_changes_applied"))
    result.setdefault("summary", {})["category_application_count"] = applied
    return result
