"""Append batches preserve observations; all acquisition is replaced by fakes."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import collectors, sampling_append as app
from mvp.pipeline.sampling import POLICY_VERSION


def settings(**changes):
    return {"sampling_policy": POLICY_VERSION, "platforms": ["jd", "douyin", "bilibili", "xiaohongshu"], "use_llm": False, "video_fallback": "caption", "collect_ecommerce_reviews": True, **changes}


def state(**changes):
    return {"settings": settings(), "mode": "live", "synthetic": False, "category_scope": {"status": "confirmed"}, "status": "waiting_selection", "results": {}, "selected": None, "stages": [{"key": "collection_wave2", "status": "pending"}], **changes}


def bundle(**changes):
    return {"category": "文创", "mode": "live", "synthetic": False, "products": [], "comments": [], "videos": [], "sources": [], "survey": {"responses": 77}, "limitations": [], **changes}


def comment(platform="douyin", parent="v1", native="c1", evidence="e1", text="好看", **changes):
    return {"id": "position-0", "platform": platform, "product_id": parent, "native_comment_id": native, "evidence_id": evidence, "source_id": "s-" + evidence, "original_text": text, "text": text, "raw": {}, **changes}


def request(**changes):
    return {"id": "request-1", "wave": 1, "platforms": ["douyin", "jd"], "comments_per_item": 50, "keywords": None, **changes}


@pytest.mark.parametrize("changes,message", [
    ({"settings": settings(sampling_policy="legacy")}, "新版"),
    ({"mode": "existing"}, "真实"), ({"synthetic": True}, "真实"),
    ({"category_scope": {"status": "pending"}}, "确认"),
    ({"status": "running"}, "执行"), ({"status": "completed"}, "已结束"),
    ({"status": "completed_with_gaps"}, "已结束"), ({"status": "cancelled"}, "已结束"),
    ({"source_retry_request": {"id": "r"}}, "未完成"),
    ({"comment_retry_request": {"id": "r"}}, "未完成"),
    ({"sampling_append_request": {"id": "r"}}, "未完成"),
    ({"selected": "书签"}, "第二波"),
    ({"results": {"wave2": {}}}, "第二波"),
    ({"results": {"evidence_wave2": {}}}, "第二波"),
    ({"collection_progress": {"wave2": {"douyin": {"phase": "searching"}}}}, "第二波"),
    ({"stages": [{"key": "collection_wave2", "status": "completed"}]}, "第二波"),
    ({"stages": [{"key": "collection_wave2", "status": "pending", "started_at": "2026-01-01"}]}, "第二波"),
])
def test_validate_rejects_inconsistent_task(changes, message):
    with pytest.raises(ValueError, match=message):
        app.validate_request(state(**changes), 1, ["douyin"], 50)


@pytest.mark.parametrize("dispatch", [{"status": status} for status in ("pending", "queued", "running", "active", "unknown")] + [{"status": "completed", "requires_reconciliation": True}])
def test_validate_rejects_active_or_uncertain_dispatch(dispatch):
    with pytest.raises(ValueError, match="调度"):
        app.validate_request(state(agent_dispatch=dispatch), 1, ["douyin"], 50)


@pytest.mark.parametrize("wave,platforms,checkpoint,keywords,message", [
    (True, ["douyin"], 50, None, "波次"), (3, ["douyin"], 50, None, "波次"),
    (1, [], 50, None, "平台"), (1, "douyin", 50, None, "平台"),
    (1, ["invalid"], 50, None, "平台"), (1, ["tmall"], 50, None, "未在"),
    (1, ["douyin"], True, None, "整数"), (1, ["douyin"], 0, None, "整数"),
    (1, ["douyin"], 5001, None, "整数"), (1, ["douyin"], 20.0, None, "整数"),
    (1, ["douyin"], 50, [], "关键词"), (1, ["douyin"], 50, "书签", "关键词"),
    (1, ["douyin"], 50, [" "], "关键词"), (1, ["douyin"], 50, [2], "关键词"),
    (1, ["douyin"], 50, ["词"] * 101, "100"), (1, ["douyin"], 50, ["词" * 151], "150"),
    (2, ["douyin"], 50, None, "选定"),
])
def test_validate_rejects_request(wave, platforms, checkpoint, keywords, message):
    with pytest.raises(ValueError, match=message):
        app.validate_request(state(), wave, platforms, checkpoint, keywords)


def test_validate_normalizes_without_mutating_original():
    original = state(selected="书签")
    snapshot = deepcopy(original)
    value = app.validate_request(original, 2, ["jd", "douyin", "jd"], 5000, [" 书签  ", "送礼", "书签"])
    assert value == {"wave": 2, "platforms": ["douyin", "jd"], "comments_per_item": 5000, "keywords": ["书签", "送礼"]}
    assert original == snapshot


@pytest.mark.parametrize("value", [True, 0, 41, 20.0, "30"])
def test_validate_rejects_invalid_items_per_keyword(value):
    with pytest.raises(ValueError, match="每关键词商品数"):
        app.validate_request(state(), 1, ["jd"], 50, ["文创 书签"], value)


def append(monkeypatch, tmp_path, existing, fresh, *, req=None, opts=None):
    calls = []
    def fake(*args, **kwargs):
        calls.append((args, kwargs))
        return fresh
    monkeypatch.setattr(collectors, "collect_bundle", fake)
    result = app.append_bundle(existing, "文创", {"keywords": ["旧词"]}, 1, tmp_path, request=req or request(), settings=opts or settings())
    return result, calls


def test_append_is_live_only_exact_keywords_and_preserves_inputs(monkeypatch, tmp_path):
    old = bundle(comments=[comment(platform="xiaohongshu", evidence="old")], custom={"keep": True}, sampling_plan={"entries": [{"keyword": "书签", "sampling_stream": "general"}]})
    fresh = bundle(comments=[comment()], survey={"responses": 999})
    opts = settings(include_existing=True, input_paths=["secret.csv"], max_keywords=1, diagnostic_keywords=["书签 差评"])
    originals = deepcopy((old, fresh, opts))
    result, calls = append(monkeypatch, tmp_path, old, fresh,
                           req=request(keywords=["书签", "书签 差评"], items_per_keyword=32), opts=opts)
    args, kwargs = calls[0]
    config = kwargs["settings"]
    assert kwargs["mode"] == "live"
    assert config["sampling_live_append"] is True and config["include_existing"] is False and config["input_paths"] == []
    assert config["platforms"] == ["douyin", "jd"] and config["comments_per_item"] == 50
    assert config["items_per_keyword"] == 32
    assert config["sampling_entries"] == [{"keyword": "书签", "intent": "existing_keyword", "sampling_stream": "general"}, {"keyword": "书签 差评", "intent": "diagnostic", "sampling_stream": "diagnostic"}]
    assert "max_keywords" not in config and config["collect_ecommerce_reviews"] is True
    assert result["survey"] == {"responses": 77} and result["custom"] == {"keep": True}
    assert result["comments"][0] == old["comments"][0]
    assert result["sampling_append_history"][0]["items_per_keyword"] == 32
    assert (old, fresh, opts) == originals
    assert (tmp_path / "sampling_append_collection.json").is_file()
    assert Path(args[3]).name == "request-1"


def test_native_comments_merge_but_distinct_short_comments_and_unknown_ids_survive(monkeypatch, tmp_path):
    old = bundle(comments=[comment(), comment(native=None, evidence="u1"), comment(platform="jd", parent="sku1", evidence="jd-old")])
    fresh = bundle(comments=[comment(evidence="e2", text="改了这句"), comment(native="c2", evidence="c2"), comment(parent="v2", evidence="v2"), comment(native=None, evidence="u2"), comment(platform="jd", parent="sku1", evidence="jd-new")])
    result, _ = append(monkeypatch, tmp_path, old, fresh)
    assert len(result["comments"]) == 6
    merged = result["comments"][0]
    assert merged["text"] == "好看" and merged["sampling_append_text_changed"] is True
    assert merged["evidence_refs"] == ["e1", "e2"]
    assert merged["observations"][1]["original_text"] == "改了这句"
    assert result["comments"][-1]["sampling_append_identity_status"] == "unknown"
    assert sum(r["platform"] == "jd" for r in result["comments"]) == 1
    history = result["sampling_append_history"][-1]
    assert history["acquired_counts"]["comments"] == 5
    assert history["new_counts"]["comments"] == 3
    assert history["merged_native_duplicates"]["comments"] == 2
    assert history["unknown_identity_counts"]["comments"] == 1
    assert not result.get("archived_ecommerce_comments")


@pytest.mark.parametrize("native,parent,raw", [(None, "v1", {"id": "same", "cid": "same"}), ("c1", None, {}), ("unknown", "v1", {}), (True, "v1", {})])
def test_import_positions_unknown_parent_and_generic_ids_are_not_native_keys(monkeypatch, tmp_path, native, parent, raw):
    row = comment(native=native, parent=parent, raw=raw)
    result, _ = append(monkeypatch, tmp_path, bundle(comments=[row]), bundle(comments=[{**row, "evidence_id": "new"}]))
    assert len(result["comments"]) == 2
    assert result["comments"][1]["sampling_append_identity_status"] == "unknown"


def test_changed_sku_measurements_are_preserved_with_time_windows(monkeypatch, tmp_path):
    old_product = {"platform": "jd", "native_product_id": "sku1", "name": "书签", "price": 20, "sales": 100, "sales_window": "30days", "collected_at": "2026-01-01T00:00:00Z", "evidence_id": "p1"}
    products = [{**old_product, "price": 25, "sales": 120, "collected_at": "2026-02-01T00:00:00Z", "evidence_id": "p2"}, {**old_product, "sales_window": "all_time", "evidence_id": "p3"}, {**old_product, "evidence_id": "p4"}]
    result, _ = append(monkeypatch, tmp_path, bundle(products=[old_product]), bundle(products=products))
    assert len(result["products"]) == 3
    assert result["products"][0]["price"] == 20 and result["products"][0]["sales"] == 100
    assert result["products"][1]["price"] == 25 and result["products"][1]["sales"] == 120
    assert result["products"][2]["sales_window"] == "all_time"
    assert result["products"][0]["evidence_refs"] == ["p1", "p4"]


def test_products_without_known_timestamp_or_native_sku_are_retained(monkeypatch, tmp_path):
    products = [{"id": "import-0", "platform": "jd", "price": 20, "collected_at": "2026-01-01"}, {"native_product_id": "sku1", "platform": "jd", "price": 20}]
    result, _ = append(monkeypatch, tmp_path, bundle(products=products), bundle(products=products))
    assert len(result["products"]) == 4


@pytest.mark.parametrize("old_stream", ["general", None])
def test_cross_stream_or_unknown_duplicate_cannot_become_general_denominator(monkeypatch, tmp_path, old_stream):
    old = comment(**({"sampling_stream": old_stream} if old_stream else {}))
    new = comment(evidence="new", sampling_stream="diagnostic" if old_stream else "general", keyword="差评" if old_stream else "文创")
    result, _ = append(monkeypatch, tmp_path, bundle(comments=[old]), bundle(comments=[new]))
    assert result["comments"][0]["sampling_stream"] == "mixed"
    assert len(result["comments"][0]["query_provenance"]) >= 2
    assert result["comments"][0]["source_refs"] == ["s-e1", "s-new"]


def test_source_only_streams_and_source_id_collision_preserve_both_provenances(monkeypatch, tmp_path):
    old = bundle(comments=[comment(source_id="same")], sources=[{"source_id": "same", "platform": "douyin", "sampling_stream": "general"}])
    new = bundle(comments=[comment(source_id="same", evidence="new")], sources=[{"source_id": "same", "platform": "douyin", "sampling_stream": "diagnostic"}])
    result, _ = append(monkeypatch, tmp_path, old, new)
    assert result["comments"][0]["sampling_stream"] == "mixed"
    assert result["comments"][0]["source_refs"] == ["same", "same:sampling:request-1"]
    assert result["sources"][0] == old["sources"][0]


def test_repeated_request_is_idempotent_and_disclaims_incremental_billing(monkeypatch, tmp_path):
    result, calls = append(monkeypatch, tmp_path, bundle(), bundle(comments=[comment()]))
    before = deepcopy(result)
    repeated = app.append_bundle(result, "文创", {}, 1, tmp_path, request=request(), settings=settings())
    assert len(calls) == 1 and result == before and repeated == result and repeated is not result
    history = result["sampling_append_history"][0]
    assert history["continuation_guaranteed"] is False and history["incremental_billing_guaranteed"] is False
    assert "第一页" in history["continuation_notice"] and history["continuation_notice"] in result["limitations"]


def test_unrequested_fresh_evidence_is_excluded_but_original_is_preserved(monkeypatch, tmp_path):
    old = comment(platform="bilibili")
    result, _ = append(monkeypatch, tmp_path, bundle(comments=[old]), bundle(comments=[comment(platform="bilibili", evidence="new")]))
    assert result["comments"] == [old]
    assert result["sampling_append_history"][0]["excluded_unrequested_counts"]["comments"] == 1


@pytest.mark.parametrize("existing,fresh,req", [
    (bundle(synthetic=True), bundle(), request()),
    (bundle(comments=[comment(synthetic=True)]), bundle(), request()),
    (bundle(), bundle(synthetic=True), request()),
    (bundle(), bundle(comments=[comment(synthetic=True)]), request()),
    (bundle(), bundle(), request(id="../escape")),
    (bundle(), bundle(), request(wave=2)),
])
def test_append_rejects_synthetic_and_inconsistent_inputs(monkeypatch, tmp_path, existing, fresh, req):
    with pytest.raises(ValueError):
        append(monkeypatch, tmp_path, existing, fresh, req=req)


def test_new_video_content_resolves_pending_flag_without_losing_original(monkeypatch, tmp_path):
    old = {"platform": "douyin", "native_content_id": "v1", "is_video": True, "summary": "", "relevance": "pending_content", "evidence_id": "v-old"}
    new = {**old, "summary": "商品发布文案", "summary_origin": "video_caption", "content_basis": "video_caption_text_only", "relevance": "relevant", "relevance_model": "deepseek", "evidence_id": "v-new", "video_caption_source_field": "desc", "video_caption_source_url": "https://www.douyin.com/video/v1", "video_caption_scope": "platform_publication"}
    result, _ = append(monkeypatch, tmp_path, bundle(videos=[old]), bundle(videos=[new]))
    assert len(result["videos"]) == 1 and result["videos"][0]["summary"] == new["summary"]
    assert result["videos"][0]["observations"][0]["summary"] == ""
    assert result["pending_video_ids"] == [] and result["video_screening_pending"] is False
    assert result["video_fallback_required"] is False


def test_real_collect_bundle_append_guard_never_reads_history(monkeypatch, tmp_path):
    def live(output, *args, **kwargs):
        output["comments"] = [comment()]
    monkeypatch.setattr(collectors, "_collect_live", live)
    for name in ("_collect_existing", "_local_export_inputs", "_import_inputs", "retry_sources", "merge_source_retry"):
        monkeypatch.setattr(collectors, name, lambda *a, **kw: pytest.fail("append must not use imports or legacy retry"))
    monkeypatch.setattr(collectors, "_collect_ecommerce_comments", lambda *a, **kw: None)
    monkeypatch.setattr(collectors, "_screen_videos", lambda *a, **kw: None)
    monkeypatch.setattr(collectors, "_collect_imported_video_comments", lambda *a, **kw: None)
    result = app.append_bundle(bundle(), "文创", {}, 1, tmp_path, request=request(keywords=["书签"]), settings=settings())
    assert result["counts"]["comments"] == 1


def test_append_query_stream_uses_recorded_selection_or_targeted_query_only(monkeypatch, tmp_path):
    old = bundle(sampling_plan={"entries": [{"keyword": "已知一般词", "sampling_stream": "general"}, {"keyword": "已知诊断词", "sampling_stream": "diagnostic"}]})
    words = ["已知一般词", "已知诊断词", "书签 差评", "书签 追评", "书签 缺点", "书签 不好用", "书签 有用排序", "新词 未声明"]
    result, calls = append(monkeypatch, tmp_path, old, bundle(), req=request(keywords=words))
    entries = calls[0][1]["settings"]["sampling_entries"]
    assert [entry["sampling_stream"] for entry in entries] == ["general", "diagnostic", "diagnostic", "diagnostic", "diagnostic", "diagnostic", "diagnostic", "unspecified"]
    assert entries[-1]["intent"] == "unspecified"
    assert result["sampling_append_history"][-1]["query_stream_metadata_pending"] == ["新词 未声明"]
    assert any("不进入一般样本分母" in line for line in result["limitations"])
