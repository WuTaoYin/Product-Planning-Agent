"""Client for an operator-selected enterprise evidence provider."""
from __future__ import annotations

from collections import Counter
import json
import math
import os
import time
from urllib.parse import parse_qsl, urlsplit

import httpx


PROVIDER = "enterprise-collector"
SCHEMA_VERSION = "enterprise_collector_v1"
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_ROWS = 10_000
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_SECRET_PARAMETERS = {"token", "access_token", "api_key", "apikey", "signature", "password", "authorization"}
_STATUSES = {"success", "partial", "empty", "unsupported"}
_PRODUCT_FIELDS = ("name", "category", "price", "price_raw", "currency", "price_currency", "sales", "sales_raw",
                   "sales_metric", "sales_unit", "sales_window", "sales_period_start", "sales_period_end",
                   "sales_is_lower_bound", "sales_is_upper_bound", "sales_is_approximate", "detail_text", "brand", "shop")
_SOCIAL_FIELDS = ("title", "description", "category", "likes", "views", "is_video")
_COMMENT_FIELDS = ("text", "published_at", "likes", "rating", "comment_level", "parent_comment_id", "parent_title", "product_name", "category")


def selected(platform: str) -> bool:
    return platform in {name.strip() for name in os.environ.get("MVP_ENTERPRISE_COLLECTOR_PLATFORMS", "").split(",") if name.strip()}


def _credentials() -> tuple[str, str] | None:
    endpoint = os.environ.get("MVP_ENTERPRISE_COLLECTOR_URL", "").strip()
    token = os.environ.get("MVP_ENTERPRISE_COLLECTOR_TOKEN", "").strip()
    if not endpoint or not token or len(endpoint) > 2048 or len(token) > 4096:
        return None
    if not token.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in token):
        return None
    try:
        address = urlsplit(endpoint)
        address.port  # Validate numeric port even though the HTTP client owns it.
        if (not address.hostname or address.username or address.password or address.query or address.fragment
                or any(char.isspace() or char == "\\" for char in endpoint)
                or not (address.scheme == "https" or address.scheme == "http" and address.hostname in _LOOPBACK)):
            return None
    except ValueError:
        return None
    return endpoint, token


def configured() -> bool:
    return _credentials() is not None


def _outcome(status: str, message: str = "", *, rows: list | None = None, field: str = "items") -> dict:
    return {"status": status, field: rows or [], "provider": PROVIDER, "acquisition": "enterprise_api",
            "sample_scope": "operator_authorized_bounded_sample", "message": message}


def _read_response(endpoint: str, token: str, payload: dict, deadline: float) -> dict:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    timeout = httpx.Timeout(remaining, connect=min(5.0, remaining))
    with httpx.stream("POST", endpoint, json=payload, timeout=timeout, follow_redirects=False, trust_env=False,
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}) as response:
        response.raise_for_status()
        if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("Expected JSON")
        data = bytearray()
        for chunk in response.iter_bytes(65536):
            if time.monotonic() >= deadline:
                raise TimeoutError
            if len(data) + len(chunk) > _MAX_RESPONSE_BYTES:
                raise ValueError("Response exceeds byte limit")
            data.extend(chunk)
    return json.loads(data)


def _record_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2048 or any(char.isspace() for char in value):
        return ""
    try:
        url = urlsplit(value)
        if (url.scheme in {"http", "https"} and url.hostname and not (url.username or url.password)
                and not any(name.casefold() in _SECRET_PARAMETERS for name, _ in parse_qsl(url.query))):
            return value
    except ValueError:
        pass
    return ""


def _safe_fields(row: dict, fields: tuple[str, ...], token: str) -> dict:
    values = {}
    for key in fields:
        value = row.get(key)
        if isinstance(value, str) and len(value) <= 20_000 and token not in value:
            values[key] = value
        elif type(value) is bool:
            values[key] = value
        elif type(value) in (int, float) and abs(value) <= 10**15 and math.isfinite(value):
            values[key] = value
    return values


def _identifier(value: object, token: str) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    name = str(value).strip()
    return name if 0 < len(name) <= 160 and token not in name and all(char.isprintable() for char in name) else ""


def _filtered_rows(rows: list, operation: str, platform: str, channel: str, parents: set[str],
                   limit: int, token: str, policy: str) -> list[dict]:
    output = []
    per_parent = Counter()
    fields = _COMMENT_FIELDS if operation != "search" else _PRODUCT_FIELDS if channel == "ecommerce" else _SOCIAL_FIELDS
    for row in rows:
        if not isinstance(row, dict) or row.get("synthetic") or row.get("platform", platform) != platform:
            raise ValueError("Unexpected evidence object")
        record_id = _identifier(row.get("id"), token)
        source_url = _record_url(row.get("source_url"))
        if not record_id or not source_url or token in source_url:
            raise ValueError("Missing evidence identity or source URL")
        record = {**_safe_fields(row, fields, token), "id": record_id, "platform": platform,
                  "source_url": source_url, "provider": PROVIDER}
        if operation != "search":
            parent = _identifier(row.get("parent_id"), token)
            if parent not in parents or not isinstance(record.get("text"), str) or not record["text"].strip():
                raise ValueError("Unexpected parent or absent comment")
            per_parent[parent] += 1
            if per_parent[parent] > limit:
                raise ValueError("Comment limit exceeded")
            link_field = "product_id" if channel == "ecommerce" else "video_id"
            record.update({link_field: parent, "native_comment_id": record_id})
        elif channel == "ecommerce":
            if not isinstance(record.get("name"), str) or not record["name"].strip():
                raise ValueError("Missing product name")
            record["native_product_id"] = record_id
        else:
            title = record.get("title")
            if not isinstance(title, str) or not title.strip() or type(record.get("is_video")) is not bool:
                raise ValueError("Missing content type or title")
            description = record.get("description")
            publication = description.strip() if isinstance(description, str) and description.strip() else title.strip()
            if not record["is_video"]:
                record.update(summary=publication, summary_origin="source_text_not_video_summary", content_basis="published_text")
            elif policy == "caption":
                field = "description" if isinstance(description, str) and description.strip() else "title"
                record.update(summary=publication, summary_origin="video_caption", content_basis="video_caption_text_only",
                              video_caption_source_field=field, video_caption_source_url=source_url,
                              video_caption_scope="title_only" if field == "title" else "published_caption",
                              video_content_disclaimer="仅依据发布文案，未读取音视频。")
        output.append(record)
    return output


def collect(request: dict, platform: dict, deadline: float, content_gate, product_gate) -> dict:
    action = request.get("action")
    field = "items" if action == "search" else "comments"
    credentials = _credentials()
    if credentials is None:
        return _outcome("action_required", "请检查企业采集地址、凭据和平台部署配置。", field=field)
    channel = "ecommerce" if platform["channel"] == "ecommerce" else "social"
    if action not in {"search", "ecommerce_comments" if channel == "ecommerce" else "comments"}:
        return _outcome("unsupported", "当前平台和采集操作不匹配。", field=field)
    endpoint, token = credentials
    limit = max(1, min(int(request.get("limit", 5)), 40 if action == "search" else 5000))
    payload = {"schema_version": SCHEMA_VERSION, "platform": platform["id"], "channel": channel, "operation": action, "limit": limit}
    policy = request.get("video_fallback", "native_only")
    parents = set()
    if action == "search":
        payload["keywords"] = [text.strip()[:150] for text in request.get("keywords", []) if isinstance(text, str) and text.strip()][:6]
        if not payload["keywords"]:
            return _outcome("input_required", "企业检索需要有效关键词。")
    else:
        gate = product_gate if channel == "ecommerce" else lambda row: content_gate(row, policy)
        parents = {_identifier(item.get("id"), token) for item in request.get("items", []) if isinstance(item, dict) and gate(item)} - {""}
        if not parents:
            return _outcome("content_gate_pending", "本次没有通过相关性审核的父记录。", field=field)
        payload["parent_ids"] = sorted(parents)
    try:
        response = _read_response(endpoint, token, payload, deadline)
        if not isinstance(response, dict) or any(response.get(key) != payload[key] for key in ("schema_version", "platform", "channel", "operation")):
            raise ValueError("Response identity does not match request")
        status, rows = response.get("status"), response.get(field)
        maximum = min(_MAX_ROWS, limit * (len(payload["keywords"]) if action == "search" else len(parents)))
        if (status not in _STATUSES or not isinstance(rows, list) or len(rows) > maximum
                or bool(rows) != (status in {"success", "partial"})):
            raise ValueError("Malformed result or row bound exceeded")
        evidence = _filtered_rows(rows, action, platform["id"], channel, parents, limit, token, policy)
        return _outcome(status, rows=evidence, field=field)
    except (httpx.TimeoutException, TimeoutError):
        return {**_outcome("timeout", "企业采集服务未在时限内响应。", field=field), "budget_exhausted": True}
    except httpx.HTTPStatusError as error:
        status = "action_required" if error.response.status_code in {401, 403} else "failed"
        return _outcome(status, f"企业采集服务返回 HTTP {error.response.status_code}。", field=field)
    except (httpx.HTTPError, ValueError, TypeError, RecursionError):
        return _outcome("failed", "企业采集响应不可用或不符合接口契约。", field=field)
