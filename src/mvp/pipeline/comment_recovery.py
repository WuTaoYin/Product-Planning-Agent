"""Retry selected comment nodes from durable, already reviewed parent content."""
from __future__ import annotations

import copy

from . import collectors as c

PLATFORMS = {"taobao", "tmall", "jd", "douyin", "bilibili", "xiaohongshu", "weibo"}


def retry(bundle, brief, settings, platforms, *, checkpoint=None, progress=None):
    requested = set(platforms)
    if not requested or requested - PLATFORMS or bundle.get("mode") != "live" or bundle.get("synthetic"):
        raise ValueError("仅支持真实任务的明确平台评论重试")
    result = copy.deepcopy(bundle)
    scratch = {**copy.deepcopy(bundle), "comments": [], "sources": [], "limitations": []}
    options = {**settings, "platforms": sorted(requested), "_reuse_content_reviews": True}
    category, selected = bundle["category"], bundle.get("selected")
    ecommerce = requested & {"taobao", "tmall", "jd"}
    if ecommerce:
        c._collect_ecommerce_comments(scratch, category, brief,
                                     {**options, "platforms": sorted(ecommerce)}, selected, checkpoint, progress)
    available = {p["id"]: c._effective_platform(p, settings) for p in c._config()["platforms"]}
    for platform in sorted(requested - ecommerce):
        videos = list({v["id"]: v for v in scratch["videos"]
                       if v.get("platform") == platform and c._content_gate_passed(v, c._video_policy(settings))}.values())
        parent_selection = None
        if platform == "weibo" and settings.get("target_comments_per_platform"):
            def visible_comment_count(video):
                raw = video.get("raw") if isinstance(video.get("raw"), dict) else {}
                for container in (video, raw):
                    for key in ("comments", "comments_count", "comment_count", "comment_count_str"):
                        if key not in container or container.get(key) in (None, ""):
                            continue
                        try:
                            return max(0, int(container[key]))
                        except (TypeError, ValueError):
                            continue
                return 0
            videos.sort(key=visible_comment_count, reverse=True)
            parent_selection = "visible_comment_count_desc"
        response = {"comments": [], "item_states": [], "status": "content_gate_blocked"}
        for offset in range(0, len(videos), 2):
            if checkpoint:
                checkpoint()
            target = settings.get("target_comments_per_platform")
            if target and len(response["comments"]) >= target:
                break
            batch = videos[offset:offset + 2]
            c._progress(progress, platform, "collecting_comments", approved_ids=[v["id"] for v in batch],
                        actual_comments=len(response["comments"]), message="软件仅重试已审核对象的评论，不重新搜索")
            part = c._worker_request({"action": "comments", "platform": available[platform],
                         "items": [c._reviewed_comment_item(v) for v in batch],
                         "limit": c._social_comment_limit(max(1, int(settings.get("comments_per_item", 20))), available[platform], settings, 100),
                         "video_fallback": c._video_policy(settings), **c._route_fields(settings)},
                         max(5, min(int(settings.get("timeout_seconds", 90)), 240)))
            response["comments"].extend(part.get("comments", []))
            response["item_states"].extend(part.get("item_states", []))
            response.update({k: v for k, v in part.items() if k not in {"comments", "item_states"}})
            c._progress(progress, platform, "comment_batch_saved", actual_comments=len(response["comments"]),
                        comment_rows=response["comments"], source_status=part.get("status"), message="重试评论批次已保存")
            if part.get("status") in {"blocked", "action_required", "failed", "timeout"} or (platform == "douyin" and part.get("stop_source")):
                break
        if response["comments"] and response["status"] != "success":
            response["status"] = "partial"
        source = {"source_id": "retry-comments-" + platform + "-" + c._hash(c._now()),
                  "platform": platform, "kind": "comment", "channel": "social",
                  "acquisition": response.get("acquisition", "reviewed_content_comment_retry"),
                  "status": response["status"], "record_count": len(response["comments"]),
                  "message": response.get("message", "仅对原任务已通过内容审核的对象重试评论"),
                  "item_states": response["item_states"], "synthetic": False, "historical": False,
                  "collected_at": c._now()}
        route = c._route_fields(settings).get("collection_routes", {}).get(platform)
        if route:
            source.update(collection_route=route, adapter=available[platform].get("comment_adapter"),
                          provider=response.get("provider") or available[platform].get("comment_adapter"))
        if parent_selection:
            source.update(parent_selection_order=parent_selection,
                          parent_selection_bias="high-visible-comment-count convenience sample; not representative")
        if platform == "douyin":
            source.update({key: response[key] for key in ("comment_adapter", "reply_pagination_supported",
                "collection_completeness", "stop_source") if key in response})
        scratch["sources"].append(source)
        scratch["comments"].extend(c._normalize(row, "comment", category, brief, source, i)
                                   for i, row in enumerate(response["comments"]))
        c._progress(progress, platform, "comments_complete", actual_comments=len(response["comments"]),
                    source_status=response["status"], message="评论节点重试结束；保留此前采集和本次结果")
    # Cross-attempt identity uses parent/platform/id/text, never text alone.
    # Retain both observations as evidence, but count the repeated record once.
    def key(row):
        return row.get("platform"), row.get("product_id"), row.get("id"), row.get("text")
    known = {key(row): row for row in result["comments"]}
    duplicates = 0
    for row in scratch["comments"]:
        old = known.get(key(row))
        if old is not None:
            old["evidence_refs"] = list(dict.fromkeys((old.get("evidence_refs") or [old["evidence_id"]])
                                                    + [row["evidence_id"]]))
            duplicates += 1
        else:
            result["comments"].append(row)
            known[key(row)] = row
    result["sources"].extend(scratch["sources"])
    result.setdefault("comment_retries", []).append({"platforms": sorted(requested), "completed_at": c._now(),
        "retrieved_records": len(scratch["comments"]), "new_records": len(scratch["comments"]) - duplicates,
        "repeated_observations": duplicates, "source_ids": [s["source_id"] for s in scratch["sources"]]})
    result["counts"] = {k: len(result[k]) for k in ("products", "comments", "videos")}
    return result
