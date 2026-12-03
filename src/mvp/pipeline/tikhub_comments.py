"""Bounded TikHub comment reads for reviewed social content."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from typing import Any, Callable
from urllib.parse import urlparse

from mvp.paths import resource_root, user_data_root
from mvp.services.provider_store import read_private_json, validate_secret

SETTINGS_PATH: Path | None = None
PLATFORMS = {"douyin", "xiaohongshu", "bilibili", "weibo"}
METHODS = {
    "douyin": ("douyin_web", "fetch_video_comments"),
    "xiaohongshu": ("xiaohongshu_app_v2", "get_note_comments"),
    "bilibili": ("bilibili_web", "fetch_video_comments"),
    "weibo": ("weibo_app", "fetch_status_comments"),
}
REPLY_METHODS = {
    "douyin": ("douyin_web", "fetch_video_comment_replies"),
    "xiaohongshu": ("xiaohongshu_app_v2", "get_note_sub_comments"),
    "bilibili": ("bilibili_web", "fetch_comment_reply"),
    "weibo": ("weibo_web_v2", "fetch_post_sub_comments"),
}
_COMMENT_KEYS = {
    "douyin": ("comments", "comment_list", "items"),
    "xiaohongshu": ("comments", "comment_list", "items"),
    "bilibili": ("replies", "comments", "items"),
    "weibo": ("comments", "data", "items"),
}
_ID_KEYS = ("native_comment_id", "comment_id", "commentId", "cid", "rpid", "id", "idstr")
_TEXT_KEYS = ("text_raw", "text", "message", "content", "comment", "comment_text", "comment_content", "desc")
_TIME_KEYS = ("published_at", "create_time", "created_at", "ctime", "created_time", "createTime", "time")
_LIKE_KEYS = ("likes", "like_count", "digg_count", "attitudes_count", "like")
_PRIVATE_AUTHOR_KEYS = {"user", "author", "user_info", "userInfo", "user_id", "userId", "uid", "nickname", "screen_name"}
_MAX_PAGES_PER_THREAD = 250
_MAX_RECORDS_PER_PARENT = 5000
_WEIBO_BID_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


class TikHubResponseError(ValueError):
    def __init__(self, reason: str, *, status_code: int | None = None):
        super().__init__(reason)
        self.status_code = status_code


def _provider_error_metadata(exc: Exception) -> dict[str, Any]:
    details: dict[str, Any] = {"error_type": type(exc).__name__}
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        details["http_status"] = status_code
    return details


def settings_path() -> Path:
    return SETTINGS_PATH or user_data_root() / ".local" / "tikhub.json"


def _api_key() -> str | None:
    value = os.environ.get("TIKHUB_API_KEY")
    try:
        if value:
            return validate_secret(value)
        return validate_secret(read_private_json(settings_path()).get("api_key"))
    except (RuntimeError, ValueError):
        return None


def configured() -> bool:
    return bool(_api_key())


def _new_client(api_key: str, timeout: float):
    from tikhub import TikHub

    return TikHub(api_key=api_key, timeout=timeout, max_retries=0)


def _success_code(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return value is None or value in (0, 200, "0", "200", "success", "SUCCESS")


def _unwrap(response: Any) -> Any:
    if not isinstance(response, dict):
        raise TikHubResponseError("invalid_response")
    for layer in (response, response.get("data")):
        if not isinstance(layer, dict):
            continue
        code = layer.get("code")
        error_code = layer.get("error_code", layer.get("errorCode"))
        if (not _success_code(code) or error_code not in (None, 0, "0", "", False)
                or layer.get("success") is False or layer.get("error") not in (None, "", False)):
            rejected_code = code if isinstance(code, int) and not isinstance(code, bool) and code >= 400 else None
            raise TikHubResponseError("api_rejected", status_code=rejected_code)
    for key in ("data", "result"):
        if key in response:
            return response[key]
    return response


def _walk_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            if isinstance(child, (dict, list)):
                yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            if isinstance(child, (dict, list)):
                yield from _walk_dicts(child)


def _find_rows(payload: Any, platform: str) -> list[dict] | None:
    for item in _walk_dicts(payload):
        for key in _COMMENT_KEYS[platform]:
            rows = item.get(key)
            if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                return rows
    if isinstance(payload, list) and all(isinstance(row, dict) for row in payload):
        return payload
    return None


def _find_value(payload: Any, names: tuple[str, ...]) -> Any:
    for item in _walk_dicts(payload):
        for name in names:
            if name in item and item[name] is not None:
                return item[name]
    return None


def _comment_fields(row: dict) -> dict:
    """Flatten provider wrappers while keeping the original row for provenance."""
    fields = {}
    current = row
    for _ in range(4):
        if not isinstance(current, dict):
            break
        fields.update(current)
        nested = current.get("data")
        if not isinstance(nested, dict) or nested is current:
            break
        current = nested
    return fields


def _comment_text(row: dict) -> str:
    row = _comment_fields(row)
    for key in _TEXT_KEYS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, dict):
            for nested in ("text", "message", "content"):
                text = value.get(nested)
                if isinstance(text, str) and text.strip():
                    return text
    return ""


def _parent_id(item: dict, platform: str) -> str:
    if platform == "weibo":
        # TikHub's fetch_status_comments takes the numeric status_id.  Search
        # adapters retain that numeric value in `id`; the URL's second path
        # component is a base62 BID and is only a fallback representation.
        numeric_id = _weibo_native_id(item)
        if numeric_id:
            return numeric_id
        for key in ("tikhub_parent_id", "mblogid", "bid", "id"):
            value = item.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""
    keys = {
        "douyin": ("aweme_id", "id"),
        "xiaohongshu": ("note_id", "noteId", "id"),
        "bilibili": ("bvid", "id"),
        "weibo": ("status_id", "mid", "id"),
    }[platform]
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _weibo_native_id(item: dict) -> str:
    for key in ("status_id", "mid", "id"):
        value = item.get(key)
        if value is not None and str(value).strip().isdigit():
            return str(value).strip()
    parsed = urlparse(str(item.get("source_url") or item.get("url") or ""))
    host = (parsed.hostname or "").casefold()
    if parsed.scheme not in {"http", "https"} or not (
            host == "weibo.com" or host.endswith(".weibo.com") or
            host == "weibo.cn" or host.endswith(".weibo.cn")):
        return ""
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[0] == "status" and parts[1].isdigit():
        return parts[1]
    if len(parts) < 2 or not parts[0].isdigit():
        return ""
    bid = parts[1]
    if bid.isdigit():
        return bid
    if not bid or any(char not in _WEIBO_BID_ALPHABET for char in bid):
        return ""
    chunks = []
    for end in range(len(bid), 0, -4):
        start = max(0, end - 4)
        value = 0
        for char in bid[start:end]:
            value = value * 62 + _WEIBO_BID_ALPHABET.index(char)
        chunk = str(value)
        if start:
            chunk = chunk.zfill(7)
        chunks.insert(0, chunk)
    return "".join(chunks)


def _clean_raw(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clean_raw(item) for key, item in value.items() if str(key) not in _PRIVATE_AUTHOR_KEYS}
    if isinstance(value, list):
        return [_clean_raw(item) for item in value]
    return value


def _map_comment(row: dict, platform: str, parent_id: str, source_url: str, page: int, position: int) -> dict | None:
    fields = _comment_fields(row)
    text = _comment_text(fields)
    if not text.strip():
        return None
    comment_id = next((str(fields[key]) for key in _ID_KEYS
                       if fields.get(key) is not None and str(fields[key]).strip()), None)
    result: dict[str, Any] = {
        "id": comment_id or f"tikhub-{page}-{position}",
        "native_comment_id": comment_id,
        "text": text,
        "original_text_raw": text,
        "product_id": parent_id,
        "source_url": source_url,
        "platform": platform,
        "source_position": position,
        "collection_page": page,
        "original_text_basis": "visible_source_comment_text",
        "provider": "tikhub",
        "raw_provider_comment": _clean_raw(row),
    }
    for key in _TIME_KEYS:
        if fields.get(key) is not None:
            result[key] = fields[key]
            break
    for key in _LIKE_KEYS:
        if fields.get(key) is not None:
            result["likes"] = fields[key]
            break
    return result


def _call_page(client: Any, platform: str, parent_id: str, state: dict[str, Any]) -> Any:
    resource_name, method_name = METHODS[platform]
    if platform == "weibo" and state.get("weibo_endpoint") == "web_v2":
        resource = getattr(client, "weibo_web_v2", None)
        method = getattr(resource, "fetch_post_comments", None) if resource is not None else None
        if not callable(method):
            raise AttributeError("TikHub Web V2 微博评论接口不可用")
        return method(id=parent_id, count=state["page_size"], max_id=state["max_id"] or "")
    method = getattr(getattr(client, resource_name), method_name)
    if platform == "douyin":
        return method(aweme_id=parent_id, cursor=state["cursor"], count=state["page_size"])
    if platform == "xiaohongshu":
        return method(note_id=parent_id, cursor=state["cursor"], index=state["index"],
                      pageArea="UNFOLDED", sort_strategy="latest_v2")
    if platform == "bilibili":
        return method(bv_id=parent_id, pn=state["page"])
    # Match the documented string contract; this alone does not explain a
    # provider's HTTP 400 because query parameters are serialized as text.
    return method(status_id=parent_id, max_id=state["max_id"], sort_type="1")


def _call_reply_page(client: Any, platform: str, parent_id: str, comment_id: str,
                     state: dict[str, Any]) -> Any:
    resource_name, method_name = REPLY_METHODS[platform]
    method = getattr(getattr(client, resource_name), method_name)
    if platform == "douyin":
        return method(item_id=parent_id, comment_id=comment_id, cursor=state["cursor"], count=20)
    if platform == "xiaohongshu":
        return method(note_id=parent_id, comment_id=comment_id, cursor=state["cursor"], index=state["index"])
    if platform == "bilibili":
        return method(bv_id=parent_id, rpid=comment_id, pn=state["page"])
    return method(id=comment_id, count=20, max_id=state["max_id"])


def _truthy(value: Any) -> bool:
    return value is True or value == 1 or str(value).strip().lower() in {"true", "1", "yes"}


def _next_page(platform: str, payload: Any, state: dict[str, Any], row_count: int) -> dict[str, Any] | None:
    if platform in {"douyin", "xiaohongshu"}:
        has_more = _find_value(payload, ("has_more", "hasMore", "has_next"))
        cursor = _find_value(payload, ("next_cursor",))
        page_index = _find_value(payload, ("next_index",))
        cursor_value = _find_value(payload, ("cursor",)) if cursor is None else None
        if isinstance(cursor_value, dict):
            cursor = cursor_value.get("cursor")
            page_index = cursor_value.get("index", page_index)
        elif cursor is None:
            cursor = cursor_value
        index = page_index if page_index is not None else _find_value(payload, ("index",))
        if has_more is not None and not _truthy(has_more):
            return None
        if platform == "xiaohongshu":
            current_index = int(state.get("index", 0))
            next_index = int(index) if index is not None else None
            cursor_advanced = cursor is not None and str(cursor) != str(state.get("cursor"))
            index_advanced = next_index is not None and next_index != current_index
            if not cursor_advanced and not index_advanced:
                return None
            next_state = dict(state)
            if cursor is not None:
                next_state["cursor"] = cursor
            next_state["index"] = next_index if next_index is not None else current_index + 1
            return next_state
        if cursor is None or str(cursor) == str(state.get("cursor")):
            return None
        return dict(state, cursor=cursor)
    if platform == "bilibili":
        has_more = _find_value(payload, ("has_more", "hasMore", "has_next"))
        if has_more is not None:
            return dict(state, page=state["page"] + 1) if _truthy(has_more) else None
        page_count = _find_value(payload, ("count", "total_count", "reply_count"))
        page_size = _find_value(payload, ("size", "page_size"))
        if page_count is not None:
            size = int(page_size or state["page_size"])
            return dict(state, page=state["page"] + 1) if state["page"] * size < int(page_count) else None
        return dict(state, page=state["page"] + 1) if row_count >= state["page_size"] else None
    max_id = _find_value(payload, ("max_id", "next_max_id"))
    if max_id in (None, "", 0, "0") or str(max_id) == str(state.get("max_id")):
        return None
    return dict(state, max_id=max_id)


def _initial_state(platform: str, page_size: int, *, weibo_endpoint: str | None = None) -> dict[str, Any]:
    if platform == "douyin":
        return {"cursor": 0, "page_size": page_size, "page": 1}
    if platform == "xiaohongshu":
        return {"cursor": "", "index": 0, "pageArea": "UNFOLDED", "sort_strategy": "latest_v2",
                "page_size": page_size, "page": 1}
    if platform == "bilibili":
        return {"page": 1, "page_size": 20}
    state = {"max_id": None, "page": 1, "page_size": 20}
    if weibo_endpoint:
        state["weibo_endpoint"] = weibo_endpoint
    return state


def _initial_reply_state(platform: str) -> dict[str, Any]:
    if platform == "douyin":
        return {"cursor": 0, "page": 1}
    if platform == "xiaohongshu":
        return {"cursor": "", "index": 1, "page": 1}
    if platform == "bilibili":
        return {"page": 1, "page_size": 20}
    return {"max_id": None, "page": 1, "page_size": 20}


def _reply_count(row: dict) -> int:
    row = _comment_fields(row)
    for key in ("reply_count", "replyCount", "sub_comment_count", "subCommentCount", "reply_comment_total",
                "reply_total", "reply_num", "reply_num_str", "rcount", "total_number"):
        try:
            value = int(row.get(key) or 0)
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return 0


def _embedded_replies(row: dict) -> list[dict]:
    row = _comment_fields(row)
    for key in ("replies", "reply_list", "sub_comments", "subComments", "reply_comments"):
        value = row.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _append_rows(rows: list[dict], platform: str, parent_id: str, source_url: str,
                 page: int, parent_comment_id: str | None, comments: list[dict], seen: set,
                 limit: int) -> int:
    added = 0
    for index, row in enumerate(rows):
        mapped = _map_comment(row, platform, parent_id, source_url, page, (page - 1) * 20 + index)
        if mapped is None:
            continue
        mapped["comment_level"] = 2 if parent_comment_id is not None else 1
        mapped["parent_comment_id"] = parent_comment_id
        identity = mapped.get("native_comment_id") or (mapped["product_id"], mapped["parent_comment_id"], mapped["text"])
        if identity in seen:
            continue
        seen.add(identity)
        comments.append(mapped)
        added += 1
        if len(comments) >= limit:
            break
    return added


def _fetch_thread_replies(client: Any, platform: str, parent_id: str, item: dict,
                          root: dict, deadline: float, remaining: int, seen: set) -> tuple[list[dict], dict]:
    fields = _comment_fields(root)
    comment_id = next((str(fields[key]) for key in _ID_KEYS
                       if fields.get(key) is not None and str(fields[key]).strip()), "")
    if not comment_id:
        return [], {"status": "unavailable", "reason": "missing_root_comment_id"}
    source_url = str(item.get("source_url") or item.get("url") or "")
    replies, states = [], []
    state = _initial_reply_state(platform)
    for page in range(1, _MAX_PAGES_PER_THREAD + 1):
        if len(replies) >= remaining:
            return replies, {"status": "limit_reached", "pages": states}
        if deadline - time.monotonic() < 1:
            return replies, {"status": "budget_exhausted", "pages": states}
        try:
            payload = _unwrap(_call_reply_page(client, platform, parent_id, comment_id, state))
        except Exception as exc:
            error = _provider_error_metadata(exc)
            states.append({"page": page, "status": "request_failed", **error})
            return replies, {"status": "partial" if replies else "failed", "pages": states,
                             "stop_source": error.get("http_status") != 400}
        rows = _find_rows(payload, platform)
        if rows is None:
            states.append({"page": page, "status": "invalid_response_shape"})
            return replies, {"status": "partial" if replies else "failed", "pages": states}
        before = len(replies)
        _append_rows(rows, platform, parent_id, source_url, page, comment_id, replies, seen, remaining)
        added = len(replies) - before
        states.append({"page": page, "status": "success", "new_unique_comments": added})
        next_state = _next_page(platform, payload, state, len(rows))
        if next_state is None:
            return replies, {"status": "success", "pages": states, "stop_reason": "platform_end"}
        if added == 0:
            return replies, {"status": "partial", "pages": states, "stop_reason": "no_new_comments"}
        state = next_state
    return replies, {"status": "partial", "pages": states, "stop_reason": "page_budget_exhausted"}


def _fetch_item(client: Any, platform: str, item: dict, limit: int, deadline: float,
                *, weibo_endpoint: str | None = None) -> dict:
    parent_id = _parent_id(item, platform)
    if not parent_id:
        return {"status": "failed", "error_type": "MissingParentId", "comments": []}
    source_url = str(item.get("source_url") or item.get("url") or "")
    comments, page_states, seen = [], [], set()
    state = _initial_state(platform, min(20, limit), weibo_endpoint=weibo_endpoint)
    stop_reason = "limit_reached"
    roots: list[dict] = []
    page = 0
    while page < _MAX_PAGES_PER_THREAD:
        page += 1
        if len(comments) >= limit:
            break
        remaining = deadline - time.monotonic()
        if remaining < 1:
            return {"status": "partial" if comments else "timeout", "comments": comments,
                    "page_states": page_states, "budget_exhausted": True, "stop_reason": "time_budget",
                    "reply_states": []}
        if platform == "douyin":
            state["page_size"] = 20
        try:
            payload = _unwrap(_call_page(client, platform, parent_id, state))
        except TikHubResponseError as exc:
            error = _provider_error_metadata(exc)
            page_states.append({"page": page, "status": "api_rejected", **error})
            return {"status": "partial" if comments else "failed", "comments": comments,
                    "page_states": page_states, **error, "error_reason": str(exc),
                    "stop_source": error.get("http_status") != 400}
        except Exception as exc:
            error = _provider_error_metadata(exc)
            page_states.append({"page": page, "status": "request_failed", **error})
            return {"status": "partial" if comments else "blocked", "comments": comments,
                    "page_states": page_states, **error, "stop_source": error.get("http_status") != 400}
        rows = _find_rows(payload, platform)
        if rows is None:
            page_states.append({"page": page, "status": "invalid_response_shape"})
            return {"status": "partial" if comments else "failed", "comments": comments,
                    "page_states": page_states, "error_type": "TikHubResponseShape"}
        before = len(comments)
        added = _append_rows(rows, platform, parent_id, source_url, page, None, comments, seen, limit)
        roots.extend(row for row in rows if _reply_count(row) > 0)
        page_states.append({"page": page, "status": "success", "new_unique_comments": added})
        next_state = _next_page(platform, payload, state, len(rows))
        if next_state is None:
            stop_reason = "platform_end"
            break
        if added == 0:
            stop_reason = "no_new_comments"
            break
        state = next_state
    if page >= _MAX_PAGES_PER_THREAD and stop_reason != "platform_end":
        stop_reason = "page_budget_exhausted"
    reply_states = []
    for root in roots:
        if len(comments) >= limit:
            break
        fields = _comment_fields(root)
        parent_comment_id = next((str(fields[key]) for key in _ID_KEYS if fields.get(key) is not None), None)
        embedded = _embedded_replies(root)
        if embedded:
            _append_rows(embedded, platform, parent_id, source_url, 1, parent_comment_id,
                         comments, seen, limit)
        expected_replies = _reply_count(root)
        if not expected_replies and embedded:
            expected_replies = len(embedded)
        if not expected_replies:
            continue
        sub, sub_state = _fetch_thread_replies(client, platform, parent_id, item, root, deadline,
                                               limit - len(comments), seen)
        comments.extend(sub)
        reply_states.append({"comment_id": parent_comment_id, "expected_reply_count": expected_replies, **sub_state})
        if sub_state.get("stop_source"):
            stop_reason = "reply_" + str(sub_state.get("status"))
            break
        if sub_state.get("status") == "unavailable":
            stop_reason = "reply_unavailable"
        elif sub_state.get("status") != "success":
            stop_reason = "reply_" + str(sub_state.get("status"))
        if deadline - time.monotonic() < 1:
            break
    incomplete = stop_reason != "platform_end"
    if len(comments) >= limit and stop_reason != "platform_end":
        stop_reason = "record_budget_reached"
        incomplete = True
    return {"status": "partial" if incomplete and comments else "timeout" if incomplete else "success" if comments else "empty", "comments": comments[:limit],
            "page_states": page_states, "stop_reason": stop_reason,
            "reply_states": reply_states, "collected_unique_count": len(comments[:limit]),
            "stop_source": any(thread.get("stop_source") for thread in reply_states),
            "sample_scope": "primary_and_reply_comments_until_provider_or_budget_end"}


def _fetch_weibo_web_v2_fallback(client: Any, item: dict, limit: int, deadline: float) -> dict | None:
    """Try TikHub's Web V2 Weibo comments after an App endpoint rejection.

    The two TikHub endpoints have different parameter contracts. Keeping this
    as a separate attempt lets the audit record distinguish an App rejection
    from a post that genuinely has no visible comments.
    """
    resource = getattr(client, "weibo_web_v2", None)
    if deadline - time.monotonic() < 1 or resource is None or not callable(getattr(resource, "fetch_post_comments", None)):
        return None
    try:
        return _fetch_item(client, "weibo", item, limit, deadline, weibo_endpoint="web_v2")
    except Exception as exc:
        return {"status": "failed", "comments": [], "page_states": [], "stop_source": True,
                **_provider_error_metadata(exc)}


def _weibo_native_fallback(item: dict, limit: int, deadline: float, *, cookies_path=None) -> dict | None:
    """Read Weibo primary comments through the pinned cookie-based engine.

    TikHub's Weibo endpoint rejects some otherwise valid public posts. The
    local engine uses the same workspace session and can recover those primary
    comments without silently treating a provider rejection as zero data.
    Reply pagination is unavailable in this fallback and is recorded below.
    """
    if deadline - time.monotonic() < 1:
        return None
    comments, page_states = [], []
    try:
        vendor = resource_root() / "third_party"
        engine_source = vendor / "cn-scraper-mcp" / "src"
        engine_runtime = vendor / "runtime"
        for folder in (engine_runtime, engine_source):
            if folder.is_dir() and str(folder) not in sys.path:
                sys.path.insert(0, str(folder))
        try:
            from cn_scraper_mcp.engines.weibo import WeiboEngine
        except ImportError:
            return None
        cookies_path = cookies_path or user_data_root() / ".local" / "cookies" / "weibo.json"
        engine = WeiboEngine(cookies_path=str(cookies_path))
        native_id = _weibo_native_id(item)
        if not native_id:
            return None
        source_url = str(item.get("source_url") or item.get("url") or "")
        comments, seen, page_states = [], set(), []
        max_id = None
        stop_reason = "time_budget"
        for page in range(1, _MAX_PAGES_PER_THREAD + 1):
            if len(comments) >= limit or deadline - time.monotonic() < 1:
                break
            payload = engine.get_comments(native_id, limit=min(20, limit - len(comments)), max_id=max_id)
            rows = payload.get("comments", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list):
                return {"status": "failed", "comments": comments, "page_states": page_states + [
                    {"page": page, "status": "invalid_native_response_shape"}],
                    "reply_states": [], "stop_reason": "invalid_response", "fallback_provider": "cn-scraper-mcp"}
            before = len(comments)
            _append_rows(rows, "weibo", native_id, source_url, page, None, comments, seen, limit)
            added = len(comments) - before
            page_states.append({"page": page, "status": "native_success", "new_unique_comments": added})
            next_max_id = payload.get("next_max_id") if isinstance(payload, dict) else None
            if not next_max_id or str(next_max_id) == str(max_id):
                stop_reason = "platform_end"
                break
            if added == 0:
                stop_reason = "no_new_comments"
                break
            max_id = str(next_max_id)
        else:
            stop_reason = "page_budget_exhausted"
        if not page_states:
            stop_reason = "time_budget"
        elif len(comments) >= limit:
            stop_reason = "limit_reached"
        for row in comments:
            row["provider"] = "cn-scraper-mcp"
            row["collection_adapter"] = "weibo_native_cookie"
        return {"status": "partial" if comments else "empty", "comments": comments[:limit],
                "page_states": page_states, "reply_states": [],
                "stop_reason": "reply_unavailable_native_fallback:" + stop_reason,
                "collected_unique_count": len(comments[:limit]), "fallback_provider": "cn-scraper-mcp"}
    except Exception as exc:
        return {"status": "partial" if comments else "native_failed", "comments": comments[:limit],
                "page_states": page_states + [{"page": len(page_states) + 1, "status": "native_request_failed",
                                                "error_type": type(exc).__name__}],
                "fallback_provider": "cn-scraper-mcp"}


def collect_weibo_local(request: dict, deadline: float, gate: Callable[[dict, str], bool], options: dict) -> dict:
    """Explicit local route: no SDK/key lookup and no cross-provider fallback."""
    output = {"status": "empty", "comments": [], "item_states": [], "provider": "cn-scraper-mcp",
              "acquisition": "weibo_native_cookie", "comment_adapter": "weibo-native-cookie",
              "reply_pagination_supported": False, "collection_completeness": "primary_comments_only",
              "sample_scope": "primary_comments_until_local_page_or_budget_end",
              "message": "本地微博会话只读取已审核原帖的一级评论，暂不覆盖楼中楼回复。"}
    items = request.get("items", [])
    if not isinstance(items, list) or not items:
        return output
    eligible = [item for item in items if isinstance(item, dict) and gate(item, request.get("video_fallback", "native_only"))]
    output["item_states"] = [{"id": _parent_id(item, "weibo") if isinstance(item, dict) else "", "status": "content_gate_blocked"}
                             for item in items if not any(item is parent for parent in eligible)]
    if not eligible:
        return {**output, "status": "blocked"}
    if not options.get("cookies_path") or not Path(options["cookies_path"]).is_file():
        return {**output, "status": "action_required", "error_type": "WeiboLocalSessionMissing",
                "message": "本地微博采集需要人工配置有效平台会话；未切换至API。"}
    limit = max(1, min(int(request.get("limit", 100)), 100))
    failed = False
    for item in eligible:
        if deadline - time.monotonic() < 1:
            output["budget_exhausted"] = True
            failed = True
            output["item_states"].append({"id": _parent_id(item, "weibo"), "status": "not_attempted_budget"})
            continue
        result = _weibo_native_fallback(item, limit, deadline, cookies_path=options["cookies_path"])
        if result is None:
            result = {"status": "not_installed", "comments": [], "error_type": "WeiboLocalAdapterUnavailable"}
        output["comments"].extend(result.get("comments", []))
        output["item_states"].append({"id": _parent_id(item, "weibo"), **{key: value for key, value in result.items() if key != "comments"}})
        failed |= result.get("status") not in {"partial", "empty", "success"}
    output["status"] = "partial" if output["comments"] else "failed" if failed else "empty"
    return output


def collect(request: dict, platform: str, deadline: float, gate: Callable[[dict, str], bool],
            client_factory: Callable[[str, float], Any] | None = None) -> dict:
    if platform not in PLATFORMS:
        return {"status": "unsupported", "comments": [], "item_states": []}
    items = request.get("items", [])
    if not isinstance(items, list) or not items:
        return {"status": "empty", "comments": [], "item_states": [], "acquisition": "tikhub_sdk"}
    video_policy = request.get("video_fallback", "native_only")
    eligible, blocked = [], []
    for item in items:
        if isinstance(item, dict) and gate(item, video_policy):
            eligible.append(item)
        else:
            blocked.append({"id": _parent_id(item, platform) if isinstance(item, dict) else "",
                            "status": "content_gate_blocked"})
    if not eligible:
        return {"status": "blocked", "comments": [], "item_states": blocked,
                "acquisition": "tikhub_sdk", "message": "没有通过内容审核的对象，未请求 TikHub 评论。"}
    api_key = _api_key()
    if not api_key:
        return {"status": "action_required", "comments": [], "item_states": [],
                "error_type": "TikHubApiKeyMissing", "message": "请在接口设置或 TIKHUB_API_KEY 环境变量配置 TikHub API Key。"}
    if client_factory is None:
        client_factory = _new_client
    limit = max(1, min(int(request.get("limit", 5000)), _MAX_RECORDS_PER_PARENT))
    output = {"status": "success", "comments": [], "item_states": blocked, "acquisition": "tikhub_sdk",
              "sample_scope": "primary_and_reply_comments_until_provider_or_budget_end"}
    fallback_used = False
    client = None
    try:
        timeout = max(1.0, min(15.0, deadline - time.monotonic()))
        client = client_factory(api_key, timeout)
        for item in eligible:
            parent_id = _parent_id(item, platform)
            if deadline - time.monotonic() < 1:
                output["item_states"].append({"id": parent_id, "status": "not_attempted_budget"})
                output["budget_exhausted"] = True
                continue
            result = _fetch_item(client, platform, item, limit, deadline)
            recoverable_provider_error = (
                result.get("stop_source") is False
                and result.get("http_status") == 400
            )
            if (platform == "weibo" and not result.get("comments")
                    and result.get("status") in {"failed", "blocked", "timeout"}
                    and recoverable_provider_error):
                web_v2 = _fetch_weibo_web_v2_fallback(client, item, limit, deadline)
                if web_v2 is not None:
                    result = {**web_v2,
                              "tikhub_app_status": result.get("status"),
                              "tikhub_app_error_type": result.get("error_type"),
                              "tikhub_app_error_reason": result.get("error_reason"),
                              "tikhub_app_page_states": result.get("page_states", [])}
            if (platform == "weibo" and request.get("collection_routes", {}).get("weibo") != "api"
                    and not result.get("comments") and not result.get("stop_source")):
                fallback = _weibo_native_fallback(item, limit, deadline)
                if fallback is not None:
                    fallback_used = True
                    if fallback.get("comments"):
                        for row in fallback["comments"]:
                            if isinstance(row, dict):
                                row.setdefault("provider", fallback.get("fallback_provider", "cn-scraper-mcp"))
                                row.setdefault("collection_adapter", "weibo_native_cookie")
                        result = {**fallback,
                                  "tikhub_status": result.get("status"),
                                  "tikhub_error_type": result.get("error_type"),
                                  "tikhub_page_states": result.get("page_states", [])}
                    else:
                        result.update(fallback_status=fallback.get("status"),
                                      fallback_provider=fallback.get("fallback_provider"),
                                      fallback_page_states=fallback.get("page_states", []),
                                      fallback_stop_reason=fallback.get("stop_reason"))
            output["comments"].extend(result.pop("comments", []))
            output["item_states"].append({"id": parent_id, **result})
            if result.get("stop_source"):
                output["stop_source"] = True
                output["stop_source_reason"] = result.get("error_reason") or result.get("error_type") or result.get("status")
                break
    except ImportError:
        return {"status": "not_installed", "comments": [], "item_states": [],
                "error_type": "TikHubSDKMissing", "message": "请安装 requirements-mvp.txt 中的 TikHub SDK。"}
    except Exception as exc:
        return {"status": "failed", "comments": output["comments"], "item_states": output["item_states"],
                "error_type": type(exc).__name__, "message": "TikHub 评论适配器初始化失败。", "acquisition": "tikhub_sdk"}
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
    failures = [row for row in output["item_states"] if row.get("status") not in {"success", "empty"}]
    recoverable_failures = [row for row in failures if row.get("stop_source") is False]
    has_comments = bool(output["comments"])
    if fallback_used:
        output["acquisition"] = "tikhub_sdk_with_cn_scraper_mcp_fallback"
        output["fallback_providers"] = ["cn-scraper-mcp"]
        output["sample_scope"] = "微博本地Cookie回退仅抓一级评论；楼中楼回复未覆盖"
    if output.get("stop_source"):
        output["status"] = "partial" if has_comments else "blocked"
        output["message"] = "部分评论请求未完成；已保存成功页面，不会自动重试 TikHub 请求。"
    elif recoverable_failures:
        output["status"] = "partial"
        output["message"] = "部分微博内容被 TikHub 拒绝；已继续尝试后续内容并保存成功页面。"
    elif failures:
        output["status"] = "partial" if has_comments else "blocked"
        output["message"] = "部分评论请求未完成；已保存成功页面，不会自动重试 TikHub 请求。"
    elif has_comments:
        output["status"] = "success"
    else:
        output["status"] = "empty"
    return output
