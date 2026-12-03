"""Local Douyin comment adapter shared with the Skill's visible-page reader.

Reads bounded visible primary comments from reviewed video parents. No TikHub,
signed API, reply pagination or automatic login fallback is used.
"""
from __future__ import annotations

from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import uuid

from . import douyin_native
from .platform_lock import PlatformBusy, douyin_lock

ROOT = Path(__file__).resolve().parents[3]
ACQUISITION = "existing_official_visible_page_worker"
_SAMPLE_STATES = {"success", "partial", "no_visible_comments", "empty"}


def _parent_url(item, policy, gate):
    identifier = item.get("id")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9]{10,24}", identifier)
            or item.get("is_video") is False or not gate(item, policy)
            or not douyin_native._comment_gate(identifier, item, policy)):
        return None
    urls = [item[key] for key in ("source_url", "url") if item.get(key)]
    if not urls:
        return None
    for value in urls:
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != "https" or parsed.hostname not in {"douyin.com", "www.douyin.com"}
                    or parsed.username or parsed.password or parsed.port is not None
                    or parsed.path.rstrip("/") != "/video/" + identifier):
                return None
        except (TypeError, ValueError):
            return None
    if item.get("requires_heritage_evidence"):
        quote = item.get("scope_evidence")
        original = str(item.get("title", "")) + "\n" + str(item.get("summary", ""))[:3000]
        if not isinstance(quote, str) or not quote.strip() or quote not in original:
            return None
    return "https://www.douyin.com/video/" + identifier


def collect(request, options, deadline, gate, *, platform_lock_path=None):
    """Collect at most 100 visible comments per parent within one worker budget."""
    output = {"status": "empty", "comments": [], "item_states": [], "acquisition": ACQUISITION,
              "comment_adapter": "douyin-visible", "sample_scope": "bounded_visible_primary_comments",
              "reply_pagination_supported": False, "collection_completeness": "bounded_sample_unknown"}
    policy = request.get("video_fallback", "native_only")
    if policy not in {"native_only", "caption", "transcript", "manual_summary"}:
        policy = "native_only"
    requested = request.get("limit", 5)
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        return {**output, "status": "failed", "error_type": "InvalidCommentLimit"}
    limit = min(requested, 100)
    output.update(requested_limit_per_parent=requested, effective_limit_per_parent=limit)
    eligible = []
    for item in request.get("items", []):
        url = _parent_url(item, policy, gate) if isinstance(item, dict) else None
        if url is None:
            output["item_states"].append({"id": item.get("id") if isinstance(item, dict) else None,
                                          "status": "content_gate_blocked"})
        else:
            eligible.append((item, url))
    if not eligible:
        if output["item_states"]:
            output["status"] = "blocked"
        return output
    if not options.get("browser_ready"):
        return {**output, "status": "action_required", "reason": "prepared_platform_browser_required", "stop_source": True}
    incomplete = bool(output["item_states"])
    try:
        with douyin_lock("research-visible-" + uuid.uuid4().hex, ROOT / "mvp_data", path=platform_lock_path):
            for item, url in eligible:
                remaining = deadline - time.monotonic()
                if remaining < 1:
                    output.update(status="partial" if output["comments"] else "timeout", budget_exhausted=True, stop_source=True)
                    output["item_states"].append({"id": item["id"], "status": "not_attempted_budget"})
                    break
                try:
                    result = douyin_native.read_douyin_comments(item["id"], port=options["port"], limit=limit,
                        timeout_seconds=min(90.0, remaining), content_gate=item, video_fallback=policy,
                        preserve_original_text=True, preserve_verification_page=True)
                except Exception as error:
                    result = {"status": "failed", "comments": [], "error_type": type(error).__name__}
                status = result.get("status", "failed")
                incomplete = incomplete or status == "partial"
                state = {"id": item["id"], "status": status,
                         **{key: result[key] for key in ("reason", "stop_reason", "error_type", "error_stage",
                            "error_reason", "verification_page_retained") if key in result}}
                output["item_states"].append(state)
                for row in result.get("comments", [])[:limit]:
                    if not isinstance(row, dict) or not isinstance(row.get("text"), str) or not row["text"].strip():
                        continue
                    if (row.get("product_id") not in {None, item["id"]}
                            or row.get("source_url") not in {None, url}):
                        state["rejected_identity_count"] = state.get("rejected_identity_count", 0) + 1
                        continue
                    output["comments"].append({**row, "original_text": row["text"], "platform": "douyin",
                        "product_id": item["id"], "source_url": url, "parent_title": item.get("title", ""),
                        "parent_summary_origin": item.get("summary_origin", ""),
                        "parent_content_basis": item.get("content_basis", ""),
                        "parent_relevance_model": item.get("relevance_model", ""),
                        "comment_level": 1, "parent_comment_id": None, "acquisition": ACQUISITION,
                        "comment_semantic_status": "not_reviewed", "usable_as_research_finding": False,
                        "reply_pagination_supported": False, "collection_completeness": "bounded_sample_unknown"})
                if state.get("rejected_identity_count"):
                    output["status"] = "partial" if output["comments"] else "failed"
                    output["stop_source"] = True
                    break
                if status not in _SAMPLE_STATES or result.get("stop_reason") in {"action_required", "unexpected_navigation"}:
                    output["status"] = "partial" if output["comments"] else status
                    output["stop_source"] = True
                    break
                if output["comments"]:
                    output["status"] = "partial" if incomplete else "success"
    except PlatformBusy:
        output.update(status="action_required", reason="douyin_platform_busy", stop_source=True)
    return output
