"""Browser regressions for navigation GPU work while idle or covered."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional browser dependency
    sync_playwright = None


STATIC = Path(__file__).resolve().parents[1] / "src/mvp/static"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


@pytest.fixture(scope="module")
def rendering_browser():
    executable = Path(os.environ.get("MVP_BROWSER_EXECUTABLE", str(EDGE)))
    if sync_playwright is None or not executable.is_file():
        pytest.skip("Navigation rendering regressions require Playwright and a browser")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=str(executable))
        yield browser
        browser.close()


def _mount_navigation(page):
    page.set_content("""<!doctype html><html><head><style>
      body { margin:0; background:#000; }
      nav { position:relative; display:flex; width:440px; height:42px; }
      a { display:block; box-sizing:border-box; width:110px; height:42px; color:white; }
      canvas { position:absolute; top:-14px; left:-14px; pointer-events:none; }
    </style></head><body><nav>
      <a class="ui-nav-link" href="#first" aria-current="page">First</a>
      <a class="ui-nav-link" href="#second">Second</a>
      <a class="ui-nav-link" href="#third">Third</a>
    </nav></body></html>""")
    page.add_script_tag(content=(STATIC / "ui-liquid-nav.js").read_text(encoding="utf-8"))
    page.evaluate("""() => {
      const nav = document.querySelector('nav');
      nav.addEventListener('click', event => {
        const link = event.target.closest('a');
        if (!link) return;
        event.preventDefault();
        for (const item of nav.querySelectorAll('a')) item.removeAttribute('aria-current');
        link.setAttribute('aria-current', 'page');
      });
      window.__workbenchLiquidMount(nav);
    }""")
    page.wait_for_function("window.__workbenchLiquidSnapshot().frameCount > 0")
    assert page.evaluate("window.__workbenchLiquidSnapshot().webgl"), "The browser needs WebGL for this regression"


def _assert_stopped(page, expression):
    before = page.evaluate(expression)
    page.wait_for_timeout(350)
    assert page.evaluate(expression) == before


def test_liquid_navigation_sleeps_at_rest_and_wakes_on_interaction(rendering_browser):
    context = rendering_browser.new_context(viewport={"width": 800, "height": 600})
    try:
        page = context.new_page()
        _mount_navigation(page)
        page.wait_for_timeout(100)
        _assert_stopped(page, "window.__workbenchLiquidSnapshot().frameCount")

        page.mouse.move(45, 20)
        page.wait_for_function("window.__workbenchLiquidSnapshot().mouseStrength === 1")
        _assert_stopped(page, "window.__workbenchLiquidSnapshot().frameCount")

        page.locator('a[href="#third"]').click()
        page.wait_for_function("""() => {
          const s = window.__workbenchLiquidSnapshot();
          return s.moving && s.head - s.tail > 24 && s.head - s.tail <= 44.01;
        }""")
        page.wait_for_function("""() => {
          const s = window.__workbenchLiquidSnapshot();
          return !s.moving && s.ripples === 0 && s.droplets === 0;
        }""", timeout=8000)
        snapshot = page.evaluate("window.__workbenchLiquidSnapshot()")
        assert abs(snapshot["head"] - snapshot["target"]) < 0.5
        assert snapshot["head"] == snapshot["tail"]
        _assert_stopped(page, "window.__workbenchLiquidSnapshot().frameCount")

        page.mouse.move(600, 200)
        page.wait_for_function("window.__workbenchLiquidSnapshot().mouseStrength === 0")
        _assert_stopped(page, "window.__workbenchLiquidSnapshot().frameCount")
    finally:
        context.close()


def test_liquid_reduced_motion_positions_selection_without_a_loop(rendering_browser):
    context = rendering_browser.new_context(reduced_motion="reduce")
    try:
        page = context.new_page()
        _mount_navigation(page)
        page.locator('a[href="#third"]').click()
        page.wait_for_function("window.__workbenchLiquidSnapshot().target > 250")
        snapshot = page.evaluate("window.__workbenchLiquidSnapshot()")
        assert snapshot["head"] == snapshot["tail"] == snapshot["target"]
        assert not snapshot["moving"] and snapshot["ripples"] == 0
        _assert_stopped(page, "window.__workbenchLiquidSnapshot().frameCount")
    finally:
        context.close()


def test_background_grid_pauses_on_page_exit_and_resumes_on_return(rendering_browser):
    context = rendering_browser.new_context(viewport={"width": 800, "height": 600})
    try:
        page = context.new_page()
        page.set_content('<!doctype html><html><body data-ui-surface="research"></body></html>')
        page.add_script_tag(content=(STATIC / "ui-grid.js").read_text(encoding="utf-8"))
        page.wait_for_function("window.__uiGridSnapshot().frameCount >= 3")
        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        assert not page.evaluate("window.__uiGridSnapshot().running")
        _assert_stopped(page, "window.__uiGridSnapshot().frameCount")
        before = page.evaluate("window.__uiGridSnapshot().frameCount")
        page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        page.wait_for_function("before => window.__uiGridSnapshot().frameCount > before", arg=before)
        assert page.evaluate("window.__uiGridSnapshot().running")
    finally:
        context.close()


def test_background_grid_follows_pointer_without_spring_overshoot(rendering_browser):
    context = rendering_browser.new_context(viewport={"width": 800, "height": 600})
    try:
        page = context.new_page()
        page.set_content('<!doctype html><html><body data-ui-surface="research"></body></html>')
        page.add_script_tag(content=(STATIC / "ui-grid.js").read_text(encoding="utf-8"))
        page.wait_for_function("window.__uiGridSnapshot().frameCount >= 3")
        density = page.evaluate("""() => {
          const s = window.__uiGridSnapshot();
          return {spacing:s.spacing,nodeCount:s.nodeCount};
        }""")
        assert density["spacing"] <= 45 and density["nodeCount"] >= 280, density

        page.mouse.move(400, 300)
        page.wait_for_function("window.__uiGridSnapshot().pointerActive")
        page.wait_for_function("""() => {
          const s = window.__uiGridSnapshot();
          return Math.max(...s.nodes.map(node => Math.hypot(node.x-node.baseX,node.y-node.baseY))) > 8;
        }""")
        offsets = page.evaluate("""() => Array.from(window.__uiGridSnapshot().nodes, node =>
          Math.hypot(node.x-node.baseX,node.y-node.baseY)
        )""")
        assert max(offsets) <= 19.1
        index = offsets.index(max(offsets))

        page.evaluate("window.dispatchEvent(new Event('blur'))")
        page.wait_for_function("!window.__uiGridSnapshot().pointerActive")
        settling = []
        for _ in range(12):
            page.wait_for_timeout(50)
            settling.append(page.evaluate("""index => {
              const node = window.__uiGridSnapshot().nodes[index];
              return Math.hypot(node.x-node.baseX,node.y-node.baseY);
            }""", index))
        assert all(current <= previous + 0.05 for previous, current in zip(settling, settling[1:])), settling
        page.wait_for_function("""() => window.__uiGridSnapshot().nodes.every(node =>
          Math.hypot(node.x-node.baseX,node.y-node.baseY) < 0.1
        )""", timeout=5000)
    finally:
        context.close()


def _control_navigation_frames(page):
    """Drive animation time explicitly so interpolation tests do not race the CPU."""
    page.wait_for_timeout(100)
    page.evaluate("""() => {
      let now = performance.now(), next = 0;
      const queued = new Map();
      Object.defineProperty(performance, 'now', {configurable:true,value:() => now});
      window.requestAnimationFrame = callback => {
        const id = ++next; queued.set(id, callback); return id;
      };
      window.cancelAnimationFrame = id => queued.delete(id);
      window.__advanceNavigationFrame = elapsed => {
        // Keep individual frames realistic even when advancing a whole interval.
        let remaining = elapsed;
        do {
          const step = Math.min(remaining, 1000 / 60); now += step;
          const callbacks = [...queued.values()]; queued.clear();
          for (const callback of callbacks) callback(now);
          remaining -= step;
        } while (remaining > 1e-7);
        return {...window.__workbenchLiquidSnapshot(), pendingFrames:queued.size};
      };
    }""")


def _step_navigation_color(page, elapsed=0.001):
    return page.evaluate("elapsed => window.__advanceNavigationFrame(elapsed)", elapsed)


def _set_navigation_color(page, value):
    page.evaluate("value => document.querySelector('[aria-current=page]').dataset.navState = value", value)
    return _step_navigation_color(page)


def _assert_intermediate_color(actual, start, target):
    assert actual != pytest.approx(start, abs=1e-5)
    assert actual != pytest.approx(target, abs=1e-5)
    for channel, first, last in zip(actual, start, target):
        assert min(first, last) - 1e-5 <= channel <= max(first, last) + 1e-5


def test_working_glass_keeps_rippling_until_status_changes(rendering_browser):
    context = rendering_browser.new_context(viewport={"width": 800, "height": 600})
    try:
        page = context.new_page()
        _mount_navigation(page)
        _control_navigation_frames(page)
        idle = page.evaluate("window.__workbenchLiquidSnapshot()")
        neutral = [18 / 255] * 3
        blue = [37 / 255, 99 / 255, 235 / 255]
        assert idle["edgeColor"] == pytest.approx(neutral)
        assert idle["edgeStrength"] == pytest.approx(0.9)
        start = _set_navigation_color(page, "working")
        assert start["selectionState"] == "working"
        assert start["colorMoving"]
        assert start["edgeColor"] == pytest.approx(neutral)
        assert start["mouseStrength"] == 0

        midway = _step_navigation_color(page, 210)
        _assert_intermediate_color(midway["edgeColor"], neutral, blue)
        assert 0.9 < midway["edgeStrength"] < 1
        assert midway["colorMoving"] and midway["frameCount"] > start["frameCount"]

        # An unchanged poll must not restart an in-progress transition.
        _set_navigation_color(page, "working")
        finished = _step_navigation_color(page, 210)
        assert finished["edgeColor"] == pytest.approx(blue)
        assert finished["edgeStrength"] == pytest.approx(1)
        assert not finished["colorMoving"] and finished["pendingFrames"] == 1
        assert _step_navigation_color(page, 50)["frameCount"] > finished["frameCount"]

        _set_navigation_color(page, "completed")
        completed = _step_navigation_color(page, 420)
        assert completed["pendingFrames"] == 0
        assert _step_navigation_color(page, 1000)["frameCount"] == completed["frameCount"]
    finally:
        context.close()


def test_status_color_redirects_from_current_color_and_fades_to_neutral(rendering_browser):
    context = rendering_browser.new_context(viewport={"width": 800, "height": 600})
    try:
        page = context.new_page()
        _mount_navigation(page)
        _control_navigation_frames(page)
        _set_navigation_color(page, "working")
        blue_in_progress = _step_navigation_color(page, 160)
        redirected = _set_navigation_color(page, "error")
        assert redirected["selectionState"] == "error"
        assert redirected["edgeColor"] == pytest.approx(blue_in_progress["edgeColor"])
        assert redirected["edgeStrength"] == pytest.approx(blue_in_progress["edgeStrength"])
        assert redirected["colorMoving"]
        midpoint = _step_navigation_color(page, 210)
        red = [220 / 255, 38 / 255, 38 / 255]
        _assert_intermediate_color(midpoint["edgeColor"], redirected["edgeColor"], red)
        error = _step_navigation_color(page, 210)
        assert error["edgeColor"] == pytest.approx(red)
        assert not error["colorMoving"] and error["pendingFrames"] == 0

        _set_navigation_color(page, "completed")
        completed = _step_navigation_color(page, 420)
        assert completed["edgeColor"] == pytest.approx([20 / 255, 83 / 255, 45 / 255])
        assert completed["edgeStrength"] == pytest.approx(1)
        neutral_start = _set_navigation_color(page, "idle")
        assert neutral_start["selectionState"] == "idle" and neutral_start["colorMoving"]
        assert neutral_start["edgeStrength"] == pytest.approx(1)
        neutral_midpoint = _step_navigation_color(page, 210)
        assert 0.9 < neutral_midpoint["edgeStrength"] < 1
        neutral = _step_navigation_color(page, 210)
        assert neutral["edgeStrength"] == pytest.approx(0.9)
        assert not neutral["colorMoving"] and neutral["pendingFrames"] == 0
        assert _step_navigation_color(page, 1000)["frameCount"] == neutral["frameCount"]
    finally:
        context.close()


def test_reduced_motion_updates_status_color_in_one_frame(rendering_browser):
    context = rendering_browser.new_context(reduced_motion="reduce")
    try:
        page = context.new_page()
        _mount_navigation(page)
        _control_navigation_frames(page)
        for state, target in (
            ("working", [37 / 255, 99 / 255, 235 / 255]),
            ("completed", [20 / 255, 83 / 255, 45 / 255]),
            ("error", [220 / 255, 38 / 255, 38 / 255]),
        ):
            snapshot = _set_navigation_color(page, state)
            assert snapshot["selectionState"] == state
            assert snapshot["edgeColor"] == pytest.approx(target)
            assert snapshot["edgeStrength"] == pytest.approx(1)
            assert not snapshot["colorMoving"] and snapshot["pendingFrames"] == 0
            assert _step_navigation_color(page, 1000)["frameCount"] == snapshot["frameCount"]
    finally:
        context.close()
