"""Descriptive research evidence, deliberately independent of scoring."""
from collections import Counter, defaultdict
import statistics


def _comment_parent(row):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    return next((row.get(key) or raw.get(key) for key in
                 ("sampling_parent_id", "parent_content_id", "video_id", "bvid", "aweme_id", "note_id", "product_id")
                 if row.get(key) or raw.get(key)), None)


def summarize(bundle, cleaning=None):
    products = bundle.get("products", [])
    comments = bundle.get("comments", [])
    videos = bundle.get("videos", [])
    groups = defaultdict(list)
    for row in products:
        groups[(row.get("platform", "unknown"), row.get("category"), row.get("sales_window") or "unspecified")].append(row)
    rows = []
    for (platform, category, window), values in sorted(groups.items(), key=lambda item: str(item[0])):
        rows.append({"platform": platform, "category": category, "sales_window": window,
                     "sample_product_count": len(values),
                     "known_sales_record_count": sum(v.get("sales") is not None for v in values),
                     "evidence_ids": [v.get("evidence_id") for v in values]})
    platform_names = {str(row.get("platform") or "unknown") for row in videos + comments}
    platform_names.update(str(source.get("platform") or "unknown") for source in bundle.get("sources", [])
                          if source.get("kind") in {"comment", "video"})
    comment_coverage = []
    for platform in sorted(platform_names):
        platform_comments = [row for row in comments if str(row.get("platform") or "unknown") == platform]
        platform_videos = [row for row in videos if str(row.get("platform") or "unknown") == platform
                           and row.get("relevance") == "relevant" and row.get("summary")]
        parent_ids = set()
        parent_counts = Counter()
        unresolved_parent_count = 0
        for row in platform_comments:
            parent = _comment_parent(row)
            if parent is None:
                unresolved_parent_count += 1
            else:
                parent_ids.add(str(parent))
                parent_counts[str(parent)] += 1
        platform_sources = [source for source in bundle.get("sources", [])
                            if str(source.get("platform") or "unknown") == platform
                            and source.get("kind") == "comment"]
        target_sources = [source for source in platform_sources if source.get("requested_comment_target") is not None]
        comment_coverage.append({
            "platform": platform,
            "reviewed_parent_content_count": len(platform_videos),
            "parents_with_comments_count": len(parent_ids),
            "comment_count": len(platform_comments),
            "unbound_comment_count": unresolved_parent_count,
            "comments_per_parent_median": statistics.median(parent_counts.values()) if parent_counts else None,
            "requested_comment_target": min((source["requested_comment_target"] for source in target_sources), default=None),
            "target_enforced": all(source.get("target_enforced") is True for source in target_sources) if target_sources else None,
            "oversampled_comments_discarded": sum(int(source.get("oversampled_comments_discarded") or 0) for source in platform_sources),
            "source_statuses": [{"channel": source.get("channel"), "kind": source.get("kind"),
                                 "status": source.get("status"), "record_count": source.get("record_count")}
                                for source in bundle.get("sources", [])
                                if str(source.get("platform") or "unknown") == platform],
        })
    return {"summary": {"product_count": len(products), "unclassified_product_count": sum(not r.get("category") for r in products),
                        "comment_count": len(comments), "kept_comment_count": sum(r.get("keep") is True for r in comments),
                        "platform_product_counts": dict(Counter(r.get("platform", "unknown") for r in products)),
                        "platform_comment_counts": dict(Counter(r.get("platform", "unknown") for r in comments)),
                        "cleaning": (cleaning or {}).get("summary", {})},
            "rows": rows, "comment_coverage_by_platform": comment_coverage, "source_status": bundle.get("sources", []),
            "limitations": [*bundle.get("limitations", []), "本表描述已采样本，不代表全平台市场份额；不同销量窗口不相加。"],
            "synthetic": bool(bundle.get("synthetic"))}
