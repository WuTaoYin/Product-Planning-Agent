"""Browser regressions for the handoff from first-wave selection to second-wave collection."""
from __future__ import annotations

import copy
import json

from test_workbench_navigation_browser import _navigate, navigation_browser, navigation_page


def _second_wave_run(mock, *, status="running", stage_status="running"):
    with mock.lock:
        run = mock.runs["nav-run"]
        run["selected"] = "Fixture product"
        run["status"] = status
        run["results"] = {
            "collection_wave1": {"product_count": 9, "comment_count": 29},
            "collection_wave2": {"product_count": 13, "comment_count": 37},
        }
        run["collection_progress"] = {
            "wave1": {"douyin": {"platform": "douyin", "phase": "comments_complete",
                                  "target": 40, "actual_comments": 29, "message": "WAVE1_PROGRESS_MARKER"}},
            "wave2": {"douyin": {"platform": "douyin", "phase": "comments_complete",
                                  "target": 60, "actual_comments": 37, "message": "WAVE2_PROGRESS_MARKER"}},
        }
        run["stages"] = [
            {"key": "collection_wave2", "title": "第二波单品商品与竞品采集", "status": stage_status},
            {"key": "cleaning", "title": "第二波清洗", "status": "pending"},
            {"key": "wave2", "title": "第二波分析", "status": "pending"},
        ]
        mock.stage_indexes["nav-run"] = [
            {"stage": "collection_wave1", "title": "第一波采集", "status": "completed",
             "result_available": True, "snapshot_id": "nav-run-collection-wave1-v1", "html_available": False},
            {"stage": "wave1", "title": "第一波选品分析", "status": "completed",
             "result_available": True, "snapshot_id": "nav-run-wave1-v1", "html_available": False},
            {"stage": "collection_wave2", "title": "第二波单品商品与竞品采集", "status": stage_status,
             "result_available": False, "snapshot_id": None, "html_available": False},
            {"stage": "cleaning", "title": "第二波清洗", "status": "pending",
             "result_available": False, "snapshot_id": None, "html_available": False},
            {"stage": "wave2", "title": "第二波单品分析", "status": "pending",
             "result_available": False, "snapshot_id": None, "html_available": False},
            {"stage": "planning", "title": "产品优化", "status": "pending",
             "result_available": False, "snapshot_id": None, "html_available": False},
        ]
    return copy.deepcopy(run)


def _open_channel(page, channel):
    tab = page.locator(f'.ui-primary-nav [data-ui-journey="collection-{channel}"]')
    tab.click()
    page.locator(f'#wb-collection-page-{channel}').wait_for()


def _reload_fixture(page):
    page.evaluate("async () => { await loadRun('nav-run'); }")
    page.wait_for_function("!state.mutating && state.run?.id === 'nav-run'")
    page.wait_for_timeout(80)


def _serve_first_wave_choice_snapshot(mock, page):
    with mock.lock:
        entry = next(item for item in mock.stage_indexes["nav-run"] if item["stage"] == "wave1")
        entry["snapshot_id"] = "nav-run-wave1-choice-v1"

    def serve_snapshot(route):
        with mock.lock:
            entry = next(item for item in mock.stage_indexes["nav-run"] if item["stage"] == "wave1")
            detail = {**copy.deepcopy(entry), "result_origin": "registered_snapshot",
                      "payload": copy.deepcopy(mock.runs["nav-run"]["results"]["wave1"]), "rows": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(detail))

    page.route("**/api/v1/research/runs/nav-run/stages/wave1", serve_snapshot)


def test_selected_product_keeps_first_wave_collection_and_uses_deep_for_wave_two(navigation_page):
    mock, page = navigation_page
    _second_wave_run(mock, stage_status="completed")
    with mock.lock:
        run = mock.runs["nav-run"]
        run["stages"][1]["status"] = "completed"
        run["results"]["cleaning"] = {"retained_count": 37}
        for entry in mock.stage_indexes["nav-run"]:
            if entry["stage"] in {"collection_wave2", "cleaning"}:
                entry["status"] = "completed"
                entry["result_available"] = True
                entry["snapshot_id"] = f"nav-run-{entry['stage']}-v1"
    _reload_fixture(page)

    _open_channel(page, "social")
    pane = page.locator('[data-ui-journey-pane="collection"]')
    assert "社交媒体" in pane.locator(":scope > .ui-journey-head").inner_text()
    assert "Fixture product" in page.locator(".ui-current-product").inner_text()
    assert "社交媒体" in page.locator('.ui-primary-nav [data-ui-journey="collection-social"]').inner_text()
    wave1 = page.locator('#collectionProgress > [data-ui-wave="wave1"]')
    wave2 = page.locator('#collectionProgress > [data-ui-wave="wave2"]')
    assert wave1.is_visible() and "WAVE1_PROGRESS_MARKER" in wave1.inner_text()
    assert not wave2.is_visible()

    assert page.locator(".ui-journey-galaxy-frame").count() == 0
    _navigate(page, "deep")
    assert "单品深研" in page.locator('[data-ui-journey-pane="deep"] > .ui-journey-head').inner_text()
    progress = page.locator("#ui-deep-progress")
    if not progress.evaluate("element => element.open"):
        progress.locator(":scope > summary").click()
    assert progress.locator("#collectionProgressPanel").count() == 1
    assert page.locator('#collectionProgressPanel h2').inner_text() == "单品采集与清洗进度"
    assert wave2.is_visible() and "WAVE2_PROGRESS_MARKER" in wave2.inner_text()
    assert not wave1.is_visible()
    previous = page.locator('[data-ui-step-guide="deep"] [data-ui-step-prev]')
    assert "选品决策" in previous.inner_text()
    assert previous.get_attribute("data-ui-go") == "decision"

    _open_channel(page, "social")
    assert wave1.is_visible() and "WAVE1_PROGRESS_MARKER" in wave1.inner_text()
    assert not wave2.is_visible()


def test_each_wave_keeps_its_own_collection_layout_and_progress_data(navigation_page):
    mock, page = navigation_page
    _second_wave_run(mock)
    _reload_fixture(page)
    _open_channel(page, "social")

    pane = page.locator('[data-ui-journey-pane="collection"]')
    assert "社交媒体" in pane.locator(":scope > .ui-journey-head").inner_text()
    assert "社交媒体" in page.locator('.ui-primary-nav [data-ui-journey="collection-social"]').inner_text()

    def layout_signature():
        return page.locator("#ui-collection-home").evaluate("""home => ({
          display: getComputedStyle(home).display,
          columns: getComputedStyle(home).gridTemplateColumns,
          channels: [...document.querySelectorAll('[data-ui-journey-pane="collection"] .wb-collection-page')]
            .map(page => page.dataset.page),
          children: [...home.children].map(child => child.id),
          progressParent: document.getElementById('collectionProgressPanel').parentElement.id,
          qualityParent: document.getElementById('dataQualityPanel').parentElement.id,
          routesParent: document.getElementById('ui-collection-routes-run')?.parentElement.id || null,
        })""")

    collection_layout = layout_signature()
    assert collection_layout["display"] == "grid"
    assert collection_layout["channels"] == ["social", "commerce"]
    assert collection_layout["progressParent"] == "ui-collection-home"
    assert collection_layout["qualityParent"] == "ui-collection-home"
    wave1 = page.locator('#collectionProgress > [data-ui-wave="wave1"]')
    wave2 = page.locator('#collectionProgress > [data-ui-wave="wave2"]')
    assert wave1.is_visible() and "WAVE1_PROGRESS_MARKER" in wave1.inner_text()
    assert not wave2.is_visible()

    _navigate(page, "deep")
    deep = page.locator('[data-ui-journey-pane="deep"]')
    assert "单品深研" in deep.locator(":scope > .ui-journey-head").inner_text()
    progress = page.locator("#ui-deep-progress")
    if not progress.evaluate("element => element.open"):
        progress.locator(":scope > summary").click()
    assert progress.locator("#collectionProgressPanel").count() == 1
    assert "单品采集与清洗进度" in progress.inner_text()
    assert wave2.is_visible() and "WAVE2_PROGRESS_MARKER" in wave2.inner_text()
    assert not wave1.is_visible()
    assert page.evaluate("state.run.results.collection_wave1.comment_count") == 29
    assert page.evaluate("state.run.results.collection_wave2.comment_count") == 37

    _open_channel(page, "social")
    assert wave1.is_visible() and "WAVE1_PROGRESS_MARKER" in wave1.inner_text()
    assert not wave2.is_visible()
    assert page.evaluate("state.run.results.collection_wave1.comment_count") == 29
    assert page.evaluate("state.run.results.collection_wave2.comment_count") == 37


def test_selected_decision_cta_opens_deep_without_another_mutation(navigation_page):
    _mock, page = navigation_page
    page.route("**/api/v1/research/runs/**", lambda route: route.abort() if route.request.method == "POST" else route.continue_())
    _navigate(page, "decision")
    page.evaluate("state.run.selected = 'Fixture product'; window.__workbenchJourneySchedule()")
    page.wait_for_timeout(80)

    handoff = page.locator('#wb-commerce-decision [data-ui-go="deep"]').first
    handoff.wait_for()
    handoff.click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'deep'")
    assert not page.locator("#confirm").is_visible()


def test_product_confirmation_starts_once_and_opens_second_wave_deep_view(navigation_page):
    mock, page = navigation_page
    with mock.lock:
        run = mock.runs["nav-run"]
        run["selected"] = None
        run["status"] = "waiting_product_confirmation"
        run["results"] = {"wave1": {"ranking": [
            {"category": "Fixture product", "eligible_for_selection": True,
             "potential_score": 42, "hot_score": 51},
        ]}}
        run["stages"] = [{"key": "wave1", "title": "第一波选品分析", "status": "completed"}]
        mock.stage_indexes["nav-run"] = [
            {"stage": "collection_wave1", "title": "第一波采集", "status": "completed",
             "result_available": True, "snapshot_id": "nav-run-collection-wave1-v1", "html_available": False},
            {"stage": "wave1", "title": "第一波选品分析", "status": "completed",
             "result_available": True, "snapshot_id": "nav-run-wave1-v1", "html_available": False},
        ]
    _serve_first_wave_choice_snapshot(mock, page)
    _reload_fixture(page)
    _navigate(page, "decision")
    page.wait_for_function("state.run?.status === 'waiting_product_confirmation' && !document.getElementById('confirmSection').classList.contains('hidden')")
    assert page.locator("#wb-commerce-decision #confirmSection").is_visible()
    posted = []

    def accept_confirm(route):
        request = route.request
        if request.method == "POST":
            path = request.url.split("/api/v1/research", 1)[-1]
            posted.append((path, request.post_data_json))
            if path == "/runs/nav-run/collection-keywords":
                assert request.post_data_json == {"wave": 2, "selected": "Fixture product"}
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "draft_id": "d" * 32, "wave": 2,
                    "context": {"wave": 2, "category": "Navigation fixture", "scope": {
                        "category": None, "description": None, "geography": None,
                        "exclusions": None, "profile": None}, "selected": "Fixture product"},
                    "keywords": ["Navigation fixture Fixture product"],
                    "generation": {"source": "deepseek"},
                }))
                return
            if path == "/runs/nav-run/confirm":
                assert request.post_data_json["collection_plan"] == {
                    "draft_id": "d" * 32,
                    "keywords": ["Manually edited Fixture product"],
                    "target_comments_per_platform": 420,
                    "items_per_keyword": 17,
                    "comments_per_item": 63,
                }
                selected = request.post_data_json["selected"]
                with mock.lock:
                    run = mock.runs["nav-run"]
                    run["selected"] = selected
                    run["status"] = "running"
                    run["results"]["collection_wave2"] = {"product_count": 0, "comment_count": 0}
                    run["stages"] = [
                        {"key": "collection_wave2", "title": "第二波单品商品与竞品采集", "status": "running"},
                        {"key": "cleaning", "title": "第二波清洗", "status": "pending"},
                    ]
                    mock.stage_indexes["nav-run"].append({
                        "stage": "collection_wave2", "title": "第二波单品商品与竞品采集",
                        "status": "running", "result_available": False,
                        "snapshot_id": None, "html_available": False,
                    })
                    result = copy.deepcopy(run)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"run": result}))
                return
        route.continue_()

    page.route("**/api/v1/research/runs/**", accept_confirm)
    page.locator("#selection").select_option("Fixture product")
    page.wait_for_function("document.getElementById('wave2Keywords')?.value.includes('Fixture product')")
    page.locator("#wave2Keywords").fill("Manually edited Fixture product")
    page.locator("#wave2Target").fill("420")
    page.locator("#wave2Items").fill("17")
    page.locator("#wave2Comments").fill("63")
    page.locator("#confirm").click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'deep' && state.run?.selected === 'Fixture product' && !state.mutating")

    assert [path for path, _body in posted] == ["/runs/nav-run/collection-keywords", "/runs/nav-run/confirm"]
    pane = page.locator('[data-ui-journey-pane="deep"]')
    assert "单品深研" in pane.locator(":scope > .ui-journey-head").inner_text()
    assert "Fixture product" in page.locator(".ui-current-product").inner_text()
    page.locator('.ui-primary-nav [data-ui-journey="collection-social"]').click()
    page.locator('#wb-collection-page-social').wait_for()
    assert not page.locator("#wb-commerce-decision #confirmSection").is_visible()
    _navigate(page, "deep")


def test_waiting_for_first_wave_choice_keeps_first_wave_decision_gate(navigation_page):
    mock, page = navigation_page
    with mock.lock:
        run = mock.runs["nav-run"]
        run["selected"] = None
        run["status"] = "waiting_product_confirmation"
        run["results"] = {"wave1": {"ranking": [
            {"category": "Fixture product", "eligible_for_selection": True,
             "potential_score": 42, "hot_score": 51},
        ]}}
        run["stages"] = [{"key": "wave1", "title": "第一波选品分析", "status": "completed"}]
        mock.stage_indexes["nav-run"] = [
            {"stage": "collection_wave1", "title": "第一波采集", "status": "completed",
             "result_available": True, "snapshot_id": "nav-run-collection-wave1-v1", "html_available": False},
            {"stage": "wave1", "title": "第一波选品分析", "status": "completed",
             "result_available": True, "snapshot_id": "nav-run-wave1-v1", "html_available": False},
        ]
    _serve_first_wave_choice_snapshot(mock, page)
    _reload_fixture(page)
    _navigate(page, "decision")

    assert "选品决策" in page.locator('.ui-primary-nav [data-ui-journey="decision"]').inner_text()
    assert page.locator('#wb-commerce-decision .ui-candidate-panel').is_visible()
    assert page.locator('#wb-commerce-decision #confirmSection').is_visible()


def test_waiting_sources_without_second_wave_bundle_stays_in_second_wave_collection(navigation_page):
    mock, page = navigation_page
    run = _second_wave_run(mock, status="waiting_sources", stage_status="waiting")
    run["results"].pop("collection_wave2", None)
    with mock.lock:
        mock.runs["nav-run"] = run
    _reload_fixture(page)

    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "collection"
    pane = page.locator('[data-ui-journey-pane="collection"]')
    assert "社交媒体" in pane.locator(":scope > .ui-journey-head").inner_text()
    assert "Fixture product" in page.locator(".ui-current-product").inner_text()
    _navigate(page, "deep")
    assert "单品深研" in page.locator('[data-ui-journey-pane="deep"] > .ui-journey-head').inner_text()
    assert "来源" in page.locator("#runNotice").inner_text() or "等待" in page.locator("#runNotice").inner_text()


def test_second_wave_collection_failure_without_bundle_stays_on_second_wave(navigation_page):
    mock, page = navigation_page
    run = _second_wave_run(mock, status="failed", stage_status="failed")
    run["results"].pop("collection_wave2", None)
    run["error"] = "Fixture second-wave source failure"
    with mock.lock:
        mock.runs["nav-run"] = run
    _reload_fixture(page)

    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "collection"
    pane = page.locator('[data-ui-journey-pane="collection"]')
    assert "社交媒体" in pane.locator(":scope > .ui-journey-head").inner_text()
    assert "Fixture product" in page.locator(".ui-current-product").inner_text()
    assert "Fixture second-wave source failure" in page.locator("#runNotice").inner_text()
    _navigate(page, "deep")
    assert "单品深研" in page.locator('[data-ui-journey-pane="deep"] > .ui-journey-head').inner_text()

