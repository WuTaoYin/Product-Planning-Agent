"""Independent channel task contexts in the production workbench UI.

All endpoints are local fixtures; no collector or external service is invoked.
"""
from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from test_chat_frontend_browser import _response
from test_workbench_navigation_browser import NavigationState, _navigation_handler, navigation_browser

try:
    from playwright.sync_api import expect
except ImportError:
    expect = None


CHANNEL_PLATFORMS = {
    "social": ["douyin", "xiaohongshu", "bilibili", "weibo"],
    "commerce": ["taobao", "tmall", "jd"],
}


def _run(channel, *, status="running"):
    platform = CHANNEL_PLATFORMS[channel][0]
    return {
        "id": channel + "-run", "project_id": 11, "category": "文创独立采集",
        "selected": None, "mode": "live", "synthetic": False, "status": status,
        "created_at": "2026-11-29T01:00:00Z", "updated_at": "2026-11-29T01:00:00Z",
        "category_scope": {"status": "confirmed"},
        "settings": {"research_track": "category", "collection_channel": channel,
                     "platforms": [platform], "include_existing": False,
                     "collect_ecommerce_reviews": False},
        "collection_channel": channel, "collection_platforms": [platform],
        "research_track": "category", "artifacts": [],
        "results": {"collection_wave1": {
            "comment_count": 51 if channel == "social" else 0,
            "product_count": 0 if channel == "social" else 7,
        }},
        "collection_progress": {"wave1": {platform: {
            "platform": platform, "phase": "searching", "message": channel + " fixture running",
        }}},
        "stages": [{"key": "collection_wave1", "status": "running", "title": "独立采集"}],
    }


class ChannelState(NavigationState):
    def __init__(self, channels):
        super().__init__()
        self.runs = {channel + "-run": _run(channel) for channel in channels}
        self.stage_indexes = {run_id: [] for run_id in self.runs}
        self.created_settings = []
        self.channel_requests = []


def _handler(state):
    class Handler(_navigation_handler(state)):
        def do_GET(self):
            path = urlsplit(self.path).path
            match = re.fullmatch(r"/api/v1/research/runs/([^/]+)/(collection|voc)", path)
            if match:
                run_id, operation = match.groups()
                with state.lock:
                    state.channel_requests.append((run_id, operation))
                    run = copy.deepcopy(state.runs.get(run_id))
                if not run:
                    return _response(self, {"detail": "missing fixture task"}, 404)
                channel = run["settings"]["collection_channel"]
                if operation == "voc":
                    return _response(self, {"voc": {"core_pain_points": [], "review_count": 51},
                                            "data_source": {"availability": "available"}})
                social = channel == "social"
                return _response(self, {
                    "run_id": run_id, "available": True, "synthetic": False,
                    "social": {"total": 51 if social else 0, "rows": [],
                               "platforms": [{"label": "抖音", "count": 51}] if social else []},
                    "ecommerce": {"all_total": 0 if social else 7, "total": 0 if social else 7,
                                  "rows": [], "categories": [] if social else [{"label": "挂件", "count": 7}],
                                  "platforms": [], "price_bands": [], "charts": {}},
                    "downloads": {"comments": f"/{run_id}/comments.xlsx" if social else None,
                                  "products": None if social else f"/{run_id}/products.xlsx"},
                })
            return super().do_GET()

        def do_POST(self):
            path = urlsplit(self.path).path
            if path == "/api/v1/research/runs":
                body = json.loads(self.read_body() or b"{}")
                channel = body["settings"]["collection_channel"]
                run = _run(channel, status="waiting_category_confirmation")
                run["id"] = "new-" + channel + "-run"
                run["category"] = body["category"]
                run["settings"] = body["settings"]
                run["category_scope"] = {"status": "pending", "original_request": body["category"]}
                run["results"] = {}
                run["stages"] = []
                with state.lock:
                    state.created_settings.append(copy.deepcopy(body["settings"]))
                    state.runs[run["id"]] = run
                    state.stage_indexes[run["id"]] = []
                return _response(self, {"run": run}, 201)
            if path.endswith("/scope-options"):
                self.read_body()
                return _response(self, {"detail": "fixture stops at scope confirmation"}, 503)
            return super().do_POST()

    return Handler


@contextmanager
def _page(browser, channels, initial="social", route=None):
    state = ChannelState(channels)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    context = browser.new_context(viewport={"width": 1360, "height": 900})
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        page.goto(base + f"/research?run={initial}-run#journey-collection-{route or initial}",
                  wait_until="domcontentloaded")
        page.wait_for_function("window.__workbenchJourneySnapshot !== undefined")
        page.wait_for_function("window.__workbenchUiSnapshot?.().pending === 0")
        yield state, page
        assert not errors
    finally:
        context.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def _switch(page, channel):
    page.locator(f'.ui-primary-nav [data-ui-journey="collection-{channel}"]').click()
    expect(page.locator(f"#wb-collection-page-{channel}")).to_be_visible()


@pytest.mark.parametrize("initial,other", [("social", "commerce"), ("commerce", "social")])
def test_running_channels_restore_their_own_task_data_and_download(navigation_browser, initial, other):
    with _page(navigation_browser, ["social", "commerce"], initial=initial) as (state, page):
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg=initial + "-run")
        pane = page.locator(f"#wb-collection-page-{initial}")
        expect(pane.locator(".wb-grab")).to_be_disabled()
        pane.locator("input[type=search]").fill(initial + " keyword")
        _switch(page, other)
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg=other + "-run")
        other_pane = page.locator(f"#wb-collection-page-{other}")
        expect(other_pane.locator(".wb-grab")).to_be_disabled()
        expected_count = "51" if other == "social" else "7"
        expect(other_pane.locator(".wb-collection-total strong")).to_have_text(expected_count)
        expect(other_pane.locator("article.wb-collection-card .wb-export")).to_have_attribute("href", re.compile(other + r"-run/"))
        assert other + " fixture running" in other_pane.locator("article.wb-collection-card .wb-collection-status").inner_text()
        assert initial + " fixture running" not in other_pane.inner_text()
        assert page.url.endswith(f"?run={other}-run#journey-collection-{other}")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg=other + "-run")
        expect(other_pane.locator(".wb-collection-total strong")).to_have_text(expected_count)
        _switch(page, initial)
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg=initial + "-run")
        assert state.runs[initial + "-run"]["status"] == "running"
        assert state.runs[other + "-run"]["status"] == "running"


@pytest.mark.parametrize("initial,other", [("social", "commerce"), ("commerce", "social")])
def test_missing_channel_is_empty_and_can_start_while_other_channel_runs(navigation_browser, initial, other):
    with _page(navigation_browser, [initial], initial=initial) as (state, page):
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg=initial + "-run")
        _switch(page, other)
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === null")
        pane = page.locator(f"#wb-collection-page-{other}")
        expect(pane.locator(".wb-grab")).to_be_enabled()
        expect(pane.locator(".wb-collection-metric")).to_have_text("尚无已保存数据")
        assert pane.locator(".wb-platforms input:disabled").count() == 0
        assert pane.locator(".wb-export:visible").count() == 0
        assert page.locator("#project").input_value() == "11"
        pane.locator("input[type=search]").fill(other + " independent keyword")
        _switch(page, initial)
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg=initial + "-run")
        expect(page.locator(f"#wb-collection-page-{initial} .wb-grab")).to_be_disabled()
        _switch(page, other)
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === null")
        expect(pane.locator("input[type=search]")).to_have_value(other + " independent keyword")
        expect(pane.locator(".wb-grab")).to_be_enabled()
        pane.locator(".wb-grab").click()
        expect(page.locator("#createRun")).to_be_visible()
        checked = page.locator("#researchPlatforms input:checked").evaluate_all("items => items.map(item => item.value)")
        assert checked == CHANNEL_PLATFORMS[other]
        page.locator("#createRun").click()
        page.wait_for_function("id => window.__workbenchJourneySnapshot().runId === id", arg="new-" + other + "-run")
        submitted = state.created_settings[-1]
        assert submitted["collection_channel"] == other
        assert submitted["platforms"] == CHANNEL_PLATFORMS[other]
        assert submitted["collect_ecommerce_reviews"] is False
        assert submitted["include_existing"] is False
        assert state.runs[initial + "-run"]["status"] == "running"


def test_commerce_url_never_shows_social_task_results(navigation_browser):
    with _page(navigation_browser, ["social"], initial="social", route="commerce") as (_, page):
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === null")
        expect(page.locator("#wb-collection-page-commerce")).to_be_visible()
        expect(page.locator("#wb-collection-page-commerce .wb-grab")).to_be_enabled()
        expect(page.locator("#wb-collection-page-commerce .wb-collection-metric")).to_have_text("尚无已保存数据")
        assert page.locator("#wb-collection-page-commerce .wb-collection-total").count() == 0


def test_switching_to_empty_project_clears_both_channel_results(navigation_browser):
    with _page(navigation_browser, ["social", "commerce"]) as (_, page):
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === 'social-run'")
        page.locator("#wb-collection-page-social input[type=search]").fill("old project keyword")
        page.locator(".ui-project-trigger").click()
        page.get_by_role("option", name="评论导入示例", exact=True).click()
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === null")
        for channel in ("social", "commerce"):
            _switch(page, channel)
            pane = page.locator(f"#wb-collection-page-{channel}")
            expect(pane.locator(".wb-grab")).to_be_enabled()
            expect(pane.locator("input[type=search]")).to_have_value("")
            expect(pane.locator(".wb-collection-metric")).to_have_text("尚无已保存数据")
            assert pane.locator(".wb-export:visible").count() == 0


def test_empty_channel_refresh_preserves_project_and_can_return_to_running_task(navigation_browser):
    with _page(navigation_browser, ["social"]) as (_, page):
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === 'social-run'")
        _switch(page, "commerce")
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === null")
        assert page.locator("#project").input_value() == "11"
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("window.__workbenchUiSnapshot?.().pending === 0")
        expect(page.locator("#project")).to_have_value("11")
        expect(page.locator("#wb-collection-page-commerce")).to_be_visible()
        expect(page.locator("#wb-collection-page-commerce .wb-grab")).to_be_enabled()
        _switch(page, "social")
        page.wait_for_function("window.__workbenchJourneySnapshot().runId === 'social-run'")
        expect(page.locator("#wb-collection-page-social .wb-grab")).to_be_disabled()

