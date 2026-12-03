"""Append explicitly requested live samples without replacing prior evidence.

The caller owns task locking, immutable pre-append snapshots and downstream
invalidation.  This module never uses the legacy source-retry merge, whose
ecommerce-review policy differs from the sampling policy.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlparse

from . import collectors
from .sampling import POLICY_VERSION, enabled

SUPPORTED_PLATFORMS = frozenset({"jd", "taobao", "tmall", "douyin", "bilibili", "xiaohongshu", "weibo"})
_KINDS = ("products", "comments", "videos")
_ALIASES = {"京东": "jd", "淘宝": "taobao", "天猫": "tmall", "抖音": "douyin", "b站": "bilibili", "小红书": "xiaohongshu", "微博": "weibo"}
_UNKNOWN = {"", "none", "null", "unknown", "unspecified", "nan"}
_PROVENANCE = {"observations", "evidence_refs", "source_refs", "sampling_append_ids"}
CONTINUATION_NOTICE = "加深检查点可能从平台第一页重新获取；不保证游标续采、每次净增条数或仅按新增条数计费。"


def _normal_request(wave, platforms, comments_per_item, keywords, items_per_keyword=None):
    if type(wave) is not int or wave not in {1, 2}:
        raise ValueError("追加采样波次只能是1或2")
    if not isinstance(platforms, (list, tuple)) or not platforms or any(not isinstance(p, str) or p not in SUPPORTED_PLATFORMS for p in platforms):
        raise ValueError("请明确选择支持的采样平台")
    if type(comments_per_item) is not int or not 1 <= comments_per_item <= 5000:
        raise ValueError("评论检查点须为1至5000的整数，不是自动饱和阈值")
    if items_per_keyword is not None and (type(items_per_keyword) is not int or not 1 <= items_per_keyword <= 40):
        raise ValueError("每关键词商品数须为1至40的整数")
    if keywords is not None:
        if not isinstance(keywords, list) or not 1 <= len(keywords) <= 100 or any(not isinstance(k, str) or not k.strip() or len(k) > 150 for k in keywords):
            raise ValueError("追加关键词须为1至100个非空字符串，每项不超过150字符")
        keywords = list(dict.fromkeys(k.strip() for k in keywords))
    result = {"wave": wave, "platforms": sorted(set(platforms)), "comments_per_item": comments_per_item, "keywords": keywords}
    if items_per_keyword is not None:
        result["items_per_keyword"] = items_per_keyword
    return result


def _wave2_started(state):
    results = state.get("results") or {}
    if any("wave2" in key or "_w2" in key or key in {"cleaning", "planning"} for key in results):
        return True
    for name in ("collection_progress", "cleaning_progress", "expectation_progress"):
        if (state.get(name) or {}).get("wave2"):
            return True
    for stage in state.get("stages") or []:
        key = str(stage.get("key", ""))
        if "wave2" in key or "_w2" in key or key in {"cleaning", "planning"}:
            if stage.get("started_at") or stage.get("finished_at") or stage.get("status", "pending") not in {"pending", "created", "not_started"}:
                return True
    return False


def validate_request(state, wave, platforms, comments_per_item, keywords=None, items_per_keyword=None):
    """Validate a persisted task before the caller records an append request."""
    request = _normal_request(wave, platforms, comments_per_item, keywords, items_per_keyword)
    settings = state.get("settings") or {}
    if not enabled(settings):
        raise ValueError("当前任务未启用新版采样策略")
    if state.get("mode") != "live" or state.get("synthetic"):
        raise ValueError("追加采样仅支持非模拟的真实在线任务")
    if (state.get("category_scope") or {}).get("status") != "confirmed":
        raise ValueError("追加采样前必须确认研究范围")
    dispatch = state.get("agent_dispatch") or {}
    active = {"pending", "queued", "running", "active", "dispatching", "unknown"}
    if state.get("status") in active or dispatch.get("status") in active or dispatch.get("requires_reconciliation"):
        raise ValueError("请先等待执行结束或核对调度状态，再追加采样")
    if state.get("status") in {"completed", "completed_with_gaps", "cancelled", "canceled"}:
        raise ValueError("已结束任务不可追加采样，请创建新任务")
    if any(state.get(key) for key in ("source_retry_request", "comment_retry_request", "sampling_append_request")):
        raise ValueError("已有未完成重试或追加采样请求，请先恢复或完成该请求")
    if set(request["platforms"]) - set(settings.get("platforms") or []):
        raise ValueError("不能追加未在本任务启用的平台")
    if wave == 1 and (state.get("selected") or _wave2_started(state)):
        raise ValueError("已进入第二波的任务不能隐式重算第一波选品")
    if wave == 2 and not state.get("selected"):
        raise ValueError("第二波追加采样需要已选定具体产品")
    return request


def _known(value):
    return not isinstance(value, bool) and value is not None and str(value).strip().casefold() not in _UNKNOWN


def _canonical(value):
    text = str(value or "").strip().casefold()
    return _ALIASES.get(text, text)


def _platform(row, sources):
    parsed = urlparse(str(row.get("source_url") or row.get("url") or ""))
    host = (parsed.hostname or "").casefold()
    for platform in SUPPORTED_PLATFORMS:
        if host == platform + ".com" or host.endswith("." + platform + ".com"):
            return platform
    if host == "weibo.cn" or host.endswith(".weibo.cn"):
        return "weibo"
    source = sources.get(str(row.get("source_id")), {})
    return _canonical(source.get("platform") or row.get("platform"))


def _native(row, keys):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    for value in (row, raw):
        for key in keys:
            if _known(value.get(key)):
                return str(value[key]).strip()
    return None


def _parent_from_url(row, platform):
    parsed = urlparse(str(row.get("source_url") or row.get("url") or ""))
    host = (parsed.hostname or "").casefold()
    if parsed.scheme not in {"http", "https"} or not (host == platform + ".com" or host.endswith("." + platform + ".com")):
        return None
    if platform in {"taobao", "tmall"}:
        value = parse_qs(parsed.query).get("id", [None])[0]
        return value if _known(value) else None
    if platform == "jd":
        match = re.fullmatch(r"/(\d+)\.html", parsed.path)
    else:
        pattern = {"bilibili": r"/video/([^/]+)", "douyin": r"/video/([^/]+)", "xiaohongshu": r"/(?:explore|discovery/item)/([^/]+)", "weibo": r"/(?:\d+|status)/([^/]+)"}.get(platform)
        match = re.search(pattern, parsed.path) if pattern else None
    return match.group(1) if match else None


def _identity(kind, row, platform):
    if platform not in SUPPORTED_PLATFORMS:
        return None
    if kind == "comments":
        native = _native(row, ("native_comment_id", "comment_id", "commentId", "rpid"))
        parent = _native(row, ("native_parent_id", "native_product_id", "native_content_id", "product_id", "sku", "item_id", "parent_content_id", "parent_post_id", "parent_video_id", "video_id", "note_id", "noteId", "aweme_id", "bvid")) or _parent_from_url(row, platform)
        return (platform, parent, native) if parent and native else None
    keys = ("native_product_id", "product_id", "sku", "item_id") if kind == "products" else ("native_content_id", "note_id", "noteId", "aweme_id", "video_id", "bvid")
    native = _native(row, keys) or _parent_from_url(row, platform)
    return (platform, native) if native else None


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _product_key(row, identity):
    # A native SKU alone cannot identify a price/sales observation.  Unknown
    # times are deliberately never collapsed across acquisitions.
    observed_at = row.get("observed_at") or row.get("collected_at") or row.get("measurement_at")
    if not identity or not _known(observed_at):
        return None
    excluded = _PROVENANCE | {"id", "evidence_id", "source_id", "imported_at", "sampling_stream", "sampling_streams", "query_provenance", "query_intent", "keyword", "sampling_append_id", "sampling_append_identity_status"}
    measurement = {key: value for key, value in row.items() if key not in excluded}
    return (*identity, str(observed_at), hashlib.sha256(_json(measurement).encode("utf-8")).hexdigest())


def _unique(values):
    result, seen = [], set()
    for value in values:
        encoded = _json(value)
        if encoded not in seen:
            seen.add(encoded)
            result.append(deepcopy(value))
    return result


def _observation(row, request_id=None):
    result = {key: deepcopy(value) for key, value in row.items() if key not in _PROVENANCE}
    if request_id:
        result["sampling_append_id"] = request_id
    return result


def _provenance(row, sources):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    source = sources.get(str(row.get("source_id")), {})
    result = []
    # Prefer explicit row provenance; a platform source may contain many queries.
    for container in (row, raw):
        if isinstance(container.get("query_provenance"), list):
            result.extend(p for p in container["query_provenance"] if isinstance(p, dict))
        if container.get("sampling_stream") or container.get("keyword"):
            result.append({key: deepcopy(container[key]) for key in ("sampling_stream", "sampling_streams", "keyword", "query_intent") if key in container})
    if not result:
        if isinstance(source.get("query_provenance"), list):
            result.extend(p for p in source["query_provenance"] if isinstance(p, dict))
        if source.get("sampling_stream"):
            result.append({key: deepcopy(source[key]) for key in ("sampling_stream", "sampling_streams", "keyword", "query_intent") if key in source})
    return _unique(result)


def _merge_rows(old, new, kind, request_id, sources):
    previous = _observation(old)
    old["observations"] = _unique([*(old.get("observations") or [previous]), _observation(new, request_id)])
    old["evidence_refs"] = _unique([value for value in [old.get("evidence_id"), *(old.get("evidence_refs") or []), new.get("evidence_id"), *(new.get("evidence_refs") or [])] if value])
    old["source_refs"] = _unique([value for value in [old.get("source_id"), *(old.get("source_refs") or []), new.get("source_id"), *(new.get("source_refs") or [])] if value])
    old["sampling_append_ids"] = _unique([*(old.get("sampling_append_ids") or []), request_id])
    provenance = _unique([*(_provenance(old, sources) or [{"sampling_stream": "unspecified", "source_id": old.get("source_id")}]),
                          *(_provenance(new, sources) or [{"sampling_stream": "unspecified", "source_id": new.get("source_id")}])])
    if provenance:
        old["query_provenance"] = provenance
    streams = set()
    for record in [old, new, *provenance]:
        if record.get("sampling_stream"):
            streams.add(str(record["sampling_stream"]))
        streams.update(str(value) for value in (record.get("sampling_streams") or []) if value)
    if streams:
        old["sampling_streams"] = sorted(streams - {"mixed"})
        old["sampling_stream"] = "mixed" if "mixed" in streams or len(streams) > 1 else next(iter(streams))
    if kind == "videos" and new.get("summary") and (not old.get("summary") or (new.get("relevance") == "relevant" and old.get("relevance") != "relevant")):
        for key in ("summary", "summary_origin", "content_basis", "relevance", "relevance_reason", "relevance_model", "requires_heritage_evidence", "scope_evidence", "scope_evidence_valid", "video_caption_source_field", "video_caption_source_url", "video_caption_scope", "video_content_disclaimer", "published_content_policy"):
            if key in new:
                old[key] = deepcopy(new[key])
    if kind == "comments" and str(old.get("original_text") or old.get("text") or "") != str(new.get("original_text") or new.get("text") or ""):
        old["sampling_append_text_changed"] = True


def _has_synthetic(bundle):
    return bundle.get("synthetic") or bundle.get("mode") == "backtest" or any(row.get("synthetic") for key in (*_KINDS, "sources") for row in bundle.get(key, []))


def _append_entries(existing, keywords, settings):
    plans = [existing.get("sampling_plan"), existing.get("sampling_append_latest_plan")]
    plans.extend(item.get("sampling_plan") for item in existing.get("sampling_append_history", []))
    known = {}
    for plan in plans:
        if not isinstance(plan, dict):
            continue
        for entry in plan.get("entries", []):
            if isinstance(entry, dict) and isinstance(entry.get("keyword"), str):
                known.setdefault(entry["keyword"].strip(), []).append(entry)
    diagnostic = {str(value).strip() for value in settings.get("diagnostic_keywords", [])}
    entries = []
    for word in keywords:
        previous = known.get(word, [])
        # This inspects the requested selection mechanism, never review text.
        targeted = word in diagnostic or any(term in word for term in ("差评", "追评", "缺点", "不好用", "有用排序", "按有用", "最有帮助"))
        targeted = targeted or any(entry.get("sampling_stream") == "diagnostic" for entry in previous)
        if targeted:
            stream, intent = "diagnostic", "diagnostic"
        elif previous and all(entry.get("sampling_stream") == "general" for entry in previous):
            stream, intent = "general", "existing_keyword"
        else:
            stream, intent = "unspecified", "unspecified"
        entries.append({"keyword": word, "intent": intent, "sampling_stream": stream})
    return entries


def append_bundle(existing, category, brief, project_id, output_dir, *, request, selected=None, settings=None, checkpoint=None, progress=None):
    """Collect and append one live batch; repeated completed request IDs are no-ops."""
    request_id = request.get("id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
        raise ValueError("追加采样需要安全且唯一的请求ID")
    normalized = _normal_request(request.get("wave"), request.get("platforms"), request.get("comments_per_item"), request.get("keywords"), request.get("items_per_keyword"))
    settings = deepcopy(settings or {})
    if not enabled(settings):
        raise ValueError("追加采样必须启用新版采样策略")
    if existing.get("mode") != "live" or _has_synthetic(existing):
        raise ValueError("追加采样拒绝模拟数据或非真实采集")
    if (normalized["wave"] == 1 and (selected or existing.get("selected"))) or (normalized["wave"] == 2 and not selected):
        raise ValueError("追加采样波次与选定产品不一致")
    history = existing.get("sampling_append_history") or []
    if any(item.get("id") == request_id for item in history):
        return deepcopy(existing)
    if set(normalized["platforms"]) - set(settings.get("platforms") or []):
        raise ValueError("不能追加未在本任务启用的平台")
    settings.update(platforms=normalized["platforms"], comments_per_item=normalized["comments_per_item"], include_existing=False, input_paths=[], sampling_live_append=True)
    if normalized.get("items_per_keyword") is not None:
        settings["items_per_keyword"] = normalized["items_per_keyword"]
    settings.pop("sampling_entries", None)
    if normalized["keywords"] is not None:
        settings["sampling_entries"] = _append_entries(existing, normalized["keywords"], settings)
        settings.pop("max_keywords", None)
    destination = Path(output_dir).resolve()
    fresh = collectors.collect_bundle(category, deepcopy(brief), project_id, destination / "sampling_append_batches" / request_id, mode="live", selected=selected, settings=settings, checkpoint=checkpoint, progress=progress)
    if _has_synthetic(fresh) or fresh.get("mode") != "live":
        raise ValueError("追加采样返回了模拟或非真实数据，拒绝合并")
    fresh = deepcopy(fresh)
    merged = deepcopy(existing)
    source_ids = {str(source.get("source_id")) for source in merged.get("sources", []) if source.get("source_id")}
    renames = {}
    for source in fresh.get("sources", []):
        source_id = source.get("source_id")
        if source_id and str(source_id) in source_ids:
            renamed = f"{source_id}:sampling:{request_id}"
            renames[str(source_id)] = renamed
            source["original_source_id"] = source_id
            source["source_id"] = renamed
        source["sampling_append_id"] = request_id
    if renames:
        for kind in _KINDS:
            for row in fresh.get(kind, []):
                if str(row.get("source_id")) in renames:
                    row["original_source_id"] = row["source_id"]
                    row["source_id"] = renames[str(row["source_id"])]
    merged.setdefault("sources", []).extend(fresh.get("sources", []))
    sources = {str(source.get("source_id")): source for source in merged["sources"] if source.get("source_id")}
    acquired, added, duplicates, excluded, unknown = ({key: 0 for key in _KINDS} for _ in range(5))
    for kind in _KINDS:
        rows = merged.setdefault(kind, [])
        index = {}
        for row in rows:
            identity = _identity(kind, row, _platform(row, sources))
            key = _product_key(row, identity) if kind == "products" else identity
            if key is not None:
                index.setdefault(key, row)
        for row in fresh.get(kind, []):
            acquired[kind] += 1
            platform = _platform(row, sources)
            if platform not in normalized["platforms"]:
                excluded[kind] += 1
                continue
            identity = _identity(kind, row, platform)
            key = _product_key(row, identity) if kind == "products" else identity
            row["sampling_append_id"] = request_id
            row["sampling_append_identity_status"] = "native_key_available" if identity else "unknown"
            if not identity:
                unknown[kind] += 1
            if key is not None and key in index:
                _merge_rows(index[key], row, kind, request_id, sources)
                duplicates[kind] += 1
            else:
                rows.append(row)
                added[kind] += 1
                if key is not None:
                    index[key] = row
    merged["limitations"] = _unique([*(merged.get("limitations") or []), *(fresh.get("limitations") or []), CONTINUATION_NOTICE])
    merged["sampling_append_latest_plan"] = deepcopy(fresh.get("sampling_plan"))
    policy_version = ((fresh.get("sampling_plan") or {}).get("version")
                      or settings.get("sampling_policy") or POLICY_VERSION)
    record = {"id": request_id, **normalized, "policy_version": policy_version, "status": "completed", "completed_at": datetime.now(timezone.utc).isoformat(), "acquired_counts": acquired, "new_counts": added, "new_counts_basis": "retained_observation_rows_not_verified_independent_consumers", "merged_native_duplicates": duplicates, "excluded_unrequested_counts": excluded, "unknown_identity_counts": unknown, "sampling_plan": deepcopy(fresh.get("sampling_plan")), "continuation_guaranteed": False, "incremental_billing_guaranteed": False, "continuation_notice": CONTINUATION_NOTICE}
    record["query_stream_metadata_pending"] = [entry["keyword"] for entry in settings.get("sampling_entries", []) if entry.get("sampling_stream") == "unspecified"]
    if record["query_stream_metadata_pending"]:
        merged["limitations"] = _unique([*merged["limitations"], "部分追加关键词缺少已声明的选取机制，暂列unspecified流，不进入一般样本分母；请补充查询意图。"])
    merged.setdefault("sampling_append_history", []).append(record)
    # Recompute flags over the complete preserved evidence, including platforms
    # that were not requested in this append operation.
    collectors._refresh_source_retry_flags(merged, settings)
    destination.mkdir(parents=True, exist_ok=True)
    final = destination / "sampling_append_collection.json"
    temporary = final.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    temporary.replace(final)
    return merged
