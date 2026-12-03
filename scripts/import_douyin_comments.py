"""Import upstream douyin-comments JSON into a separate, unverified review area.

This module is offline and standard-library only. Importing does not establish
fresh acquisition, completeness, parent relevance, or comment validity.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = "douyin_comments_import_v1"
REVIEW_FLAGS = {
    "provenance": "imported_unverified",
    "parent_review_status": "pending",
    "comment_semantic_status": "not_reviewed",
    "usable_as_research_finding": False,
    "collection_completeness": "unknown",
}


def native_id(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    candidate = str(value).strip()
    return candidate if re.fullmatch(r"[0-9]{1,40}", candidate) else None


def official_parent_url(value: Any) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("source_url_not_a_string")
    try:
        parsed = urlsplit(value.strip())
        match = re.fullmatch(r"/(video|note)/([0-9]{1,40})/?", parsed.path)
        if (parsed.scheme != "https" or parsed.hostname not in {"douyin.com", "www.douyin.com"}
                or parsed.username or parsed.password or parsed.port is not None or not match):
            raise ValueError("source_url_not_official_permanent_link")
    except (ValueError, TypeError) as exc:
        raise ValueError("source_url_not_official_permanent_link") from exc
    return f"https://www.douyin.com/{match[1]}/{match[2]}", match[2]


def source_identity(data: dict, supplied_url: str | None) -> tuple[str, str, str]:
    info = data.get("video_info", {})
    if not isinstance(info, dict):
        raise ValueError("video_info_not_an_object")
    ids = []
    for container in (info, data):
        for key in ("video_id", "aweme_id"):
            if key in container and container[key] not in (None, ""):
                value = native_id(container[key])
                if value is None:
                    raise ValueError("invalid_explicit_video_id")
                ids.append(value)
    links = []
    for container in (info, data):
        for key in ("url", "source_url"):
            if key in container and container[key] not in (None, ""):
                canonical, linked_id = official_parent_url(container[key])
                links.append((canonical, linked_id, "observed_official_url_canonicalized"))
    if supplied_url is not None:
        canonical, linked_id = official_parent_url(supplied_url)
        links.append((canonical, linked_id, "operator_supplied_official_url"))
    all_ids = set(ids + [link[1] for link in links])
    if len(all_ids) > 1:
        raise ValueError("source_video_id_url_conflict")
    if not all_ids:
        raise ValueError("source_video_identity_missing")
    video_id = next(iter(all_ids))
    if links:
        return video_id, links[0][0], links[0][2]
    return video_id, f"https://www.douyin.com/video/{video_id}", "constructed_from_explicit_video_id"


def published_time(value: Any) -> tuple[str | None, str]:
    """Parse explicit epoch seconds or a timestamp that already has a timezone."""
    if value is None or value == "":
        return None, "missing"
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None, "invalid"
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value.strip()):
            seconds = float(value)
            if not math.isfinite(seconds):
                return None, "invalid"
            parsed = datetime.fromtimestamp(seconds, timezone.utc)
        else:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                return None, "unresolved_timezone"
            parsed = parsed.astimezone(timezone.utc)
        return parsed.isoformat(), "parsed"
    except (OverflowError, OSError, ValueError):
        return None, "invalid"


def _write_bytes(path: Path, value: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())


def _write_json(path: Path, value: Any) -> None:
    _write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def _write_jsonl(path: Path, values: list[dict]) -> None:
    text = "".join(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n" for value in values)
    _write_bytes(path, text.encode("utf-8"))


def _commit_directory(staging: Path, destination: Path) -> None:
    # UUID names plus an existence check; Windows rename refuses an existing target.
    if destination.exists():
        raise FileExistsError(f"Import directory already exists: {destination}")
    os.rename(staging, destination)


def _strict_json(raw: bytes) -> dict:
    def invalid_constant(token):
        raise ValueError(f"Non-finite JSON number: {token}")
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    data = json.loads(raw.decode("utf-8-sig"), parse_constant=invalid_constant, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        raise ValueError("Expected upstream JSON object with a comments array")
    return data


def import_files(inputs: list[Path], output_dir: Path, parent_url: str | None = None) -> dict:
    if not inputs:
        raise ValueError("At least one input file is required")
    if parent_url is not None and len(inputs) != 1:
        raise ValueError("--parent-url requires exactly one --input")
    if parent_url is not None:
        official_parent_url(parent_url)
    loaded = []
    for path in inputs:
        path = Path(path).resolve(strict=True)
        raw = path.read_bytes()
        try:
            data = _strict_json(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValueError(f"Invalid upstream JSON in {path.name}: {exc}") from exc
        loaded.append((path, raw, data))
    imported_at = datetime.now(timezone.utc).isoformat()
    import_id = datetime.now(timezone.utc).strftime("import_%Y%m%dT%H%M%S%fZ_") + uuid.uuid4().hex[:12]
    records: list[dict] = []
    duplicates: list[dict] = []
    rejected: list[dict] = []
    sources: list[dict] = []
    seen: dict[str, dict] = {}
    counts = {"input_comment_observations": 0, "review_records": 0, "primary_records": 0,
              "reply_records": 0, "duplicate_records": 0, "conflicting_records": 0,
              "rejected_comment_records": 0, "rejected_sources": 0}
    for index, (path, raw_bytes, data) in enumerate(loaded, 1):
        source = {"source_file": str(path), "source_copy": f"raw/source_{index:03d}.json",
                  "source_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                  "source_scraped_at_raw": data.get("scraped_at"),
                  "import_id": import_id, "imported_at": imported_at, **REVIEW_FLAGS}
        sources.append(source)
        try:
            video_id, source_url, url_basis = source_identity(data, parent_url)
        except ValueError as exc:
            source["source_identity_status"] = "rejected"
            rejected.append({**source, "scope": "source", "reason": str(exc)})
            counts["rejected_sources"] += 1
            continue
        source.update(source_identity_status="resolved_unverified", video_id=video_id,
                      source_url=source_url, source_url_basis=url_basis)
        info = data.get("video_info", {})

        def reject(pointer, reason, cid=None):
            rejected.append({**source, "scope": "comment", "source_record_pointer": pointer,
                             "native_comment_id": cid, "reason": reason})
            counts["rejected_comment_records"] += 1

        def process(row, pointer, parent_cid=None, parent_ok=True, level=1):
            counts["input_comment_observations"] += 1
            if not isinstance(row, dict):
                reject(pointer, "comment_not_an_object")
                return
            cid = native_id(row.get("cid"))
            text = row.get("text")
            reason = None
            if level > 2:
                reason = "unsupported_nested_reply_depth"
            elif not parent_ok:
                reason = "parent_comment_not_accepted"
            elif not cid:
                reason = "native_comment_id_missing_or_invalid"
            elif not isinstance(text, str) or not text.strip():
                reason = "original_text_missing_or_invalid"
            elif isinstance(row.get("create_time"), (dict, list, bool)):
                reason = "create_time_not_a_scalar_timestamp"
            for field in ("aweme_id", "video_id", "item_id"):
                if row.get(field) not in (None, "") and native_id(row[field]) != video_id:
                    reason = reason or "comment_video_id_conflict"
            declared_parent = row.get("_reply_to")
            if declared_parent not in (None, "", 0, "0") and native_id(declared_parent) != parent_cid:
                reason = reason or "reply_parent_id_conflict"
            accepted = False
            if reason:
                reject(pointer, reason, cid)
            else:
                timestamp, time_status = published_time(row.get("create_time"))
                normalized = {
                    "schema_version": SCHEMA_VERSION, "platform": "douyin", "record_type": "comment",
                    "evidence_id": "douyin-import-comment-" + hashlib.sha256(cid.encode()).hexdigest()[:24],
                    "dedup_key": "douyin:native:" + cid, "identity_basis": "native_comment_id",
                    "native_comment_id": cid, "parent_id": video_id, "video_id": video_id,
                    "parent_comment_id": parent_cid, "comment_level": level,
                    "original_text": text, "original_text_basis": "upstream_json_text_unverified",
                    "create_time_raw": row.get("create_time"), "published_at": timestamp,
                    "published_at_status": time_status,
                    "parent_title": info.get("title") if isinstance(info.get("title"), str) else None,
                    "mode": "imported", "collected_at": None, "freshness_status": "unknown",
                    "historical": None, "synthetic": None, "qualification_status": "pending_review",
                    **source, "source_record_pointer": pointer,
                }
                prior = seen.get(cid)
                if prior is not None:
                    fields = ("parent_id", "parent_comment_id", "original_text", "create_time_raw")
                    different = [field for field in fields if prior[field] != normalized[field]]
                    duplicates.append({
                        **source, "native_comment_id": cid, "source_record_pointer": pointer,
                        "canonical_source_copy": prior["source_copy"],
                        "canonical_source_record_pointer": prior["source_record_pointer"],
                        "reason": "native_id_conflict" if different else "duplicate_native_id",
                        "conflict_fields": different,
                    })
                    if different:
                        counts["conflicting_records"] += 1
                    else:
                        counts["duplicate_records"] += 1
                        accepted = True
                else:
                    records.append(normalized)
                    seen[cid] = normalized
                    counts["review_records"] += 1
                    counts["primary_records" if level == 1 else "reply_records"] += 1
                    accepted = True
            replies = row.get("_replies", [])
            if not isinstance(replies, list):
                rejected.append({**source, "scope": "structure", "source_record_pointer": pointer + "/_replies",
                                 "reason": "replies_not_an_array"})
            elif level < 3:
                for reply_index, reply in enumerate(replies):
                    process(reply, f"{pointer}/_replies/{reply_index}", cid, accepted, level + 1)
        for row_index, row in enumerate(data["comments"]):
            process(row, f"/comments/{row_index}")

    manifest = {"schema_version": SCHEMA_VERSION, "import_id": import_id, "imported_at": imported_at,
                **REVIEW_FLAGS, "input_count": len(loaded), "counts": counts, "sources": sources,
                "formal_sample_updated": False, "fresh_live_records_added": 0,
                "deduplication_policy": "global_native_cid_first_observation_retained_conflicts_logged",
                "files": {"records": "review_records.jsonl", "duplicates": "duplicates.jsonl",
                          "rejected": "rejected.jsonl"}}
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / import_id
    staging = Path(tempfile.mkdtemp(prefix=".import_staging_", dir=output_dir))
    try:
        (staging / "raw").mkdir()
        for source, (_, raw_bytes, _) in zip(sources, loaded):
            _write_bytes(staging / source["source_copy"], raw_bytes)
        _write_jsonl(staging / "review_records.jsonl", records)
        _write_jsonl(staging / "duplicates.jsonl", duplicates)
        _write_jsonl(staging / "rejected.jsonl", rejected)
        _write_json(staging / "manifest.json", manifest)
        _commit_directory(staging, destination)
    except BaseException:
        # Delete only this operation's verified temporary child, never the root.
        if (staging.exists() and staging.resolve().parent == output_dir
                and staging.name.startswith(".import_staging_")):
            shutil.rmtree(staging)
        raise
    return {"output_dir": str(destination), "manifest": str(destination / "manifest.json"),
            "counts": counts, **REVIEW_FLAGS, "fresh_live_records_added": 0}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, action="append", required=True, help="Upstream JSON; repeat for multiple files")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data/douyin_comments_imports",
                        help="Root under which a new import directory is created")
    parser.add_argument("--parent-url", help="Official permanent link; only valid with one input")
    args = parser.parse_args(argv)
    try:
        result = import_files(args.input, args.output_dir, args.parent_url)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
