"""Collector provenance, isolation, gating and schema tests; no network/secret use."""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from mvp import db
from mvp.pipeline import collectors as c


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    old_engine, old_session = db._engine, db._SessionLocal
    monkeypatch.setenv("MVP_DB_URL", "sqlite:///" + str(tmp_path / "project.db"))
    db._engine = db._SessionLocal = None
    db.init_db()
    with db.get_session() as session:
        p1 = db.Project(name="collector-own", is_demo=False)
        p2 = db.Project(name="collector-other", is_demo=False)
        session.add_all([p1, p2]); session.commit()
        ids = p1.id, p2.id
    yield ids
    db._engine.dispose()
    db._engine, db._SessionLocal = old_engine, old_session


def test_existing_keeps_project_scope_and_excludes_simulated_sources(isolated_db, tmp_path):
    own, other = isolated_db
    with db.get_session() as session:
        for project_id, origin, label in ((own, "淘宝", "真实上传"), (other, "淘宝", "别的项目"), (own, "模拟测试数据", "演示")):
            ds = db.MarketDataset(project_id=project_id, data_source=origin, status="ready", file_name="products.csv")
            session.add(ds); session.flush()
            session.add(db.MarketProduct(project_id=project_id, dataset_id=ds.id, product_name=label + "书签", category="文具", price=20, sales_volume=12))
        session.commit()
    bundle = c.collect_bundle("文创", {"categories": ["书签"]}, own, tmp_path / "out")
    assert len(bundle["products"]) == 1
    assert bundle["products"][0]["name"] == "真实上传书签"
    assert bundle["products"][0]["historical"] is True
    assert bundle["products"][0]["sales_window"] == "unspecified"
    assert any(source["status"] == "excluded_synthetic" for source in bundle["sources"])


def test_comments_do_not_use_product_sku_as_comment_identity(isolated_db, tmp_path):
    own, _ = isolated_db
    path = tmp_path / "reviews.csv"
    path.write_text("sku,product_name,review_text\nB1,书签,容易折断\nB1,书签,容易折断\n", encoding="utf-8")
    with db.get_session() as session:
        session.add(db.Dataset(project_id=own, dataset_type="reviews", is_active=True, source="历史评价", file_path=str(path)))
        session.commit()
    bundle = c.collect_bundle("文创", {"categories": ["书签"]}, own, tmp_path / "out")
    assert len(bundle["comments"]) == 2
    assert bundle["comments"][0]["id"] != bundle["comments"][1]["id"]
    assert all(row["original_text"] == "容易折断" for row in bundle["comments"])
    source = next(item for item in bundle["sources"] if item.get("kind") == "comment")
    snapshot = Path(source["input_snapshot_path"])
    assert snapshot.is_relative_to(tmp_path / "out")
    assert snapshot.read_bytes() == path.read_bytes()
    path.write_text("changed", encoding="utf-8")
    assert "容易折断" in snapshot.read_text("utf-8")


def test_product_duplicate_imports_merge_evidence_not_sales(isolated_db, tmp_path):
    own, _ = isolated_db
    path = tmp_path / "products.json"
    path.write_text(json.dumps([{"id": "a", "name": "书签", "price": 10, "sales": "1万+人付款", "url": "https://detail.tmall.com/item.htm?id=123&track=a"},
                                {"id": "b", "name": "书签", "price": 10, "sales": "1万+人付款", "url": "https://detail.tmall.com/item.htm?id=123&track=b"}]), encoding="utf-8")
    bundle = c.collect_bundle("文创", {"categories": ["书签"]}, own, tmp_path / "out", settings={"input_paths": [{"path": str(path), "kind": "product", "platform": "taobao"}]})
    assert len(bundle["products"]) == 1
    row = bundle["products"][0]
    assert row["sales"] == 10000
    assert row["sales_is_lower_bound"] is True
    assert len(row["evidence_refs"]) == 2
    assert bundle["deduplication"]["removed_exact_records"]["products"] == 1


def test_missing_metrics_and_ranges_are_not_invented():
    for value in (None, "", "暂无", "10-20", "10～20", float("nan")):
        assert c._number(value) is None
    assert c._number("5万+人付款") == 50000
    assert c._number("￥12.5") == 12.5


def test_native_comment_identity_and_publication_metadata_survive_normalization():
    source = {"source_id": "public", "platform": "bilibili", "collected_at": "2026-11-10"}
    row = c._normalize({"id": "adapter-row", "rpid": 123456, "text": "容易碎", "ctime": 1700000000},
                       "comment", "文创", {}, source, 1)
    assert row["id"] == "123456"
    assert row["native_comment_id"] == "123456"
    assert row["published_at"] == 1700000000
    assert row["published_at_source_field"] == "ctime"
    ui_row = c._normalize({"id": "ui-visible-row-1", "text": "容易碎"}, "comment", "文创", {}, source, 2)
    assert ui_row["native_comment_id"] is None
    assert ui_row["published_at"] is None
    assert ui_row["published_at_source_field"] is None


def test_repeated_native_comment_is_deduplicable_even_when_adapter_row_ids_change():
    from mvp.pipeline.analysis import clean_comments
    source = {"source_id": "public", "platform": "bilibili"}
    rows = [c._normalize({"id": f"visible-{i}", "comment_id": "C-1", "product_id": "BV-parent", "text": "颜色掉了"},
                         "comment", "文创", {}, source, i) for i in range(2)]
    result = clean_comments(rows, use_llm=False)
    assert sum(row["keep"] for row in result["rows"]) == 1


def test_backtests_are_deterministic_and_never_presented_as_real(tmp_path):
    brief = {"categories": ["中性笔", "笔记本", "书签"]}
    first = c.collect_bundle("文具", brief, 1, tmp_path / "one", mode="backtest")
    second = c.collect_bundle("文具", brief, 1, tmp_path / "two", mode="backtest")
    assert [r["price"] for r in first["products"]] == [r["price"] for r in second["products"]]
    assert all(row["synthetic"] for key in ("products", "comments", "videos") for row in first[key])
    assert first["synthetic"] and not first["video_fallback_required"]
    assert first["counts"]["products"] > 0
    selected = c.collect_bundle("文具", brief, 1, tmp_path / "selected", mode="backtest", selected="中性笔")
    assert {r["category"] for r in selected["products"]} == {"中性笔"}


def test_synthetic_imports_are_rejected_by_real_mode(isolated_db, tmp_path):
    own, _ = isolated_db
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps([{"name": "测试书签", "synthetic": True}]), encoding="utf-8")
    bundle = c.collect_bundle("文创", {}, own, tmp_path / "out", settings={"input_paths": [{"path": str(path), "kind": "product"}]})
    assert bundle["products"] == []
    assert any(s["status"] == "excluded_synthetic" for s in bundle["sources"])
    assert c._boolean("false") is False


def test_blocked_live_sources_are_not_replaced_by_fixtures(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "_worker_request", lambda *args: {"status": "blocked", "message": "requires manual verification"})
    bundle = c.collect_bundle("文创", {"keywords": ["文创"]}, 1, tmp_path / "out", mode="live",
                              settings={"include_existing": False, "platforms": ["taobao", "bilibili"]})
    assert not bundle["products"] and not bundle["videos"] and not bundle["comments"]
    assert {s["status"] for s in bundle["sources"] if not s.get("kind")} == {"blocked"}
    assert all(s["status"] == "input_required" for s in bundle["sources"] if s.get("kind") == "comment")


def test_video_without_native_content_does_not_trigger_comment_fetch(tmp_path, monkeypatch):
    actions = []
    def worker(request, timeout):
        actions.append(request["action"])
        return {"status": "success", "items": [{"id": "BV-test", "title": "文创", "summary": "", "is_video": True, "url": "https://www.bilibili.com/video/BV-test"}]}
    monkeypatch.setattr(c, "_worker_request", worker)
    bundle = c.collect_bundle("文创", {"keywords": ["文创"]}, 1, tmp_path / "out", mode="live", settings={"include_existing": False, "platforms": ["bilibili"]})
    assert actions == ["search"]
    assert bundle["video_fallback_required"] is True
    assert bundle["comments"] == []


def test_only_ai_relevant_videos_get_comments(tmp_path, monkeypatch):
    actions = []
    def worker(request, timeout):
        actions.append(request)
        if request["action"] == "comments":
            return {"status": "success", "comments": [{"id": "R1", "text": "耐用性不好", "product_id": "BV-good"}]}
        return {"status": "success", "items": [{"id": name, "title": name, "summary": "官方摘要", "summary_origin": "bilibili_native_ai_summary", "is_video": True} for name in ("BV-good", "BV-other")]}
    def screen(videos, *args):
        for video in videos:
            video["relevance"] = "relevant" if video["id"] == "BV-good" else "irrelevant"
            video["relevance_model"] = "deepseek-test"
    monkeypatch.setattr(c, "_worker_request", worker)
    monkeypatch.setattr(c, "_screen_videos", screen)
    bundle = c.collect_bundle("文创", {"keywords": ["文创"]}, 1, tmp_path / "out", mode="live", settings={"include_existing": False, "platforms": ["bilibili"]})
    assert [v["id"] for v in actions[1]["items"]] == ["BV-good"]
    assert bundle["comments"][0]["text"] == "耐用性不好"
    assert not bundle["video_fallback_required"]


def test_official_summary_upload_can_replace_unreadable_video_and_resume_comments(tmp_path, monkeypatch):
    path = tmp_path / "summary.json"
    path.write_text(json.dumps([{"id": "BV-test", "title": "文创", "summary": "人工从官方 AI 总结导出", "summary_origin": "bilibili_native_ai_summary", "is_video": True,
                                "url": "https://www.bilibili.com/video/BV-test"}], ensure_ascii=False), encoding="utf-8")
    actions = []
    def worker(request, timeout):
        actions.append(request["action"])
        if request["action"] == "comments":
            return {"status": "success", "comments": [{"id": "R1", "text": "做工差"}]}
        return {"status": "success", "items": [{"id": "BV-test", "title": "文创", "summary": "", "is_video": True}]}
    monkeypatch.setattr(c, "_worker_request", worker)
    monkeypatch.setattr(c, "_screen_videos", lambda videos, *args: [v.update(relevance="relevant", relevance_model="deepseek-test") for v in videos if v.get("summary")])
    bundle = c.collect_bundle("文创", {"keywords": ["文创"]}, 1, tmp_path / "out", mode="live",
                              settings={"include_existing": False, "platforms": ["bilibili"], "input_paths": [{"path": str(path), "kind": "video", "platform": "bilibili"}]})
    assert not bundle["video_fallback_required"]
    assert actions == ["search", "comments"]
    assert len(bundle["videos"]) == 1 and len(bundle["videos"][0]["evidence_refs"]) == 2
    assert len(bundle["comments"]) == 1


def test_unconfigured_ai_keeps_relevance_pending(monkeypatch):
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": False})
    videos = [{"id": "a", "evidence_id": "v-a", "title": "文创", "summary": "摘要", "content_basis": "platform_native_summary_basis_unverified"}]
    c._screen_videos(videos, "文创", None, True)
    assert videos[0]["relevance"] == "pending_ai_screening"


@pytest.mark.parametrize("basis,origin,reason,conflict", [
    ("platform_text_post", "source_text_not_video_summary", "官方总结提到了文创", True),
    ("video_caption_text_only", "video_caption", "发布文案提到了文创", False),
    ("platform_native_summary_basis_unverified", "douyin_native_ai_summary", "官方总结提到了文创", False),
])
def test_relevance_keeps_actual_basis_and_flags_model_reason_conflict(monkeypatch, basis, origin, reason, conflict):
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": True, "provider": "deepseek", "model": "deepseek-test"})
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: {"videos": [{"id": "v-a", "relevant": True, "reason": reason}]})
    video = {"id": "a", "evidence_id": "v-a", "title": "文创", "summary": "文创使用体验", "content_basis": basis, "summary_origin": origin}
    c._screen_videos([video], "文创", None, True)
    assert video["relevance"] == "relevant"
    assert video["relevance_basis"] == basis
    assert video["summary_origin"] == origin
    assert video["relevance_reason"] == reason
    assert video["relevance_reason_basis_conflict"] is conflict


def test_capability_does_not_claim_candidate_is_live_verified():
    result = c.get_capabilities()
    assert len(result["platforms"]) >= 9
    assert all("source_downloaded" in p and "runtime_ready" in p and "live_test" in p for p in result["platforms"])
    assert next(p for p in result["platforms"] if p["id"] == "kuaishou")["adapter_status"] == "export_import_only"


def test_requires_valid_mode_and_explicit_project(tmp_path):
    with pytest.raises(ValueError):
        c.collect_bundle("文创", {}, None, tmp_path, mode="existing")
    with pytest.raises(ValueError):
        c.collect_bundle("文创", {}, 1, tmp_path, mode="pretend_live")


def test_session_paths_are_local_only_and_not_taken_from_request(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(c, "ROOT", tmp_path)
    directory = tmp_path / ".local"
    directory.mkdir()
    (directory / "collector_sessions.json").write_text(json.dumps({"platforms": {"douyin": {"browser_ready": True, "port": 9231, "cookies_path": "../outside.json"}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="inside the workspace"):
        c._session_options("douyin")
    (directory / "collector_sessions.json").write_text(json.dumps({"platforms": {"douyin": {"browser_ready": True, "port": 9231, "profile_dir": ".local/profiles/dy"}}}), encoding="utf-8")
    options = c._session_options("douyin")
    assert options["port"] == 9231
    assert options["profile_dir"] == str((tmp_path / ".local/profiles/dy").resolve())


def test_local_mediacrawler_exports_have_correct_ids_and_no_invented_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(c, "ROOT", tmp_path)
    local = tmp_path / ".local"
    local.mkdir()
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "search_comments.jsonl").write_text(json.dumps({"comment_id": "C1", "aweme_id": "123", "content": "颜色容易掉", "like_count": 3}) + "\n", encoding="utf-8")
    (exports / "search_contents.jsonl").write_text(json.dumps({"aweme_id": "123", "title": "书签使用", "desc": "标题描述不等于视频内容"}) + "\n", encoding="utf-8")
    (local / "collector_sessions.json").write_text(json.dumps({"platforms": {"douyin": {"exports": [{"path": "exports", "adapter": "MediaCrawler", "project_id": 2, "category": "文创"}]}}}), encoding="utf-8")
    bundle = {"sources": []}
    inputs = c._local_export_inputs(bundle, 2, "文创")
    assert {i["kind"] for i in inputs} == {"video", "comment"}
    comment = c._adapt_external_row({"comment_id": "C1", "aweme_id": "123", "content": "颜色容易掉"}, "MediaCrawler", "douyin", "comment")
    assert comment["id"] == "C1" and comment["product_id"] == "123"
    video = c._adapt_external_row({"aweme_id": "123", "title": "书签使用", "desc": "标题描述不等于视频内容"}, "MediaCrawler", "douyin", "video")
    assert video["summary"] == "" and video["is_video"]
    assert video["source_url"] == "https://www.douyin.com/video/123"


def test_taobao_and_jd_export_mapping_preserves_original_fields():
    taobao = c._adapt_external_row({"初次评价": "容易断", "追评内容": "已退货"}, "taobao-review-playwright", "taobao", "comment")
    normalized = c._normalize(taobao, "comment", "文具", {}, {"source_id": "tb", "platform": "taobao"}, 2)
    assert normalized["original_text"] == "容易断" and normalized["follow_up_text"] == "已退货"
    jd = c._adapt_external_row({"comment_id": "J1", "content": "墨水漏了", "source": {"sku": "99"}, "main_collection": {"status": "provisional"}}, "jingdong-scraper", "jd", "comment")
    assert jd["id"] == "J1" and jd["product_id"] == "99"
    assert jd["source_url"] == "https://item.jd.com/99.html"
    assert jd["provenance_quality"] == "provisional"


def test_ecommerce_readers_require_manual_session_before_reading_pages():
    assert c._ecommerce_comments_worker({"items": []}, "taobao", {"comment_adapter": "taobao-review-playwright"})["status"] == "action_required"
    assert c._ecommerce_comments_worker({"items": []}, "douyin", {"comment_adapter": "douyin-mall-comments", "browser_ready": False})["status"] == "action_required"


def test_error_codes_retained_without_raw_error_or_secrets():
    result = c._safe_error(RuntimeError("Bilibili API returned code -403: credential SHOULD_NOT_APPEAR"))
    assert result["platform_error_code"] == -403
    assert "SHOULD_NOT_APPEAR" not in json.dumps(result)


def test_configured_exports_cannot_cross_projects_or_categories(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(c, "ROOT", tmp_path)
    local = tmp_path / ".local"; local.mkdir()
    path = tmp_path / "comments.jsonl"; path.write_text('{"content":"书签容易断"}\n', encoding="utf-8")
    exports = [{"path": "comments.jsonl", "project_id": 2, "category": "文创"}, {"path": "comments.jsonl"}]
    (local / "collector_sessions.json").write_text(json.dumps({"platforms": {"douyin": {"exports": exports}}}), encoding="utf-8")
    bundle = {"sources": []}
    assert c._local_export_inputs(bundle, 3, "文创") == []
    assert c._local_export_inputs(bundle, 2, "文具") == []
    matching = c._local_export_inputs(bundle, 2, "文创")
    assert len(matching) == 1
    assert all(s["status"] == "excluded_scope" for s in bundle["sources"])


def test_imports_filter_wrong_category_and_selected_without_default_inference(isolated_db, tmp_path):
    own, _ = isolated_db
    path = tmp_path / "products.json"
    path.write_text(json.dumps([{"name": "书签", "category": "文具"}, {"name": "帆布袋", "category": "箱包"},
                                {"name": "电钻", "category": "工具"}, {"name": "未知商品"}], ensure_ascii=False), encoding="utf-8")
    settings = {"input_paths": [{"path": str(path), "kind": "product"}]}
    bundle = c.collect_bundle("文创", {"categories": ["书签", "帆布包"]}, own, tmp_path / "out", settings=settings)
    assert {p["name"] for p in bundle["products"]} == {"书签", "帆布袋"}
    assert bundle["sources"][-1]["excluded_scope_count"] == 2
    selected = c.collect_bundle("文创", {"categories": ["书签", "帆布包"]}, own, tmp_path / "selected", selected="帆布包", settings=settings)
    assert {p["name"] for p in selected["products"]} == {"帆布袋"}
    assert selected["sources"][-1]["excluded_scope_count"] == 3


def test_checkpoint_stops_before_next_keyword_or_platform(monkeypatch):
    requests = []
    class Cancelled(RuntimeError):
        pass
    def worker(request, timeout):
        requests.append(request)
        return {"status": "empty", "items": []}
    def checkpoint():
        if requests:
            raise Cancelled("cancelled")
    monkeypatch.setattr(c, "_worker_request", worker)
    with pytest.raises(Cancelled):
        c._collect_live({"sources": [], "products": [], "comments": [], "videos": [], "limitations": []}, "文创", {"keywords": ["书签", "帆布包"]}, None,
                        {"platforms": ["taobao", "bilibili"]}, checkpoint)
    assert len(requests) == 1
    assert requests[0]["keywords"] == ["书签"]
    assert "checkpoint" not in requests[0]


def test_checkpoint_cancellation_is_not_swallowed_by_ai_or_import_errors(tmp_path, monkeypatch):
    class Cancelled(RuntimeError):
        pass
    def checkpoint():
        raise Cancelled("cancelled")
    with pytest.raises(Cancelled):
        c._screen_videos([{"summary": "摘要"}], "文创", None, True, checkpoint)
    reads = []
    monkeypatch.setattr(c, "_read_rows", lambda path: reads.append(path))
    with pytest.raises(Cancelled):
        c._import_inputs({"sources": []}, [{"path": str(tmp_path / "file.json"), "kind": "comment"}], "文创", {}, "existing", checkpoint=checkpoint)
    assert reads == []


def test_collect_bundle_checks_cancellation_before_any_work(tmp_path, monkeypatch):
    class Cancelled(RuntimeError):
        pass
    monkeypatch.setattr(c, "_collect_backtest", lambda *args: pytest.fail("must not start"))
    def checkpoint():
        raise Cancelled("cancelled")
    with pytest.raises(Cancelled):
        c.collect_bundle("文创", {}, 1, tmp_path, mode="backtest", checkpoint=checkpoint)


def test_display_views_do_not_become_sales_and_explicit_views_are_preserved():
    source = {"source_id": "live", "platform": "taobao"}
    viewed = c._normalize({"id": "1", "title": "书签", "sales": "9人看过"}, "product", "文创", {}, source, 1)
    assert viewed["sales"] is None and viewed["views"] == 9
    assert viewed["sales_raw"] == "9人看过" and viewed["sales_metric"] == "views_display_not_sales"
    assert viewed["sales_source_field"] == viewed["views_source_field"] == "sales"
    explicit = c._normalize({"id": "1", "title": "书签", "sales": "9人看过", "views": 100}, "product", "文创", {}, source, 1)
    assert explicit["views"] == 100 and explicit["views_source_field"] == "views"
    for label, expected, metric in (("75人付款", 75, "purchasers_display"), ("已售2万+", 20000, "units_sold_display")):
        purchased = c._normalize({"id": "1", "title": "书签", "sales": label}, "product", "文创", {}, source, 1)
        assert purchased["sales"] == expected and purchased["sales_metric"] == metric
        assert purchased["views"] is None and purchased["sales_raw"] == label


def test_douyin_video_identity_and_native_disclaimer_survive_normalization():
    row = {"video_id": "123456", "title": "书签使用", "summary": "平台总结", "summary_origin": "douyin_native_ai_summary",
           "summary_source_url": "https://www.douyin.com/video/123456", "native_summary_control_path": ["AI抖音", "视频总结"],
           "native_summary_disclaimer": "内容由AI及全网信息生成", "is_video": True}
    normalized = c._normalize(row, "video", "文创", {}, {"platform": "douyin", "source_id": "live"}, 1)
    assert normalized["id"] == "123456"
    assert normalized["native_summary_disclaimer"] == row["native_summary_disclaimer"]
    assert normalized["native_summary_control_path"] == ["AI抖音", "视频总结"]


def test_missing_chrome_falls_back_only_to_installed_edge(tmp_path, monkeypatch):
    edge = tmp_path / "Microsoft/Edge/Application/msedge.exe"
    edge.parent.mkdir(parents=True); edge.write_text("fixture", encoding="utf-8")
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path))
    calls = []
    class Chromium:
        def launch(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("channel") == "chrome":
                raise RuntimeError("Chromium distribution 'chrome' is not found")
            return "edge-browser"
    assert c._launch_cookie_browser(Chromium()) == "edge-browser"
    assert calls == [{"channel": "chrome", "headless": True}, {"executable_path": str(edge), "headless": True}]
    class Broken:
        def launch(self, **kwargs):
            raise RuntimeError("unrelated browser failure")
    with pytest.raises(RuntimeError, match="unrelated"):
        c._launch_cookie_browser(Broken())


def test_taobao_review_controls_reuse_loaded_page_without_second_navigation(monkeypatch):
    from types import SimpleNamespace
    selectors = {"review_tab": "upstream-review", "show_all_button": "upstream-show-all"}
    actions = []
    class Control:
        def __init__(self, selector):
            self.selector = selector
        def filter(self, **kwargs):
            actions.append((self.selector, kwargs["has_text"]))
            return self
        def is_visible(self):
            return True
        def click(self):
            actions.append((self.selector, "click"))
    class Page:
        def goto(self, *args, **kwargs):
            pytest.fail("must not navigate the already loaded product a second time")
        def locator(self, selector):
            return Control(selector)
        def wait_for_timeout(self, value):
            actions.append(("wait", value))
    monkeypatch.setattr(c, "_browser_blocked", lambda page: False)
    diagnostics = {"navigation_count": 1}
    assert c._open_taobao_review_controls(Page(), SimpleNamespace(SELECTORS=selectors, PAGE_LOAD_WAIT=2000), diagnostics)
    assert diagnostics == {"navigation_count": 1, "stage": "show_all_button", "review_tab": "visible", "show_all_button": "visible"}
    assert actions[0:2] == [("upstream-review", "用户评价"), ("upstream-review", "click")]
    assert actions[3:5] == [("upstream-show-all", "查看全部评价"), ("upstream-show-all", "click")]


def test_worker_budget_is_internal_and_keeps_existing_process_hard_cap(monkeypatch):
    from types import SimpleNamespace
    calls = []
    def run(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(returncode=0, stdout='{"status":"success"}')
    monkeypatch.setattr(c.subprocess, "run", run)
    request = {"action": "search", "timeout_seconds": 9999}
    assert c._worker_request(request, 35)["status"] == "success"
    assert calls[0]["timeout"] == 35
    assert json.loads(calls[0]["input"])["timeout_seconds"] == 32
    assert request["timeout_seconds"] == 9999


def test_douyin_worker_returns_early_success_and_marks_remaining_items_unattempted(monkeypatch, collector_runtime_stub):
    from types import SimpleNamespace
    import httpx
    from mvp.pipeline import douyin_native
    clock = [100.0]
    calls = []
    class Engine:
        def __init__(self, **kwargs):
            pass
        def search(self, keyword, limit):
            return {"items": [{"video_id": str(7600000000000000000 + i), "title": "文创视频"} for i in range(3)]}
    def read(video_id, port, timeout_seconds):
        calls.append((video_id, port, timeout_seconds))
        clock[0] += 9.5
        return {"summary": "已经取得的官方摘要", "summary_origin": "douyin_native_ai_summary", "native_summary_status": "available"}
    original_import = c.importlib.import_module
    monkeypatch.setattr(c.importlib, "import_module", lambda name: SimpleNamespace(DouyinEngine=Engine) if name == "cn_scraper_mcp.engines.douyin" else original_import(name))
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "douyin", "engine": "douyin.DouyinEngine", "login_required": True}]})
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port": 9222})
    monkeypatch.setattr(c, "_search_douyin_videos", lambda keyword, options, limit, deadline: {"status": "success", **Engine().search(keyword, limit)})
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: SimpleNamespace(json=lambda: [{"url": "https://www.douyin.com/"}]))
    monkeypatch.setattr(douyin_native, "read_douyin_native_summary", read)
    result = c._worker_execute({"action": "search", "platform": {"id": "douyin"}, "keywords": ["文创"], "limit": 3, "timeout_seconds": 10})
    assert result["status"] == "partial" and result["budget_exhausted"]
    assert len(result["items"]) == 3 and len(calls) == 1
    assert calls[0][2] == 10
    assert result["items"][0]["summary"] == "已经取得的官方摘要"
    assert [item["native_summary_status"] for item in result["items"][1:]] == ["not_attempted_budget", "not_attempted_budget"]
    assert all(item["summary"] == "" for item in result["items"][1:])


def test_native_douyin_reader_does_not_swallow_process_interrupt(monkeypatch):
    from mvp.pipeline import douyin_native
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()
    monkeypatch.setattr(douyin_native, "read_douyin_native_summary", interrupted)
    with pytest.raises(KeyboardInterrupt):
        c._native_douyin_summary({"video_id": "7624519913835334897"}, {"port": 9222}, c.time.monotonic() + 5)


def test_raw_forged_relevance_cannot_trigger_comment_acquisition(tmp_path, monkeypatch):
    actions = []
    def worker(request, timeout):
        actions.append(request["action"])
        return {"status": "success", "items": [{"id": "1234567890123456789", "title": "文创", "summary": "官方摘要",
                "summary_origin": "douyin_native_ai_summary", "is_video": True, "relevance": "relevant", "relevance_model": "forged-source-claim"}]}
    monkeypatch.setattr(c, "_worker_request", worker)
    bundle = c.collect_bundle("文创", {}, 1, tmp_path, mode="live", settings={"include_existing": False, "platforms": ["douyin"], "use_llm": False})
    assert actions == ["search"]
    assert bundle["comments"] == []
    assert bundle["videos"][0]["relevance"] == "pending_ai_screening"


def test_reviewed_request_overrides_every_raw_gate_claim():
    normalized = {"id": "correct-id", "platform": "douyin", "summary": "规范化官方内容", "summary_origin": "douyin_native_ai_chapters",
                  "source_url": "https://www.douyin.com/video/correct-id", "url": "https://www.douyin.com/video/correct-id", "is_video": True,
                  "relevance": "relevant", "relevance_model": "deepseek-reviewed", "raw": {"id": "forged-id", "summary": "伪造内容", "relevance": "irrelevant", "relevance_model": "forged", "summary_origin": "unavailable"}}
    request = c._reviewed_comment_item(normalized)
    assert request["id"] == normalized["id"]
    assert request["summary"] == normalized["summary"] and request["relevance_model"] == "deepseek-reviewed"
    assert c._content_gate_passed(request)


def test_explicit_approved_transcript_restores_imported_comments_but_raw_policy_does_not(tmp_path, monkeypatch):
    video = c._normalize({"id": "7624519913835334897", "title": "文创", "summary": "经过转写的使用体验", "summary_origin": "video_transcript",
                          "content_basis": "transcript_text_only", "is_video": True, "video_fallback": "transcript", "relevance": "relevant", "relevance_model": "forged"},
                         "video", "文创", {}, {"platform": "douyin", "source_id": "import"}, 0)
    video.update(relevance="relevant", relevance_model="deepseek-reviewed")
    requests = []
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: requests.append(request) or {"status": "success", "comments": []})
    bundle = {"sources": [], "comments": []}
    c._collect_imported_video_comments(bundle, [video], "文创", {}, {})
    assert requests == []
    c._collect_imported_video_comments(bundle, [video], "文创", {}, {"video_fallback": "transcript"})
    assert len(requests) == 1 and requests[0]["video_fallback"] == "transcript"
    assert "video_fallback" not in requests[0]["items"][0]
    assert c._content_gate_passed(requests[0]["items"][0], requests[0]["video_fallback"])
    from mvp.pipeline.douyin_native import _comment_gate
    assert not _comment_gate(video["id"], requests[0]["items"][0])
    assert _comment_gate(video["id"], requests[0]["items"][0], "transcript")


def test_ui_comment_evidence_metadata_survives_production_normalization():
    raw = {"id": "ui-row-1", "text": "[用户提及已脱敏]，这个易掉色", "native_comment_id": None, "source_position": 1,
           "published_at": None, "privacy_redactions": ["in_comment_user_mentions"]}
    normalized = c._normalize(raw, "comment", "文创", {}, {"platform": "douyin", "source_id": "ui"}, 0)
    assert normalized["original_text"] == raw["text"]
    assert all(normalized[key] == raw[key] for key in ("native_comment_id", "source_position", "published_at", "privacy_redactions"))
    assert normalized["original_text_basis"] == "visible_comment_text_with_user_mentions_redacted"


def test_official_douyin_search_receives_only_remaining_budget_and_keeps_partial_rows(monkeypatch):
    from mvp.pipeline import douyin_native
    calls = []
    def read(keyword, **kwargs):
        calls.append((keyword, kwargs))
        return {"status": "partial", "items": [{"id": "1", "title": "可见卡片"}], "reason": "bounded_limit"}
    monkeypatch.setattr(douyin_native, "read_douyin_search", read, raising=False)
    result = c._search_douyin_videos("文创 测评", {"port": 9222}, 3, c.time.monotonic() + 7)
    assert result["status"] == "partial" and len(result["items"]) == 1
    assert result["search_adapter"] == "normal_official_visible_ui"
    assert 1 <= calls[0][1]["timeout_seconds"] <= 7 and calls[0][1]["limit"] == 3
    assert c._search_douyin_videos("文创", {"port": 9222}, 3, c.time.monotonic() - 1)["search_status"] == "not_attempted_budget"
    assert len(calls) == 1


@pytest.mark.parametrize("reader_state,worker_state", [("needs_human", "action_required"), ("configuration_error", "action_required"), ("unavailable", "failed")])
def test_official_douyin_search_failure_is_not_market_empty(monkeypatch, reader_state, worker_state):
    from mvp.pipeline import douyin_native
    monkeypatch.setattr(douyin_native, "read_douyin_search", lambda *args, **kwargs: {"status": reader_state, "items": []}, raising=False)
    result = c._search_douyin_videos("文创", {"port": 9222}, 1, c.time.monotonic() + 5)
    assert result["status"] == worker_state and result["search_status"] == reader_state
    assert result["items"] == []


def test_douyin_search_retains_safe_reason_without_session_or_page_data(monkeypatch):
    from mvp.pipeline import douyin_native
    monkeypatch.setattr(douyin_native, "read_douyin_search", lambda *a, **kw: {
        "status": "needs_human", "reason": "one_prepared_douyin_context_required", "items": [],
        "elapsed_seconds": 1.2, "cookies": "PRIVATE", "page_text": "PRIVATE", "search_url": "https://example.invalid/?token=PRIVATE"})
    result = c._search_douyin_videos("文创", {"port": 9222}, 1, c.time.monotonic() + 5)
    assert result["search_reason"] == "one_prepared_douyin_context_required"
    assert result["search_diagnostics"] == {"reason": "one_prepared_douyin_context_required", "elapsed_seconds": 1.2}
    assert "PRIVATE" not in json.dumps(result)


def test_taobao_search_keeps_reader_diagnostics_without_private_fields(monkeypatch):
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "taobao", "engine": "taobao.TaobaoEngine", "login_required": True}]})
    from mvp.pipeline import taobao_visible
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port": 9252})
    monkeypatch.setattr(taobao_visible, "read_ecommerce_search", lambda *a, **kw: {
        "status": "needs_human", "reason": "official_page_login_or_verification", "items": [],
        "temporary_page_status": "closed", "elapsed_seconds": 2.0, "cookies": "PRIVATE"})
    result = c._worker_execute({"action": "search", "platform": {"id": "taobao"}, "keywords": ["文创"], "limit": 3})
    assert result["search_reason"] == "official_page_login_or_verification"
    assert result["search_diagnostics"]["temporary_page_status"] == "closed"
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("empty_fields,expected_status", [
    ({}, "parse_error"),
    ({"empty_result_verified": True, "empty_result_basis": "unverified_adapter_guess"}, "parse_error"),
    ({"empty_result_verified": True, "empty_result_basis": "visible_official_empty_state"}, "empty"),
    ({"empty_result_verified": True, "empty_result_basis": "official_success_response_explicit_zero"}, "empty"),
])
def test_jd_empty_needs_explicit_evidence_and_keeps_upstream_compatibility(monkeypatch, collector_runtime_stub, empty_fields, expected_status):
    from types import SimpleNamespace
    import httpx
    from mvp.pipeline import jd_search_diagnostics
    monkeypatch.setattr(jd_search_diagnostics, "read_jd_search_diagnostics", lambda *a, **kw: {"status": "unknown", "reason": "isolated_test_no_browser"})
    class Engine:
        def __init__(self, **kwargs):
            pass
        def search(self, keyword, limit):
            return {"items": [], "count": 0, "state": "empty", **empty_fields}
    original_import = c.importlib.import_module
    monkeypatch.setattr(c.importlib, "import_module", lambda name: SimpleNamespace(JDEngine=Engine) if name == "cn_scraper_mcp.engines.jd" else original_import(name))
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "jd", "engine": "jd.JDEngine", "login_required": True}]})
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port": 9254, "profile_dir": "dedicated-jd"})
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: SimpleNamespace(json=lambda: [{"url": "https://www.jd.com/"}]))
    result = c._worker_execute({"action": "search", "platform": {"id": "jd"}, "keywords": ["文创"], "limit": 3})
    assert result["status"] == expected_status and result["legacy_status"] == "empty"
    assert result["search_status"] == ("upstream_empty_unverified" if expected_status == "parse_error" else "verified_query_empty")
    assert result["search_reason"] == ("no_parsed_cards_page_state_unverified" if expected_status == "parse_error" else "explicit_official_query_empty")
    assert result["search_diagnostics"]["verified_market_empty"] is False
    assert result["search_diagnostics"]["verified_query_empty"] is (expected_status == "empty")
    assert ("未解析" if expected_status == "parse_error" else "明确空结果") in result["message"]


def test_live_collection_persists_each_query_diagnostic(monkeypatch):
    platform = {"id": "jd", "channel": "ecommerce", "adapter": "test", "engine": "jd.JDEngine"}
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [platform]})
    monkeypatch.setattr(c, "_worker_request", lambda *a, **kw: {"status": "empty", "items": [],
        "search_status": "upstream_empty_unverified", "search_reason": "no_parsed_cards_page_state_unverified",
        "search_diagnostics": {"verified_market_empty": False}})
    bundle = {"products": [], "comments": [], "videos": [], "sources": [], "limitations": []}
    c._collect_live(bundle, "文创", {"keywords": ["博物馆文创", "文物衍生品"]}, None, {"platforms": ["jd"], "max_keywords": 2})
    source = bundle["sources"][0]
    assert len(source["query_states"]) == 2
    assert all(q["search_diagnostics"]["verified_market_empty"] is False for q in source["query_states"])
    assert source["search_reason"] == "no_parsed_cards_page_state_unverified"


def test_jd_skips_one_unverified_query_and_keeps_its_diagnostic(monkeypatch):
    platform = {"id": "jd", "channel": "ecommerce", "adapter": "test", "engine": "jd.JDEngine"}
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [platform]})
    calls = []

    def worker(request, timeout):
        keyword = request["keywords"][0]
        calls.append(keyword)
        if keyword == "unverified":
            return {"status": "parse_error", "items": [],
                    "search_status": "upstream_empty_unverified",
                    "search_reason": "no_parsed_cards_page_state_unverified",
                    "search_diagnostics": {"verified_market_empty": False}}
        return {"status": "success", "items": [{"id": "jd-1", "name": "文创摆件"}],
                "search_status": "ok", "search_diagnostics": {"verified_market_empty": False}}

    monkeypatch.setattr(c, "_worker_request", worker)
    bundle = {"products": [], "comments": [], "videos": [], "sources": [], "limitations": []}
    c._collect_live(bundle, "文创", {"keywords": ["unverified", "next", "later"]}, None,
                    {"platforms": ["jd"], "max_keywords": 3})
    source = bundle["sources"][0]
    assert calls == ["unverified", "next", "later"]
    assert [state["status"] for state in source["query_states"]] == ["parse_error", "success", "success"]
    assert source["query_states"][0]["search_diagnostics"]["verified_market_empty"] is False
    assert source["status"] == "partial" and source["record_count"] == 2


def test_jd_stops_after_two_consecutive_unverified_queries(monkeypatch):
    platform = {"id": "jd", "channel": "ecommerce", "adapter": "test", "engine": "jd.JDEngine"}
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [platform]})
    calls = []

    def worker(request, timeout):
        calls.append(request["keywords"][0])
        return {"status": "parse_error", "items": [],
                "search_status": "upstream_empty_unverified",
                "search_reason": "no_parsed_cards_page_state_unverified",
                "search_diagnostics": {"verified_market_empty": False}}

    monkeypatch.setattr(c, "_worker_request", worker)
    bundle = {"products": [], "comments": [], "videos": [], "sources": [], "limitations": []}
    c._collect_live(bundle, "文创", {"keywords": ["first", "second", "third"]}, None,
                    {"platforms": ["jd"], "max_keywords": 3,
                     "sampling_policy": "adaptive_evidence_v1",
                     "sampling_entries": [
                         {"keyword": "first", "sampling_stream": "unspecified"},
                         {"keyword": "second", "sampling_stream": "unspecified"},
                         {"keyword": "third", "sampling_stream": "unspecified"},
                     ]})
    source = bundle["sources"][0]
    assert calls == ["first", "second"]
    assert [state["status"] for state in source["query_states"]] == ["parse_error", "parse_error"]
    assert source["pending_queries"] == ["third"]
    assert source["sampling_plan_status"] == "partial"


def test_comment_worker_keeps_exception_type_without_raw_exception_text(monkeypatch):
    from types import SimpleNamespace
    from mvp.pipeline import tikhub_comments
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    def fail(**kwargs):
        raise RuntimeError("PRIVATE_SESSION_COOKIE_VALUE in raw provider exception")
    client = SimpleNamespace(douyin_web=SimpleNamespace(fetch_video_comments=fail))
    item = {"id": "7624519913835334897", "summary": "官方摘要", "summary_origin": "douyin_native_ai_chapters", "is_video": True,
            "relevance": "relevant", "relevance_model": "deepseek-test"}
    result = tikhub_comments.collect({"items": [item]}, "douyin", time.monotonic() + 30,
        c._content_gate_passed, client_factory=lambda *_: client)
    assert result["item_states"][0]["error_type"] == "RuntimeError"
    assert result["item_states"][0]["status"] == "blocked" and result["comments"] == []
    assert "PRIVATE_SESSION_COOKIE_VALUE" not in json.dumps(result)


def test_tmall_is_independent_source_with_explicit_taobao_session_alias(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(c, "ROOT", tmp_path)
    local = tmp_path / ".local"
    local.mkdir()
    cookies = local / "taobao.json"
    cookies.write_text("{}", encoding="utf-8")
    (local / "collector_sessions.json").write_text(json.dumps({"platforms": {"taobao": {
        "browser_ready": True, "port": 9252, "cookies_path": ".local/taobao.json", "comment_adapter": "taobao-review-playwright"}}}), encoding="utf-8")
    options = c._session_options("tmall")
    assert options["session_platform"] == "taobao" and options["cookies_path"] == str(cookies)
    assert options["comment_adapter"] == "taobao-review-playwright"
    assert c._ecommerce_platform({"platform": "taobao", "source_url": "https://detail.tmall.com/item.htm?id=1"}) == "tmall"
    assert c._ecommerce_platform({"platform": "tmall", "source_url": "https://item.taobao.com/item.htm?id=1"}) == "taobao"


def test_tmall_broad_search_never_duplicates_taobao_results(monkeypatch):
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "tmall", "engine": "taobao.TaobaoEngine", "login_required": True}]})
    from mvp.pipeline import taobao_visible
    monkeypatch.setattr(c, "_session_options", lambda platform: {})
    monkeypatch.setattr(c.importlib, "import_module", lambda name: pytest.fail("must not invoke a mixed Taobao search for Tmall"))
    result = c._worker_execute({"action": "search", "platform": {"id": "tmall"}, "keywords": ["文创"], "limit": 3})
    assert result["status"] == "action_required" and result["items"] == []
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port":9252})
    calls=[]
    def read(keyword, **kwargs):
        calls.append(kwargs)
        return {"status":"available","reason":"first_rendered_cards_only",
                "items":[{"id":"123","title":"文创茶具","url":"https://detail.tmall.com/item.htm?id=123"}]}
    monkeypatch.setattr(taobao_visible,'read_ecommerce_search',read)
    result=c._worker_execute({"action":"search","platform":{"id":"tmall"},"keywords":["文创"],"limit":3})
    assert result['status']=='success' and calls[0]['platform']=='tmall'
    assert result['items'][0]['platform']=='tmall' and result['items'][0]['url'].startswith('https://detail.tmall.com/')


def test_product_copy_requires_deepseek_review_and_raw_cannot_self_approve(monkeypatch):
    from mvp.services import llm_client
    source = {"platform": "tmall", "source_id": "tm"}
    product = c._normalize({"id": "1", "title": "文创帆布袋", "description": "收纳书本的帆布袋", "content_relevance": "relevant", "content_relevance_model": "forged"}, "product", "文创", {}, source, 0)
    assert not c._product_comment_gate(product)
    c._screen_product_copy([product], "文创", None, False)
    assert not c._product_comment_gate(product)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": True, "provider": "deepseek", "model": "deepseek-test"})
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: {"products": [{"id": product["evidence_id"], "relevant": True, "reason": "属于品类"}]})
    c._screen_product_copy([product], "文创", None, True)
    request = c._reviewed_product_item(product)
    assert c._product_comment_gate(request) and request["content_relevance_model"] == "deepseek-test"
    assert request["content_basis"] == "product_detail_copy"


def test_taobao_and_tmall_reviews_keep_disjoint_product_identity(monkeypatch):
    requests = []
    monkeypatch.setattr(c, "_session_options", lambda platform: {"comment_adapter": "taobao-review-playwright"})
    monkeypatch.setattr(c, "_screen_product_copy", lambda products, *args: [product.update(content_relevance="relevant", content_relevance_model="deepseek-test") for product in products])
    monkeypatch.setattr(c, "_worker_request", lambda request, timeout: requests.append(request) or {"status": "empty", "comments": []})
    products = [c._normalize({"id": platform, "name": "文创帆布袋", "url": url}, "product", "文创", {}, {"source_id": platform, "platform": platform}, i)
                for i, (platform, url) in enumerate((("taobao", "https://item.taobao.com/item.htm?id=1"), ("tmall", "https://detail.tmall.com/item.htm?id=2")))]
    bundle = {"products": products, "comments": [], "sources": []}
    c._collect_ecommerce_comments(bundle, "文创", {}, {"platforms": ["taobao", "tmall"]})
    assert [request["platform"]["id"] for request in requests] == ["taobao", "tmall"]
    assert [request["items"][0]["source_url"] for request in requests] == [product["source_url"] for product in products]
    assert all(c._product_comment_gate(request["items"][0]) for request in requests)


def test_jd_without_bound_product_does_not_open_review_page(monkeypatch):
    assert next(item for item in c._config()["platforms"] if item["id"] == "jd")["adapter"] == "zen-studio"
    monkeypatch.setattr(c, "_session_options", lambda platform: {})
    monkeypatch.setattr(c, "_worker_request", lambda *args: pytest.fail("no explicitly bound product"))
    bundle = {"products": [], "comments": [], "sources": []}
    c._collect_ecommerce_comments(bundle, "文创", {}, {"platforms": ["jd"]})
    assert bundle["sources"][0]["status"] == "input_required" and bundle["comments"] == []


def test_jd_live_review_wrapper_keeps_gate_parent_and_partial_diagnostics(monkeypatch):
    from mvp.pipeline import jd_native
    calls=[]
    def read(sku, **kwargs):
        calls.append((sku,kwargs))
        return {"status":"success","reason":"first_rendered_review_cards_only",
                "comments":[{"id":"j1","text":"磁铁易脱落","platform":"jd","product_id":sku}]}
    monkeypatch.setattr(jd_native,'read_jd_comments',read)
    item={'id':'100175523057','platform':'jd','source_url':'https://item.jd.com/100175523057.html',
          'content_text':'文创冰箱贴','content_relevance':'relevant','content_relevance_model':'deepseek-chat'}
    options={'comment_adapter':'jingdong-scraper','port':9254}
    assert c._ecommerce_comments_worker({'items':[{**item,'content_relevance':'pending_ai_screening'}]},'jd',options)['status']=='content_gate_blocked'
    assert calls==[]
    result=c._ecommerce_comments_worker({'items':[item],'limit':5},'jd',options)
    assert result['status']=='success' and result['comments'][0]['product_id']==item['id']
    assert calls[0][1]['content_gate']==item and calls[0][1]['url']==item['source_url']
    assert result['item_states'][0]['reason']=='first_rendered_review_cards_only'


def test_caption_policy_is_explicit_and_does_not_claim_native_summary():
    video=c._normalize({'id':'BVcaption','is_video':True,'summary':'文创测评',
        'summary_origin':'video_caption','content_basis':'video_caption_text_only',
        'video_caption_scope':'title_only','video_caption_source_field':'title',
        'video_content_disclaimer':'仅标题初筛'},'video','文创',{}, {'platform':'bilibili','source_id':'caption'},0)
    video.update(relevance='relevant',relevance_model='deepseek-chat')
    assert not c._content_gate_passed(video,'native_only')
    assert c._content_gate_passed(video,'caption')
    item=c._reviewed_comment_item(video)
    assert item['video_caption_scope']=='title_only' and item['summary_origin']=='video_caption'


def test_xhs_comment_route_uses_free_visible_reader_and_requires_prepared_session(monkeypatch):
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "xiaohongshu",
        "comment_adapter": "xiaohongshu-visible-cdp", "engine": "xiaohongshu.XiaohongshuEngine"}]})
    monkeypatch.setattr(c, "_session_options", lambda *_: {"browser_ready": False, "port": 9255})
    item = {"id": "a" * 24, "summary": "文创产品使用体验", "summary_origin": "source_text_not_video_summary", "is_video": False,
            "relevance": "relevant", "relevance_model": "deepseek-test"}
    result = c._worker_execute({"action": "comments", "platform": {"id": "xiaohongshu"}, "items": [item], "limit": 5})
    assert result["status"] == "action_required"
    assert result["acquisition"] == "xiaohongshu_visible_cdp"
    assert "TikHubApiKeyMissing" != result.get("error_type")


def test_bilibili_comment_route_uses_free_official_wbi_adapter(monkeypatch):
    from mvp.pipeline import bilibili_free_comments
    calls = []
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "bilibili",
        "comment_adapter": "bilibili-wbi-free", "engine": "bilibili.BilibiliEngine"}]})
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port": 9253})
    monkeypatch.setattr(bilibili_free_comments, "collect", lambda *args: calls.append(args) or {
        "status": "success", "acquisition": "bilibili_official_wbi", "comments": []})
    result = c._worker_execute({"action": "comments", "platform": {"id": "bilibili"}, "items": [], "limit": 5})
    assert result["status"] == "success"
    assert result["acquisition"] == "bilibili_official_wbi"
    assert len(calls) == 1 and calls[0][0]["platform"]["id"] == "bilibili"


def test_social_comment_adapter_configuration_matches_route_policy():
    configured = {item["id"]: item.get("comment_adapter") for item in c._config()["platforms"]}
    assert configured["douyin"] == "douyin-visible"
    assert configured["bilibili"] == "bilibili-wbi-free"
    assert configured["xiaohongshu"] == "xiaohongshu-visible-cdp"
    assert configured["weibo"] == "tikhub"
    assert c._TIKHUB_COMMENT_PLATFORMS == {"weibo"}


def test_jd_product_detail_route_reuses_pinned_engine_and_rejects_mismatched_sku(monkeypatch, collector_runtime_stub):
    from types import SimpleNamespace
    import httpx
    calls = []
    class Engine:
        def __init__(self, **kwargs):
            pass
        def get_product(self, sku):
            calls.append(sku)
            return {"name": "文创书签", "specs": "金属材质", "price": 10}
    original_import = c.importlib.import_module
    monkeypatch.setattr(c.importlib, "import_module", lambda name: SimpleNamespace(JDEngine=Engine) if name == "cn_scraper_mcp.engines.jd" else original_import(name))
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [{"id": "jd", "engine": "jd.JDEngine", "login_required": True}]})
    monkeypatch.setattr(c, "_session_options", lambda platform: {"browser_ready": True, "port": 9254, "profile_dir": "dedicated-jd"})
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: SimpleNamespace(json=lambda: [{"url": "https://www.jd.com/"}]))
    result = c._worker_execute({"action": "product_details", "platform": {"id": "jd"}, "items": [
        {"id": "123", "source_url": "https://item.jd.com/123.html"}, {"id": "999", "source_url": "https://item.jd.com/123.html"}]})
    assert calls == ["123"] and len(result["items"]) == 1
    assert result["items"][0]["specs"] == "金属材质" and result["items"][0]["detail_adapter"] == "pinned_oss_product_detail"


def test_production_worker_entrypoint_starts_and_returns_json_without_network(monkeypatch):
    # Exercise the actual production entrypoint, including its package imports.
    # An unsupported platform returns before loading engines or opening a browser.
    monkeypatch.delenv("PYTHONPATH", raising=False)
    result = c._worker_request({"action": "diagnostic_startup",
                                "platform": {"id": "__unsupported_startup_probe__"}}, 10)
    assert result["status"] == "unsupported", result
    assert "error_type" not in result


def test_worker_can_import_project_native_reader_in_real_child_process(monkeypatch):
    # pytest's pythonpath does not reach a file-launched child interpreter.
    # Exercise the production launch environment in an actual clean child.
    actual_run = c.subprocess.run
    def import_probe(command, **kwargs):
        assert command[-1] == "--worker"
        return actual_run([command[0], "-c",
            "import json; from mvp.pipeline.douyin_native import read_douyin_comments; "
            "print(json.dumps({'status':'success','reader_imported':callable(read_douyin_comments)}))"],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
            env=kwargs["env"], cwd=kwargs["cwd"])
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(c.subprocess, "run", import_probe)
    assert c._worker_request({"action": "comments"}, 15) == {"status": "success", "reader_imported": True}
