"""Read one reviewed Douyin video's bounded visible comments into an isolated review area.

This wrapper uses the existing isolated visible worker, never the upstream signed API.
Exit 0 means a bounded sample was obtained, not that all comments were collected.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import urlsplit, urlunsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "data/douyin_comments_collections"
WORKER = Path(__file__).resolve()
_PRIVATE = {"user", "author", "nickname", "username", "user_id", "uid", "author_id",
            "avatar", "cookie", "cookies", "authorization", "access_token", "refresh_token",
            "xsec_token", "websocketdebuggerurl"}
_PARENT_FIELDS = {"id", "title", "summary", "summary_origin", "content_basis", "is_video",
                  "relevance", "relevance_model", "requires_heritage_evidence", "scope_evidence",
                  "scope_evidence_valid", "evidence_id", "video_caption_source_field",
                  "video_caption_scope", "video_content_disclaimer"}


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def official_url(value, video_id):
    if not isinstance(value, str):
        raise ValueError("parent source_url must be an official permanent video URL")
    parts = urlsplit(value)
    if (parts.scheme != "https" or parts.hostname not in {"douyin.com", "www.douyin.com"}
            or parts.username or parts.password or parts.port is not None
            or parts.path.rstrip("/") != "/video/" + video_id):
        raise ValueError("parent source URL must match its numeric video ID; this visible reader supports /video/ only")
    return "https://www.douyin.com/video/" + video_id


def validate_parent(data):
    if not isinstance(data, dict):
        raise ValueError("parent file must contain one reviewed parent object")
    video_id = data.get("id")
    if not isinstance(video_id, str) or not re.fullmatch(r"[0-9]{10,24}", video_id):
        raise ValueError("parent.id must be a numeric Douyin video ID string")
    if data.get("platform") not in {None, "douyin"}:
        raise ValueError("parent platform must be douyin")
    urls = [data[key] for key in ("source_url", "url") if data.get(key)]
    if not urls:
        raise ValueError("parent source_url is required")
    canonical = official_url(urls[0], video_id)
    for url in urls[1:]:
        official_url(url, video_id)
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    from mvp.pipeline.collectors import _content_gate_passed
    from mvp.pipeline.douyin_native import _comment_gate
    if not _content_gate_passed(data, "caption") or not _comment_gate(video_id, data, "caption"):
        raise ValueError("parent content gate is not approved for the existing visible reader")
    if data.get("requires_heritage_evidence"):
        quote = data.get("scope_evidence")
        original = str(data.get("title", "")) + "\n" + str(data.get("summary", ""))[:3000]
        if not isinstance(quote, str) or not quote.strip() or quote not in original:
            raise ValueError("parent heritage quote is not present in its original content")
    parent = {key: data[key] for key in _PARENT_FIELDS if key in data}
    parent.update(platform="douyin", source_url=canonical, url=canonical)
    return parent


def public_data(value, key=None):
    """Remove account/credential fields without rewriting public comment bodies."""
    if isinstance(value, dict):
        return {str(k): public_data(v, str(k)) for k, v in value.items()
                if str(k).lower() not in _PRIVATE
                and not re.search(r"cookie|api.?key|password|secret|authorization|token", str(k), re.I)}
    if isinstance(value, list):
        return [public_data(item, key) for item in value]
    if isinstance(value, str) and key not in {"text", "original_text", "content", "summary", "title", "scope_evidence"}:
        if value.startswith(("https://", "http://")):
            parts = urlsplit(value)
            return urlunsplit((parts.scheme, parts.hostname or "", parts.path, "", ""))
        return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[REDACTED]", value)
    return value


def visible_worker(request):
    sys.path.insert(0, str(ROOT / "src"))
    from mvp.pipeline import collectors, douyin_native

    options = collectors._session_options("douyin")
    if not options.get("browser_ready"):
        return {"status": "action_required", "comments": [], "reason": "prepared_platform_browser_required"}
    parent = validate_parent(request["parent"])
    return douyin_native.read_douyin_comments(
        str(parent["id"]), port=options["port"], limit=min(100, int(request["limit"])),
        timeout_seconds=min(90, int(request["timeout_seconds"])), content_gate=parent,
        video_fallback="caption", preserve_verification_page=True, preserve_original_text=True,
    )


def run_worker(request, timeout):
    try:
        process = subprocess.run([sys.executable, "-B", str(WORKER), "--_visible-worker"],
            input=json.dumps(request, ensure_ascii=False, allow_nan=False), text=True, encoding="utf-8",
            capture_output=True, timeout=timeout + 5, cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
        if process.returncode:
            return {"status": "failed", "error_type": "VisibleWorkerExit", "comments": []}
        response = json.loads(process.stdout)
        if not isinstance(response, dict):
            raise ValueError("invalid worker envelope")
        return response
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error_type": "VisibleWorkerTimeout", "comments": []}
    except (OSError, ValueError):
        return {"status": "failed", "error_type": "InvalidOrUnavailableVisibleWorker", "comments": []}


def operation_status(response, rows):
    status = response.get("status")
    diagnostic = " ".join(str(response.get(key, "")) for key in
                          ("reason", "stop_reason", "error_reason", "error_type"))
    if status in {"action_required", "needs_human", "needs_login", "challenge"} or re.search(
            r"captcha|challenge|verification|login|action_required", diagnostic, re.I):
        return "action_required"
    if status in {"blocked", "content_gate_blocked", "refused"}:
        return "blocked"
    if status in {"failed", "timeout", "unexpected_navigation", "unsupported"}:
        return status
    if status == "partial":
        return "partial"
    if status == "success" and rows:
        return "collected"
    return "unknown"


def normalize(response, parent, started_at, finished_at, limit):
    rows, rejected, duplicates, seen = [], [], [], {}
    raw_rows = response.get("comments", [])
    if not isinstance(raw_rows, list):
        return [], [{"reason": "invalid_comments_array"}], []
    for index, raw in enumerate(raw_rows, 1):
        reason = None
        if not isinstance(raw, dict):
            rejected.append({"response_index": index, "reason": "invalid_comment_object"})
            continue
        text = raw.get("text") if isinstance(raw.get("text"), str) else raw.get("content")
        if not isinstance(text, str) or not text.strip():
            reason = "missing_original_text"
        if any(str(raw[field]) != parent["id"] for field in ("product_id", "parent_id", "aweme_id")
               if raw.get(field) is not None):
            reason = "mismatched_parent_identity"
        if raw.get("source_url"):
            try:
                official_url(raw["source_url"], parent["id"])
            except ValueError:
                reason = "mismatched_source_url"
        if reason:
            rejected.append({"response_index": index, "reason": reason})
            continue
        native = next((str(raw[k]) for k in ("native_comment_id", "cid", "comment_id")
                       if isinstance(raw.get(k), (str, int)) and not isinstance(raw.get(k), bool)
                       and str(raw[k]).strip() and "ui-row" not in str(raw[k])), None)
        normalized = " ".join(unicodedata.normalize("NFKC", text).split()).casefold()
        key = "douyin:native:" + native if native else "douyin:parent-text:" + sha(parent["id"] + "\n" + normalized)
        if key in seen:
            conflict = seen[key]["original_text"] != text
            duplicates.append({"response_index": index, "dedup_key": key, "conflicting_text": conflict})
            continue
        if len(rows) >= limit:
            rejected.append({"response_index": index, "reason": "limit_surplus"})
            continue
        row = {"platform": "douyin", "record_type": "comment", "original_text": text, "text": text,
               "native_comment_id": native, "dedup_key": key,
               "identity_basis": "native_comment_id" if native else "parent_and_normalized_text_conservative",
               "parent_id": parent["id"], "source_url": parent["source_url"],
               "parent_evidence_id": parent.get("evidence_id"), "parent_title": parent.get("title"),
               "published_at": raw.get("published_at"), "create_time": raw.get("create_time"),
               "collected_at": finished_at, "request_started_at": started_at, "request_finished_at": finished_at,
               "raw_response": "raw_response.json", "raw_response_index": index,
               "acquisition": "existing_official_visible_page_worker",
               "parent_review_status": "provided_review_passed_structural_validation",
               "comment_semantic_status": "not_reviewed", "usable_as_research_finding": False,
               "collection_completeness": "bounded_sample_unknown", "reply_pagination_supported": False}
        rows.append(row)
        seen[key] = row
    return rows, rejected, duplicates


def write_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def write_jsonl(path, rows):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def collect(parent_file, output_dir=DEFAULT_OUTPUT, limit=5, timeout_seconds=30, plan=False, worker=None):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be 1..100")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 90:
        raise ValueError("timeout-seconds must be 1..90")
    parent_bytes = Path(parent_file).read_bytes()
    parent = validate_parent(json.loads(parent_bytes.decode("utf-8-sig")))
    output_dir = Path(output_dir).resolve()
    request = {"platform": "douyin", "parent": parent, "limit": limit, "timeout_seconds": timeout_seconds,
               "preserve_verification_page": True}
    if plan:
        return {"status": "planned", "parent_id": parent["id"], "source_url": parent["source_url"],
                "output_root": str(output_dir), "limit": limit, "timeout_seconds": timeout_seconds,
                "network_requests": 0, "reply_pagination_supported": False,
                "sample_scope": "bounded_visible_ui_convenience_sample"}, 0
    started_at = now()
    response = (worker or run_worker)(request, timeout_seconds)
    finished_at = now()
    if not isinstance(response, dict):
        response = {"status": "failed", "error_type": "InvalidWorkerEnvelope", "comments": []}
    rows, rejected, duplicates = normalize(response, parent, started_at, finished_at, limit)
    status = operation_status(response, rows)
    if status == "collected" and (any(r["reason"] != "limit_surplus" for r in rejected)
                                  or any(d["conflicting_text"] for d in duplicates)):
        status = "partial"
    for row in rows:
        row["collection_status"] = status
    run_id = "collect_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "_" + uuid.uuid4().hex
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".staging_", dir=output_dir))
    destination = output_dir / run_id
    manifest = {"schema_version": "douyin_visible_review_v1", "collection_id": run_id,
        "status": status, "reader_status": response.get("status"), "parent_id": parent["id"],
        "source_url": parent["source_url"], "started_at": started_at, "finished_at": finished_at,
        "parent_input_sha256": hashlib.sha256(parent_bytes).hexdigest(), "output_dir": str(destination),
        "requested_limit": limit, "unique_review_records": len(rows), "rejected_records": len(rejected),
        "duplicate_records": len(duplicates), "collection_complete": False,
        "sample_scope": "bounded_visible_ui_convenience_sample", "collection_completeness": "unknown",
        "reply_pagination_supported": False, "automatically_counted_as_formal_sample": False,
        "comment_semantic_status": "not_reviewed", "usable_as_research_finding": False,
        "stop_reason": response.get("stop_reason") or response.get("reason") or response.get("error_type"),
        "identity_limitations": "Missing native IDs use parent and normalized text; identical comments may be merged and do not represent unique people.",
        "files": {"records": "review_records.jsonl", "raw_response": "raw_response.json",
                  "parent": "parent.reviewed.json", "rejected": "rejected.jsonl", "duplicates": "duplicates.jsonl"}}
    try:
        write_json(staging / "raw_response.json", public_data(response))
        write_json(staging / "parent.reviewed.json", public_data(parent))
        write_jsonl(staging / "review_records.jsonl", rows)
        write_jsonl(staging / "rejected.jsonl", rejected)
        write_jsonl(staging / "duplicates.jsonl", duplicates)
        write_json(staging / "manifest.json", public_data(manifest))
        os.rename(staging, destination)
    except BaseException:
        # Only remove this operation's resolved temporary child.
        if (staging.exists() and staging.resolve().parent == output_dir
                and staging.name.startswith(".staging_")):
            shutil.rmtree(staging)
        raise
    return manifest, 0 if status == "collected" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-file", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--timeout-seconds", type=int, default=30)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)
    try:
        summary, code = collect(args.parent_file, args.output_dir, args.limit, args.timeout_seconds, args.plan)
    except (ValueError, OSError) as error:
        print(json.dumps({"status": "stopped", "error_type": type(error).__name__, "message": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    if sys.argv[1:] == ["--_visible-worker"]:
        print(json.dumps(visible_worker(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
        raise SystemExit(0)
    raise SystemExit(main())
