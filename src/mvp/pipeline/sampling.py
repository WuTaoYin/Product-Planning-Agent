"""Versioned sampling plans and descriptive provenance checks, without I/O work.

No function acquires reviews, calls models, or declares population saturation.
Identity hashes compare observed texts, not authenticated independent consumers.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import unicodedata
from urllib.parse import parse_qs, urlparse

from mvp.paths import resource_root

LEGACY_POLICY_VERSION = "adaptive_evidence_v1"
POLICY_VERSION = "adaptive_evidence_v2"
SUPPORTED_POLICY_VERSIONS = (LEGACY_POLICY_VERSION, POLICY_VERSION)
POLICY_CONFIG = resource_root() / "config/pipeline/research_sampling.json"
_LEGACY_POLICY_CONFIG = resource_root() / "config/pipeline/research_sampling_v1.json"
_LEGACY_V1_CONFIG_SHA256 = "f21d84ec39519c0a88820d090879cafe0c2f1ae57d581f99aaca2a6c0c021cbc"
_STREAMS = {"general", "diagnostic", "unspecified"}
_ALIASES = {"抖音": "douyin", "小红书": "xiaohongshu", "京东": "jd", "淘宝": "taobao",
            "天猫": "tmall", "b站": "bilibili", "哔哩哔哩": "bilibili", "微博": "weibo"}
_UNKNOWN = {"", "none", "null", "unknown", "unspecified", "nan", "import", "existing"}
_PARENT_FIELDS = ("native_parent_id", "native_product_id", "native_content_id", "product_id", "sku",
                  "item_id", "parent_post_id", "parent_video_id", "video_id", "post_id",
                  "note_id", "noteId", "aweme_id", "bvid")
_META_FIELDS = ("sampling_stream", "query_intent", "rating_filter", "review_filter", "selection_filter",
                "sampling_streams", "keyword", "query_provenance")
_DIAGNOSTIC_INTENTS = {"diagnostic", "negative", "negative_reviews", "complaints", "follow_up",
                       "helpfulness", "helpful", "targeted", "差评", "追评", "问题诊断", "缺点"}
_GENERAL_INTENTS = {"general", "baseline", "existing_keyword", "domain", "product_form",
                    "usage_experience", "usage_context", "gift_context", "price_context", "alternatives",
                    "audience_context", "purchase_motive", "price_band", "category_comparison",
                    "design_preference", "material_preference", "specification", "material",
                    "direct_competitor", "after_sales", "durability", "holiday_context", "household_use",
                    "office_use", "travel_use", "daily_use", "premium_price", "value_assessment",
                    "price_comparison", "brand_comparison", "craftsmanship", "size_spec", "color_preference",
                    "matching", "packaging", "care", "recommendations", "budget_range", "compatibility",
                    "function", "accessories", "storage", "portability", "quality", "purchase_channel"}


def _text(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()


def _known(value):
    return _text(value).casefold() not in _UNKNOWN


def _hash(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _platform(value):
    value = _text(value).casefold()
    return _ALIASES.get(value, value)


def _row_platform(row, sources=()):
    host = (urlparse(str(row.get("source_url") or row.get("url") or "")).hostname or "").casefold()
    for platform in ("jd", "tmall", "taobao", "douyin", "bilibili", "xiaohongshu", "weibo"):
        if host == platform + ".com" or host.endswith("." + platform + ".com"):
            return platform
    if host == "weibo.cn" or host.endswith(".weibo.cn"):
        return "weibo"
    source = _sources(sources).get(str(row.get("source_id")), {})
    value = _platform(row.get("platform") or source.get("platform"))
    return value if value in {"jd", "tmall", "taobao", "douyin", "bilibili", "xiaohongshu", "weibo"} else "unknown"


def enabled(settings):
    if not isinstance(settings, dict) or settings.get("sampling_policy") is None:
        return False
    if not supports_policy(settings.get("sampling_policy")):
        raise ValueError("不支持的新版采样策略版本")
    return True


def supports_policy(version):
    return version in SUPPORTED_POLICY_VERSIONS


def policy_version_for(bundle=None, plan=None, settings=None):
    for item in (settings, bundle, plan):
        if not isinstance(item, dict):
            continue
        version = item.get("sampling_policy") or item.get("version")
        if supports_policy(version):
            return version
    return POLICY_VERSION


def policy_info(version=None, config_sha256=None):
    version = version or POLICY_VERSION
    if not supports_policy(version):
        raise ValueError("不支持的新版采样策略版本")
    path = _LEGACY_POLICY_CONFIG if version == LEGACY_POLICY_VERSION else POLICY_CONFIG
    data = path.read_bytes()
    policy = json.loads(data)
    if policy.get("version") != version:
        raise ValueError("采样策略配置与程序版本不一致")
    actual_hash = hashlib.sha256(data).hexdigest()
    if config_sha256 and config_sha256 != actual_hash:
        if version != LEGACY_POLICY_VERSION or config_sha256 != _LEGACY_V1_CONFIG_SHA256:
            raise ValueError("采样配置摘要与策略版本不一致")
        # The pre-snapshot v1 bytes are no longer present; preserve their recorded checkpoints.
        policy = deepcopy(policy)
        policy["default_comment_checkpoint"] = 20
        policy["comment_checkpoints"] = [20, 50, 100, 200]
        policy.pop("wave1_query_intents", None)
        policy.pop("wave2_query_intents", None)
    return {**policy, "config_sha256": config_sha256 or actual_hash,
            "sample_size_optimum_validated": False, "composite_weights_calibrated": False}


def _intent_round_robin(entries, limit):
    """Choose an operation batch without dropping or reordering the full plan."""
    if limit is None:
        return deepcopy(entries), []
    groups = {}
    for index, entry in enumerate(entries):
        key = (entry["sampling_stream"], entry["intent"])
        if entry.get("origin") == "explicit_diagnostic":
            key = (*key, entry["keyword"])
        groups.setdefault(key, []).append(index)
    chosen = []
    offset = 0
    while len(chosen) < min(limit, len(entries)):
        for indexes in groups.values():
            if offset < len(indexes):
                chosen.append(indexes[offset])
                if len(chosen) == limit:
                    break
        offset += 1
    selected = set(chosen)
    return ([deepcopy(entries[index]) for index in chosen],
            [deepcopy(entry) for index, entry in enumerate(entries) if index not in selected])


def build_plan(category, brief, selected=None, settings=None):
    brief, settings = brief or {}, settings or {}
    version = settings.get("sampling_policy", POLICY_VERSION)
    policy = policy_info(version, settings.get("sampling_config_sha256"))
    scope = brief.get("scope") if isinstance(brief.get("scope"), dict) else {}
    root = _text(scope.get("category") or category or brief.get("category"))
    if not root:
        raise ValueError("采样计划必须具有研究品类")
    if isinstance(selected, dict):
        selected = selected.get("category") or selected.get("name")
    selected = _text(selected)
    checkpoint = settings.get("comments_per_item", policy["default_comment_checkpoint"])
    if type(checkpoint) is not int or checkpoint < 1:
        raise ValueError("comments_per_item须为正整数测量检查点")
    item_checkpoint = settings.get("items_per_keyword", policy["default_items_per_keyword"])
    if type(item_checkpoint) is not int or not 1 <= item_checkpoint <= 40:
        raise ValueError("items_per_keyword须为1至40的整数对象检查点")
    batch_size = settings.get("max_keywords", policy["default_keyword_checkpoint"])
    if batch_size is not None and (type(batch_size) is not int or batch_size < 1):
        raise ValueError("max_keywords须为正整数操作批次大小")
    diagnostic = settings.get("diagnostic_keywords", [])
    if not isinstance(diagnostic, list) or any(not isinstance(x, str) or not x.strip() for x in diagnostic):
        raise ValueError("diagnostic_keywords须为非空字符串列表")
    confirmed_keywords = settings.get("collection_keywords")
    if confirmed_keywords is not None:
        if (not isinstance(confirmed_keywords, list) or not 1 <= len(confirmed_keywords) <= 6
                or any(not isinstance(value, str) or not value.strip() or len(value.strip()) > 150
                       for value in confirmed_keywords)):
            raise ValueError("collection_keywords须为1到6项、每项不超过150字符")
        batch_size = len(confirmed_keywords)
    candidates = [_text(x) for x in brief.get("categories", []) if isinstance(x, str) and x.strip()]
    others = [x for x in candidates if selected and x != selected and selected not in x]
    museum = scope.get("profile") == "museum_heritage" or any(x in root for x in ("文物", "博物馆", "馆藏"))
    entries, seen = [], set()

    def scoped(term):
        term = _text(term)
        if selected and any(other in term for other in others):
            return None
        has_domain = root in term or (museum and any(x in term for x in ("博物馆", "文物", "馆藏", "博物院")))
        term = term if has_domain else f"{root} {term}".strip()
        if selected and selected not in term:
            term = f"{term} {selected}"
        return term

    def append(term, intent, stream="general", origin="generated_hypothesis"):
        term = _text(term) if origin == "user_confirmed" else scoped(term)
        if not term or (term, stream) in seen:
            return
        seen.add((term, stream))
        entries.append({"keyword": term, "intent": intent, "sampling_stream": stream,
                        "origin": origin, "hypothesis_only": origin == "generated_hypothesis",
                        "semantic_distinctiveness_verified": False})

    base = f"{root} {selected}".strip() if selected else root
    wave = 2 if selected else 1
    if confirmed_keywords is not None:
        for term in confirmed_keywords:
            append(term, "user_confirmed_keyword", origin="user_confirmed")
        active, pending = deepcopy(entries), []
    else:
        for term in brief.get("keywords", []):
            if isinstance(term, str) and term.strip():
                append(term, "existing_keyword", origin="provided_keyword")
        append(root, "domain", origin="research_scope")
        for candidate in [selected] if selected else candidates:
            if candidate:
                append(candidate, "product_form", origin="provided_candidate")
        for term in diagnostic:
            append(term, "diagnostic", "diagnostic", origin="explicit_diagnostic")
        for item in policy.get(f"wave{wave}_query_intents", policy["query_intents"]):
            append(f"{base} {item['suffix']}", item["intent"])
        active, pending = _intent_round_robin(entries, batch_size)
    distinct_keywords = len({entry["keyword"] for entry in active})
    shortfall = max(0, batch_size - distinct_keywords) if batch_size is not None else 0
    coverage = {"planned_entry_count": len(entries), "active_entry_count": len(active),
                "active_distinct_keyword_count": distinct_keywords, "distinct_keyword_shortfall": shortfall,
                "planned_intent_counts": dict(Counter(entry["intent"] for entry in entries)),
                "active_intent_counts": dict(Counter(entry["intent"] for entry in active)),
                "semantic_distinctiveness_verified": False,
                "distinctiveness_basis": "normalized_query_strings_only_not_verified_semantic_difference",
                "status": "keyword_count_shortfall" if shortfall else "semantic_distinctiveness_review_pending"}
    diagnostic_suffixes = policy.get(f"wave{wave}_diagnostic_suggestion_suffixes", policy["diagnostic_suggestion_suffixes"])
    return {"version": version, "wave": wave,
            "config_sha256": policy["config_sha256"], "research_category": root,
            "selected": selected or None, "keyword_checkpoint": batch_size,
            "item_checkpoint": item_checkpoint, "comment_checkpoint": checkpoint,
            "candidate_ranges": deepcopy(policy["candidate_ranges"]),
            "checkpoints": list(policy["comment_checkpoints"]), "checkpoints_are_optima": False,
            "no_global_count_cap": True, "global_count_cap": None, "monetary_cap": None,
            "keyword_batch_limit": batch_size, "entries": entries,
            "active_entries": active, "pending_entries": pending,
            "query_selection_strategy": "user_confirmed_order" if confirmed_keywords is not None else "intent_round_robin",
            "keyword_coverage": coverage,
            "diagnostic_suggestions": [f"{base} {s}" for s in diagnostic_suffixes],
            "diagnostic_suggestions_executed": False,
            "cross_platform_stage_dependency": deepcopy(policy["cross_platform_stage_dependency"]),
            "coverage_status": "pending_execution", "sample_size_optimum_validated": False,
            "limitations": ["操作批次大小不代表研究总上限或总体覆盖。", "检索意图是待核假设，不是已确认消费者需求。",
                            "不同查询字符串不证明语义差异；不足检查点时不以机械同义词补足。",
                            "对象数与评论数为采集请求检查点，不保证实际取得数、相关率或总体代表性。",
                            "单个来源加深与增加相关来源的收益须分别测量。",
                            "电商审核结果自动生成下一阶段社媒查询的依赖尚未接通。"]}


def _sources(sources):
    if isinstance(sources, dict):
        if "source_id" in sources:
            return {str(sources["source_id"]): sources}
        return {str(k): v for k, v in sources.items() if isinstance(v, dict)}
    return {str(s.get("source_id")): s for s in sources or () if isinstance(s, dict) and s.get("source_id")}


def classify_stream(row, sources=()):
    source = _sources(sources).get(str(row.get("source_id")), {})
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    # A source can describe an entire mixed batch. Its aggregate stream is not
    # the stream of every individually bound observation in that batch.
    explicit = _text(row.get("sampling_stream", raw.get("sampling_stream"))).casefold()
    if row.get("sampling_parent_bound") is False or explicit in {"unknown", "unspecified"}:
        return "unspecified"
    row_has_provenance = any(any(key in container for key in
        ("sampling_stream", "sampling_streams", "query_provenance", "query_intent")) for container in (row, raw))
    source_streams = set(source.get("sampling_streams") or [])
    source_mixed = source.get("sampling_stream") == "mixed" or len(source_streams) > 1
    containers = (row, raw) if row_has_provenance and source_mixed else (row, raw, source)
    declared, mixed = set(), False
    for container in containers:
        explicit = _text(container.get("sampling_stream")).casefold()
        mixed = mixed or explicit == "mixed"
        if explicit in _STREAMS:
            declared.add(explicit)
        streams = container.get("sampling_streams")
        if isinstance(streams, (list, tuple, set)):
            values = {_text(s).casefold() for s in streams if _text(s)}
            declared.update(values.intersection(_STREAMS))
            mixed = mixed or "mixed" in values or len(values) > 1
        provenance = container.get("query_provenance")
        if isinstance(provenance, list):
            values = {_text(p.get("sampling_stream")).casefold() for p in provenance
                      if isinstance(p, dict) and p.get("sampling_stream")}
            declared.update(values.intersection(_STREAMS))
            mixed = mixed or "mixed" in values or len(values) > 1
        intent = _text(container.get("query_intent") or container.get("intent")).casefold()
        if intent in _DIAGNOSTIC_INTENTS:
            declared.add("diagnostic")
        elif intent in _GENERAL_INTENTS:
            declared.add("general")
        for field in ("rating_filter", "review_filter", "selection_filter"):
            value = _text(container.get(field)).casefold()
            if value and value not in {"all", "全部", "所有", "unfiltered", "none", "无"}:
                declared.add("diagnostic")
    # A deduplicated object selected through both streams cannot be attributed
    # uniquely. Preserve provenance while excluding it from general ratios.
    if mixed:
        return "unspecified"
    # Explicit targeted acquisition cannot be laundered into a general stream.
    return "diagnostic" if "diagnostic" in declared else "general" if "general" in declared else "unspecified"


def annotate_streams(bundle):
    result = deepcopy(bundle)
    sources = _sources(result.get("sources"))
    version = policy_version_for(bundle=result, plan=result.get("sampling_plan"))
    for kind in ("products", "videos", "comments"):
        for row in result.get(kind, []):
            source = sources.get(str(row.get("source_id")), {})
            raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
            for field in _META_FIELDS[1:]:
                if field not in row:
                    if field in raw:
                        row[field] = deepcopy(raw[field])
                    elif field in source:
                        row[field] = deepcopy(source[field])
            if "sampling_stream" in row:
                row.setdefault("sampling_stream_declared", row["sampling_stream"])
            row["sampling_stream"] = classify_stream(row, sources)
            row["sampling_stream_policy"] = version
    return result


def _url_parent(row, platform):
    parsed = urlparse(str(row.get("source_url") or row.get("url") or ""))
    host = (parsed.hostname or "").casefold()
    if parsed.scheme not in {"http", "https"}:
        return None
    def domain(value):
        return host == value or host.endswith("." + value)
    if platform in {"taobao", "tmall"} and domain(platform + ".com"):
        return parse_qs(parsed.query).get("id", [None])[0]
    if platform == "jd" and domain("jd.com"):
        match = re.fullmatch(r"/(\d+)\.html", parsed.path)
        return match.group(1) if match else None
    paths = {"douyin": ("douyin.com", r"/video/([^/]+)"),
             "xiaohongshu": ("xiaohongshu.com", r"/(?:explore|discovery/item)/([^/]+)"),
             "bilibili": ("bilibili.com", r"/video/([^/]+)"),
             "weibo": ("weibo.com", r"/(?:\d+|status)/([^/]+)")}
    if platform in paths and domain(paths[platform][0]):
        match = re.search(paths[platform][1], parsed.path)
        return match.group(1) if match else None
    return None


def _declared_parent(row, platform):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    for container in (row, raw):
        for field in _PARENT_FIELDS:
            if _known(container.get(field)):
                return _text(container[field])
    return _url_parent(row, platform)


def _aliases(bundle):
    values = defaultdict(set)
    for kind in ("products", "videos"):
        for row in bundle.get(kind, []):
            platform = _row_platform(row, bundle.get("sources", []))
            parent = _declared_parent(row, platform)
            if not parent:
                continue
            for key in ("id", "evidence_id", *_PARENT_FIELDS):
                if _known(row.get(key)):
                    values[(platform, _text(row[key]))].add(parent)
    return {key: next(iter(v)) if len(v) == 1 else None for key, v in values.items()}


def _row_identity(row, aliases, sources):
    source = sources.get(str(row.get("source_id")), {})
    platform = _row_platform(row, sources)
    if not _known(platform):
        return None, "platform_missing"
    parent = _declared_parent(row, platform)
    if parent and (platform, parent) in aliases:
        parent = aliases[(platform, parent)]
    if not parent and _known(row.get("parent_evidence_id")):
        parent = aliases.get((platform, _text(row["parent_evidence_id"])))
    if not parent:
        return None, "native_parent_missing_or_conflicting"
    text = next((_text(row[field]) for field in ("original_text_raw", "original_text", "text", "review_text")
                 if _known(row.get(field))), "")
    if not text:
        return None, "original_text_missing"
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    native_comment = next((_text(c[k]) for c in (row, raw) for k in ("native_comment_id", "comment_id", "commentId", "rpid")
                           if _known(c.get(k))), None)
    parent_key = _hash(platform, parent)
    return {"fingerprint": _hash(platform, parent, text), "parent": parent_key, "platform": platform,
            "native_comment_key": _hash(platform, parent, native_comment) if native_comment else None}, None


def wave_fingerprints(bundle):
    aliases, sources = _aliases(bundle), _sources(bundle.get("sources"))
    version = policy_version_for(bundle=bundle, plan=bundle.get("sampling_plan"))
    known, reasons = {}, Counter()
    for row in bundle.get("comments", []):
        identity, reason = _row_identity(row, aliases, sources)
        if reason:
            reasons[reason] += 1
        else:
            # A newly available native ID enriches provenance, not novelty.
            old = known.get(identity["fingerprint"])
            if not old or not old.get("native_comment_key"):
                known[identity["fingerprint"]] = identity
    raw_count = len(bundle.get("comments", []))
    return {"schema_version": "wave_comment_fingerprints_v1", "policy_version": version,
            "raw_comment_count": raw_count, "known_unique_comment_count": len(known),
            "duplicate_comment_observation_count": raw_count - len(known) - sum(reasons.values()),
            "unknown_comment_observation_count": sum(reasons.values()), "unknown_reasons": dict(reasons),
            "parent_keys": sorted({r["parent"] for r in known.values()}),
            "comments": sorted(known.values(), key=lambda x: x["fingerprint"]),
            "identity_basis": "observed_platform_parent_and_normalized_original_text_not_independent_consumers"}


def compare_waves(bundle, previous_summary=None):
    current = wave_fingerprints(bundle)
    base = {"current_unique_comments": current["known_unique_comment_count"],
            "unknown": current["unknown_comment_observation_count"],
            "duplicate_observations": current["duplicate_comment_observation_count"],
            "independent_validation_status": "pending", "independent_validation_passed": False}
    if not isinstance(previous_summary, dict) or previous_summary.get("schema_version") != "wave_comment_fingerprints_v1":
        return {**base, "status": "baseline_missing", "overlap": None, "new_same_parent": None,
                "new_parent": None, "new_parent_count": None, "overlap_fraction": None}
    previous = {r["fingerprint"] for r in previous_summary.get("comments", [])}
    parents = set(previous_summary.get("parent_keys", []))
    native_keys = {r["native_comment_key"] for r in previous_summary.get("comments", []) if r.get("native_comment_key")}
    reused = [r for r in current["comments"] if r["fingerprint"] in previous]
    novel = [r for r in current["comments"] if r["fingerprint"] not in previous]
    same_parent = [r for r in novel if r["parent"] in parents]
    new_parents = [r for r in novel if r["parent"] not in parents]
    status = "all_observed_comments_reused" if reused and not novel and not base["unknown"] else (
        "no_comparable_comments" if not current["comments"] else "new_observations_independence_unverified")
    return {**base, "status": status, "overlap": len(reused), "new_same_parent": len(same_parent),
            "new_parent": len(new_parents), "new_parent_count": len({r["parent"] for r in new_parents}),
            "changed_text_same_native_comment": sum(r.get("native_comment_key") in native_keys for r in novel),
            "overlap_fraction": len(reused) / len(current["comments"]) if current["comments"] else None,
            "previous_unknown_observations": previous_summary.get("unknown_comment_observation_count", 0),
            "limitations": ["新原文或新父内容不自动证明独立消费者、独立来源或前瞻验证。",
                            "重新采集时间和新的evidence_id不会使相同原文变成新证据。"]}


def sampling_assessment(bundle, plan=None, previous_summary=None):
    annotated = annotate_streams(bundle)
    version = policy_version_for(bundle=annotated, plan=plan or annotated.get("sampling_plan"))
    config_hash = (plan or {}).get("config_sha256") if isinstance(plan, dict) else None
    policy = policy_info(version, config_hash)
    sources, aliases = _sources(annotated.get("sources")), _aliases(annotated)
    groups = defaultdict(lambda: {"raw_count": 0, "known": {}, "unknown_identity_count": 0,
                                  "pending_count": 0, "excluded_count": 0, "reviewed_retained_count": 0})
    for row in annotated.get("comments", []):
        platform = _row_platform(row, sources)
        group = groups[(platform, row["sampling_stream"])]
        group["raw_count"] += 1
        identity, reason = _row_identity(row, aliases, sources)
        if reason:
            group["unknown_identity_count"] += 1
        else:
            group["known"][identity["fingerprint"]] = identity
        if row.get("keep") is False:
            group["excluded_count"] += 1
        elif row.get("keep") is True and row.get("analysis_method") == "llm_semantic_cleaning":
            group["reviewed_retained_count"] += 1
        else:
            group["pending_count"] += 1
    strata = []
    for (platform, stream), group in sorted(groups.items()):
        known = group.pop("known")
        depths = Counter(row["parent"] for row in known.values())
        strata.append({"platform": platform, "sampling_stream": stream, **group,
                       "deduplicated_comment_count": len(known),
                       "parent_count": len(depths),
                       "parent_comment_depth": {
                           "minimum": min(depths.values()) if depths else None,
                           "median": median(depths.values()) if depths else None,
                           "maximum": max(depths.values()) if depths else None,
                           "largest_parent_comment_share": max(depths.values()) / len(known) if known else None,
                           "basis": "deduplicated_observed_texts_per_known_parent_not_independent_consumers",
                           "achieved_relevant_sample_size": None},
                       "duplicate_observation_count": group["raw_count"] - len(known) - group["unknown_identity_count"],
                       "denominator_scope": "this_platform_and_sampling_stream_only"})
    comparison = compare_waves(bundle, previous_summary)
    pending_by_platform = {}
    for platform, execution in (plan or {}).get("platform_execution", {}).items():
        pending_by_platform[platform] = {"pending_keywords": sorted({r["keyword"] for r in execution.get("pending_entries", [])}),
            "incomplete_keywords": sorted(set(execution.get("incomplete_queries", []))), "pending_parent_ids": []}
    for source in annotated.get("sources", []):
        if source.get("pending_queries") or source.get("incomplete_queries") or source.get("pending_parent_ids"):
            platform = _platform(source.get("platform")) or "unknown"
            item = pending_by_platform.setdefault(platform, {"pending_keywords": [], "incomplete_keywords": [], "pending_parent_ids": []})
            for target, key in (("pending_keywords", "pending_queries"), ("incomplete_keywords", "incomplete_queries"), ("pending_parent_ids", "pending_parent_ids")):
                item[target] = sorted(set(item[target]) | {str(v) for v in source.get(key, [])})
    latest_queries, latest_parents = defaultdict(dict), defaultdict(dict)
    for source in annotated.get("sources", []):
        platform = _platform(source.get("platform")) or "unknown"
        for query in source.get("query_states", []):
            if query.get("keyword"):
                latest_queries[platform][query["keyword"]] = query.get("status")
        for batch in source.get("comment_batch_states", []):
            for parent in batch.get("parent_ids", []):
                latest_parents[platform][str(parent)] = batch.get("status")
    success = {"success", "empty", "no_visible_comments"}
    for platform in set(pending_by_platform) | set(latest_queries) | set(latest_parents):
        item = pending_by_platform.setdefault(platform, {"pending_keywords": [], "incomplete_keywords": [], "pending_parent_ids": []})
        item["pending_keywords"] = [v for v in item["pending_keywords"] if latest_queries[platform].get(v) not in success]
        item["incomplete_keywords"] = sorted((set(item["incomplete_keywords"]) |
            {v for v, status in latest_queries[platform].items() if status not in success}) -
            {v for v, status in latest_queries[platform].items() if status in success})
        item["pending_parent_ids"] = [v for v in item["pending_parent_ids"] if latest_parents[platform].get(v) not in success]
        item["incomplete_parent_ids"] = sorted(v for v, status in latest_parents[platform].items() if status not in success)
    pending_keywords = {r["keyword"] for r in (plan or {}).get("pending_entries", [])}
    research_platforms = set((plan or {}).get("platform_execution", {})) or set(latest_queries)
    if research_platforms:
        pending_keywords = {v for v in pending_keywords if not all(latest_queries[p].get(v) in success for p in research_platforms)}
    pending_keywords.update(v for item in pending_by_platform.values() for v in item["pending_keywords"])
    interrupted = any(item["incomplete_keywords"] or item["pending_parent_ids"] or item["incomplete_parent_ids"] for item in pending_by_platform.values())
    actions = ["比较新增相关来源与旧来源加深的真实信息增量；没有新增语义核验时不计算需求收益。"]
    if pending_keywords or interrupted:
        actions.append("继续尚未执行的检索计划；操作批次结束不代表检索覆盖完成。")
    if any(s["unknown_identity_count"] for s in strata):
        actions.append("补齐原生父内容身份和原文；未知身份观察不能认证为新增独立证据。")
    if any(s["pending_count"] for s in strata):
        actions.append("先完成语义与范围审核，并抽查剔除材料，再比较清洗后的信息收益。")
    if any(s["sampling_stream"] == "unspecified" for s in strata):
        actions.append("补齐采样流和筛选元信息；未知流不得混入一般评价比例。")
    if comparison["status"] == "all_observed_comments_reused":
        actions.append("第二轮全为已观察原文，需新增来源或真实新增原文；不得报告独立复验通过。")
    return {"policy_version": version, "status": "descriptive_sampling_audit",
            "strata": strata, "cross_wave": comparison,
            "sample_size_optimum_validated": False, "population_saturation_established": False,
            "predictive_validation_passed": False, "recommended_next_actions": actions,
            "pending_keyword_count": len(pending_keywords), "platform_pending_work": pending_by_platform,
            "source_roles": policy["source_roles"],
            "limitations": ["去重依据为平台/父内容/原文，不能认证独立消费者。",
                            "已保存语义状态仅作描述，未在这里重新认证模型语义准确率。",
                            "没有统一的最优关键词数、每来源评论数或未经校准的商业权重。"]}
