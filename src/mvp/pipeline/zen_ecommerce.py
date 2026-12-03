"""Pinned Zen Studio actors for product evidence and bound product reviews.

Only an actor start is a paid operation. It is sent once; uncertain starts are
never replayed. Polling and dataset reads refer to the resulting opaque receipt.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from mvp.paths import user_data_root
from mvp.services.provider_store import read_private_json, validate_secret

SETTINGS_PATH: Path | None = None
API_BASE = "https://api.apify.com/v2"
PLATFORMS = {"jd", "taobao", "tmall"}
ACTORS = {
    "taobao_search": ("zen-studio/taobao-search-scraper", "0.0.113"),
    "taobao_detail": ("zen-studio/taobao-detail-scraper", "0.0.128"),
    "jd_search": ("zen-studio/jd-com-search-scraper", "0.0.80"),
}
_TERMINAL = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_DATASET_PAGE_SIZE = 100
_MAX_DATASET_ROWS = 1000
_DEFAULT_MAX_CHARGE_USD = 0.5
_HARD_MAX_CHARGE_USD = 5.0


class ZenResponseError(ValueError):
    pass


def settings_path() -> Path:
    return SETTINGS_PATH or user_data_root() / ".local" / "apify.json"


def _settings() -> dict:
    try:
        return read_private_json(settings_path())
    except (RuntimeError, ValueError):
        return {}


def _api_token(settings: dict | None = None) -> str:
    value = os.environ.get("APIFY_TOKEN") or (settings if settings is not None else _settings()).get("api_token")
    try:
        return validate_secret(value)
    except ValueError:
        return ""


def configured() -> bool:
    return bool(_api_token())


def _max_charge(settings: dict) -> float:
    value = settings.get("max_total_charge_usd", _DEFAULT_MAX_CHARGE_USD)
    if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
        return _DEFAULT_MAX_CHARGE_USD
    return min(float(value), _HARD_MAX_CHARGE_USD)


def _new_client(api_token: str, timeout: float):
    import httpx
    return httpx.Client(headers={"Authorization": "Bearer " + api_token}, timeout=timeout,
                        follow_redirects=False)


def _remaining(deadline: float, maximum: float = 15.0) -> float:
    return max(0.1, min(maximum, deadline - time.monotonic()))


def _data(response: Any) -> dict:
    response.raise_for_status()
    value = response.json()
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise ZenResponseError("invalid_apify_response")
    return value["data"]


def _dataset_provider_error(row: Any) -> str | None:
    """Return a stable code for an Apify dataset error row.

    Some free-tier actor runs complete successfully but publish a single error
    object instead of product/review rows.  Treat that as provider
    unavailability rather than attempting to bind the error object as a
    product.
    """
    if not isinstance(row, dict):
        return None
    code = row.get("error")
    message = row.get("message")
    if isinstance(code, str) and code and isinstance(message, str) and message:
        return code[:80]
    return None


def _receipt(run: dict, actor: str, build: str, max_charge: float) -> dict:
    result = {"actor": actor, "build": build, "max_total_charge_usd": max_charge,
              "status": str(run.get("status", "UNKNOWN"))}
    for source, target in (("id", "run_id"), ("defaultDatasetId", "dataset_id")):
        value = run.get(source)
        if isinstance(value, str) and _OPAQUE_ID.fullmatch(value):
            result[target] = value
    if type(run.get("usageTotalUsd")) in {int, float} and math.isfinite(run["usageTotalUsd"]):
        result["usage_total_usd"] = run["usageTotalUsd"]
    return result


def _abort(client: Any, receipt: dict) -> None:
    run_id = receipt.get("run_id")
    if not run_id or receipt.get("status") in _TERMINAL:
        return
    try:
        aborted = _data(client.post(f"{API_BASE}/actor-runs/{run_id}/abort", timeout=2.0))
        receipt["abort_status"] = str(aborted.get("status", "UNKNOWN"))
        receipt["abort_requested"] = True
    except Exception as exc:
        receipt.update(abort_requested=False, abort_error_type=type(exc).__name__)


def _run_actor(client: Any, actor_key: str, actor_input: dict, deadline: float,
               max_charge: float) -> tuple[list[dict], dict]:
    actor, build = ACTORS[actor_key]
    receipt = _receipt({}, actor, build, max_charge)
    if deadline - time.monotonic() < 1:
        receipt.update(stop_reason="time_budget", attempted=False)
        return [], receipt
    params = {"build": build, "timeout": max(1, math.ceil(deadline - time.monotonic())),
              "maxTotalChargeUsd": max_charge}
    try:
        run = _data(client.post(f"{API_BASE}/acts/{actor.replace('/', '~')}/runs",
                                params=params, json=actor_input, timeout=_remaining(deadline)))
    except Exception as exc:
        # A timed-out POST may already have started an actor; a second POST can
        # charge twice. Preserve uncertainty and stop this collection attempt.
        receipt.update(stop_reason="start_failed", error_type=type(exc).__name__,
                       outcome_unknown=True, attempted=True)
        return [], receipt
    receipt.update(_receipt(run, actor, build, max_charge), attempted=True)
    if not receipt.get("run_id"):
        receipt.update(stop_reason="invalid_run_receipt", outcome_unknown=True)
        return [], receipt
    try:
        while receipt["status"] not in _TERMINAL:
            if deadline - time.monotonic() < 1:
                receipt["stop_reason"] = "time_budget"
                _abort(client, receipt)
                break
            wait = max(1, min(10, int(deadline - time.monotonic())))
            run = _data(client.get(f"{API_BASE}/actor-runs/{receipt['run_id']}",
                                   params={"waitForFinish": wait}, timeout=_remaining(deadline)))
            if run.get("id") != receipt["run_id"]:
                raise ZenResponseError("run_identity_mismatch")
            receipt.update(_receipt(run, actor, build, max_charge))
    except Exception as exc:
        receipt.update(stop_reason="poll_failed", error_type=type(exc).__name__)
        _abort(client, receipt)
    if receipt["status"] != "SUCCEEDED":
        receipt.setdefault("stop_reason", "actor_" + receipt["status"].lower())
    rows: list[dict] = []
    dataset_id = receipt.get("dataset_id")
    if not dataset_id:
        receipt.setdefault("stop_reason", "missing_dataset")
        return rows, receipt
    offset = 0
    try:
        while offset < _MAX_DATASET_ROWS:
            if deadline - time.monotonic() < 0.1:
                receipt["stop_reason"] = "time_budget"
                break
            response = client.get(f"{API_BASE}/datasets/{dataset_id}/items",
                params={"format": "json", "clean": "true", "offset": offset,
                        "limit": min(_DATASET_PAGE_SIZE, _MAX_DATASET_ROWS - offset)},
                timeout=_remaining(deadline))
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
                raise ZenResponseError("invalid_dataset_page")
            provider_errors = [_dataset_provider_error(item) for item in page]
            provider_errors = [code for code in provider_errors if code]
            if provider_errors:
                receipt.update(stop_reason="dataset_provider_unavailable",
                               provider_error_code=provider_errors[0])
                break
            rows.extend(page)
            offset += len(page)
            receipt["dataset_rows_read"] = offset
            if len(page) < _DATASET_PAGE_SIZE:
                receipt["dataset_end"] = True
                break
        if not receipt.get("dataset_end"):
            receipt.setdefault("stop_reason", "dataset_row_budget")
    except Exception as exc:
        receipt.update(stop_reason="dataset_read_failed", error_type=type(exc).__name__)
    return rows, receipt


def _text(value: Any) -> str:
    if isinstance(value, str):
        return html.unescape(re.sub(r"<[^>]*>", " ", value)).strip()
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value) if value is not None else ""


def _platform_url(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    parsed = urlparse(url)
    if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password:
        return ""
    host = (parsed.hostname or "").lower()
    for domain, platform in (("tmall.com", "tmall"), ("taobao.com", "taobao"), ("jd.com", "jd")):
        if host == domain or host.endswith("." + domain):
            return platform
    return ""


def _bound_id(item: dict, platform: str) -> str:
    url = item.get("source_url") or item.get("url")
    if _platform_url(url) != platform:
        return ""
    parsed = urlparse(url)
    match = re.fullmatch(r"/(\d+)\.html", parsed.path) if platform == "jd" else None
    value = match.group(1) if match else str(parse_qs(parsed.query).get("id", [""])[0])
    claimed = next((str(item[key]) for key in ("skuId", "itemId", "id", "sku", "product_id")
                    if item.get(key) is not None), "")
    if claimed.startswith("jd-"):
        claimed = claimed[3:]
    return value if value.isdigit() and (not claimed or value == claimed) else ""


def _product(row: dict, platform: str) -> dict | None:
    url = row.get("url") or row.get("source_url") or row.get("resolvedUrl")
    identifier = _bound_id({**row, "source_url": url}, platform)
    if not identifier or row.get("cardType") == "shortVideo":
        return None
    if platform in {"taobao", "tmall"} and isinstance(row.get("isTmall"), bool):
        if row["isTmall"] != (platform == "tmall"):
            return None
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    description = next((_text(value) for value in (row.get("descriptionShort"), row.get("descriptionHtml"),
                       row.get("sellingPoint"), detail.get("description"), detail.get("attributes")) if value), "")
    sales = row.get("soldText") if platform == "jd" else row.get("sales")
    sales = sales if sales is not None else row.get("totalSold")
    price = row.get("price")
    currency = row.get("priceCurrency") or "CNY"  # These pinned actors specify native CNY.
    shop = row.get("shop")
    shop_name = next((shop[key] for key in ("name", "title", "shopName") if shop.get(key)), "") if isinstance(shop, dict) else _text(shop)
    result = {**row, "id": identifier, "native_product_id": identifier, "product_id": identifier,
              "platform": platform, "name": _text(row.get("titleOriginal") or row.get("title") or row.get("name")),
              "source_url": url, "price": price, "price_raw": row.get("priceDisplay") or price,
              "currency": currency, "price_currency": currency, "price_verified": row.get("priceVerified"),
              "sales": sales, "sales_raw": sales, "sales_metric": "units_sold_display" if platform == "jd" and row.get("soldText") is not None else "unspecified_sales_metric",
              "sales_unit": "units" if platform == "jd" and row.get("soldText") is not None else None,
              "sales_window": "unspecified", "brand": row.get("brandName") or detail.get("brandName"),
              "shop": shop_name, "description": description, "detail_text": description,
              "specs": _text(row.get("attributes") or row.get("specs") or detail.get("attributes")),
              "provider": "zen-studio", "raw_provider_product": row,
              "collected_at": row.get("scrapedAt"), "search_sort": row.get("searchSort"),
              "search_rank": row.get("searchRank")}
    if row.get("priceVerified") is False:
        result["is_estimated"] = True
    return result


def _review_text(row: Any) -> str:
    if isinstance(row, str):
        return row
    if isinstance(row, dict):
        return next((row[key] for key in ("originalText", "textOriginal", "content", "text", "rateContent")
                     if isinstance(row.get(key), str) and row[key].strip()), "")
    return ""


def _reviews(row: dict, parent: dict, limit: int) -> list[dict]:
    output, seen = [], set()
    reviews = row.get("reviews")
    if not isinstance(reviews, list):
        return output
    for review in reviews:
        if not isinstance(review, dict):
            continue
        text = _review_text(review)
        if parent["platform"] == "jd" and review.get("originalLanguage") not in {"en", "en-us", "en-US"}:
            # JD exposes translated `text` beside its source `originalText`.
            # A missing source field must not turn the translation into evidence.
            text = next((review[key] for key in ("originalText", "textOriginal", "content")
                         if isinstance(review.get(key), str) and review[key].strip()), "")
        if not text.strip():
            continue
        native = next((str(review[key]) for key in ("rateId", "externalId", "reviewId", "commentId", "id")
                       if review.get(key) is not None and str(review[key]).strip()), None)
        published = next((review[key] for key in ("createdTime", "date", "created_at", "published_at")
                          if review.get(key) is not None), None)
        identity = native or "zen-review-" + hashlib.sha256(json.dumps(
            [parent["platform"], parent["id"], text, published], ensure_ascii=False).encode()).hexdigest()[:24]
        if identity in seen:
            continue
        seen.add(identity)
        append = review.get("appendList")
        follow_up = "\n".join(filter(None, (_review_text(item) for item in append))) if isinstance(append, list) else ""
        likes = review.get("useful", review.get("likeCount"))
        if likes is None and isinstance(review.get("featuredValues"), list):
            likes = next((v.get("value") for v in review["featuredValues"] if isinstance(v, dict) and v.get("name") == "likeCount"), None)
        base = {"id": identity, "native_comment_id": native, "product_id": parent["id"],
                "product_name": parent["name"], "parent_title": parent["name"], "platform": parent["platform"],
                "source_url": parent["source_url"], "text": text, "original_text_raw": text,
                "published_at": published, "rating": review.get("rating", review.get("score")), "likes": likes,
                "follow_up_text": follow_up, "replies": review.get("reply"), "comment_level": 1,
                "parent_comment_id": None, "provider": "zen-studio", "content_kind": "product_review",
                "original_text_basis": "provider_original_review_text", "raw_provider_comment": review}
        output.append(base)
        if len(output) >= limit:
            break
        reply_value = review.get("reply") or review.get("replies")
        replies = reply_value if isinstance(reply_value, list) else [reply_value]
        for reply in replies:
            reply_text = _review_text(reply)
            if not reply_text.strip():
                continue
            reply = reply if isinstance(reply, dict) else {"content": reply_text}
            reply_native = next((str(reply[key]) for key in ("replyId", "commentId", "id")
                                 if reply.get(key) is not None and str(reply[key]).strip()), None)
            reply_id = reply_native or "zen-reply-" + hashlib.sha256(
                (identity + "\n" + reply_text).encode()).hexdigest()[:24]
            if reply_id in seen:
                continue
            seen.add(reply_id)
            output.append({**base, "id": reply_id, "native_comment_id": reply_native,
                "text": reply_text, "original_text_raw": reply_text,
                "published_at": reply.get("createdTime", reply.get("date")),
                "rating": None, "likes": reply.get("useful", reply.get("likeCount")),
                "follow_up_text": "", "replies": None, "comment_level": 2,
                "parent_comment_id": identity, "review_role": "seller_reply",
                "raw_provider_comment": reply})
            if len(output) >= limit:
                break
        if len(output) >= limit:
            break
    return output


def _completed(receipt: dict) -> bool:
    return receipt.get("status") == "SUCCEEDED" and receipt.get("dataset_end") is True and not receipt.get("stop_reason")


def collect(request: dict, platform: str, deadline: float, gate: Callable[[dict], bool],
            client_factory: Callable[[str, float], Any] | None = None) -> dict:
    action = request.get("action")
    output: dict[str, Any] = {"status": "empty", "items": [], "comments": [], "item_states": [],
        "run_receipts": [], "limitations": [], "acquisition": "zen_studio_apify", "provider": "zen-studio",
        "paid_collection_service_used": False, "sample_scope": "bounded_provider_dataset"}
    if platform not in PLATFORMS or action not in {"search", "product_details", "ecommerce_comments"}:
        return {**output, "status": "unsupported"}
    try:
        limit = max(1, min(int(request.get("limit", 20)), 1000))
    except (ValueError, TypeError, OverflowError):
        return {**output, "status": "failed", "error_type": "InvalidLimit"}
    items = request.get("items", [])
    eligible = []
    if action != "search":
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            identifier = _bound_id(item, platform)
            if not identifier or (action == "ecommerce_comments" and not gate(item)):
                output["item_states"].append({"id": str(item.get("id", "")), "status": "content_gate_blocked" if identifier else "identity_mismatch"})
            else:
                eligible.append(item)
        if not eligible:
            return {**output, "status": "blocked" if output["item_states"] else "input_required"}
    if platform == "jd" and action == "product_details":
        for item in eligible:
            raw = item.get("raw_provider_product") or item.get("raw") or item
            mapped = _product(raw, platform) if isinstance(raw, dict) and raw.get("detail") else None
            if mapped and mapped["id"] == _bound_id(item, platform):
                output["items"].append(mapped)
        output.update(status="success" if output["items"] else "input_required")
        output["limitations"].append("京东仅有关键词搜索 Actor；此步骤复用已采集且绑定同一 SKU 的详情，不请求未公开的直接商品详情接口。")
        return output
    jobs = []
    if action == "search":
        keywords = request.get("keywords", [])
        for keyword in keywords[:6] if isinstance(keywords, list) else []:
            if not isinstance(keyword, str) or not keyword.strip():
                continue
            actor_input = {"keyword": keyword[:400], "maxItems": max(10, limit) if platform != "jd" else limit,
                           "enrichWithDetails": True, "fetchReviews": False, "sort": "relevance"}
            if platform != "jd":
                actor_input["tmallOnly"] = platform == "tmall"
            jobs.append(("jd_search" if platform == "jd" else "taobao_search", actor_input, None))
    elif platform in {"taobao", "tmall"}:
        jobs.append(("taobao_detail", {"items": [item.get("source_url") or item.get("url") for item in eligible[:1000]],
                     "fetchReviews": action == "ecommerce_comments", "maxReviewsPerItem": limit}, eligible))
    else:
        output["limitations"].append("京东评价用精确 SKU 作为关键词搜索且只接纳同一 SKU；Actor 无直接 SKU 评价入口，搜索未返回该 SKU 时不会借用其他商品评价。")
        for item in eligible[:20]:
            jobs.append(("jd_search", {"keyword": _bound_id(item, platform), "maxItems": 1,
                         "enrichWithDetails": True, "fetchReviews": True, "maxReviewsPerItem": limit}, [item]))
    if not jobs:
        return {**output, "status": "input_required"}
    settings = _settings()
    api_token = _api_token(settings)
    if not api_token:
        return {**output, "status": "action_required", "error_type": "ApifyTokenMissing",
                "message": "请在接口设置或 APIFY_TOKEN 环境变量配置 Apify Token。"}
    client = None
    try:
        client = (client_factory or _new_client)(api_token, _remaining(deadline))
        for actor_key, actor_input, parents in jobs:
            rows, receipt = _run_actor(client, actor_key, actor_input, deadline, _max_charge(settings))
            output["run_receipts"].append(receipt)
            output["paid_collection_service_used"] |= bool(receipt.get("attempted"))
            allowed = {_bound_id(parent, platform): parent for parent in parents or []}
            matched = set()
            review_states = {}
            for row in rows:
                mapped = _product(row, platform)
                if mapped is None or (parents and mapped["id"] not in allowed):
                    continue
                matched.add(mapped["id"])
                if action == "ecommerce_comments":
                    reviews = _reviews(row, mapped, limit)
                    output["comments"].extend(reviews)
                    root_count = sum(review["comment_level"] == 1 for review in reviews)
                    available = (isinstance(row.get("reviews"), list) and row.get("_reviewsFetched") is not False
                                 and (not row["reviews"] or root_count > 0))
                    total = row.get("reviewsTotalCount")
                    total = total if type(total) is int and total >= 0 else None
                    limited = len(reviews) >= limit or (total is not None and total > root_count)
                    review_states[mapped["id"]] = {
                        "status": "review_unavailable" if not available else "partial" if limited else "success",
                        "returned_review_count": len(reviews), "requested_review_limit": limit,
                        "provider_total_count": total,
                        "review_completeness": "bounded_review_limit" if limited else "provider_returned_reviews_only"}
                elif len(output["items"]) < limit or action == "product_details":
                    output["items"].append(mapped)
            for identifier in allowed:
                state = review_states.get(identifier, {})
                fallback_status = ("provider_unavailable"
                                   if receipt.get("stop_reason") == "dataset_provider_unavailable"
                                   else "identity_not_returned")
                output["item_states"].append({"id": identifier, **state,
                    "status": state.get("status", "success") if identifier in matched and _completed(receipt) else "partial" if identifier in matched else fallback_status,
                    "run_id": receipt.get("run_id"), "dataset_id": receipt.get("dataset_id")})
            if not _completed(receipt):
                break  # No new charge after an incomplete or uncertain attempt.
        records = output["comments"] if action == "ecommerce_comments" else output["items"]
        provider_unavailable = any(receipt.get("stop_reason") == "dataset_provider_unavailable"
                                   for receipt in output["run_receipts"])
        if provider_unavailable:
            output["limitations"].append("Zen Studio 返回免费预览暂不可用，本次未获得商品或评价数据。")
        complete = (all(_completed(receipt) for receipt in output["run_receipts"])
                    and len(output["run_receipts"]) == len(jobs) and not provider_unavailable)
        if any(state["status"] != "success" for state in output["item_states"]):
            complete = False
        output["status"] = ("success" if records else "empty") if complete else "partial" if records else "blocked"
        if provider_unavailable:
            output["message"] = "Zen Studio 的免费预览暂不可用，未获得本次请求的数据；未自动重试付费采集。"
        elif not complete:
            output["message"] = "Zen Studio 本次采集未完整结束，已保留成功数据及云端运行回执，不自动重启付费采集。"
        if any(receipt.get("stop_reason") == "time_budget" for receipt in output["run_receipts"]):
            output["budget_exhausted"] = True
        if any(receipt.get("outcome_unknown") for receipt in output["run_receipts"]):
            output["requires_reconciliation"] = True
    except Exception as exc:
        output.update(status="partial" if output["items"] or output["comments"] else "failed",
                      error_type=type(exc).__name__, message="Zen Studio 适配器运行失败，未自动重试付费请求。")
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
    return output
