"""Run-bound original comment projection and literal product mentions."""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from mvp.pipeline.product_taxonomy import form_evidence
from mvp.services.review_rules import clean_value

_REVIEW_STATUS = "not_reviewed"
_DISPLAY_STATUS = "sample_observation_pending_review"


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", clean_value(value)).strip()


def _original_text(value: Any) -> str:
    """Preserve all source whitespace while rejecting null-like placeholders."""
    if value is None:
        return ""
    result = str(value)
    return "" if result.strip().casefold() in {"nan", "nat", "none", "null", "<na>"} else result


def _query_value(row: dict[str, Any], key: str) -> str:
    query = row.get("query")
    return _text(query.get(key)) if isinstance(query, dict) else ""


def _museum(row: dict[str, Any]) -> str:
    return _query_value(row, "institution") or "未标注博物馆"


def _comment_row(row: dict[str, Any]) -> dict[str, Any] | None:
    original_text = _original_text(row.get("original_text")) or _original_text(row.get("text"))
    text = original_text
    if not text.strip():
        return None
    evidence_id = _text(row.get("evidence_id")) or _text(row.get("id"))
    return {
        "id": _text(row.get("id")) or evidence_id,
        "evidence_id": evidence_id,
        "text": text,
        "original_text": original_text,
        "platform": _text(row.get("platform")) or "未标注",
        "platform_label": _text(row.get("platform_label")) if row.get("synthetic") is True
            and row.get("platform") == "synthetic_fixture" else "",
        "parent_title": _text(row.get("parent_title")),
        "parent_heritage_quote": _text(row.get("parent_heritage_quote")),
        "museum": _museum(row),
        "source_url": _text(row.get("source_url")),
        "collected_at": _text(row.get("collected_at")),
        "review_status": _text(row.get("comment_semantic_status")) or _REVIEW_STATUS,
        "display_status": _DISPLAY_STATUS,
        "usable_as_research_finding": bool(row.get("usable_as_research_finding", False)),
        "synthetic": bool(row.get("synthetic", False)),
        "historical": bool(row.get("historical", False)),
        "source_kind": "registered_social_comment",
        "cleaning_status": "deduplicated_source_preserved_observation",
        "classification_status": "not_semantically_reviewed",
    }


def _minimal_evidence(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": row.get("evidence_id"),
        "id": row.get("id"),
        "text": row.get("text", ""),
        "platform": row.get("platform", "未标注"),
        "museum": row.get("museum", "未标注博物馆"),
        "parent_title": row.get("parent_title", ""),
        "parent_heritage_quote": row.get("parent_heritage_quote", ""),
        "source_url": row.get("source_url", ""),
        "review_status": row.get("review_status", _REVIEW_STATUS),
        "display_status": row.get("display_status", _DISPLAY_STATUS),
        "usable_as_research_finding": bool(row.get("usable_as_research_finding", False)),
    }


def _product_heat(comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Count literal product-form mentions attached to comment parent content."""
    groups: dict[str, dict[str, Any]] = {}
    for row in comments:
        source = " ".join(
            value for value in (row.get("parent_title"), row.get("parent_heritage_quote"), row.get("text")) if value
        )
        forms = form_evidence({"title": source})
        for match in forms:
            label = match["category"]
            group = groups.setdefault(label, {"members": {}, "museums": defaultdict(dict)})
            evidence_id = row.get("evidence_id") or row.get("id")
            group["members"].setdefault(evidence_id, row)
            museum = row.get("museum") or "未标注博物馆"
            group["museums"][museum].setdefault(evidence_id, row)
    denominator = len(comments)
    output = []
    for label, group in groups.items():
        members = list(group["members"].values())
        evidence = [_minimal_evidence(row) for row in members[:20]]
        n = len(members)
        museum_breakdown = [
            {"museum": museum, "n": len(rows), "comment_count": len(rows)}
            for museum, rows in sorted(group["museums"].items(), key=lambda item: (-len(item[1]), item[0]))
        ]
        output.append({
            "mention_label": label,
            "label": label,
            "product_form": label,
            "n": n,
            "count": n,
            "mention_count": n,
            "denominator": denominator,
            "ratio": round(n / denominator, 6) if denominator else None,
            "evidence_count": len(evidence),
            "evidence": evidence,
            "evidence_ids": [row["evidence_id"] for row in members],
            "museum_breakdown": museum_breakdown,
            "heat_basis": "comment_parent_title_heritage_quote_or_text_literal_form_mention",
            "review_status": _REVIEW_STATUS,
            "display_status": _DISPLAY_STATUS,
            "usable_as_research_finding": False,
            "limitation": "评论样本关联父内容中的明确商品形态提及频次，不是销量、付款人数或总体市场热度。",
        })
    return sorted(output, key=lambda item: (-item["n"], item["mention_label"]))
