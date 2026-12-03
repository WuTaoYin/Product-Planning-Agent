"""User-confirmed, wave-specific collection plan helpers."""
from __future__ import annotations

import hashlib
import json


def context_for(wave: int, category: str, scope: dict | None, selected: str | None = None) -> dict:
    scope = scope if isinstance(scope, dict) else {}
    return {
        "wave": wave,
        "category": str(category or "").strip(),
        "scope": {key: scope.get(key) for key in ("category", "description", "geography", "exclusions", "profile")},
        "selected": str(selected or "").strip() or None,
    }


def context_sha256(context: dict) -> str:
    encoded = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def confirm_plan(state: dict, wave: int, payload: dict | None, category: str,
                 scope: dict | None, selected: str | None = None) -> dict | None:
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError("采集计划格式无效")
    draft_id = payload.get("draft_id")
    draft = state.get("collection_plan_drafts", {}).get(str(wave))
    if not isinstance(draft, dict) or not isinstance(draft_id, str) or draft.get("draft_id") != draft_id:
        raise ValueError("关键词建议已失效，请按当前范围重新生成")
    context = context_for(wave, category, scope, selected)
    if draft.get("context_sha256") != context_sha256(context):
        raise ValueError("品类、范围或选定产品已变化，请重新生成关键词")

    keywords = payload.get("keywords")
    if (not isinstance(keywords, list) or not 1 <= len(keywords) <= 6
            or any(not isinstance(value, str) or not 1 <= len(value.strip()) <= 150 for value in keywords)):
        raise ValueError("采集关键词须为1到6项，每项不超过150字符")
    keywords = list(dict.fromkeys(" ".join(value.strip().split()) for value in keywords))
    if not keywords:
        raise ValueError("至少保留一个采集关键词")
    if wave == 2 and selected and any(selected not in keyword for keyword in keywords):
        raise ValueError(f"第二波每个关键词都须包含已选单品“{selected}”，请编辑后重试")
    limits = (("target_comments_per_platform", 1, 5000), ("items_per_keyword", 1, 40),
              ("comments_per_item", 1, 5000))
    for name, lower, upper in limits:
        value = payload.get(name)
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(f"{name}须为{lower}到{upper}的整数")
    return {
        "draft_id": draft_id,
        "wave": wave,
        "context": context,
        "context_sha256": draft["context_sha256"],
        "suggested_keywords": list(draft.get("keywords", [])),
        "keywords": keywords,
        "keyword_generation": draft.get("generation", {}),
        "keywords_edited": keywords != draft.get("keywords", []),
        "target_comments_per_platform": payload["target_comments_per_platform"],
        "items_per_keyword": payload["items_per_keyword"],
        "comments_per_item": payload["comments_per_item"],
    }
