"""Offline HTTP contracts for pinned, charge-bounded Zen Studio actors."""
from __future__ import annotations

import json
import time

import httpx
import pytest

from mvp.pipeline import zen_ecommerce as zen


TOKEN = "fixture-apify-token-never-live"


def product(platform="taobao", identifier="123", **fields):
    url = f"https://item.jd.com/{identifier}.html" if platform == "jd" else (
        f"https://detail.tmall.com/item.htm?id={identifier}" if platform == "tmall" else f"https://item.taobao.com/item.htm?id={identifier}")
    return {("skuId" if platform == "jd" else "itemId"): identifier, "url": url,
            "title": "Chinese product", "titleOriginal": "文创书签", "price": "19.80",
            "isTmall": platform == "tmall", **fields}


class Api:
    def __init__(self, rows=None, *, initial_status="SUCCEEDED", page_size=None):
        self.rows = rows or []
        self.initial_status = initial_status
        self.calls = []
        self.polls = 0
        self.aborts = 0
        self.page_size = page_size
        self.fail_start = None
        self.fail_dataset_offset = None
        self.run_status = "SUCCEEDED"
        self.closed = False

    def __call__(self, request):
        self.calls.append(request)
        path = request.url.path
        if request.method == "POST" and path.endswith("/runs"):
            if self.fail_start:
                raise self.fail_start
            return httpx.Response(201, json={"data": {"id": "run-1", "status": self.initial_status,
                                                      "defaultDatasetId": "dataset-1"}})
        if path.endswith("/abort"):
            self.aborts += 1
            return httpx.Response(200, json={"data": {"id": "run-1", "status": "ABORTING"}})
        if path.endswith("/actor-runs/run-1"):
            self.polls += 1
            return httpx.Response(200, json={"data": {"id": "run-1", "status": self.run_status,
                                                      "defaultDatasetId": "dataset-1"}})
        if path.endswith("/datasets/dataset-1/items"):
            offset = int(request.url.params["offset"])
            if offset == self.fail_dataset_offset:
                return httpx.Response(503, json={"error": {"message": "private upstream details"}})
            limit = int(request.url.params["limit"])
            return httpx.Response(200, json=self.rows[offset:offset + limit])
        raise AssertionError(f"unexpected HTTP route: {request.method} {path}")


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setenv("APIFY_TOKEN", TOKEN)
    monkeypatch.setattr(zen, "SETTINGS_PATH", tmp_path / "missing-apify.json")


def collect(api, request=None, platform="taobao", gate=lambda _: True, deadline=None):
    client = httpx.Client(transport=httpx.MockTransport(api), headers={"Authorization": "Bearer " + TOKEN})
    constructed = []
    def factory(*_):
        constructed.append(True)
        return client
    result = zen.collect(request or {"action": "search", "keywords": ["文创"], "limit": 2}, platform,
                         deadline if deadline is not None else time.monotonic() + 30, gate,
                         client_factory=factory)
    assert client.is_closed if constructed else not api.calls
    client.close()
    return result


@pytest.mark.parametrize("platform,actor,build,minimum", [
    ("taobao", "taobao-search-scraper", "0.0.113", 10),
    ("tmall", "taobao-search-scraper", "0.0.113", 10),
    ("jd", "jd-com-search-scraper", "0.0.80", 2),
])
def test_search_uses_pinned_actor_auth_and_no_explicit_review_charge(configured, platform, actor, build, minimum):
    api = Api([product(platform)])
    result = collect(api, platform=platform)
    start = api.calls[0]
    body = json.loads(start.content)
    assert start.method == "POST" and start.url.path == f"/v2/acts/zen-studio~{actor}/runs"
    assert start.url.params["build"] == build
    assert float(start.url.params["maxTotalChargeUsd"]) == 0.5
    assert start.headers["Authorization"] == "Bearer " + TOKEN
    assert TOKEN not in str(start.url)
    assert body["maxItems"] == minimum and body["enrichWithDetails"] is True and body["fetchReviews"] is False
    if platform != "jd":
        assert body["tmallOnly"] is (platform == "tmall")
    assert result["status"] == "success" and result["paid_collection_service_used"]
    assert result["items"][0]["id"] == "123" and result["items"][0]["name"] == "文创书签"
    assert TOKEN not in json.dumps(result)


def test_taobao_and_tmall_hosts_and_identity_remain_disjoint(configured):
    rows = [product("tmall", "1"), product("taobao", "2"),
            product("taobao", "3", url="https://evil.example/item.htm?id=3"),
            product("taobao", "4", url="https://item.taobao.com/item.htm?id=5")]
    assert [row["id"] for row in collect(Api(rows), platform="taobao")["items"]] == ["2"]
    assert [row["id"] for row in collect(Api(rows), platform="tmall")["items"]] == ["1"]


def test_dataset_is_read_by_offset_even_when_output_limit_is_small(configured, monkeypatch):
    monkeypatch.setattr(zen, "_DATASET_PAGE_SIZE", 2)
    api = Api([product(identifier=str(i)) for i in range(5)])
    result = collect(api)
    reads = [r for r in api.calls if "/datasets/" in r.url.path]
    assert [int(r.url.params["offset"]) for r in reads] == [0, 2, 4]
    assert len(result["items"]) == 2 and result["run_receipts"][0]["dataset_end"]


def test_async_actor_is_started_once_then_polled(configured):
    api = Api([product()], initial_status="RUNNING")
    result = collect(api)
    assert result["status"] == "success" and api.polls == 1
    assert len([r for r in api.calls if r.method == "POST" and r.url.path.endswith("/runs")]) == 1
    poll = next(r for r in api.calls if "/actor-runs/" in r.url.path)
    assert int(poll.url.params["waitForFinish"]) > 0


def test_dataset_failure_preserves_rows_receipt_and_stops_next_charge(configured, monkeypatch):
    monkeypatch.setattr(zen, "_DATASET_PAGE_SIZE", 1)
    api = Api([product()])
    api.fail_dataset_offset = 1
    result = collect(api, {"action": "search", "keywords": ["一", "二"], "limit": 2})
    assert result["status"] == "partial" and len(result["items"]) == 1
    assert len(result["run_receipts"]) == 1
    assert result["run_receipts"][0]["stop_reason"] == "dataset_read_failed"
    assert result["run_receipts"][0]["run_id"] == "run-1"
    assert "private upstream details" not in json.dumps(result)


def test_provider_dataset_error_is_not_reported_as_identity_mismatch(configured):
    row = {"error": "free_tier_unavailable", "message": "provider detail omitted", "upgradeUrl": "https://example.invalid"}
    result = collect(Api([row]), {"action": "ecommerce_comments",
        "items": [{"id": "123", "source_url": "https://item.taobao.com/item.htm?id=123"}]})
    assert result["status"] == "blocked" and not result["comments"]
    assert result["item_states"][0]["status"] == "provider_unavailable"
    receipt = result["run_receipts"][0]
    assert receipt["stop_reason"] == "dataset_provider_unavailable"
    assert receipt["provider_error_code"] == "free_tier_unavailable"
    assert "免费预览暂不可用" in result["message"]
    assert any("免费预览暂不可用" in item for item in result["limitations"])
    assert "provider detail omitted" not in json.dumps(result)


def test_provider_dataset_error_blocks_search_instead_of_looking_empty(configured):
    result = collect(Api([{"error": "free_tier_unavailable", "message": "preview unavailable"}]),
                     {"action": "search", "keywords": ["书签"], "limit": 1})
    assert result["status"] == "blocked" and not result["items"]
    assert "免费预览暂不可用" in result["message"]


def test_start_network_uncertainty_never_replays_paid_post(configured):
    api = Api()
    api.fail_start = httpx.ReadTimeout("secret request detail")
    result = collect(api, {"action": "search", "keywords": ["one", "two"]})
    assert len(api.calls) == 1 and result["status"] == "blocked"
    assert result["requires_reconciliation"] and result["run_receipts"][0]["outcome_unknown"]
    assert "secret request detail" not in json.dumps(result)


def test_poll_failure_aborts_cloud_run_and_keeps_dataset_receipt(configured):
    api = Api([product()], initial_status="RUNNING")
    def transport(request):
        if request.method == "GET" and "/actor-runs/" in request.url.path:
            raise httpx.ConnectError("do not expose")
        return api(request)
    client = httpx.Client(transport=httpx.MockTransport(transport))
    result = zen.collect({"action": "search", "keywords": ["文创"]}, "taobao", time.monotonic() + 20,
                         lambda _: True, client_factory=lambda *_: client)
    assert api.aborts == 1 and result["status"] == "partial"
    receipt = result["run_receipts"][0]
    assert receipt["abort_requested"] and receipt["run_id"] == "run-1" and receipt["dataset_id"] == "dataset-1"


def test_no_time_budget_does_not_launch(configured):
    api = Api()
    result = collect(api, deadline=time.monotonic() - 1)
    assert not api.calls and result["budget_exhausted"]


def test_deadline_during_poll_requests_abort_without_restarting(configured, monkeypatch):
    api = Api(initial_status="RUNNING")
    clock = [100.0]
    monkeypatch.setattr(zen.time, "monotonic", lambda: clock[0])
    def transport(request):
        response = api(request)
        if request.method == "POST" and request.url.path.endswith("/runs"):
            clock[0] = 110.0
        return response
    client = httpx.Client(transport=httpx.MockTransport(transport))
    result = zen.collect({"action": "search", "keywords": ["一", "二"]}, "jd", 105.0,
                         lambda _: True, client_factory=lambda *_: client)
    assert api.aborts == 1 and result["budget_exhausted"]
    assert len(result["run_receipts"]) == 1 and result["run_receipts"][0]["abort_requested"]
    assert len([r for r in api.calls if r.url.path.endswith("/runs")]) == 1


def test_token_missing_reports_action_required_without_constructing_client(monkeypatch, tmp_path):
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    monkeypatch.setattr(zen, "SETTINGS_PATH", tmp_path / "no-file.json")
    assert not zen.configured()
    result = zen.collect({"action": "search", "keywords": ["文创"]}, "jd", time.monotonic() + 10,
                         lambda _: True, client_factory=lambda *_: pytest.fail("not configured"))
    assert result["status"] == "action_required" and result["error_type"] == "ApifyTokenMissing"


def test_local_token_config_and_charge_cap_are_bounded(monkeypatch, tmp_path):
    path = tmp_path / "apify.json"
    path.write_text(json.dumps({"api_token": TOKEN, "max_total_charge_usd": 10000}))
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    monkeypatch.setattr(zen, "SETTINGS_PATH", path)
    assert zen.configured()
    api = Api([product()])
    collect(api)
    assert float(api.calls[0].url.params["maxTotalChargeUsd"]) == zen._HARD_MAX_CHARGE_USD


def test_review_gate_and_url_identity_run_before_config_or_http(configured):
    api = Api()
    item = {"id": "123", "source_url": "https://item.taobao.com/item.htm?id=123"}
    for bound, gate in ((item, lambda _: False), ({**item, "id": "999"}, lambda _: True)):
        result = collect(api, {"action": "ecommerce_comments", "items": [bound]}, gate=gate)
        assert result["status"] == "blocked" and not api.calls


def test_taobao_bound_details_and_review_raw_fields_are_preserved(configured):
    row = product("tmall", priceVerified=False, sales=500, attributes=[{"材质": "金属"}],
        reviews=[{"rateId": 100, "content": "颜色很正", "date": "2026-11-01", "useful": 3,
                  "reply": {"content": "谢谢支持"}, "appendList": [{"content": "用了一周未掉色"}]}])
    api = Api([row])
    item = {"id": "123", "source_url": row["url"]}
    result = collect(api, {"action": "ecommerce_comments", "items": [item], "limit": 5000}, "tmall")
    start = api.calls[0]
    assert start.url.params["build"] == "0.0.128"
    assert json.loads(start.content) == {"items": [row["url"]], "fetchReviews": True, "maxReviewsPerItem": 1000}
    review = result["comments"][0]
    assert review["text"] == "颜色很正" and review["published_at"] == "2026-11-01"
    assert review["native_comment_id"] == "100" and review["product_id"] == "123"
    assert review["follow_up_text"] == "用了一周未掉色" and review["replies"] == {"content": "谢谢支持"}
    assert review["comment_level"] == 1 and review["parent_comment_id"] is None
    reply = result["comments"][1]
    assert reply["text"] == "谢谢支持" and reply["comment_level"] == 2
    assert reply["parent_comment_id"] == "100" and reply["review_role"] == "seller_reply"
    assert result["status"] == "success"


@pytest.mark.parametrize("fields", [{}, {"reviews": None}, {"reviews": [], "_reviewsFetched": False}])
def test_unavailable_reviews_do_not_masquerade_as_no_reviews(configured, fields):
    row = product(**fields)
    result = collect(Api([row]), {"action": "ecommerce_comments", "items": [{"id": "123", "source_url": row["url"]}]})
    assert not result["comments"] and result["status"] == "blocked"
    assert result["item_states"][0]["status"] == "review_unavailable"


def test_review_cap_remains_partial_when_provider_reports_more(configured):
    row = product("jd", reviews=[{"externalId": "r1", "originalText": "真实评论"}], reviewsTotalCount=25)
    result = collect(Api([row]), {"action": "ecommerce_comments", "items": [{"id": "123", "source_url": row["url"]}], "limit": 10}, "jd")
    assert result["status"] == "partial" and len(result["comments"]) == 1
    assert result["item_states"][0]["provider_total_count"] == 25
    assert result["item_states"][0]["review_completeness"] == "bounded_review_limit"


def test_taobao_product_details_use_url_actor_without_review_charge(configured):
    row = product()
    api = Api([row])
    result = collect(api, {"action": "product_details", "items": [{"id": "123", "source_url": row["url"]}]})
    assert json.loads(api.calls[0].content)["fetchReviews"] is False
    assert "taobao-detail-scraper" in api.calls[0].url.path
    assert result["status"] == "success" and result["items"][0]["id"] == "123"


def test_jd_reviews_accept_only_exact_returned_sku_and_use_original_chinese(configured):
    row = product("jd", reviews=[{"externalId": "r1", "text": "Translated", "originalText": "容易断",
                                  "createdTime": "2026-11-01", "rating": 2,
                                  "featuredValues": [{"name": "likeCount", "value": "4"}]}])
    item = {"id": "123", "source_url": row["url"]}
    api = Api([row, product("jd", "999", reviews=[{"text": "must not enter"}])])
    result = collect(api, {"action": "ecommerce_comments", "items": [item], "limit": 25}, "jd")
    body = json.loads(api.calls[0].content)
    assert body["keyword"] == "123" and body["maxItems"] == 1 and body["fetchReviews"]
    assert [r["text"] for r in result["comments"]] == ["容易断"]
    assert result["comments"][0]["likes"] == "4" and result["limitations"]


def test_jd_search_mismatch_is_not_other_products_reviews(configured):
    result = collect(Api([product("jd", "999", reviews=[{"content": "unrelated"}])]),
        {"action": "ecommerce_comments", "items": [{"id": "123", "source_url": "https://item.jd.com/123.html"}]}, "jd")
    assert result["status"] == "blocked" and not result["comments"]
    assert result["item_states"][0]["status"] == "identity_not_returned"


def test_jd_translated_text_without_original_is_not_promoted_to_source_comment(configured):
    row = product("jd", reviews=[{"externalId": "r1", "text": "Translated review", "originalLanguage": "zh-chs"}])
    result = collect(Api([row]), {"action": "ecommerce_comments", "items": [{"id": "123", "source_url": row["url"]}]}, "jd")
    assert result["status"] == "blocked" and not result["comments"]
    assert result["item_states"][0]["status"] == "review_unavailable"


def test_review_ids_without_native_identity_are_stable_and_duplicates_removed(configured):
    row = product(reviews=[{"content": "牢固", "date": "2026"}, {"content": "牢固", "date": "2026"}])
    request = {"action": "ecommerce_comments", "items": [{"id": "123", "source_url": row["url"]}]}
    first, second = collect(Api([row]), request), collect(Api([row]), request)
    assert len(first["comments"]) == 1 and first["comments"][0]["id"] == second["comments"][0]["id"]
    assert first["comments"][0]["native_comment_id"] is None


def test_product_price_flag_and_unknown_sales_units_do_not_gain_false_precision(configured):
    row = product(priceVerified=False, sales=100, totalSold=999, descriptionHtml="<p>金属书签</p>")
    mapped = collect(Api([row]))["items"][0]
    assert mapped["price"] == mapped["price_raw"] == "19.80" and mapped["currency"] == "CNY"
    assert mapped["price_verified"] is False and mapped["is_estimated"] is True
    assert mapped["sales"] == 100 and mapped["sales_unit"] is None and mapped["sales_window"] == "unspecified"
    assert mapped["description"] == "金属书签" and mapped["raw_provider_product"] == row


def test_jd_details_reuse_only_existing_exact_sku_data_without_paid_run(configured):
    row = product("jd", detail={"attributes": {"材质": "金属"}})
    result = zen.collect({"action": "product_details", "items": [{"id": "123", "source_url": row["url"], "raw": row}]},
                         "jd", time.monotonic() + 20, lambda _: True,
                         client_factory=lambda *_: pytest.fail("JD has no direct detail actor"))
    assert result["status"] == "success" and result["items"][0]["id"] == "123"
    assert not result["paid_collection_service_used"] and result["limitations"]
    mismatch = zen.collect({"action": "product_details", "items": [{"id": "999", "source_url": "https://item.jd.com/999.html", "raw": row}]},
                           "jd", time.monotonic() + 20, lambda _: True,
                           client_factory=lambda *_: pytest.fail("no replacement SKU lookup"))
    assert mismatch["status"] == "input_required" and not mismatch["items"]
