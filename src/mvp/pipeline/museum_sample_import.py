"""Explicit structure adapter for frozen museum sample journals, never approval."""
from __future__ import annotations

from copy import deepcopy
import re

ADAPTER = "museum_sample_v1"
_PLATFORMS = {"product": {"taobao", "tmall", "jd"},
              "comment": {"douyin", "bilibili", "xiaohongshu", "weibo"},
              "video": {"douyin", "bilibili", "xiaohongshu", "weibo"}}
_PRODUCT_FIELDS = (
    "price_raw", "price_currency", "price_basis", "price_conditions", "price_is_conditional",
    "price_checkout_verified", "sales_raw", "sales_count", "sales_lower_bound",
    "sales_is_lower_bound", "sales_is_approximate", "sales_metric", "sales_window",
    "sales_unit", "sales_observations", "canonical_product_key", "association_status",
    "qualification_status", "scope_review_method", "scope_title_matches", "observed_at",
    "observation_id", "raw_observation_index", "price_conditions", "source_position",
    "collector_version", "query_id", "query_platform", "search_keyword", "museum_stratum",
    "form_stratum", "price_checkout_verified")
_COMMENT_FIELDS = (
    "parent_id", "parent_evidence_id", "parent_title", "parent_heritage_quote",
    "parent_relevance_model", "parent_content_basis", "dedup_key", "identity_basis",
    "collection_id", "schema_version", "published_at", "published_at_source_field",
    "source_position", "original_text_basis", "privacy_redactions", "request_started_at",
    "request_finished_at", "operation_id", "raw_response", "comment_semantic_status",
    "usable_as_research_finding", "query", "comment_level", "comment_level_values",
    "comment_level_conflict", "parent_comment_id", "native_comment_id", "canonical_comment_id",
    "canonical_parent_id", "observations", "observation_count", "historical", "collected_at",
    "same_text_distinct_native_ids", "legacy_observation_ambiguous", "parent_identity_conflict")
_PUBLICATION_FIELDS = ("desc", "description", "text", "content", "title", "name",
                       "id", "bvid", "aweme_id", "note_id", "noteId", "is_video",
                       "type", "note_type", "url", "source_url", "href", "tags")


def normalize_sample_rows(rows, kind, category, brief, source, normalize):
    """Keep source identities and measurements; all semantic decisions are fresh.

    This opt-in adapter only accepts explicit non-synthetic known-platform rows.
    It preserves the entire imported row in raw and never interprets a saved
    model summary as publication text or reuses saved model approval.
    """
    if kind not in _PLATFORMS:
        raise ValueError("Unsupported museum sample kind")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("synthetic") is not False:
            raise ValueError("Museum sample rows require explicit synthetic=false")
        evidence = row.get("evidence_id")
        if not isinstance(evidence, str) or not re.fullmatch(r"[A-Za-z0-9_:.-]{1,160}", evidence):
            raise ValueError("Museum sample evidence_id is missing or invalid")
        if evidence in seen:
            raise ValueError("Duplicate museum sample evidence_id")
        seen.add(evidence)
        if row.get("platform") not in _PLATFORMS[kind] or not str(row.get("id") or "").strip():
            raise ValueError("Museum sample platform and native/observation identity are required")
    result = []
    for position, row in enumerate(rows, 2):
        value = normalize(row, kind, category, brief, source, position)
        value.update(id=str(row["id"]), evidence_id=row["evidence_id"], raw=deepcopy(row),
                     source_adapter=ADAPTER, original_source_id=row.get("source_id"),
                     original_source_row=row.get("source_row"),
                     imported_evidence_semantics="structure_only_not_fresh_semantic_approval")
        if kind == "product":
            for key in _PRODUCT_FIELDS:
                if key in row:
                    value[key] = deepcopy(row[key])
            if row.get("price_currency") is not None:
                value["currency"] = row["price_currency"]
        elif kind == "comment":
            for key in _COMMENT_FIELDS:
                if key in row:
                    value[key] = deepcopy(row[key])
            value["text"] = row.get("text", value["text"])
            value["original_text"] = row.get("original_text", value["text"])
            value["comment_semantic_status"] = "not_reviewed"
            value["usable_as_research_finding"] = False
        else:
            value["import_observations"] = [deepcopy(row)]
            upstream = row.get("raw") if isinstance(row.get("raw"), dict) else {}
            published = {key: deepcopy(upstream[key]) for key in _PUBLICATION_FIELDS if key in upstream}
            # The captured top-level title and URL are source metadata too.
            published.setdefault("title", row.get("title", ""))
            published.setdefault("source_url", row.get("source_url", ""))
            published.setdefault("is_video", row.get("is_video", row["platform"] != "weibo"))
            value["original_publication_fields"] = published
            value["title"] = str(published.get("title") or "")
            value["is_video"] = published["is_video"] is not False
            value.update(summary="", summary_origin="unavailable", content_basis="metadata_only",
                         relevance="pending_content", relevance_model=None,
                         published_content_policy="caption_only")
            if value["is_video"]:
                from .video_policy import apply_video_content_policy
                policy = apply_video_content_policy(published, value["platform"], "caption")
                for key in ("summary", "summary_origin", "content_basis", "relevance",
                            "video_caption_source_field", "video_caption_source_url",
                            "video_caption_scope", "video_content_disclaimer"):
                    if key in policy:
                        value[key] = policy[key]
            else:
                text = next((published[key] for key in ("desc", "description", "text", "content", "title")
                             if isinstance(published.get(key), str) and published[key].strip()), "")
                if text:
                    value.update(summary=text, summary_origin="source_text_not_video_summary",
                                 content_basis="platform_text_post", relevance="pending_ai_screening")
        result.append(value)
    return result


def reconcile_sample_parents(bundle):
    """Resolve native-parent aliases after deduplication, preserving old IDs."""
    parents = {(row.get("platform"), str(row.get("id"))): row
               for row in bundle.get("videos", [])}
    for comment in bundle.get("comments", []):
        if comment.get("source_adapter") != ADAPTER:
            continue
        parent_id = str(comment.get("parent_id") or comment.get("product_id") or "")
        parent = parents.get((comment.get("platform"), parent_id))
        original = comment.get("original_parent_evidence_id") or comment.get("parent_evidence_id")
        if parent is None or not original or original not in {parent.get("evidence_id"), *parent.get("evidence_refs", [])}:
            raise ValueError("Museum sample comment parent cannot be resolved to a captured evidence alias")
        comment["original_parent_evidence_id"] = original
        comment["parent_evidence_id"] = parent["evidence_id"]
