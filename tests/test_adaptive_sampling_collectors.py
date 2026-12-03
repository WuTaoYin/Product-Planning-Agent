"""Adaptive collector integration: fake workers only, no network or model calls."""
import copy

import pytest

from mvp.pipeline import collectors as c, sampling


POLICY = {"sampling_policy": sampling.POLICY_VERSION, "use_llm": False}
BRIEF = {"keywords": ["文创"], "categories": ["帆布包", "冰箱贴"]}


def bundle(**changes):
    return {"products": [], "comments": [], "videos": [], "sources": [], "limitations": [], **changes}


def configure(monkeypatch, platform="douyin", channel="social"):
    entry = {"id": platform, "channel": channel, "adapter": "fake", "engine": "fake.Engine"}
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [entry]})
    monkeypatch.setattr(c, "_record_live_verification", lambda *args, **kwargs: None)
    monkeypatch.setattr(c, "_screen_videos", lambda *args, **kwargs: None)
    monkeypatch.setattr(c, "_content_gate_passed", lambda *args, **kwargs: True)
    monkeypatch.setattr(c, "_screen_product_copy", lambda *args, **kwargs: None)
    monkeypatch.setattr(c, "_product_comment_gate", lambda *args, **kwargs: True)
    monkeypatch.setattr(c, "_session_options", lambda *args: {"comment_adapter": "jingdong-scraper"})
    return entry


def fake_comments(request):
    return {"status": "success", "comments": [{"id": "c-" + item["id"], "product_id": item["id"],
            "text": "已使用，记录具体反馈"} for item in request["items"]], "item_states": []}


@pytest.mark.parametrize("explicit,expected", [(None, 30), (50, 50)])
def test_social_uses_full_plan_and_checkpoint_without_legacy_keyword_cap(monkeypatch, explicit, expected):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        if request["action"] == "search":
            return {"status": "success", "items": [{"id": "v-" + str(len(calls)), "title": "相关内容"}]}
        return fake_comments(request)

    monkeypatch.setattr(c, "_worker_request", worker)
    settings = {**POLICY, "platforms": ["douyin"]}
    if explicit is not None:
        settings["comments_per_item"] = explicit
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, settings)
    plan = output["sampling_plan"]
    searches = [call for call in calls if call["action"] == "search"]
    comments = [call for call in calls if call["action"] == "comments"]
    assert len(searches) == len(plan["active_entries"]) == 30
    assert all(call["limit"] == 30 for call in searches)
    assert plan["pending_entries"]
    assert all(call["limit"] == expected for call in comments)
    assert all(len(call["items"]) <= 2 for call in comments)
    assert all(row["keyword"] and row["query_intent"] and row["sampling_parent_bound"] for row in output["comments"])
    assert all(row["search_rank"] == 1 and row["sampling_stream"] == "general" for row in output["comments"])
    source = output["sources"][-1]
    assert source["requested_comment_checkpoint"] == source["effective_comment_checkpoint"] == expected
    assert source["record_count"] == len(output["comments"]) < len(output["videos"]) * expected
    assert source["checkpoint_is_collection_limit_not_achieved_count"] is True


def test_explicit_keyword_batch_keeps_pending_and_partial_plan(monkeypatch):
    configure(monkeypatch)
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(request) or {"status": "empty", "items": []})
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"], "max_keywords": 2})
    assert len(calls) == 2
    assert len(output["sampling_plan"]["pending_entries"]) > 0
    source = output["sources"][0]
    assert source["pending_queries"] == [entry["keyword"] for entry in output["sampling_plan"]["pending_entries"]]
    assert source["sampling_plan_status"] == "partial"
    assert source["search_page_scope"] == "first_search_page"
    assert source["population_representative"] is False


def test_empty_official_page_continues_but_marks_batch_partial(monkeypatch):
    configure(monkeypatch, "taobao", "ecommerce")
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        keyword = request["keywords"][0]
        if keyword == "评论区提到的冷门形态":
            return {"status": "failed", "search_reason": "timeout_no_rendered_cards", "items": []}
        return {"status": "success", "items": [{"id": "123", "name": "博物馆书签",
            "url": "https://item.taobao.com/item.htm?id=123", "price": 20}]}

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle()
    c._collect_live(output, "文创", {"keywords": ["评论区提到的冷门形态", "博物馆文创 书签"]}, None, {
        "use_llm": False, "video_fallback": "caption", "platforms": ["taobao"],
        "max_keywords": 2, "items_per_keyword": 40, "collection_routes": {"taobao": "local"},
    })
    assert [call["keywords"][0] for call in calls] == ["评论区提到的冷门形态", "博物馆文创 书签"]
    assert all(call["limit"] == 40 for call in calls)
    assert output["sources"][-1]["status"] == "partial"
    assert output["sources"][-1]["record_count"] == 1


def test_blocked_search_retains_unattempted_queries(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(c, "_worker_request", lambda *args: {"status": "blocked", "items": []})
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"]})
    source = output["sources"][0]
    assert len(source["query_states"]) == 1
    assert len(source["pending_queries"]) == len(output["sampling_plan"]["entries"]) - 1
    assert source["incomplete_queries"] == [source["query_states"][0]["keyword"]]
    assert output["sampling_plan"]["platform_execution"]["douyin"]["status"] == "partial"


def test_same_video_across_queries_collected_once_with_mixed_provenance(monkeypatch):
    configure(monkeypatch)
    comment_calls = []

    def worker(request, timeout):
        if request["action"] == "search":
            return {"status": "success", "items": [{"id": "one-video", "title": "同一作品"}]}
        comment_calls.append(request)
        return fake_comments(request)

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"], "diagnostic_keywords": ["文创 缺点"]})
    assert len(output["videos"]) == len(comment_calls) == len(output["comments"]) == 1
    video, comment = output["videos"][0], output["comments"][0]
    assert video["sampling_stream"] == comment["sampling_stream"] == "mixed"
    assert set(comment["sampling_streams"]) == {"general", "diagnostic"}
    assert len(comment["query_provenance"]) == len(output["sampling_plan"]["active_entries"])
    assert len(output["sampling_plan"]["pending_entries"]) == 3
    assert sampling.classify_stream(comment, output["sources"]) == "unspecified"


def product(identifier, stream=None, keyword="文创"):
    raw = {"id": identifier, "name": "文创商品", "platform": "jd", "source_url": f"https://item.jd.com/{identifier}.html"}
    if stream:
        raw.update(keyword=keyword, query_intent="diagnostic" if stream == "diagnostic" else "general",
                   sampling_stream=stream, sampling_streams=[stream],
                   query_provenance=[{"keyword": keyword, "sampling_stream": stream}])
    return c._normalize(raw, "product", "文创", BRIEF, {"source_id": "product-search", "platform": "jd"}, int(identifier))


@pytest.mark.parametrize("explicit,requested,effective", [(None, 30, 30), (50, 50, 50), (200, 200, 100)])
def test_ecommerce_covers_more_than_two_native_skus_and_records_adapter_cap(monkeypatch, explicit, requested, effective):
    configure(monkeypatch, "jd", "ecommerce")
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(copy.deepcopy(request)) or fake_comments(request))
    output = bundle(products=[product(str(i)) for i in range(1, 5)])
    settings = {**POLICY, "platforms": ["jd"]}
    if explicit is not None:
        settings["comments_per_item"] = explicit
    c._collect_ecommerce_comments(output, "文创", BRIEF, settings)
    assert [item["id"] for call in calls for item in call["items"]] == ["1", "2", "3", "4"]
    assert all(call["limit"] == effective and len(call["items"]) <= 2 for call in calls)
    assert len(output["comments"]) == 4
    source = output["sources"][-1]
    assert source["requested_comment_checkpoint"] == requested
    assert source["effective_comment_checkpoint"] == effective
    assert source["record_count"] == 4
    assert source["pending_parent_ids"] == []
    assert all(row["sampling_stream"] == "unknown" for row in output["comments"])
    assert all(sampling.classify_stream(row, output["sources"]) == "unspecified" for row in output["comments"])


def test_ecommerce_duplicate_sku_keeps_cross_stream_provenance(monkeypatch):
    configure(monkeypatch, "jd", "ecommerce")
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(request) or fake_comments(request))
    output = bundle(products=[product("1", "general"), product("1", "diagnostic", "文创 缺点"), product("2", "general"), product("3", "general")])
    c._collect_ecommerce_comments(output, "文创", BRIEF, {**POLICY, "platforms": ["jd"]})
    assert [item["id"] for call in calls for item in call["items"]] == ["1", "2", "3"]
    first = next(row for row in output["comments"] if row["product_id"] == "1")
    assert first["sampling_stream"] == "mixed" and len(first["query_provenance"]) == 2
    assert sampling.classify_stream(first, output["sources"]) == "unspecified"


def test_general_and_diagnostic_queries_keep_distinct_row_denominators(monkeypatch):
    configure(monkeypatch)

    def worker(request, timeout):
        if request["action"] == "search":
            return {"status": "success", "items": [{"id": request["keywords"][0], "title": "相关内容"}]}
        return fake_comments(request)

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"], "diagnostic_keywords": ["文创 缺点"]})
    assert output["sources"][0]["sampling_stream"] == "mixed"
    assert {sampling.classify_stream(row, output["sources"]) for row in output["comments"]} == {"general", "diagnostic"}


def test_unbound_comment_cannot_inherit_a_batch_general_stream(monkeypatch):
    configure(monkeypatch)

    def worker(request, timeout):
        if request["action"] == "search":
            return {"status": "success", "items": [{"id": request["keywords"][0], "title": "相关内容"}]}
        return {"status": "success", "comments": [{"id": "unbound", "text": "缺少父内容标识"}]}

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"], "max_keywords": 2})
    comment = output["comments"][0]
    assert comment["sampling_stream"] == "unknown" and comment["sampling_parent_bound"] is False
    assert sampling.classify_stream(comment, output["sources"]) == "unspecified"


def test_internal_append_entries_only_search_explicit_queries(monkeypatch):
    configure(monkeypatch)
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(request) or {"status": "empty", "items": []})
    output = bundle()
    entries = [{"keyword": "文创 帆布包 新增场景", "intent": "usage_context", "sampling_stream": "general"}]
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"], "sampling_entries": entries})
    assert [call["keywords"] for call in calls] == [[entries[0]["keyword"]]]
    assert output["sampling_plan"]["collection_action"] == "keyword_append"
    assert output["sampling_plan"]["pending_entries"] == []


def test_legacy_sampling_defaults_and_ecommerce_two_parent_contract_unchanged(monkeypatch):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(request)
        return {"status": "success", "items": [{"id": request["keywords"][0], "title": "相关内容"}]} if request["action"] == "search" else fake_comments(request)

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle()
    c._collect_live(output, "文创", {"keywords": ["词一", "词二", "词三"]}, None, {"platforms": ["douyin"]})
    assert len([call for call in calls if call["action"] == "search"]) == 2
    assert all(call["limit"] == 5 for call in calls if call["action"] == "search")
    assert next(call for call in calls if call["action"] == "comments")["limit"] == 100
    assert "sampling_plan" not in output
    assert all("sampling_stream" not in row for row in output["comments"])
    configure(monkeypatch, "jd", "ecommerce")
    calls.clear()
    output = bundle(products=[product(str(i)) for i in range(1, 5)])
    c._collect_ecommerce_comments(output, "文创", BRIEF, {"platforms": ["jd"]})
    assert [item["id"] for call in calls for item in call["items"]] == ["1", "2"]


def test_normalization_and_native_dedup_preserve_sampling_metadata():
    first, second = product("1", "general"), product("1", "diagnostic", "文创 缺点")
    second["source_version"] = 1
    output = bundle(products=[first, second])
    c._deduplicate(output)
    assert len(output["products"]) == 1
    assert output["products"][0]["sampling_stream"] == "mixed"
    assert set(output["products"][0]["sampling_streams"]) == {"general", "diagnostic"}
    imported = c._normalize({"id": "old", "text": "历史评论"}, "comment", "文创", BRIEF,
                            {"source_id": "old-import", "historical": True}, 0)
    assert "sampling_stream" not in imported
    assert sampling.classify_stream(imported) == "unspecified"


def test_live_append_never_reimports_existing_or_local_exports(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("a sampling append must not import historical files")

    for name in ("_collect_existing", "_local_export_inputs", "_import_inputs"):
        monkeypatch.setattr(c, name, forbidden)
    monkeypatch.setattr(c, "_collect_live", lambda *args, **kwargs: None)
    monkeypatch.setattr(c, "_screen_videos", lambda *args, **kwargs: None)
    monkeypatch.setattr(c, "_collect_imported_video_comments", lambda *args, **kwargs: None)
    output = c.collect_bundle("文创", BRIEF, 1, tmp_path, mode="live", settings={**POLICY,
        "sampling_live_append": True, "include_existing": True, "input_paths": ["should-not-read.csv"]})
    assert output["counts"] == {"products": 0, "comments": 0, "videos": 0}
    assert (tmp_path / "collection_wave1.json").is_file()


@pytest.mark.parametrize("enabled", [False, True])
def test_retry_respects_task_ecommerce_setting_with_adaptive_policy(monkeypatch, tmp_path, enabled):
    calls = []
    reviews = []
    monkeypatch.setattr(c, "_collect_live", lambda output, category, brief, selected, settings, *args: calls.append(settings))
    monkeypatch.setattr(c, "_collect_ecommerce_comments", lambda *args, **kwargs: reviews.append(args[3]))
    c.retry_sources(bundle(category="文创"), "文创", BRIEF, 1, tmp_path, platforms=["jd"], retry_id="adaptive-test",
                    settings={**POLICY, "collect_ecommerce_reviews": enabled})
    assert calls[0]["collect_ecommerce_reviews"] is enabled
    assert len(reviews) == int(enabled)
    if enabled:
        assert reviews[0]["_reuse_content_reviews"] is True
    assert calls[0]["include_existing"] is False and calls[0]["input_paths"] == []


def test_explicit_ecommerce_batch_target_records_remaining_parents(monkeypatch):
    configure(monkeypatch, "jd", "ecommerce")
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: fake_comments(request))
    output = bundle(products=[product(str(i), "general") for i in range(1, 5)])
    c._collect_ecommerce_comments(output, "文创", BRIEF, {**POLICY, "platforms": ["jd"], "target_comments_per_platform": 2})
    source = output["sources"][-1]
    assert source["attempted_parent_ids"] == ["1", "2"]
    assert source["pending_parent_ids"] == ["3", "4"]
    assert source["sampling_plan_status"] == "partial"


def test_social_platform_target_is_distributed_and_hard_capped_if_worker_overshoots(monkeypatch):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        if request["action"] == "search":
            return {"status": "success", "items": [{"id": f"v-{index}", "title": "相关内容"} for index in range(4)]}
        parent_id = request["items"][0]["id"]
        return {"status": "success", "comments": [{"id": f"{parent_id}-c-{index}", "video_id": parent_id,
            "text": f"有效评论{index}"} for index in range(100)], "item_states": []}

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle()
    c._collect_live(output, "文创", {"keywords": ["文创"]}, None, {
        "use_llm": False, "video_fallback": "caption", "platforms": ["douyin"],
        "max_keywords": 1, "items_per_keyword": 10, "comments_per_item": 100,
        "target_comments_per_platform": 10,
    })

    comment_calls = [call for call in calls if call["action"] == "comments"]
    source = output["sources"][-1]
    assert [call["limit"] for call in comment_calls] == [3, 3, 2, 2]
    assert len(output["comments"]) == source["actual_comment_count"] == 10
    assert source["requested_comment_target"] == 10
    assert source["target_shortfall_count"] == 0
    assert source["eligible_parent_count"] == source["attempted_parent_count"] == 4
    assert source["parents_with_comments_count"] == 4
    assert source["oversampled_comments_discarded"] == 390


def test_ecommerce_target_is_distributed_and_hard_capped_if_worker_overshoots(monkeypatch):
    configure(monkeypatch, "jd", "ecommerce")
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        product_id = request["items"][0]["id"]
        return {"status": "success", "comments": [{"id": f"{product_id}-c-{index}", "product_id": product_id,
            "text": f"有效评价{index}"} for index in range(100)], "item_states": []}

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle(products=[product(str(index)) for index in range(1, 5)])
    c._collect_ecommerce_comments(output, "文创", BRIEF, {
        **POLICY, "platforms": ["jd"], "comments_per_item": 100,
        "target_comments_per_platform": 10,
    })

    source = output["sources"][-1]
    assert [call["limit"] for call in calls] == [3, 3, 2, 2]
    assert len(output["comments"]) == source["actual_comment_count"] == 10
    assert source["requested_comment_target"] == 10
    assert source["target_shortfall_count"] == 0
    assert source["eligible_parent_count"] == source["attempted_parent_count"] == 4
    assert source["parents_with_comments_count"] == 4
    assert source["oversampled_comments_discarded"] == 390


def test_partial_ecommerce_batch_is_not_erased_by_later_success(monkeypatch):
    configure(monkeypatch, "jd", "ecommerce")

    def worker(request, timeout):
        result = fake_comments(request)
        if request["items"][0]["id"] == "1":
            result["status"] = "partial"
        return result

    monkeypatch.setattr(c, "_worker_request", worker)
    output = bundle(products=[product(str(i), "general") for i in range(1, 5)])
    c._collect_ecommerce_comments(output, "文创", BRIEF, {**POLICY, "platforms": ["jd"]})
    source = output["sources"][-1]
    assert source["status"] == source["sampling_plan_status"] == "partial"
    assert [state["status"] for state in source["comment_batch_states"]] == ["partial", "success"]


def test_imported_parent_keeps_unknown_stream_and_explicit_adapter_cap(monkeypatch):
    configure(monkeypatch)
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(request) or fake_comments(request))
    imported = c._normalize({"id": "old-video", "summary": "历史发布文案", "platform": "douyin"}, "video", "文创", BRIEF,
                            {"source_id": "old-import", "historical": True}, 0)
    output = bundle(videos=[imported])
    c._collect_imported_video_comments(output, [imported], "文创", BRIEF, {**POLICY, "comments_per_item": 200})
    assert calls[0]["limit"] == 100
    source = output["sources"][0]
    assert source["requested_comment_checkpoint"] == 200 and source["effective_comment_checkpoint"] == 100
    assert source["search_page_scope"] == "imported_parent_search_scope_unknown"
    assert sampling.classify_stream(output["comments"][0], output["sources"]) == "unspecified"


@pytest.mark.parametrize("adaptive,explicit,expected", [
    (False, None, 5), (True, None, 30), (True, 1, 1), (True, 40, 40),
])
def test_search_object_default_and_explicit_breadth_limit(monkeypatch, adaptive, explicit, expected):
    configure(monkeypatch)
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(request) or
                        {"status": "empty", "items": []})
    settings = {**(POLICY if adaptive else {}), "platforms": ["douyin"]}
    if explicit is not None:
        settings["items_per_keyword"] = explicit
    if adaptive:
        settings["sampling_entries"] = [{"keyword": "文创 使用", "intent": "usage_context", "sampling_stream": "general"}]
    c._collect_live(bundle(), "文创", {"keywords": ["文创"]}, None, settings)
    assert len(calls) == 1
    assert calls[0]["limit"] == expected


def test_collector_uses_planned_object_checkpoint_without_hardcoded_default(monkeypatch):
    configure(monkeypatch)
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(request) or
                        {"status": "empty", "items": []})
    original = c._collector_sampling_plan

    def plan_with_different_checkpoint(*args, **kwargs):
        plan = original(*args, **kwargs)
        plan["item_checkpoint"] = 27
        return plan

    monkeypatch.setattr(c, "_collector_sampling_plan", plan_with_different_checkpoint)
    settings = {**POLICY, "platforms": ["douyin"], "sampling_entries": [
        {"keyword": "文创 使用", "intent": "usage_context", "sampling_stream": "general"}]}
    c._collect_live(bundle(), "文创", BRIEF, None, settings)
    assert len(calls) == 1 and calls[0]["limit"] == 27


def test_explicit_append_plan_does_not_retain_generated_keyword_coverage():
    plan = c._collector_sampling_plan("文创", BRIEF, None, {**POLICY, "sampling_entries": [
        {"keyword": "文创 新词", "intent": "usage_context", "sampling_stream": "general"}]})
    assert len(plan["entries"]) == 1 and plan["pending_entries"] == []
    assert plan["keyword_checkpoint"] is None
    assert plan["query_selection_strategy"] == "explicit_append_order"
    assert plan["keyword_coverage"]["planned_entry_count"] == 1
    assert plan["keyword_coverage"]["active_distinct_keyword_count"] == 1
    assert plan["keyword_coverage"]["active_intent_counts"] == {"usage_context": 1}
    assert plan["keyword_coverage"]["semantic_distinctiveness_verified"] is False


def test_parent_interleave_balances_strata_and_keywords_without_relabeling():
    def row(identifier, keyword, stream="general"):
        return {"id": identifier, "platform": "douyin", "keyword": keyword,
                "query_intent": "diagnostic" if stream == "diagnostic" else "usage_context",
                "sampling_stream": stream, "query_provenance": [{"keyword": keyword, "sampling_stream": stream}]}

    rows = [row("a1", "a"), row("a2", "a"), row("b1", "b"), row("b2", "b"),
            row("d1", "d", "diagnostic"), row("d2", "d", "diagnostic")]
    original = copy.deepcopy(rows)
    result = c._sampling_interleave_parents(c._sampling_unique_parents(rows))
    assert [item["id"] for item in result] == ["a1", "d1", "b1", "a2", "d2", "b2"]
    assert len({id(item) for item in result}) == len(rows)
    assert rows == original


@pytest.mark.parametrize("mixed_intents", [False, True])
def test_live_comment_budget_covers_distinct_keywords_before_deepening(monkeypatch, mixed_intents):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        if request["action"] == "search":
            keyword = request["keywords"][0]
            return {"status": "success", "items": [{"id": f"{keyword}-{index}", "title": "相关内容"} for index in range(3)]}
        return fake_comments(request)

    monkeypatch.setattr(c, "_worker_request", worker)
    keywords = ["文创a", "文创b", "文创c"] + (["文创x"] if mixed_intents else [])
    entries = [{"keyword": keyword,
                "intent": "usage_context" if keyword == "文创x" or not mixed_intents else "existing_keyword",
                "sampling_stream": "general"} for keyword in keywords]
    output = bundle()
    c._collect_live(output, "文创", BRIEF, None, {**POLICY, "platforms": ["douyin"],
        "sampling_entries": entries, "target_comments_per_platform": len(keywords)})
    comment_calls = [call for call in calls if call["action"] == "comments"]
    expected = ["文创a-0", "文创x-0", "文创b-0", "文创c-0"] if mixed_intents else ["文创a-0", "文创b-0", "文创c-0"]
    assert [call["items"][0]["id"] for call in comment_calls] == expected
    assert all(call["limit"] == 1 for call in comment_calls)
    assert len(output["sources"][-1]["pending_parent_ids"]) == len(keywords) * 2


def test_ecommerce_budget_interleaves_keywords_after_native_dedup(monkeypatch):
    configure(monkeypatch, "jd", "ecommerce")
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(copy.deepcopy(request)) or fake_comments(request))
    parents = [product("1", "general", "词a"), product("2", "general", "词a"),
               product("3", "general", "词b"), product("4", "general", "词b")]
    output = bundle(products=parents)
    c._collect_ecommerce_comments(output, "文创", BRIEF, {**POLICY, "platforms": ["jd"], "target_comments_per_platform": 2})
    assert [call["items"][0]["id"] for call in calls] == ["1", "3"]
    assert output["sources"][-1]["pending_parent_ids"] == ["2", "4"]


def imported_parent(identifier, keyword="文创"):
    return c._normalize({"id": identifier, "summary": "发布文案", "platform": "douyin",
        "keyword": keyword, "query_intent": "usage_context", "sampling_stream": "general"},
        "video", "文创", BRIEF, {"source_id": "import", "historical": True}, 0)


@pytest.mark.parametrize("adaptive", [False, True])
def test_reviewed_resume_never_requests_a_disabled_platform(monkeypatch, adaptive):
    douyin = configure(monkeypatch)
    xiaohongshu = {**douyin, "id": "xiaohongshu"}
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [douyin, xiaohongshu]})
    calls = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: calls.append(copy.deepcopy(request)) or fake_comments(request))
    parents = [imported_parent("allowed"), {**imported_parent("disabled"), "platform": "xiaohongshu"}]
    output = bundle(videos=parents)
    c._collect_imported_video_comments(output, parents, "文创", BRIEF,
        {**(POLICY if adaptive else {}), "platforms": ["douyin"]})
    assert [call["platform"]["id"] for call in calls] == ["douyin"]
    assert all(item["id"] == "allowed" for call in calls for item in call["items"])
    assert {source["platform"] for source in output["sources"]} == {"douyin"}


def test_reviewed_resume_uses_two_parent_batches_and_retains_pending(monkeypatch):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        return {"status": "success" if len(calls) == 1 else "blocked", "comments": [], "item_states": []}

    monkeypatch.setattr(c, "_worker_request", worker)
    parents = [imported_parent(f"a{index}", "词a") for index in range(3)] + [imported_parent(f"b{index}", "词b") for index in range(2)]
    output = bundle(videos=parents)
    c._collect_imported_video_comments(output, parents, "文创", BRIEF, {**POLICY, "platforms": ["douyin"]})
    assert [[item["id"] for item in call["items"]] for call in calls] == [["a0", "b0"], ["a1", "b1"]]
    source = output["sources"][-1]
    assert source["attempted_parent_ids"] == ["a0", "b0", "a1", "b1"]
    assert source["pending_parent_ids"] == ["a2"]
    assert [state["status"] for state in source["comment_batch_states"]] == ["success", "blocked"]
    assert source["sampling_plan_status"] == "partial"


@pytest.mark.parametrize("has_comments", [False, True])
def test_reviewed_resume_preserves_partial_batch_after_later_success(monkeypatch, has_comments):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(request)
        return {**fake_comments(request), "comments": fake_comments(request)["comments"] if has_comments else [],
                "status": "partial" if len(calls) == 1 else "success"}

    monkeypatch.setattr(c, "_worker_request", worker)
    parents = [imported_parent(str(index)) for index in range(4)]
    output = bundle(videos=parents)
    c._collect_imported_video_comments(output, parents, "文创", BRIEF, POLICY)
    assert len(calls) == 2
    source = output["sources"][-1]
    assert source["status"] == source["sampling_plan_status"] == "partial"
    assert source["pending_parent_ids"] == []


def test_reviewed_resume_distributes_and_enforces_explicit_target(monkeypatch):
    configure(monkeypatch)
    calls = []

    def worker(request, timeout):
        calls.append(copy.deepcopy(request))
        parent_id = request["items"][0]["id"]
        return {"status": "success", "comments": [{"id": f"{parent_id}-{index}", "product_id": parent_id,
            "text": "使用反馈"} for index in range(100)]}

    monkeypatch.setattr(c, "_worker_request", worker)
    parents = [imported_parent(str(index)) for index in range(4)]
    output = bundle(videos=parents)
    c._collect_imported_video_comments(output, parents, "文创", BRIEF, {**POLICY, "target_comments_per_platform": 10})
    assert [call["limit"] for call in calls] == [3, 3, 2, 2]
    assert len(output["comments"]) == 10
    source = output["sources"][-1]
    assert source["attempted_parent_count"] == 4 and source["pending_parent_ids"] == []
    assert source["oversampled_comments_discarded"] == 390


def test_api_breadth_limits_apply_only_to_adaptive_policy():
    from mvp.pipeline import api
    adaptive = api._check_settings({"max_keywords": 24, "items_per_keyword": 40})
    assert adaptive["sampling_policy"] == sampling.POLICY_VERSION
    assert adaptive["max_keywords"] == 24 and adaptive["items_per_keyword"] == 40
    assert api._check_settings({"max_keywords": 100})["max_keywords"] == 100
    for settings in ({"max_keywords": 101}, {"items_per_keyword": 41}, {"items_per_keyword": True},
                     {"analysis_provider": "legacy", "max_keywords": 7},
                     {"analysis_provider": "legacy", "items_per_keyword": 21},
                     {"sampling_policy": None, "items_per_keyword": 21}):
        with pytest.raises(ValueError):
            api._check_settings(settings)
