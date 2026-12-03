"""Task-scoped acquisition routes: isolated persistence and offline dispatch tests."""
from __future__ import annotations

import copy
import json
import time
from concurrent.futures import Future
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mvp import db
from mvp.app import app
from mvp.pipeline import api, collectors as c, comment_recovery, engine, store, tikhub_comments as t
from mvp.pipeline import zen_ecommerce as zen
from mvp.services import dsh_dispatch


@pytest.fixture
def route_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'routes.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(dsh_dispatch, "submit", lambda *_args, **_kw: pytest.fail("Saving routes must not dispatch"))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client, db.get_active_project_id(), tmp_path
    engine._running.clear()
    db.get_engine().dispose()
    db._engine = db._SessionLocal = None


def make_run(env, **extra):
    client, pid, _ = env
    payload = {"project_id": pid, "category": "文创", "mode": "live", "settings": {"use_llm": False}}
    payload.update(extra)
    response = client.post("/api/v1/research/runs", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["run"]


def save(env, run, routes, **extra):
    return env[0].post(f"/api/v1/research/runs/{run['id']}/collection-routes",
                       json={"collection_routes": routes, **extra})


@pytest.mark.parametrize("value", [None, [], "api", {"pdd": "api"}, {"weibo": "API"},
                                    {"weibo": True}, {"weibo": 1}, {"weibo": {}}, {1: "api"}])
def test_settings_reject_invalid_routes(value):
    with pytest.raises(ValueError):
        api._check_settings({"collection_routes": value})


def test_settings_accept_partial_mapping_and_preserve_defaults():
    assert "collection_routes" not in api._check_settings({})
    chosen = {"douyin": "local", "weibo": "api", "jd": "local"}
    assert api._check_settings({"collection_routes": chosen})["collection_routes"] == chosen


def test_save_before_scope_confirmation_only_changes_routes_and_audit(route_env):
    run = make_run(route_env)
    before = store.get(run["id"])
    response = save(route_env, run, {"jd": "local", "weibo": "api"})
    assert response.status_code == 200, response.text
    after = response.json()["run"]
    assert after["settings"]["collection_routes"] == {"jd": "local", "weibo": "api"}
    assert after["collection_route_history"][-1]["before"] == {}
    assert len(after["events"]) == len(before["events"]) + 1
    for key in ("status", "category_scope", "results", "stages", "artifacts", "selected", "sources"):
        assert after.get(key) == before.get(key)
    settings = copy.deepcopy(after["settings"])
    settings.pop("collection_routes")
    assert settings == before["settings"]
    assert not after.get("agent_dispatch")
    assert not list(store.run_dir(run["id"]).glob("bundle_*.json"))


@pytest.mark.parametrize("status", ["created", "interrupted", "paused", "waiting_video_fallback",
                                    "waiting_selection", "completed", "completed_with_gaps"])
def test_save_allowed_on_idle_live_tasks_and_merges_partial_routes(route_env, status):
    run = make_run(route_env, settings={"use_llm": False, "collection_routes": {"douyin": "local"}})
    store.mutate(run["id"], lambda s: s.update(status=status, results={"wave1": {"kept": True}}, artifacts=[{"kept": True}]))
    response = save(route_env, run, {"weibo": "api"})
    assert response.status_code == 200, response.text
    after = response.json()["run"]
    assert after["status"] == status
    assert after["results"] == {"wave1": {"kept": True}} and after["artifacts"] == [{"kept": True}]
    assert after["settings"]["collection_routes"] == {"douyin": "local", "weibo": "api"}


@pytest.mark.parametrize("status", ["running", "queued", "active", "starting"])
def test_save_rejects_active_run_status(route_env, status):
    run = make_run(route_env)
    store.mutate(run["id"], lambda s: s.update(status=status))
    assert save(route_env, run, {"jd": "local"}).status_code == 400
    assert "collection_routes" not in store.get(run["id"])["settings"]


@pytest.mark.parametrize("dispatch", [{"status": state} for state in ("pending", "queued", "running", "active", "dispatching", "unknown")]
                         + [{"status": "completed", "requires_reconciliation": True}])
def test_save_rejects_unreconciled_dispatch(route_env, dispatch):
    run = make_run(route_env)
    store.mutate(run["id"], lambda s: s.update(agent_dispatch=dispatch))
    assert save(route_env, run, {"jd": "local"}).status_code == 400


def test_save_rejects_worker_future_and_active_owner(route_env, monkeypatch):
    run = make_run(route_env)
    engine._running[run["id"]] = Future()
    assert save(route_env, run, {"jd": "local"}).status_code == 400
    engine._running.clear()
    # Persist a stale/remote active claim without the store's automatic release.
    with monkeypatch.context() as patch:
        patch.setattr(store, "_refresh_owner", lambda _s: None)
        store.mutate(run["id"], lambda s: s.update(execution_owner={"state": "running", "host": "other-host"}))
    assert save(route_env, run, {"jd": "local"}).status_code == 400


@pytest.mark.parametrize("key", ["sampling_append_request", "source_retry_request", "comment_retry_request"])
def test_save_rejects_unfinished_immutable_collection_request(route_env, key):
    run = make_run(route_env)
    store.mutate(run["id"], lambda s: s.update({key: {"id": "pending", "status": "pending"}}))
    assert save(route_env, run, {"jd": "local"}).status_code == 400


@pytest.mark.parametrize("mode", ["existing", "backtest"])
def test_save_rejects_non_live_tasks(route_env, mode):
    run = make_run(route_env, mode=mode)
    assert save(route_env, run, {"jd": "local"}).status_code == 400


@pytest.mark.parametrize("value", [None, [], {"pdd": "api"}, {"douyin": 1}, {"weibo": "legacy"}])
def test_endpoint_strict_mapping_validation(route_env, value):
    run = make_run(route_env)
    assert save(route_env, run, value).status_code == 422


def test_endpoint_forbids_extra_fields_and_does_not_mutate_other_task(route_env):
    first, second = make_run(route_env), make_run(route_env)
    assert save(route_env, first, {"jd": "local"}, start=True).status_code == 422
    assert save(route_env, first, {"jd": "local"}).status_code == 200
    assert "collection_routes" not in store.get(second["id"])["settings"]
    event_count = len(store.get(first["id"])["events"])
    assert save(route_env, first, {"jd": "local"}).status_code == 200
    assert len(store.get(first["id"])["events"]) == event_count


def test_effective_config_is_task_scoped_and_defaults_unchanged():
    config = c._config()
    original = copy.deepcopy(config)
    for platform in config["platforms"]:
        assert c._effective_platform(platform, {}) == platform
        name = platform["id"]
        if name in c._ECOMMERCE_ROUTE_PLATFORMS:
            local = c._effective_platform(platform, {"collection_routes": {name: "local"}})
            assert local["adapter"] == "cn-scraper-mcp" and local["engine"] == platform["legacy_engine"]
            assert local["login_required"] is True
        elif name in c._SOCIAL_ROUTE_PLATFORMS:
            assert c._effective_platform(platform, {"collection_routes": {name: "api"}})["comment_adapter"] == "tikhub"
    assert config == original


def reviewed(platform="weibo", identifier="parent-1"):
    return {"id": identifier, "platform": platform, "summary": "文创产品的发布文案", "title": "文创",
            "summary_origin": "source_text_not_video_summary", "is_video": False,
            "relevance": "relevant", "relevance_model": "test-model",
            "source_url": f"https://example.invalid/{identifier}"}


@pytest.mark.parametrize("platform", ["douyin", "bilibili", "xiaohongshu", "weibo"])
def test_explicit_social_api_dispatch_never_uses_local_sessions(monkeypatch, platform):
    monkeypatch.setattr(c, "_session_options", lambda *_: pytest.fail("API route requested local session"))
    seen = []
    monkeypatch.setattr(t, "collect", lambda request, wanted, deadline, gate: seen.append((wanted, request)) or {"status": "success"})
    request = {"action": "comments", "platform": {"id": platform}, "collection_routes": {platform: "api"}}
    assert c._worker_execute(request)["status"] == "success"
    assert seen[0][0] == platform and seen[0][1]["collection_routes"] == {platform: "api"}


@pytest.mark.parametrize("platform", ["douyin", "bilibili", "xiaohongshu", "weibo"])
def test_explicit_local_social_dispatch_never_invokes_api(monkeypatch, platform):
    from mvp.pipeline import bilibili_free_comments, douyin_visible_comments
    monkeypatch.setattr(t, "collect", lambda *_: pytest.fail("Local route called TikHub"))
    monkeypatch.setattr(c, "_session_options", lambda *_: {})
    monkeypatch.setattr(douyin_visible_comments, "collect", lambda *_: {"status": "local-douyin"})
    monkeypatch.setattr(bilibili_free_comments, "collect", lambda *_: {"status": "local-bilibili"})
    monkeypatch.setattr(c, "_xiaohongshu_visible_comments", lambda *_: {"status": "local-xiaohongshu"})
    monkeypatch.setattr(t, "collect_weibo_local", lambda *_: {"status": "local-weibo"})
    result = c._worker_execute({"action": "comments", "platform": {"id": platform}, "collection_routes": {platform: "local"}})
    assert result["status"] == "local-" + platform


@pytest.mark.parametrize("platform", ["jd", "taobao", "tmall"])
def test_ecommerce_explicit_api_and_local_select_different_providers(monkeypatch, platform):
    monkeypatch.setattr(zen, "collect", lambda *_: {"status": "api-zen"})
    monkeypatch.setattr(c, "_session_options", lambda *_: {})
    monkeypatch.setattr(c, "_ecommerce_comments_worker", lambda *_: {"status": "local-ecommerce"})
    for route, status in (("api", "api-zen"), ("local", "local-ecommerce")):
        result = c._worker_execute({"action": "ecommerce_comments", "platform": {"id": platform},
                                   "collection_routes": {platform: route}})
        assert result["status"] == status


def test_missing_tikhub_key_is_action_required_without_local_fallback(monkeypatch):
    monkeypatch.setattr(t, "_api_key", lambda: None)
    monkeypatch.setattr(t, "_weibo_native_fallback", lambda *_a, **_kw: pytest.fail("Missing key fell back to local"))
    result = c._worker_execute({"action": "comments", "platform": {"id": "weibo"},
        "items": [reviewed()], "collection_routes": {"weibo": "api"}})
    assert result["status"] == "action_required" and result["error_type"] == "TikHubApiKeyMissing"


def test_explicit_weibo_api_provider_error_does_not_fall_back_to_local(monkeypatch):
    monkeypatch.setattr(t, "_api_key", lambda: "offline-test-key")
    monkeypatch.setattr(t, "_fetch_item", lambda *_: {"status": "failed", "comments": [], "stop_source": False,
                                                   "http_status": 400, "error_type": "ProviderError"})
    monkeypatch.setattr(t, "_fetch_weibo_web_v2_fallback", lambda *_: None)
    monkeypatch.setattr(t, "_weibo_native_fallback", lambda *_: pytest.fail("Explicit API crossed to local"))
    result = t.collect({"items": [reviewed()], "collection_routes": {"weibo": "api"}}, "weibo",
                       time.monotonic() + 30, c._content_gate_passed, client_factory=lambda *_: SimpleNamespace())
    assert not result["comments"] and result["status"] != "success"


def test_missing_local_weibo_session_never_looks_up_api_key(monkeypatch):
    monkeypatch.setattr(t, "_api_key", lambda: pytest.fail("Local route looked up API credentials"))
    result = t.collect_weibo_local({"items": [reviewed()]}, time.monotonic() + 30, c._content_gate_passed, {})
    assert result["status"] == "action_required" and not result["reply_pagination_supported"]


def test_capability_route_metadata_has_stable_defaults_and_no_private_fields(monkeypatch):
    monkeypatch.setattr(t, "configured", lambda: True)
    monkeypatch.setattr(zen, "configured", lambda: False)
    monkeypatch.setattr(c, "_session_options", lambda *_: {"browser_ready": True, "cookies_path": "PRIVATE_PATH_SECRET",
                                                        "port": 9222, "profile_dir": "PRIVATE_PATH_SECRET"})
    routes = c.get_capabilities()["collection_routes"]
    assert set(routes) == c._COLLECTION_ROUTE_PLATFORMS
    for name, meta in routes.items():
        assert meta["default"] == ("api" if name in {"jd", "taobao", "tmall", "weibo"} else "local")
        assert {option["id"] for option in meta["options"]} == {"api", "local"}
        api_option = next(option for option in meta["options"] if option["id"] == "api")
        assert api_option["label"] == ("Zen Studio API" if name in c._ECOMMERCE_ROUTE_PLATFORMS else "TikHub API")
        assert api_option["configured"] == (name not in c._ECOMMERCE_ROUTE_PLATFORMS)
    encoded = json.dumps(routes)
    assert "PRIVATE_PATH_SECRET" not in encoded and "cookies_path" not in encoded and "api_key" not in encoded


def test_social_normal_import_and_retry_requests_propagate_route_and_checkpoint(monkeypatch):
    rows = [p for p in c._config()["platforms"] if p["id"] == "weibo"]
    monkeypatch.setattr(c, "_config", lambda: {"platforms": rows, "default_platforms": ["weibo"]})
    monkeypatch.setattr(c, "_record_live_verification", lambda *_: None)
    monkeypatch.setattr(c, "_screen_videos", lambda videos, *_a, **_kw: [v.update(
        relevance="relevant", relevance_model="test-model", summary="已审核", summary_origin="source_text_not_video_summary", is_video=False) for v in videos])
    requests = []

    def worker(request, _timeout):
        requests.append(copy.deepcopy(request))
        if request["action"] == "search":
            return {"status": "success", "items": [reviewed()]}
        return {"status": "empty", "comments": [], "item_states": []}

    monkeypatch.setattr(c, "_worker_request", worker)
    settings = {"platforms": ["weibo"], "use_llm": False, "comments_per_item": 750,
                "collection_routes": {"weibo": "api"}}
    bundle = {"mode": "live", "category": "文创", "products": [], "videos": [], "comments": [], "sources": [], "limitations": []}
    c._collect_live(bundle, "文创", {"keywords": ["文创"]}, None, settings)
    c._collect_imported_video_comments(bundle, [reviewed()], "文创", {}, settings)
    comment_recovery.retry(bundle, {}, settings, ["weibo"])
    assert len(requests) == 4
    assert all(r["collection_routes"] == {"weibo": "api"} for r in requests)
    assert all(r["limit"] == 750 for r in requests if r["action"] == "comments")


def test_ecommerce_outer_collection_uses_effective_local_configuration(monkeypatch):
    item = {"id": "123", "evidence_id": "jd-123", "platform": "jd", "name": "文创书签", "source_url": "https://item.jd.com/123.html",
            "content_text": "文创书签", "content_relevance": "relevant", "content_relevance_model": "test"}
    settings = {"platforms": ["jd"], "collection_routes": {"jd": "local"}, "comments_per_item": 700, "_reuse_content_reviews": True}
    monkeypatch.setattr(c, "_session_options", lambda *_: {"comment_adapter": "jingdong-scraper"})
    requests = []
    monkeypatch.setattr(c, "_worker_request", lambda request, _timeout: requests.append(request) or {
        "status": "empty", "comments": [], "item_states": []})
    bundle = {"products": [item], "comments": [], "sources": [], "limitations": []}
    c._collect_ecommerce_comments(bundle, "文创", {}, settings)
    assert len(requests) == 1 and requests[0]["collection_routes"] == {"jd": "local"}
    assert requests[0]["limit"] == 100
    assert bundle["sources"][-1]["adapter"] == "jingdong-scraper"


@pytest.mark.parametrize("route,adapter", [("local", "cn-scraper-mcp"), ("api", "zen-studio")])
def test_live_ecommerce_search_uses_task_adapter_and_preserves_installed_defaults(monkeypatch, route, adapter):
    installed = next(p for p in c._config()["platforms"] if p["id"] == "jd")
    original = copy.deepcopy(installed)
    monkeypatch.setattr(c, "_config", lambda: {"platforms": [installed]})
    monkeypatch.setattr(c, "_record_live_verification", lambda *_: None)
    requests = []
    monkeypatch.setattr(c, "_worker_request", lambda request, _timeout: requests.append(request) or {"status": "empty", "items": []})
    bundle = {"products": [], "videos": [], "comments": [], "sources": [], "limitations": []}
    c._collect_live(bundle, "文创", {"keywords": ["文创"]}, None,
                    {"platforms": ["jd"], "collection_routes": {"jd": route}})
    assert requests[0]["platform"]["adapter"] == adapter
    assert requests[0]["collection_routes"] == {"jd": route}
    assert bundle["sources"][0]["adapter"] == adapter and bundle["sources"][0]["collection_route"] == route
    assert installed == original


@pytest.mark.parametrize("route", ["api", "local"])
def test_source_retry_route_survives_settings_and_reviews_stay_disabled(monkeypatch, tmp_path, route):
    original = {"mode": "live", "synthetic": False, "products": [], "videos": [], "comments": [], "sources": [], "limitations": []}
    captured = []
    monkeypatch.setattr(c, "_collect_live", lambda _bundle, _category, _brief, _selected, settings, *_:
                        captured.append(copy.deepcopy(settings)))
    monkeypatch.setattr(c, "_collect_ecommerce_comments", lambda *_a, **_kw: pytest.fail("Route enabled disabled ecommerce reviews"))
    c.retry_sources(original, "文创", {}, 1, tmp_path, platforms=["jd"], retry_id="test-routes",
                    settings={"collection_routes": {"jd": route}, "collect_ecommerce_reviews": False})
    assert captured[0]["collection_routes"] == {"jd": route}
    assert captured[0]["collect_ecommerce_reviews"] is False


def test_append_preserves_snapshot_routes_through_request_overrides(monkeypatch, tmp_path):
    from mvp.pipeline import sampling, sampling_append
    original = {"category": "文创", "mode": "live", "synthetic": False, "products": [], "videos": [],
                "comments": [], "sources": [], "limitations": []}
    captured = []
    monkeypatch.setattr(c, "collect_bundle", lambda *_a, **kw: captured.append(copy.deepcopy(kw["settings"])) or copy.deepcopy(original))
    sampling_append.append_bundle(original, "文创", {}, 1, tmp_path,
        request={"id": "append-route-test", "wave": 1, "platforms": ["jd"], "comments_per_item": 600},
        settings={"sampling_policy": sampling.POLICY_VERSION, "platforms": ["jd", "weibo"],
                  "collection_routes": {"jd": "local", "weibo": "api"}, "collect_ecommerce_reviews": False})
    assert captured[0]["collection_routes"] == {"jd": "local", "weibo": "api"}
    assert captured[0]["platforms"] == ["jd"] and captured[0]["comments_per_item"] == 600
    assert captured[0]["collect_ecommerce_reviews"] is False


@pytest.mark.parametrize("wave", [1, 2])
def test_engine_normal_waves_pass_task_routes(route_env, monkeypatch, wave):
    run = make_run(route_env, settings={"use_llm": False, "collection_routes": {"jd": "local"},
                                       "collect_ecommerce_reviews": False})
    store.mutate(run["id"], lambda s: s.update(status="created", selected="书签" if wave == 2 else None))
    captured = []
    def fake_collect(*_a, **kw):
        captured.append(copy.deepcopy(kw["settings"]))
        return {"mode": "live", "category": "文创", "products": [], "videos": [], "comments": [], "sources": [], "limitations": []}
    monkeypatch.setattr(c, "collect_bundle", fake_collect)
    monkeypatch.setattr(engine, "_report", lambda *_a, **_kw: None)
    engine._collect(run["id"], wave, {})
    assert captured[0]["collection_routes"] == {"jd": "local"}
    assert captured[0]["wave"] == wave and captured[0]["collect_ecommerce_reviews"] is False
