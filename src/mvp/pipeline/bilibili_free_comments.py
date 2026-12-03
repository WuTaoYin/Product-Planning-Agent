"""Read Bilibili comments from the official WBI API using a local session."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[3]
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
    5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
    24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59,
    6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]
_WBI_FILTER = re.compile(r"[!'()*]")
_PRIVATE_RAW_KEYS = {"member", "user", "author", "user_info", "userInfo", "mid", "uid", "uname", "nickname"}
_MAX_MAIN_PAGES = 200
_MAX_REPLY_PAGES = 10
_PAGE_SIZE = 20
_MAIN_PAGE_DELAY_SECONDS = 0.8
_REPLY_PAGE_DELAY_SECONDS = 0.5


class BilibiliAPIError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None, http_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def _cookie_from_file(path: str | None) -> str:
    if not path:
        return ""
    try:
        raw = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    if len(raw) > 256 * 1024:
        return ""
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        return raw.strip()
    if isinstance(value, dict) and isinstance(value.get("cookies"), list):
        value = value["cookies"]
    if isinstance(value, list):
        pairs = [(str(row.get("name")), str(row.get("value"))) for row in value
                 if isinstance(row, dict) and row.get("name") and row.get("value") is not None]
        return "; ".join(f"{name}={content}" for name, content in pairs)
    if isinstance(value, dict):
        nested = value.get("cookies")
        if isinstance(nested, dict):
            value = nested
        pairs = [(str(name), str(content)) for name, content in value.items()
                 if isinstance(content, (str, int, float)) and str(name).strip()]
        return "; ".join(f"{name}={content}" for name, content in pairs)
    return ""


def _cookie_header(options: dict[str, Any]) -> str:
    configured = os.environ.get("BILI_COOKIE", "").strip()
    return configured or _cookie_from_file(options.get("cookies_path"))


def _http_json(url: str, cookie: str, timeout: float) -> dict[str, Any]:
    headers = {"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com/"}
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=max(1.0, timeout)) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as error:
        raise BilibiliAPIError("official_api_http_error", http_status=error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise BilibiliAPIError(type(error).__name__) from None
    if not isinstance(payload, dict):
        raise BilibiliAPIError("invalid_response_shape")
    return payload


def _mixin_key(cookie: str, timeout: float) -> str:
    nav = _http_json("https://api.bilibili.com/x/web-interface/nav", cookie, timeout)
    data = nav.get("data") or {}
    image = (data.get("wbi_img") or {}).get("img_url", "").rsplit("/", 1)[-1].split(".", 1)[0]
    sub = (data.get("wbi_img") or {}).get("sub_url", "").rsplit("/", 1)[-1].split(".", 1)[0]
    raw = image + sub
    if len(raw) < max(MIXIN_KEY_ENC_TAB) + 1:
        raise BilibiliAPIError("wbi_key_unavailable", code=nav.get("code"))
    return "".join(raw[index] for index in MIXIN_KEY_ENC_TAB)[:32]


def _signed_query(params: dict[str, Any], mixin_key: str, timestamp: int | None = None) -> str:
    values = {str(key): _WBI_FILTER.sub("", str(value)) for key, value in params.items()}
    values["wts"] = str(int(timestamp if timestamp is not None else time.time()))
    canonical = urllib.parse.urlencode(sorted(values.items()))
    digest = hashlib.md5((canonical + mixin_key).encode("utf-8")).hexdigest()
    return canonical + "&w_rid=" + digest


def _bvid(value: Any) -> str:
    match = re.search(r"BV[0-9A-Za-z]{10}", str(value or ""))
    return match.group(0) if match else ""


def _safe_raw(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _safe_raw(item) for key, item in value.items() if key not in _PRIVATE_RAW_KEYS}
    if isinstance(value, list):
        return [_safe_raw(item) for item in value]
    return value


def _row(raw: dict[str, Any], *, bvid: str, source_url: str, level: int,
         parent_comment_id: str | None, page: int, position: int) -> dict[str, Any] | None:
    content = raw.get("content") if isinstance(raw.get("content"), dict) else {}
    text = content.get("message")
    comment_id = raw.get("rpid")
    if not isinstance(text, str) or not text.strip() or comment_id is None:
        return None
    created = raw.get("ctime")
    try:
        published_at = datetime.fromtimestamp(float(created), timezone.utc).isoformat() if created else None
    except (OverflowError, OSError, TypeError, ValueError):
        published_at = None
    return {
        "id": str(comment_id), "native_comment_id": str(comment_id), "text": text,
        "original_text_raw": text, "original_text_basis": "bilibili_official_wbi_comment_api",
        "product_id": bvid, "source_url": source_url, "platform": "bilibili",
        "source_position": position, "collection_page": page, "comment_level": level,
        "parent_comment_id": parent_comment_id, "published_at": published_at,
        "created_at": created, "likes": raw.get("like"), "reply_count": raw.get("rcount"),
        "provider": "bilibili_official_wbi", "collection_adapter": "bilibili-wbi-free",
        "raw_provider_comment": _safe_raw(raw),
    }


def _api_data(payload: dict[str, Any]) -> dict[str, Any]:
    code = payload.get("code")
    if code != 0:
        raise BilibiliAPIError("official_api_rejected", code=code if isinstance(code, int) else None)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise BilibiliAPIError("invalid_response_shape")
    return data


def _pace(deadline: float, delay: float) -> bool:
    remaining = deadline - time.monotonic()
    wait = min(delay, remaining - 0.5)
    if wait <= 0:
        return False
    time.sleep(wait)
    return deadline - time.monotonic() >= 0.5


def _fetch_item(item: dict[str, Any], cookie: str, limit: int, deadline: float) -> dict[str, Any]:
    bvid = _bvid(item.get("bvid") or item.get("id") or item.get("source_url") or item.get("url"))
    if not bvid:
        return {"status": "failed", "error_type": "BilibiliVideoIdMissing", "comments": []}
    source_url = str(item.get("source_url") or item.get("url") or f"https://www.bilibili.com/video/{bvid}")
    states: list[dict[str, Any]] = []
    replies_states: list[dict[str, Any]] = []
    comments: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if deadline - time.monotonic() < 1:
        return {"status": "timeout", "comments": [], "budget_exhausted": True}
    try:
        video = _api_data(_http_json("https://api.bilibili.com/x/web-interface/view?" +
                                     urllib.parse.urlencode({"bvid": bvid}), cookie,
                                     min(15.0, deadline - time.monotonic())))
        aid = video.get("aid")
        if not aid:
            raise BilibiliAPIError("video_metadata_missing_aid")
        mixin = _mixin_key(cookie, min(15.0, deadline - time.monotonic()))
    except BilibiliAPIError as error:
        code = error.code
        state = "action_required" if code in {-403, -101} or error.http_status in {401, 403} else "blocked" if code in {-352, -412} or error.http_status == 429 else "failed"
        return {"status": state, "comments": [], "error_type": type(error).__name__,
                "platform_error_code": code, "http_status": error.http_status}

    offset: Any = ""
    cursor_keys: set[str] = set()
    roots: list[dict[str, Any]] = []
    stop_reason = "limit_reached"
    for page in range(1, _MAX_MAIN_PAGES + 1):
        if len(comments) >= limit:
            break
        if page > 1 and not _pace(deadline, _MAIN_PAGE_DELAY_SECONDS):
            stop_reason = "time_budget"
            break
        remaining = deadline - time.monotonic()
        if remaining < 1:
            stop_reason = "time_budget"
            break
        pagination = json.dumps({"offset": offset}, ensure_ascii=False, separators=(",", ":"))
        query = _signed_query({"oid": aid, "type": 1, "mode": 3,
                               "pagination_str": pagination, "plat": 1,
                               "web_location": 1315875}, mixin)
        try:
            data = _api_data(_http_json("https://api.bilibili.com/x/v2/reply/wbi/main?" + query,
                                        cookie, min(15.0, remaining)))
        except BilibiliAPIError as error:
            states.append({"page": page, "status": "request_failed", "platform_error_code": error.code,
                           "http_status": error.http_status})
            stop_reason = "request_failed"
            break
        rows = data.get("replies") or []
        if not isinstance(rows, list):
            states.append({"page": page, "status": "invalid_response_shape"})
            stop_reason = "invalid_response"
            break
        added = 0
        for position, raw in enumerate(rows, 1):
            if not isinstance(raw, dict):
                continue
            row = _row(raw, bvid=bvid, source_url=source_url, level=1,
                       parent_comment_id=None, page=page, position=(page - 1) * _PAGE_SIZE + position)
            if row is None or row["native_comment_id"] in seen_ids:
                continue
            seen_ids.add(row["native_comment_id"])
            comments.append(row)
            roots.append(raw)
            added += 1
            if len(comments) >= limit:
                break
        cursor = data.get("cursor") or {}
        states.append({"page": page, "status": "success", "new_unique_comments": added})
        if cursor.get("is_end") or not rows:
            stop_reason = "platform_end"
            break
        pagination_reply = cursor.get("pagination_reply") or {}
        next_offset = pagination_reply.get("next_offset")
        if not next_offset:
            stop_reason = "platform_end_or_no_continuation"
            break
        cursor_key = json.dumps(next_offset, ensure_ascii=False, sort_keys=True)
        if added == 0 or cursor_key in cursor_keys:
            stop_reason = "no_progress_or_repeated_cursor"
            break
        cursor_keys.add(cursor_key)
        offset = next_offset
    else:
        stop_reason = "main_page_budget_exhausted"

    for root in roots:
        if len(comments) >= limit:
            stop_reason = "limit_reached"
            break
        root_id = root.get("rpid")
        if not root_id or not root.get("rcount"):
            continue
        root_state = {"parent_comment_id": str(root_id), "status": "success", "pages": 0}
        for page in range(1, _MAX_REPLY_PAGES + 1):
            if len(comments) >= limit or deadline - time.monotonic() < 1:
                root_state["status"] = "limit_reached" if len(comments) >= limit else "budget_exhausted"
                break
            if not _pace(deadline, _REPLY_PAGE_DELAY_SECONDS):
                root_state["status"] = "budget_exhausted"
                break
            query = urllib.parse.urlencode({"type": 1, "oid": aid, "root": root_id,
                                             "ps": _PAGE_SIZE, "pn": page, "web_location": "333.788"})
            try:
                data = _api_data(_http_json("https://api.bilibili.com/x/v2/reply/reply?" + query,
                                            cookie, min(15.0, deadline - time.monotonic())))
            except BilibiliAPIError as error:
                root_state.update(status="partial" if root_state["pages"] else "failed",
                                  platform_error_code=error.code, http_status=error.http_status)
                break
            rows = data.get("replies") or []
            if not isinstance(rows, list):
                root_state["status"] = "failed"
                break
            root_state["pages"] += 1
            new_count = 0
            for position, raw in enumerate(rows, 1):
                if not isinstance(raw, dict):
                    continue
                row = _row(raw, bvid=bvid, source_url=source_url, level=2,
                           parent_comment_id=str(root_id), page=page, position=position)
                if row is None or row["native_comment_id"] in seen_ids:
                    continue
                seen_ids.add(row["native_comment_id"])
                comments.append(row)
                new_count += 1
                if len(comments) >= limit:
                    break
            if not rows or len(rows) < _PAGE_SIZE:
                break
            if new_count == 0:
                root_state.update(status="partial", stop_reason="no_new_comments")
                break
        replies_states.append(root_state)

    failed = any(row.get("status") not in {"success", "limit_reached"} for row in replies_states)
    if stop_reason in {"request_failed", "no_progress_or_repeated_cursor", "main_page_budget_exhausted", "time_budget"} or failed:
        status = "partial" if comments else "blocked"
    else:
        status = "success" if comments else "empty"
    return {"status": status, "comments": comments[:limit], "page_states": states,
            "reply_states": replies_states, "stop_reason": stop_reason,
            "collected_unique_count": len(comments[:limit]),
            "sample_scope": "official_wbi_primary_and_reply_comments",
            "comment_adapter": "bilibili-wbi-free", "provider": "bilibili_official_wbi"}


def collect(request: dict[str, Any], deadline: float, options: dict[str, Any],
            gate: Callable[[dict[str, Any], str], bool]) -> dict[str, Any]:
    items = request.get("items", [])
    if not isinstance(items, list) or not items:
        return {"status": "empty", "comments": [], "item_states": [], "acquisition": "bilibili_official_wbi"}
    cookie = _cookie_header(options)
    if not cookie:
        return {"status": "action_required", "comments": [], "item_states": [],
                "error_type": "BilibiliSessionMissing",
                "message": "B站官方评论接口需要本地登录态；请在本机配置 BILI_COOKIE 或 .local/cookies/bilibili.json。"}
    video_policy = request.get("video_fallback", "native_only")
    eligible, states = [], []
    for item in items:
        if isinstance(item, dict) and gate(item, video_policy):
            eligible.append(item)
        else:
            states.append({"id": str((item or {}).get("id", "")) if isinstance(item, dict) else "",
                           "status": "content_gate_blocked"})
    if not eligible:
        return {"status": "blocked", "comments": [], "item_states": states,
                "acquisition": "bilibili_official_wbi"}
    limit = max(1, min(int(request.get("limit", 100)), 5000))
    output = {"status": "success", "comments": [], "item_states": states,
              "acquisition": "bilibili_official_wbi"}
    for item in eligible:
        if deadline - time.monotonic() < 1:
            output["item_states"].append({"id": _bvid(item.get("id")), "status": "not_attempted_budget"})
            output["budget_exhausted"] = True
            continue
        result = _fetch_item(item, cookie, limit, deadline)
        comments = result.pop("comments", [])
        for comment in comments:
            comment.update(parent_title=item.get("title", ""),
                           parent_summary_origin=item.get("summary_origin", ""),
                           parent_content_basis=item.get("content_basis", ""),
                           parent_relevance_model=item.get("relevance_model", ""),
                           user=None, user_id=None, userName=None, userId=None)
        output["comments"].extend(comments)
        output["item_states"].append({"id": _bvid(item.get("bvid") or item.get("id")), **result})
    failures = [state for state in output["item_states"]
                if state.get("status") not in {"success", "empty", "content_gate_blocked"}]
    if failures:
        output["status"] = "partial" if output["comments"] else next(
            (state["status"] for state in failures if state.get("status") in {"action_required", "blocked"}), "failed")
    output["sample_scope"] = "official_wbi_primary_and_reply_comments"
    return output
