"""Integration contracts for routing ecommerce collection through Zen Studio."""
from __future__ import annotations

import copy
import sys

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import collectors as c


def platform_config(name):
    return next(item for item in c._config()["platforms"] if item["id"] == name)


def product(platform="taobao", identifier="123", *, approved=True):
    url = f"https://item.jd.com/{identifier}.html" if platform == "jd" else (
        f"https://detail.tmall.com/item.htm?id={identifier}" if platform == "tmall" else
        f"https://item.taobao.com/item.htm?id={identifier}")
    return {"id": identifier, "native_product_id": identifier, "product_id": identifier,
            "evidence_id": f"product-{platform}-{identifier}",
            "platform": platform, "name": "文创金属书签", "source_url": url,
            "content_text": "文创金属书签，耐用礼品", "content_basis": "product_detail_copy",
            "content_relevance": "relevant" if approved else "pending_ai_screening",
            "content_relevance_model": "deepseek-test" if approved else None,
            "raw": {"id": identifier, "title": "文创金属书签", "url": url}}


def review(parent, identifier="review-1", text="收到后一个月，仍然很牢固"):
    return {"id": identifier, "native_comment_id": identifier, "platform": parent["platform"],
            "product_id": parent["id"], "product_name": parent["name"], "source_url": parent["source_url"],
            "text": text, "original_text_raw": text, "published_at": "2026-11-10",
            "comment_level": 1, "parent_comment_id": None, "provider": "zen-studio",
            "content_kind": "product_review", "original_text_basis": "provider_original_review_text"}


def zen_config(monkeypatch, *platforms):
    rows = [platform_config(name) for name in platforms]
    monkeypatch.setattr(c, "_config", lambda: {"default_platforms": list(platforms), "platforms": rows})
    return rows


@pytest.mark.parametrize("platform", ["jd", "taobao", "tmall"])
def test_worker_routes_zen_platform_before_legacy_session_or_engine(monkeypatch, platform):
    zen_config(monkeypatch, platform)
    captured = []
    monkeypatch.setattr(c, "_session_options", lambda *_: pytest.fail("Zen must not request legacy sessions"))
    from mvp.pipeline import zen_ecommerce
    monkeypatch.setattr(zen_ecommerce, "collect", lambda request, name, deadline, gate: captured.append((request, name, callable(gate))) or {
        "status": "success", "provider": "zen-studio"})

    result = c._worker_execute({"action": "search", "platform": {"id": platform}, "keywords": ["文创"]})

    assert result["provider"] == "zen-studio"
    assert captured[0][0]["action"] == "search" and captured[0][1:] == (platform, True)


def test_missing_apify_token_surfaces_action_required_without_network_or_old_session(monkeypatch, tmp_path):
    zen_config(monkeypatch, "jd")
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    from mvp.pipeline import zen_ecommerce
    monkeypatch.setattr(zen_ecommerce, "SETTINGS_PATH", tmp_path / "missing-apify.json")
    monkeypatch.setattr(c, "_session_options", lambda *_: pytest.fail("missing token does not fall back to CDP"))

    result = c._worker_execute({"action": "search", "platform": {"id": "jd"}, "keywords": ["文创"]})

    assert result["status"] == "action_required" and result["error_type"] == "ApifyTokenMissing"
    assert result["acquisition"] == "zen_studio_apify" and not result["paid_collection_service_used"]


def test_live_search_collects_each_keyword_and_combines_receipts_and_paid_marker(monkeypatch):
    rows = zen_config(monkeypatch, "jd")
    monkeypatch.setattr(c, "_record_live_verification", lambda *_: None)
    monkeypatch.setattr(c, "_screen_product_copy", lambda *_args, **_kwargs: None)
    keywords = []
    def worker(request, timeout):
        keywords.extend(request["keywords"])
        keyword = request["keywords"][0]
        return {"status": "success", "items": [{"id": keyword, "name": "文创" + keyword,
                "platform": "jd", "source_url": f"https://item.jd.com/{len(keywords)}.html",
                "price": 10, "price_currency": "CNY", "provider": "zen-studio"}],
                "run_receipts": [{"run_id": "run-" + keyword, "dataset_id": "dataset-" + keyword}],
                "paid_collection_service_used": True, "provider": "zen-studio",
                "limitations": ["bounded"], "sample_scope": "bounded_provider_dataset"}
    monkeypatch.setattr(c, "_worker_request", worker)
    bundle = {"products": [], "comments": [], "videos": [], "sources": [], "limitations": []}

    c._collect_live(bundle, "文创", {"keywords": ["博物馆", "金属"]}, None,
                    {"platforms": ["jd"], "max_keywords": 2, "items_per_keyword": 3,
                     "use_llm": False, "timeout_seconds": 30})

    source = bundle["sources"][0]
    assert keywords == ["博物馆", "金属"]
    assert len(bundle["products"]) == 2
    assert source["adapter"] == rows[0]["adapter"] == "zen-studio"
    assert source["paid_collection_service_used"] is True
    assert [receipt["run_id"] for receipt in source["run_receipts"]] == ["run-博物馆", "run-金属"]
    assert source["sample_scope"] != "first_search_page"
    assert source["query_states"][0]["run_receipts"][0]["dataset_id"] == "dataset-博物馆"


@pytest.mark.parametrize("platform", ["jd", "taobao", "tmall"])
def test_ecommerce_reviews_are_gated_and_stay_bound_to_platform_product(monkeypatch, platform):
    zen_config(monkeypatch, platform)
    approved = product(platform, "123")
    pending = product(platform, "456", approved=False)
    wrong_platform = product("taobao" if platform != "taobao" else "tmall", "789")
    screened = []
    monkeypatch.setattr(c, "_screen_product_copy", lambda items, *args, **kwargs: screened.extend(items))
    requests = []
    def worker(request, timeout):
        requests.append(request)
        parent = request["items"][0]
        return {"status": "success", "comments": [review(parent)],
                "item_states": [{"id": parent["id"], "status": "success", "review_completeness": "provider_returned_reviews_only"}],
                "run_receipts": [{"run_id": "run-review", "dataset_id": "reviews"}],
                "provider": "zen-studio", "paid_collection_service_used": True}
    monkeypatch.setattr(c, "_worker_request", worker)
    bundle = {"products": [approved, pending, wrong_platform], "comments": [], "sources": [], "limitations": []}

    c._collect_ecommerce_comments(bundle, "文创", {}, {"platforms": [platform], "use_llm": True,
        "comments_per_item": 700, "timeout_seconds": 30})

    assert screened == [approved, pending]
    assert len(requests) == 1
    assert requests[0]["platform"]["id"] == platform
    assert [item["id"] for item in requests[0]["items"]] == ["123"]
    assert requests[0]["items"][0]["source_url"] == approved["source_url"]
    assert len(bundle["comments"]) == 1
    normalized = bundle["comments"][0]
    assert normalized["platform"] == platform and normalized["product_id"] == "123"
    source = bundle["sources"][-1]
    assert source["adapter"] == "zen-studio" and source["paid_collection_service_used"]
    assert source["run_receipts"][0]["run_id"] == "run-review"


def test_ecommerce_retry_keeps_and_merges_reviews_only_when_task_enabled(monkeypatch, tmp_path):
    zen_config(monkeypatch, "jd")
    old_product = product("jd", "123")
    old_comment = review(old_product, "review-same", "旧评价")
    original = {"mode": "live", "synthetic": False, "products": [], "videos": [],
                "comments": [old_comment], "sources": [{"source_id": "old-review", "platform": "jd",
                    "channel": "ecommerce", "kind": "comment", "status": "success"}], "limitations": []}
    captured = []

    def collect_live(fresh, category, brief, selected, settings, checkpoint, progress):
        captured.append(copy.deepcopy(settings))
        fresh["products"].append(copy.deepcopy(old_product))

    monkeypatch.setattr(c, "_collect_live", collect_live)
    monkeypatch.setattr(c, "_screen_product_copy", lambda products, *args, **kwargs: [
        product_row.update(content_relevance="relevant", content_relevance_model="deepseek-test") for product_row in products])
    calls = []
    def worker(request, timeout):
        calls.append(request["action"])
        return {"status": "success", "comments": [review(request["items"][0], "review-same", "新评价")],
                "item_states": [{"id": "123", "status": "success"}],
                "run_receipts": [{"run_id": "retry-review", "dataset_id": "retry-dataset"}],
                "paid_collection_service_used": True}
    monkeypatch.setattr(c, "_worker_request", worker)

    kept = c.retry_sources(original, "文创", {"categories": ["书签"]}, 1, tmp_path / "enabled",
        platforms=["jd"], retry_id="enabled-review", settings={"collect_ecommerce_reviews": True,
        "use_llm": True, "timeout_seconds": 30})

    assert captured[-1]["collect_ecommerce_reviews"] is True
    assert calls == ["ecommerce_comments"]
    assert len(kept["comments"]) == 1 and kept["comments"][0]["text"] == "旧评价"
    assert kept["comments"][0]["evidence_refs"]
    assert kept["source_retry_history"][-1]["merged_native_duplicates"]["comments"] == 1
    assert not kept.get("archived_ecommerce_comments")
    assert kept["sources"][-1]["run_receipts"][0]["dataset_id"] == "retry-dataset"

    calls.clear()
    archived = c.retry_sources(original, "文创", {"categories": ["书签"]}, 1, tmp_path / "disabled",
        platforms=["jd"], retry_id="disabled-review", settings={"collect_ecommerce_reviews": False,
        "use_llm": False, "timeout_seconds": 30})

    assert captured[-1]["collect_ecommerce_reviews"] is False
    assert calls == []
    assert archived["comments"] == []
    assert archived["archived_ecommerce_comments"] == [old_comment]
