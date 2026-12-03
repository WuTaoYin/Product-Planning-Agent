"""Collection-provider choices in the real UI, using only ephemeral API fixtures.

The browser never connects to the application's listening ports or provider APIs.
Screenshots are test artifacts, not evidence of a live collection run.
"""
from __future__ import annotations

import copy
import json
import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from test_chat_frontend_browser import STATIC, _response
from test_workbench_navigation_browser import (
    NavigationState,
    _navigation_handler,
    _research_html,
    navigation_browser,
)


PLATFORMS = ("douyin", "xiaohongshu", "bilibili", "weibo", "taobao", "tmall", "jd")
ALL_API = dict.fromkeys(PLATFORMS, "api")
ALL_LOCAL = dict.fromkeys(PLATFORMS, "local")
ARTIFACTS = Path(__file__).resolve().parents[1] / ".test_runs/collection_routes_ui_20261112"


def _capabilities():
    return {
        platform: {
            "default": "api",
            "options": [
                {"id": "local", "label": "本地 Skill", "provider": "local_browser",
                 "available": True, "configured": False, "requires_browser": True,
                 "description": "使用本地已登录会话，保留来源和去重记录。"},
                {"id": "api", "label": "API", "provider": "tikhub" if index < 4 else "zen_studio",
                 "available": True, "configured": True, "requires_browser": False,
                 "description": "使用已配置的服务商接口，调用按服务商规则计费。"},
            ],
        }
        for index, platform in enumerate(PLATFORMS)
    }


def _run(run_id, project_id=11, routes=None):
    return {
        "id": run_id, "project_id": project_id, "category": "文物文创",
        "selected": "博物馆冰箱贴", "mode": "live", "status": "interrupted",
        "category_scope": {"status": "confirmed", "category": "文物文创",
                           "description": "博物馆及文物衍生产品", "geography": "全国", "exclusions": []},
        "settings": {"collection_routes": copy.deepcopy(routes or ALL_API),
                     "collect_ecommerce_reviews": False, "survey_enabled": False},
        "results": {}, "stages": [], "events": [], "artifacts": [],
    }


class RoutesState(NavigationState):
    def __init__(self):
        super().__init__()
        self.runs = {
            "route-run": _run("route-run"),
            "second-run": _run("second-run", routes=ALL_LOCAL),
            "project-run": _run("project-run", project_id=22,
                                routes={**ALL_API, "weibo": "local"}),
        }
        self.stage_indexes = {key: [] for key in self.runs}
        self.active_project = 11
        self.writes = []
        self.unexpected_writes = []
        self.capabilities = _capabilities()
        self.save_failure = False
        self.saved_override = {}
        self.hold_save = False
        self.save_received = threading.Event()
        self.release_save = threading.Event()


def _routes_html():
    # Reuse the existing navigation fixture's source synchronization, adding the
    # new canonical module so tests also work before generated HTML is refreshed.
    html = _research_html().decode("utf-8")
    script = '<script data-workbench-ui="collection-routes">\n' + (
        STATIC / "ui-collection-routes.js").read_text(encoding="utf-8") + "\n</script>"
    html, replaced = re.subn(
        r'<script data-workbench-ui="collection-routes">[\s\S]*?</script>',
        lambda _match: script, html, count=1,
    )
    assert replaced == 1, "Collection routing must be integrated in the real page"
    style = '<style data-collection-route-test-source>\n' + (
        STATIC / "ui-collection-routes.css").read_text(encoding="utf-8") + "\n</style>"
    # A core module contains a literal </head> in its report template. Insert
    # after the document's opening tag rather than modifying that JS string.
    return re.sub(r"(<head\b[^>]*>)", lambda match: match.group(1) + style,
                  html, count=1).encode("utf-8")


def _routes_handler(mock):
    class Handler(_navigation_handler(mock)):
        def do_GET(self):
            parsed = urlsplit(self.path)
            path = parsed.path
            if path in {"/research", "/research.html"}:
                return _response(self, _routes_html(), content_type="text/html; charset=utf-8")
            if path == "/api/v1/research/capabilities":
                return _response(self, {"collectors": {"collection_routes": mock.capabilities}})
            if path == "/api/v1/projects":
                return _response(self, {"projects": [
                    {"id": 11, "name": "采集选项测试项目"}, {"id": 22, "name": "另一个测试项目"}]})
            if path == "/api/v1/projects/active":
                return _response(self, {"project": {"id": mock.active_project, "name": "测试项目"}})
            if path == "/api/v1/research/runs":
                project_id = int(parse_qs(parsed.query).get("project_id", [mock.active_project])[0])
                with mock.lock:
                    runs = [copy.deepcopy(run) for run in mock.runs.values() if run["project_id"] == project_id]
                return _response(self, {"runs": runs})
            return super().do_GET()

        def do_POST(self):
            path = urlsplit(self.path).path
            body = json.loads(self.read_body() or b"{}")
            with mock.lock:
                mock.writes.append((path, body))
            if path == "/api/v1/projects/active":
                mock.active_project = int(body["project_id"])
                return _response(self, {"project": {"id": mock.active_project}})
            if path == "/api/v1/research/runs":
                run = _run("created-run", project_id=body["project_id"],
                           routes=body["settings"].get("collection_routes"))
                run.update(category=body["category"], status="waiting_category_confirmation", selected=None)
                run["settings"] = copy.deepcopy(body["settings"])
                run["category_scope"] = {"status": "pending", "original_request": body["category"],
                                         "suggested_categories": [], "ai_options": {
                                             "category": [], "description": [], "geography": [], "exclusions": []}}
                with mock.lock:
                    mock.runs[run["id"]] = run
                    mock.stage_indexes[run["id"]] = []
                return _response(self, {"run": run})
            if re.fullmatch(r"/api/v1/research/runs/[^/]+/scope-options", path):
                return _response(self, {"options": {"category": [], "description": [],
                                                    "geography": [], "exclusions": []}})
            match = re.fullmatch(r"/api/v1/research/runs/([^/]+)/collection-routes", path)
            if match and match.group(1) in mock.runs:
                mock.save_received.set()
                if mock.hold_save:
                    mock.release_save.wait(10)
                if mock.save_failure:
                    return _response(self, {"message": "测试保存失败，请核对后重试"}, 503)
                with mock.lock:
                    run = mock.runs[match.group(1)]
                    run["settings"]["collection_routes"] = {**body["collection_routes"], **mock.saved_override}
                    result = copy.deepcopy(run)
                return _response(self, {"run": result})
            # Deliberately do not implement /start, /resume or provider endpoints.
            mock.unexpected_writes.append(path)
            return _response(self, {"message": "Unexpected isolated test mutation"}, 404)

    return Handler


@pytest.fixture
def routes_page(navigation_browser):
    mock = RoutesState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _routes_handler(mock))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    context = navigation_browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
    external = []

    def local_only(route):
        url = route.request.url
        if url.startswith(base + "/") or url.startswith(("data:", "blob:", "about:")):
            return route.continue_()
        external.append(url)
        return route.abort()

    context.route("**/*", local_only)
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(base + "/research#journey-brief", wait_until="domcontentloaded")
        page.wait_for_function("window.__workbenchCollectionRoutes && "
                               "document.querySelector('#ui-collection-routes-draft input:enabled') && "
                               "document.querySelector('.ui-request-loader')?.hidden === true")
        yield mock, page
        assert not errors
        assert not external, "Browser attempted a request outside its isolated fixture"
        assert not mock.unexpected_writes
    finally:
        mock.release_save.set()
        context.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _open_run(page, run_id="route-run", pane="collection"):
    page.evaluate("async ({id,pane}) => { await loadRun(id); window.__workbenchJourneyNavigate(pane); }",
                  {"id": run_id, "pane": pane})
    page.wait_for_function("({id,pane}) => state.run?.id === id && "
                           "window.__workbenchJourneySnapshot?.().key === pane && !state.mutating",
                           arg={"id": run_id, "pane": pane})
    page.locator("#ui-collection-routes-run").wait_for(state="visible")


def _card(page, kind="run"):
    return page.locator(f"#ui-collection-routes-{kind}")


def _choose(page, platform, value, kind="run"):
    _card(page, kind).locator(f'[data-collection-platform="{platform}"] input[value="{value}"]').check()


def _selected(page, kind="run"):
    return _card(page, kind).locator("input:checked").evaluate_all(
        "inputs => Object.fromEntries(inputs.map(input => "
        "[input.closest('[data-collection-platform]').dataset.collectionPlatform,input.value]))")


def _feedback(page):
    return _card(page).locator(".ui-collection-route-feedback")


def test_creation_shows_all_seven_platforms_and_submits_mixed_routes(routes_page):
    mock, page = routes_page
    page.locator("#ui-collection-routes-draft").evaluate("node => node.closest('details').open = true")
    card = _card(page, "draft")
    assert card.locator("fieldset").count() == 7
    for platform in PLATFORMS:
        row = card.locator(f'[data-collection-platform="{platform}"]')
        assert row.locator('input[value="local"]').count() == 1
        assert row.locator('input[value="api"]').count() == 1
        assert row.locator("input:enabled").count() == 2
    card.get_by_role("button", name="全部使用本地", exact=True).click()
    assert _selected(page, "draft") == ALL_LOCAL
    _choose(page, "weibo", "api", "draft")
    _choose(page, "jd", "api", "draft")
    mixed = {**ALL_LOCAL, "weibo": "api", "jd": "api"}
    assert page.evaluate("window.__workbenchCollectionRoutes.forCreate()") == mixed
    page.locator("#category").fill("文物文创")
    page.locator("#createRun").click()
    page.wait_for_function("state.run?.id === 'created-run' && !state.mutating")
    creates = [(path, body) for path, body in mock.writes if path == "/api/v1/research/runs"]
    assert len(creates) == 1
    path, payload = creates[0]
    assert path == "/api/v1/research/runs"
    assert payload["settings"]["collection_routes"] == mixed
    assert _selected(page) == mixed
    assert all(not path.endswith("/start") for path, _body in mock.writes)


def test_existing_routes_bulk_mixed_save_and_server_readback(routes_page):
    mock, page = routes_page
    _open_run(page)
    card = _card(page)
    assert _selected(page) == ALL_API
    card.get_by_role("button", name="全部使用本地", exact=True).click()
    assert _selected(page) == ALL_LOCAL
    card.get_by_role("button", name="全部使用 API", exact=True).click()
    assert _selected(page) == ALL_API
    _choose(page, "douyin", "local")
    _choose(page, "taobao", "local")
    expected = {**ALL_API, "douyin": "local", "taobao": "local"}
    reads_before = mock.request_count("/api/v1/research/runs/route-run")
    card.get_by_role("button", name="保存采集方式", exact=True).click()
    page.wait_for_function("!state.mutating && document.querySelector(" 
                           "'#ui-collection-routes-run .ui-collection-route-feedback').textContent.includes('采集方式已保存')")
    assert mock.writes == [("/api/v1/research/runs/route-run/collection-routes", {"collection_routes": expected})]
    assert mock.request_count("/api/v1/research/runs/route-run") > reads_before
    assert _selected(page) == expected
    assert card.get_by_role("button", name="保存采集方式", exact=True).is_disabled()


def test_poll_render_preserves_dirty_choice_and_undo_restores_saved(routes_page):
    _mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    page.evaluate("async () => { await loadRun('route-run'); renderRun(); }")
    assert _selected(page) == {**ALL_API, "douyin": "local"}
    assert "未保存" in _feedback(page).inner_text()
    _card(page).get_by_role("button", name="撤销修改", exact=True).click()
    assert _selected(page) == ALL_API
    assert _card(page).get_by_role("button", name="保存采集方式", exact=True).is_disabled()


def test_switching_runs_and_projects_does_not_transfer_unsaved_choices(routes_page):
    mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    _open_run(page, "second-run")
    assert _selected(page) == ALL_LOCAL
    _choose(page, "weibo", "api")
    _open_run(page)
    assert _selected(page) == ALL_API
    page.locator(".ui-project-trigger").click()
    page.locator("#ui-project-list").get_by_role("option", name="另一个测试项目", exact=True).click()
    page.wait_for_function("state.project === '22' && state.run === null")
    _open_run(page, "project-run")
    assert _selected(page) == {**ALL_API, "weibo": "local"}
    assert mock.writes == [("/api/v1/projects/active", {"project_id": 22})]


def test_failed_save_keeps_draft_and_reports_failure(routes_page):
    mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    mock.save_failure = True
    _card(page).get_by_role("button", name="保存采集方式", exact=True).click()
    page.wait_for_function("!state.mutating && document.querySelector(" 
                           "'#ui-collection-routes-run .ui-collection-route-feedback.is-error')")
    assert _selected(page) == {**ALL_API, "douyin": "local"}
    feedback = _feedback(page).inner_text()
    assert "测试保存失败" in feedback
    assert "已保存" not in feedback
    assert _card(page).get_by_role("button", name="保存采集方式", exact=True).is_enabled()
    assert mock.runs["route-run"]["settings"]["collection_routes"] == ALL_API
    assert len(mock.writes) == 1


def test_mismatched_readback_does_not_claim_success_or_discard_draft(routes_page):
    mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    mock.saved_override = {"tmall": "local"}
    _card(page).get_by_role("button", name="保存采集方式", exact=True).click()
    page.wait_for_function("!state.mutating && document.querySelector("
                           "'#ui-collection-routes-run .ui-collection-route-feedback.is-error')")
    assert _selected(page) == {**ALL_API, "douyin": "local"}
    assert "尚未核对" in _feedback(page).inner_text()
    assert "已保存" not in _feedback(page).inner_text()
    assert page.evaluate("state.run.settings.collection_routes.tmall") == "local"


def test_superseded_save_readback_keeps_choice_until_verified(routes_page):
    mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    # loadRun deliberately returns undefined when a newer refresh supersedes it.
    # A successful POST alone must not clear the UI's unverified draft.
    page.evaluate("loadRun = async () => undefined")
    _card(page).get_by_role("button", name="保存采集方式", exact=True).click()
    page.wait_for_function("!state.mutating && document.querySelector("
                           "'#ui-collection-routes-run .ui-collection-route-feedback.is-error')")
    assert mock.runs["route-run"]["settings"]["collection_routes"]["douyin"] == "local"
    assert page.evaluate("state.run.settings.collection_routes.douyin") == "api"
    assert _selected(page)["douyin"] == "local"
    assert "尚未核对" in _feedback(page).inner_text()
    assert "已保存" not in _feedback(page).inner_text()


def test_late_save_response_does_not_change_another_run(routes_page):
    mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    mock.hold_save = True
    _card(page).get_by_role("button", name="保存采集方式", exact=True).click()
    assert mock.save_received.wait(3)
    page.evaluate("async () => { await loadRun('second-run'); window.__workbenchJourneyNavigate('collection'); }")
    assert page.evaluate("state.run.id") == "second-run"
    mock.release_save.set()
    page.wait_for_function("!state.mutating && document.querySelector("
                           "'#ui-collection-routes-run button.primary').textContent === '保存采集方式'")
    assert page.evaluate("state.run.id") == "second-run"
    assert _selected(page) == ALL_LOCAL
    assert "采集方式已保存" not in _feedback(page).inner_text()


@pytest.mark.parametrize("status,button_id", [("created", "start"), ("interrupted", "resume")])
def test_unsaved_route_changes_block_collection_actions(routes_page, status, button_id):
    mock, page = routes_page
    mock.runs["route-run"]["status"] = status
    _open_run(page)
    _choose(page, "douyin", "local")
    page.locator("#ui-run-nav-menu > summary").click()
    page.locator(f"#{button_id}").click()
    page.wait_for_function("!state.mutating && document.getElementById('error').textContent.includes('先保存或撤销')")
    assert not mock.writes
    assert _selected(page)["douyin"] == "local"


@pytest.mark.parametrize("status,dispatch", [
    ("running", None),
    ("queued", None),
    ("created", {"status": "queued"}),
    ("created", {"status": "pending"}),
    ("interrupted", {"status": "unknown", "requires_reconciliation": True}),
])
def test_active_or_uncertain_dispatch_disables_route_changes(routes_page, status, dispatch):
    mock, page = routes_page
    mock.runs["route-run"]["status"] = status
    if dispatch:
        mock.runs["route-run"]["agent_dispatch"] = dispatch
    _open_run(page)
    card = _card(page)
    assert card.locator("input:disabled").count() == 14
    assert card.locator("button:enabled").count() == 0
    assert card.get_attribute("data-locked") == "true"
    assert _selected(page) == ALL_API
    assert not mock.writes


def test_route_card_moves_between_waves_without_duplication_or_losing_draft(routes_page):
    _mock, page = routes_page
    _open_run(page)
    _choose(page, "douyin", "local")
    assert _card(page).evaluate("node => node.parentElement.id") == "ui-collection-home"
    page.evaluate("window.__workbenchJourneyNavigate('deep')")
    page.wait_for_function("window.__workbenchJourneySnapshot().key === 'deep'")
    assert _card(page).is_visible()
    assert _card(page).evaluate("node => node.closest('[data-ui-journey-pane]').dataset.uiJourneyPane") == "deep"
    assert _selected(page)["douyin"] == "local"
    page.evaluate("window.__workbenchJourneyNavigate('collection')")
    page.wait_for_function("window.__workbenchJourneySnapshot().key === 'collection'")
    assert _card(page).evaluate("node => node.parentElement.id") == "ui-collection-home"
    assert page.locator("#ui-collection-routes-run").count() == 1
    assert _selected(page)["douyin"] == "local"


def _route_text_contrast(card):
    """Composite text/background alpha and group opacity through the real DOM."""
    return card.evaluate(r"""root => {
      const rgba = value => {
        const parts = value.match(/[\d.]+/g).map(Number);
        return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
      };
      const over = (front, back) => {
        const alpha = front[3] + back[3] * (1 - front[3]);
        return alpha ? [0, 1, 2].map(i =>
          (front[i] * front[3] + back[i] * back[3] * (1 - front[3])) / alpha
        ).concat(alpha) : [0, 0, 0, 0];
      };
      const luminance = pixel => {
        const channels = pixel.slice(0, 3).map(v => {
          v /= 255;
          return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
        });
        return channels[0] * .2126 + channels[1] * .7152 + channels[2] * .0722;
      };
      const selectors = '.ui-collection-route-option strong, .ui-collection-route-option small, '
        + '.ui-collection-route-detail, .ui-collection-route-row legend, .ui-collection-route-feedback';
      return [...root.querySelectorAll(selectors)].filter(node => node.textContent.trim()).map(node => {
        const style = getComputedStyle(node);
        let foreground = rgba(style.color), background = [0, 0, 0, 0], opacity = 1;
        for (let parent = node; parent; parent = parent.parentElement) {
          const parentStyle = getComputedStyle(parent), groupOpacity = Number(parentStyle.opacity);
          const fill = rgba(parentStyle.backgroundColor);
          foreground = over(foreground, fill);
          background = over(background, fill);
          foreground[3] *= groupOpacity;
          background[3] *= groupOpacity;
          opacity *= groupOpacity;
        }
        const fg = luminance(over(foreground, [255, 255, 255, 1]));
        const bg = luminance(over(background, [255, 255, 255, 1]));
        return {text:node.textContent.trim(), tag:node.tagName, color:style.color, opacity,
          contrast:(Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05)};
      });
    }""")


@pytest.mark.parametrize("scenario,width", [
    ("draft", 971), ("editable", 971), ("locked", 971), ("locked", 390),
])
def test_light_collection_provider_labels_remain_readable_when_locked(routes_page, scenario, width):
    mock, page = routes_page
    page.set_viewport_size({"width": width, "height": 883})
    if scenario == "draft":
        page.locator("#ui-collection-routes-draft").evaluate("node => node.closest('details').open = true")
        card = _card(page, "draft")
    else:
        if scenario == "locked":
            mock.runs["route-run"].update(mode="history", status="completed")
            mock.runs["route-run"]["settings"]["collection_routes"] = {**ALL_API, "douyin": "local"}
        _open_run(page, pane="deep")
        card = _card(page)

    # Capture existing dark behavior to ensure the light override stays scoped.
    page.evaluate("document.documentElement.dataset.uiTheme = document.body.dataset.uiTheme = 'dark'")
    page.wait_for_function("getComputedStyle(document.body).backgroundColor === 'rgb(0, 0, 0)'")
    dark_before = _route_text_contrast(card)
    page.evaluate("document.documentElement.dataset.uiTheme = document.body.dataset.uiTheme = 'light'")
    readable = _route_text_contrast(card)
    assert len(readable) >= 42
    assert all(item["opacity"] == 1 for item in readable), readable
    assert all(item["contrast"] >= 4.5 for item in readable), readable
    assert all(item["color"] in {"rgb(24, 24, 27)", "rgb(39, 39, 42)"}
               for item in readable if item["tag"] == "STRONG")
    assert all(item["color"] == "rgb(82, 82, 91)" for item in readable if item["tag"] == "SMALL")
    assert card.locator("input:checked").count() == 7
    assert card.locator("input:disabled").count() == (14 if scenario == "locked" else 0)
    assert card.get_attribute("data-locked") == ("true" if scenario == "locked" else "false")
    assert not mock.writes
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.evaluate("document.documentElement.dataset.uiTheme = document.body.dataset.uiTheme = 'dark'")
    page.wait_for_function("getComputedStyle(document.body).backgroundColor === 'rgb(0, 0, 0)'")
    assert _route_text_contrast(card) == dark_before


@pytest.mark.parametrize("width,height,label", [(1440, 1000, "desktop"), (390, 844, "mobile")])
def test_collection_routes_fit_black_workbench_and_capture_screenshot(routes_page, width, height, label):
    _mock, page = routes_page
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("document.documentElement.dataset.uiTheme = document.body.dataset.uiTheme = 'dark'")
    _open_run(page)
    geometry = page.evaluate("""() => ({
      width: innerWidth, scroll: document.documentElement.scrollWidth,
      body: getComputedStyle(document.body).backgroundColor,
      html: getComputedStyle(document.documentElement).backgroundColor,
      overflowing: [...document.querySelectorAll('#ui-collection-routes-run fieldset, #ui-collection-routes-run label')]
        .filter(node => { const r = node.getBoundingClientRect(); return r.left < -1 || r.right > innerWidth + 1; })
        .map(node => node.tagName)
    })""")
    assert geometry["scroll"] <= geometry["width"]
    assert geometry["overflowing"] == []
    assert geometry["body"] == "rgb(0, 0, 0)"
    assert geometry["html"] == "rgb(0, 0, 0)"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS / f"collection-routes-{label}.png"), full_page=True)
