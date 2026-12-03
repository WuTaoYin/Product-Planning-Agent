"""Behavioral tests for the research workflow's step-by-step guide."""
from __future__ import annotations

import pytest

from test_workbench_navigation_browser import (
    _navigate,
    _open_setup_run,
    _setup_run,
    navigation_browser,
    navigation_page,
    setup_page,
)


PRIMARY_STEPS = ("brief", "collection", "deep", "planning", "discussion")


def _guide(page, key):
    return page.locator(f'.ui-step-guide[data-ui-step-guide="{key}"]')


def _next(page, key):
    return _guide(page, key).locator("[data-ui-step-next]")


def _prev(page, key):
    return _guide(page, key).locator("[data-ui-step-prev]")


def _focus_within(page, selector):
    return page.locator(selector).evaluate(
        "element => element === document.activeElement || element.contains(document.activeElement)"
    )



def test_primary_steps_follow_the_current_workbench_routes(navigation_page):
    _mock, page = navigation_page
    names = page.locator(".ui-step-guide[data-ui-step-guide]").evaluate_all(
        "nodes => nodes.map(node => node.dataset.uiStepGuide)"
    )
    assert tuple(names) == PRIMARY_STEPS
    assert _prev(page, "brief").is_hidden()
    assert _next(page, "discussion").is_hidden()
    assert _guide(page, "collection").is_hidden()

    _navigate(page, "brief")
    _next(page, "brief").click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().route === 'collection-social'")

    _navigate(page, "discussion")
    _prev(page, "discussion").click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'planning'")
    _next(page, "planning").click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'discussion'")



def test_first_step_guides_new_research_input_without_starting_a_run(setup_page):
    mock, page = setup_page
    assert page.evaluate("window.__workbenchJourneySnapshot().runId") is None

    _next(page, "brief").click()
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "brief"
    assert page.evaluate("document.activeElement?.id") == "category"
    assert not mock.writes


def test_pending_scope_guide_focuses_scope_without_submitting(setup_page):
    mock, page = setup_page
    _open_setup_run(mock, page, _setup_run())
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "brief"

    _next(page, "brief").click()
    assert _focus_within(page, "#scopePanel")
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "brief"
    assert not mock.writes


def test_confirmed_but_unstarted_run_guides_to_existing_start_control(setup_page):
    mock, page = setup_page
    _open_setup_run(mock, page, _setup_run(confirmed=True))

    _next(page, "brief").click()
    start = page.locator('[data-ui-scope-start="true"]')
    assert start.is_visible()
    assert start.evaluate("element => element === document.activeElement")
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "brief"
    assert not mock.writes



def test_decision_hides_selection_when_no_confirmation_is_available(setup_page):
    mock, page = setup_page
    run = _setup_run(confirmed=True)
    run["status"] = "completed"
    run["selected"] = None
    _open_setup_run(mock, page, run, journey="decision")
    assert page.locator("#confirmSection").is_hidden()
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "decision"
    assert not mock.writes



def test_decision_landing_preserves_pending_confirmation_without_submitting(setup_page):
    mock, page = setup_page
    run = _setup_run(confirmed=True)
    run["status"] = "waiting_product_confirmation"
    run["results"] = {"wave1": {"ranking": [{"category": "桌面收纳", "potential_score": 5}]}}
    _open_setup_run(mock, page, run, journey="decision")
    assert page.locator("#confirmSection").is_visible()
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "decision"
    assert page.evaluate("window.__workbenchJourneySnapshot().selected") is None
    assert all(path.endswith('/collection-keywords') for path, _body in mock.writes)


def test_failed_step_displays_failure_instead_of_waiting_copy(setup_page):
    mock, page = setup_page
    run = _setup_run(confirmed=True)
    run["status"] = "failed"
    run["error"] = "fixture_collection_failure"
    run["stages"] = [{"key": "collection_wave1", "title": "第一波采集", "status": "failed", "error": run["error"]}]
    _open_setup_run(mock, page, run, journey="collection")

    text = _guide(page, "collection").locator(".ui-step-message").inner_text()
    assert "fixture_collection_failure" in text
    assert "失败" in text
    assert not mock.writes



def test_old_comment_view_link_resolves_to_the_current_collection_tab(setup_page):
    mock, page = setup_page
    run = _setup_run(confirmed=True)
    _open_setup_run(mock, page, run, journey="galaxy1")

    assert page.evaluate("window.__workbenchJourneySnapshot().route") == "collection-social"
    assert page.locator("#wb-collection-page-social").is_visible()
    assert not mock.writes


def test_cancelled_run_guidance_does_not_claim_that_collection_is_active(setup_page):
    mock, page = setup_page
    run = _setup_run(confirmed=True)
    run["status"] = "cancelled"
    _open_setup_run(mock, page, run, journey="collection")

    text = _guide(page, "collection").locator(".ui-step-message").inner_text()
    assert "已取消" in text
    assert "正在采集" not in text
    assert not mock.writes



def test_manual_collection_tab_remains_open_when_background_gate_changes(navigation_page):
    _mock, page = navigation_page
    _navigate(page, "collection-commerce")
    page.evaluate(
        """async () => {
          state.run.status = 'waiting_product_confirmation';
          delete state.run.selected;
          window.__workbenchJourneySchedule();
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }"""
    )
    assert page.evaluate("window.__workbenchJourneySnapshot().route") == "collection-commerce"
    assert page.locator("#wb-collection-page-commerce").is_visible()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])

def test_visible_step_controls_fit_the_viewport(navigation_page, width, height):
    _mock, page = navigation_page
    page.set_viewport_size({"width": width, "height": height})

    for key in ("brief", "planning"):
        _navigate(page, key)
        button = _next(page, key)
        button.scroll_into_view_if_needed()
        bounds = button.bounding_box()
        assert bounds is not None
        assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width + 1
        assert bounds["y"] >= 0 and bounds["y"] + bounds["height"] <= height + 1
