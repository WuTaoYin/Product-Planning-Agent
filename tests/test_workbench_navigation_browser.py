"""Navigation regressions in the real research UI with isolated local API data.

Assert avoided reloads, requests and DOM work rather than machine-dependent timings.
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from test_chat_frontend_browser import EDGE, STATIC, MockState, _handler, _response

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional browser dependency
    sync_playwright = None


class NavigationState(MockState):
    def __init__(self):
        super().__init__()
        self.requests = []
        self.runs = {}
        self.stage_indexes = {}
        for run_id in ("nav-run", "other-run"):
            self.runs[run_id] = {
                "id": run_id, "project_id": 11, "category": "Navigation fixture",
                "selected": "Fixture product", "mode": "existing", "status": "completed",
                "category_scope": {"status": "confirmed"}, "results": {}, "stages": [],
            }
            # Start on a non-summary stage: wave1 is downloaded by the background
            # summary reader, not by loadRun's preferred-stage path.
            self.stage_indexes[run_id] = [
                {"stage": key, "title": key, "status": "completed", "result_available": True,
                 "snapshot_id": f"{run_id}-{key}-v1", "html_available": False}
                for key in ("collection_wave1", "wave1", "wave2", "planning")
            ]
        sample_run_id = "review-fixture"
        self.runs[sample_run_id] = {
            "id": sample_run_id, "project_id": 17, "category": "家居收纳 · 评论导入样本（27 条）",
            "selected": None, "mode": "existing", "status": "completed_with_gaps",
            "category_scope": {"status": "confirmed"},
            "sample_import": {"role": "default_comment_sample", "label": "项目导入样本 · 27 条评论",
                              "note": "第二波需先确认具体单品。"},
            "results": {"collection_wave1": {"comment_count": 27},
                        "cleaning_wave1": {"summary": {"input_count": 27, "retained_count": 25,
                                                       "removed_count": 2}}},
            "stages": [],
        }
        self.stage_indexes[sample_run_id] = [
            {"stage": stage, "title": stage, "status": "completed", "result_available": True,
             "snapshot_id": f"sample-{stage}-v1", "html_available": False}
            for stage in ("collection_wave1", "cleaning_wave1")
        ]

    def request_count(self, path):
        with self.lock:
            return self.requests.count(path)


def _research_html():
    """Exercise shared sources and ensure the served journey script stays in sync."""
    html = (STATIC / "research.html").read_text(encoding="utf-8")
    embedded_journey = re.search(r'<script data-workbench-ui="journey">([\s\S]*?)</script>', html)
    assert embedded_journey is not None
    journey_source = (STATIC / "ui-journey.js").read_text(encoding="utf-8")
    assert embedded_journey.group(1).strip() == journey_source.strip()
    for name in ("core", "liquid-nav", "grid", "chat"):
        html, replacements = re.subn(
            rf'<script data-workbench-ui="{name}">[\s\S]*?</script>',
            lambda _match, name=name: f'<script data-workbench-ui="{name}">\n'
            + (STATIC / f"ui-{name}.js").read_text(encoding="utf-8") + "\n</script>",
            html, count=1,
        )
        assert replacements == 1
    css = "\n".join((STATIC / name).read_text(encoding="utf-8") for name in (
        "ui-theme.css", "ui-research.css", "ui-journey.css", "ui-chat.css", "ui-light.css",
        "ui-restraint.css", "ui-type-scale.css", "ui-workbench.css", "ui-workbench-decision.css",
        "ui-workbench-pain.css", "ui-workbench-commerce.css"))
    html, replacements = re.subn(
        r'<style data-workbench-ui="theme">[\s\S]*?</style>',
        lambda _match: '<style data-workbench-ui="theme">\n' + css + "\n</style>",
        html, count=1,
    )
    assert replacements == 1
    return html.encode("utf-8")


def _text_contrast(locator):
    """Measure painted text after alpha backgrounds and ancestor opacity."""
    return locator.evaluate("""node => {
      const rgba = value => {
        const values = value.match(/[\\d.]+/g)?.map(Number) || [0,0,0,0];
        return [...values.slice(0,3), values[3] ?? 1];
      };
      const over = (front, back) => {
        const alpha = front[3] + back[3] * (1-front[3]);
        return alpha ? [...front.slice(0,3).map((value,index) =>
          (value*front[3]+back[index]*back[3]*(1-front[3]))/alpha),alpha] : [0,0,0,0];
      };
      const luminance = rgb => {
        const channels = rgb.slice(0,3).map(value => {
          value /= 255;
          return value <= .04045 ? value/12.92 : ((value+.055)/1.055)**2.4;
        });
        return channels[0]*.2126+channels[1]*.7152+channels[2]*.0722;
      };
      const style = getComputedStyle(node);
      let foreground = rgba(style.color), background = [0,0,0,0];
      for (let parent=node; parent; parent=parent.parentElement) {
        const parentStyle = getComputedStyle(parent), fill=rgba(parentStyle.backgroundColor);
        foreground=over(foreground,fill); background=over(background,fill);
        foreground[3]*=Number(parentStyle.opacity); background[3]*=Number(parentStyle.opacity);
      }
      const fg=luminance(over(foreground,[255,255,255,1]));
      const bg=luminance(over(background,[255,255,255,1]));
      return {color:style.color,contrast:(Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05)};
    }""")


def _navigation_handler(state):
    class Handler(_handler(state)):
        def do_GET(self):
            path = urlsplit(self.path).path
            with state.lock:
                state.requests.append(path)
            if path in {"/research", "/research.html"}:
                return _response(self, _research_html(), content_type="text/html; charset=utf-8")
            if path == "/review.html":
                # A small same-origin scene records the production parent's
                # visibility bridge and gives every document a unique identity.
                html = b'''<!doctype html><html><body><p>Local scene fixture</p><script>
                  window.__sceneId = crypto.randomUUID();
                  window.__visibility = [];
                  addEventListener('message', event => {
                    if(event.source === parent && event.origin === location.origin &&
                       event.data?.type === 'workbench:galaxy-visibility')
                      window.__visibility.push(event.data.active);
                  });
                </script></body></html>'''
                return _response(self, html, content_type="text/html; charset=utf-8")
            if path == "/api/v1/projects":
                return _response(self, {"projects": [
                    {"id": 17, "name": "评论导入示例"},
                    {"id": 11, "name": "Navigation fixture"},
                ]})
            if path == "/api/v1/projects/active":
                return _response(self, {"project": {"id": 11, "name": "Navigation fixture"}})
            if path == "/api/v1/research/runs":
                project_id = int(parse_qs(urlsplit(self.path).query).get("project_id", [11])[0])
                return _response(self, {"runs": [run for run in state.runs.values()
                                                  if run["project_id"] == project_id]})
            match = re.fullmatch(r"/api/v1/research/runs/([^/]+)(?:/stages(?:/([^/]+))?)?", path)
            if match and match.group(1) in state.runs:
                run_id, stage = match.groups()
                with state.lock:
                    run = copy.deepcopy(state.runs[run_id])
                    entries = copy.deepcopy(state.stage_indexes[run_id])
                if not path.endswith("/stages") and stage is None:
                    return _response(self, {"run": run})
                if stage is None:
                    return _response(self, {"stages": entries})
                entry = next((item for item in entries if item["stage"] == stage), None)
                if entry:
                    detail = {**entry, "result_origin": "registered_snapshot",
                              "payload": {"note": "Fixture stage " + stage}, "rows": []}
                    if stage == "wave1":
                        detail["rows"] = [{"id": f"evidence-{i:04d}", "comment": f"Source comment {i}"}
                                          for i in range(2500)]
                    return _response(self, detail)
                return _response(self, {"message": "Unknown fixture stage"}, 404)
            return super().do_GET()

    return Handler


@pytest.fixture(scope="module")
def navigation_browser():
    executable = Path(os.environ.get("MVP_BROWSER_EXECUTABLE", str(EDGE)))
    if sync_playwright is None or not executable.is_file():
        pytest.skip("Navigation regressions require Playwright and an installed browser")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=str(executable))
        yield browser
        browser.close()


@pytest.fixture
def navigation_page(navigation_browser):
    state = NavigationState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _navigation_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    context = navigation_browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        page.goto(base + "/research?run=nav-run#journey-collection", wait_until="domcontentloaded")
        page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'nav-run'")
        page.wait_for_function("window.__workbenchJourneySnapshot?.().summaryPending === 0 && window.__workbenchUiSnapshot?.().pending === 0")
        page.wait_for_function("document.querySelector('.ui-request-loader')?.hidden === true")
        yield state, page
        assert not errors
    finally:
        context.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_active_project_and_explicit_sample_links_resolve_independently(navigation_page):
    _, page = navigation_page
    base = f"http://{urlsplit(page.url).netloc}"
    page.goto(base + "/research", wait_until="domcontentloaded")
    page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'nav-run'")
    assert page.locator("#project").input_value() == "11"
    assert page.locator("#ui-default-comment-sample").is_hidden()

    page.goto(base + "/research?run=review-fixture#journey-collection-social", wait_until="domcontentloaded")
    page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'review-fixture'")
    assert page.locator("#project").input_value() == "17"
    sample = page.locator("#ui-default-comment-sample")
    sample.wait_for(state="visible")
    assert sample.get_by_role("heading").inner_text() == "项目导入样本 · 27 条评论"
    assert "25" in sample.inner_text()



def test_theme_preference_survives_reload(navigation_page):
    _state, page = navigation_page
    assert page.locator("html").get_attribute("data-ui-theme") == "light"
    toggle = page.locator(".ui-theme-toggle")
    toggle.click()
    assert page.locator("html").get_attribute("data-ui-theme") == "dark"
    assert page.evaluate("localStorage.getItem('workbench-theme-v3')") == "dark"
    page.reload(wait_until="domcontentloaded")
    page.locator(".ui-theme-toggle").wait_for()
    assert page.locator("html").get_attribute("data-ui-theme") == "dark"
    toggle.click()
    assert page.locator("html").get_attribute("data-ui-theme") == "light"


def test_light_brief_copy_is_readable_without_changing_dark_theme(navigation_page):
    _state, page = navigation_page
    _navigate(page, "brief")

    def colors():
        return page.evaluate("""() => Object.fromEntries([
          ['heading', '.ui-journey-head h2'],
          ['description', '.ui-journey-head p'],
          ['stepPosition', '.ui-step-position'],
          ['stepMessage', '.ui-step-message'],
          ['scopeTitle', '#ui-scope-summary > h2'],
          ['scopeValue', '#ui-scope-summary > p']
        ].map(([key, selector]) => [key, getComputedStyle(document.querySelector(selector)).color]))""")

    light = colors()
    assert light == {
        "heading": "rgb(9, 9, 11)",
        "description": "rgb(95, 96, 104)",
        "stepPosition": "rgb(82, 82, 91)",
        "stepMessage": "rgb(63, 63, 70)",
        "scopeTitle": "rgb(24, 24, 27)",
        "scopeValue": "rgb(39, 39, 42)",
    }

    page.locator("html").evaluate("element => element.setAttribute('data-ui-theme', 'dark')")
    page.wait_for_function("getComputedStyle(document.body).backgroundColor === 'rgb(0, 0, 0)'")
    dark = colors()
    assert dark["heading"] == "rgb(239, 241, 245)"
    support_color = page.locator(".ui-journey-head p").first.evaluate("""element => {
      const probe=document.createElement('span');probe.style.color='var(--ui-support)';
      element.append(probe);const color=getComputedStyle(probe).color;probe.remove();return color;
    }""")
    assert dark["description"] == support_color
    assert dark["stepPosition"] == "rgb(174, 183, 197)"
    assert dark["stepMessage"] == "rgb(196, 203, 213)"
    assert dark["scopeTitle"] == "rgb(240, 242, 246)"
    assert dark["scopeValue"] == "rgb(224, 228, 235)"


def test_light_research_text_contrast_is_consistent_across_journey_components(navigation_browser):
    """Dark-canvas component colors must not leak onto the light workbench."""
    styles = "\n".join((STATIC / name).read_text(encoding="utf-8") for name in (
        "ui-theme.css", "ui-research.css", "ui-journey.css", "ui-survey.css", "ui-light.css", "ui-restraint.css"))
    page = navigation_browser.new_page(viewport={"width": 1280, "height": 900})
    try:
        page.set_content(f'''<!doctype html><html data-ui-theme="light"><head><style>{styles}</style></head>
          <body data-ui-surface="research" class="ui-journey-ready">
            <main id="ui-journey-panes">
              <section class="ui-journey-pane">
                <details id="ui-deep-progress" class="ui-source-disclosure ui-deep-disclosure">
                  <summary><span class="ui-disclosure-title">本波进度</span><small class="ui-disclosure-meta">尚未开始</small></summary>
                  <p class="subtle">深研补充说明</p>
                </details>
                <section class="ui-empty-guidance"><h3>尚未生成结果</h3><p>补充说明内容</p><a href="#">开始</a></section>
                <section class="ui-candidate-panel" id="ui-decision-overview">
                  <h2>候选商品</h2><p>候选商品说明</p>
                  <div class="ui-quality-summary"><strong>12</strong><span>条证据</span></div>
                  <div class="ui-ranking-table"><table><tbody><tr><td>1</td><td>商品名称</td><td>候选说明</td></tr></tbody></table></div>
                  <button class="ui-candidate-expand">展开更多</button>
                </section>
                <div id="stages"><details class="ui-execution-stage running" open>
                  <summary><span class="ui-stage-label">正在执行</span><span class="ui-stage-state">进行中</span></summary>
                  <p class="ui-stage-full-title">采集阶段</p>
                </details></div>
                <section class="ui-survey-card"><div class="ui-survey-head"><h3>品类消费者问卷</h3></div>
                  <p class="ui-survey-copy">问卷说明文本</p><div class="ui-survey-actions"><button class="ui-survey-primary">生成问卷</button></div>
                </section>
                <section class="ui-step-guide"><div class="ui-step-copy"><span class="ui-step-position">下一步</span><p class="ui-step-message">补充研究范围</p></div>
                  <div class="ui-step-actions"><button class="ui-step-next">继续</button></div>
                </section>
              </section>
              <section id="ui-result-home" class="ui-journey-pane"><div id="result"><details class="stage-result-disclosure" open>
                <summary>结果说明与记录</summary><div class="stage-result-records"><div class="stage-result-record"><b>候选结果</b><span>可查看结果</span></div></div>
              </details></div></section>
            </main>
          </body></html>''')

        light = page.evaluate('''() => {
          const selectors = [
            '.ui-disclosure-title', '.ui-disclosure-meta', '.ui-deep-disclosure > summary',
            '.ui-empty-guidance h3', '.ui-empty-guidance p', '.ui-stage-label', '.ui-stage-state',
            '.ui-quality-summary strong', '.ui-candidate-panel td:nth-child(2)',
            '.ui-survey-card h3', '.ui-survey-copy', '.ui-survey-primary',
            '.ui-step-position', '.ui-step-message', '.ui-step-next', '.ui-candidate-expand',
            '.stage-result-disclosure > summary', '.stage-result-record b', '.stage-result-record span'
          ];
          return Object.fromEntries(selectors.map(selector => {
            const node = document.querySelector(selector);
            return [selector, node && getComputedStyle(node).color];
          }));
        }''')
        assert all(color and color not in {"rgb(220, 224, 231)", "rgb(200, 200, 206)",
                                           "rgb(148, 157, 170)", "rgb(150, 158, 172)",
                                           "rgb(240, 242, 247)", "rgb(241, 243, 247)"}
                   for color in light.values()), light
        assert light[".ui-disclosure-title"] == "rgb(24, 24, 27)"
        assert light[".ui-disclosure-meta"] == "rgb(82, 82, 91)"
        assert light[".ui-survey-primary"] == "rgb(255, 255, 255)"
        assert _text_contrast(page.locator(".ui-survey-primary"))["contrast"] >= 4.5
        assert light[".ui-step-next"] == "rgb(255, 255, 255)"
        assert _text_contrast(page.locator(".ui-step-next"))["contrast"] >= 4.5

        page.locator("html").evaluate("element => element.setAttribute('data-ui-theme', 'dark')")
        page.wait_for_function("getComputedStyle(document.querySelector('.ui-disclosure-title')).color === 'rgb(220, 224, 231)'")
        dark = page.evaluate('''() => ({
          title:getComputedStyle(document.querySelector('.ui-disclosure-title')).color,
          meta:getComputedStyle(document.querySelector('.ui-disclosure-meta')).color,
          survey:getComputedStyle(document.querySelector('.ui-survey-card h3')).color
        })''')
        assert dark == {
            "title": "rgb(220, 224, 231)",
            "meta": "rgb(148, 157, 170)",
            "survey": "rgb(238, 240, 245)",
        }
    finally:
        page.close()


def _navigate(page, key):
    route = "collection-social" if key == "collection" else key
    primary = page.locator(f'.ui-primary-nav [data-ui-journey="{route}"]')
    if primary.count():
        primary.click()
        page.locator(f'.ui-primary-nav [data-ui-journey="{route}"][aria-current="page"]').wait_for()
        return
    else:
        menu = page.locator('#ui-utility-panel')
        if not menu.is_visible():
            page.locator('.ui-utility-toggle').click()
        menu.locator(f'[data-ui-journey="{key}"]').click()
    page.wait_for_function("key => window.__workbenchJourneySnapshot?.().key === key", arg=key)


def test_task_menu_uses_readable_solid_surface_and_hides_galaxy_shortcut(navigation_browser):
    styles = "\n".join((STATIC / name).read_text(encoding="utf-8") for name in (
        "ui-theme.css", "ui-research.css", "ui-journey.css", "ui-light.css",
        "ui-restraint.css", "ui-type-scale.css"))
    page = navigation_browser.new_page(viewport={"width": 900, "height": 700})
    try:
        page.set_content(f'''<!doctype html><html data-ui-theme="light"><head><style>{styles}</style></head>
          <body data-ui-surface="research" class="ui-journey-ready">
            <a class="ui-galaxy-link" href="/review.html">评论星云</a>
            <div class="layout"><main class="main">
            <section class="card ui-run-summary"><a id="reviewGalaxy" class="review-link">查看评论星云</a></section>
            <section data-ui-journey-pane="decision" data-active="true"></section>
            </main></div>
            <div class="ui-run-nav-panel"><div class="ui-run-nav-actions">
              <button id="reload">刷新</button>
            </div></div>
          </body></html>''')
        summary = page.locator(".ui-run-summary")
        panel = page.locator(".ui-run-nav-panel")
        summary_style = summary.evaluate("element => ({background:getComputedStyle(element).backgroundColor, backdrop:getComputedStyle(element).backdropFilter, shadow:getComputedStyle(element).boxShadow})")
        assert summary_style["background"] == "rgb(255, 255, 255)"
        assert summary.evaluate("element => getComputedStyle(element).backgroundImage") == "none"
        assert summary_style["backdrop"] == "none"
        assert "inset" not in summary_style["shadow"]
        panel_style = panel.evaluate("element => { const s=getComputedStyle(element); return {background:s.backgroundColor, backdrop:s.backdropFilter, border:s.borderTopColor, radius:s.borderTopLeftRadius, shadow:s.boxShadow}; }")
        assert panel_style["background"] == "rgb(255, 255, 255)"
        assert panel_style["border"] in {"rgb(224, 224, 229)", "rgb(228, 228, 231)"}
        assert panel_style["radius"] == "18px"
        assert panel_style["backdrop"] == "none"
        assert panel_style["shadow"] != "none" and "inset" not in panel_style["shadow"]
        assert "12px 30px" in panel_style["shadow"]
        reload_copy = _text_contrast(page.locator("#reload"))
        assert reload_copy["contrast"] >= 4.5, reload_copy
        shortcut = page.locator("#reviewGalaxy")
        assert not shortcut.is_visible()
        page.locator(".ui-run-nav-actions").evaluate("(actions, link) => actions.append(link)", shortcut.element_handle())
        assert not shortcut.is_visible()
        assert page.locator("#reload").is_visible()
        assert page.locator(".ui-galaxy-link").is_visible()
    finally:
        page.close()


def _primary_navigation_document(*, include_restraint=False):
    names = ["ui-theme.css", "ui-research.css", "ui-journey.css", "ui-chat.css"]
    if include_restraint:
        names.extend(["ui-light.css", "ui-restraint.css", "ui-type-scale.css"])
    styles = "\n".join((STATIC / name).read_text(encoding="utf-8") for name in names)
    liquid = (STATIC / "ui-liquid-nav.js").read_text(encoding="utf-8")
    core = (STATIC / "ui-core.js").read_text(encoding="utf-8")
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>{styles}</style></head>
      <body data-ui-surface="research" class="ui-journey-ready"><main class="layout" style="min-height:1800px"></main>
      <script>{liquid}</script><script>{core}</script></body></html>'''


@pytest.mark.parametrize(("width", "title_size", "number_size"), [(1440, "28px", "34px"), (390, "24px", "30px")])
def test_research_typography_uses_four_system_font_levels(navigation_browser, width, title_size, number_size):
    page = navigation_browser.new_page(viewport={"width": width, "height": 900})
    try:
        page.set_content(_primary_navigation_document(), wait_until="domcontentloaded")
        page.locator(".layout").evaluate("""layout => {
          layout.innerHTML = `<section id="typography-fixture">
            <h1>页面主标题</h1><h2>关键模块</h2><p>常规正文</p>
            <small class="hint-line">次要说明</small><label>字段名称</label>
            <div class="metrics"><div><b>14</b><span>连续打卡天数</span></div></div>
            <div class="detail">详细补充文本</div><div class="ui-journey-eyebrow">SECTION</div>
            <div class="chat-markdown"><code>token</code><pre>sample code</pre></div>
          </section>`;
        }""")
        metrics = page.evaluate("""() => {
          const style = selector => getComputedStyle(document.querySelector(selector));
          return {
            sizes:[...new Set([...document.body.querySelectorAll('*')].map(element => getComputedStyle(element).fontSize))].sort(),
            title:style('#typography-fixture h1').fontSize,
            body:style('#typography-fixture p').fontSize,
            meta:style('#typography-fixture small').fontSize,
            number:style('#typography-fixture .metrics b').fontSize,
            numberVariant:style('#typography-fixture .metrics b').fontVariantNumeric,
            detailFamily:style('#typography-fixture .detail').fontFamily,
            codeFamily:style('#typography-fixture code').fontFamily,
            eyebrow:{size:style('#typography-fixture .ui-journey-eyebrow').fontSize,transform:style('#typography-fixture .ui-journey-eyebrow').textTransform,style:style('#typography-fixture .ui-journey-eyebrow').fontStyle},
            style:{italic:[...document.body.querySelectorAll('*')].some(element => getComputedStyle(element).fontStyle === 'italic'), letterSpacing:[...new Set([...document.body.querySelectorAll('*')].map(element => getComputedStyle(element).letterSpacing))]}
          };
        }""")
        expected_sizes = sorted([title_size, "15px", "12px", number_size])
        assert metrics["sizes"] == expected_sizes
        assert metrics["title"] == title_size
        assert metrics["body"] == "15px"
        assert metrics["meta"] == "12px"
        assert metrics["number"] == number_size
        assert "tabular-nums" in metrics["numberVariant"]
        assert metrics["eyebrow"] == {"size": "12px", "transform": "none", "style": "normal"}
        assert not metrics["style"]["italic"]
        assert set(metrics["style"]["letterSpacing"]) <= {"0px", "normal"}
    finally:
        page.close()


def test_workbench_entrances_are_quiet_and_respect_reduced_motion(navigation_browser):
    styles = "\n".join((STATIC / name).read_text(encoding="utf-8") for name in (
        "ui-theme.css", "ui-research.css", "ui-journey.css", "ui-chat.css"))
    page = navigation_browser.new_page(viewport={"width": 1200, "height": 800})
    try:
        page.set_content(f'''<!doctype html><html><head><style>{styles}</style></head>
          <body data-ui-surface="research" class="ui-journey-ready">
            <section class="page active"></section>
            <main class="layout"></main>
            <div class="ui-journey-pane" data-active="true"></div>
            <iframe class="ui-journey-galaxy-frame"></iframe>
            <dialog class="chat-modal" open></dialog>
            <button class="bubble">词条</button>
            <div class="research-chat"><button class="chat-send">发送</button></div>
          </body></html>''')

        motion = page.evaluate("""() => {
          const flatten = rules => [...rules].flatMap(rule => [rule, ...(rule.cssRules ? flatten(rule.cssRules) : [])]);
          const rules = flatten([...document.styleSheets].flatMap(sheet => [...sheet.cssRules]));
          const names = ['ui-page-enter','ui-content-enter','ui-journey-enter','chat-message-in','chat-welcome-in','chat-modal-in'];
          const transforms = Object.fromEntries(names.map(name => {
            const keyframes = rules.find(rule => rule.type === CSSRule.KEYFRAMES_RULE && rule.name === name);
            return [name, keyframes ? [...keyframes.cssRules].map(frame => frame.style.transform).filter(Boolean) : null];
          }));
          return {
            pageAnimation: getComputedStyle(document.querySelector('.page')).animationName,
            paneAnimation: getComputedStyle(document.querySelector('.ui-journey-pane')).animationName,
            paneViewName: getComputedStyle(document.querySelector('.ui-journey-pane')).viewTransitionName,
            modalAnimation: getComputedStyle(document.querySelector('.chat-modal')).animationName,
            galaxyTransform: getComputedStyle(document.querySelector('.ui-journey-galaxy-frame')).transform,
            transforms
          };
        }""")
        assert motion["pageAnimation"] == "ui-page-enter"
        assert motion["paneAnimation"] == "none"
        assert motion["paneViewName"] == "none"
        assert motion["modalAnimation"] == "chat-modal-in"
        assert motion["galaxyTransform"] == "none"
        assert all(frames is not None for frames in motion["transforms"].values())
        assert all("translateY" not in " ".join(frames) for frames in motion["transforms"].values())

        page.locator(".bubble").hover()
        page.locator(".chat-send").hover()
        assert page.locator(".bubble").evaluate("element => getComputedStyle(element).transform") == "none"
        assert page.locator(".chat-send").evaluate("element => getComputedStyle(element).transform") == "none"

        page.emulate_media(reduced_motion="reduce")
        assert page.locator(".page").evaluate("element => getComputedStyle(element).animationName") == "none"
        assert page.locator(".chat-modal").evaluate("element => getComputedStyle(element).animationName") == "none"
    finally:
        page.close()


def test_navigation_and_project_popups_use_readable_solid_surfaces(navigation_browser):
    page = navigation_browser.new_page(viewport={"width": 460, "height": 800})
    try:
        page.set_content(_primary_navigation_document(include_restraint=True), wait_until="domcontentloaded")
        page.locator("html").evaluate("element => element.dataset.uiTheme = 'light'")
        page.evaluate("window.__workbenchJourneyNavigate = key => { window.__testJourney = key; };")
        utility = page.locator("#ui-utility-panel")
        utility.wait_for(state="attached")
        assert utility.evaluate("element => element.parentElement === document.body")
        assert utility.evaluate("element => getComputedStyle(element).position === 'fixed'")

        for cls in ("ui-utility-panel", "ui-project-list", "ui-project-create-menu"):
            if cls != "ui-utility-panel":
                    page.locator("body").evaluate("(body, cls) => { const popup = document.createElement('div'); popup.className = cls; popup.hidden = true; popup.textContent = 'popup'; if (cls === 'ui-project-create-menu') { const input = document.createElement('input'); const button = document.createElement('button'); popup.replaceChildren(input, button); } body.append(popup); }", cls)
            popup = page.locator("." + cls)
            style = popup.evaluate("element => { const s=getComputedStyle(element); return {background:s.backgroundColor, fill:s.backgroundImage, backdrop:s.backdropFilter, shadow:s.boxShadow, border:s.borderTopColor, radius:s.borderTopLeftRadius}; }")
            assert style["background"] == "rgb(255, 255, 255)", (cls, style)
            assert style["fill"] == "none", (cls, style)
            assert style["border"] in {"rgb(224, 224, 229)", "rgb(228, 228, 231)"}, (cls, style)
            assert style["radius"] == "18px", (cls, style)
            assert style["backdrop"] == "none", (cls, style)
            assert style["shadow"] != "none" and "inset" not in style["shadow"], (cls, style)
            assert "12px 30px" in style["shadow"], (cls, style)
            if cls == "ui-project-create-menu":
                for control in (popup.locator("input"), popup.locator("button")):
                    control_style = control.evaluate("""element => {
                      const style=getComputedStyle(element);
                      return {background:style.backgroundColor,backdrop:style.backdropFilter,shadow:style.boxShadow};
                    }""")
                    assert control_style["background"] in {
                        "rgb(255, 255, 255)", "rgb(244, 244, 245)", "rgba(255, 255, 255, 0.8)",
                    }, control_style
                    assert control_style["backdrop"] == "none", control_style
                    assert "inset" not in control_style["shadow"], control_style

        page.locator(".ui-utility-toggle").click()
        assert utility.is_visible()
        link = utility.locator('[data-ui-journey="history"]')
        page.wait_for_function("""() => {
          for (let node=document.querySelector('#ui-utility-panel [data-ui-journey="history"]');node;node=node.parentElement)
            if (getComputedStyle(node).opacity !== '1') return false;
          return true;
        }""")
        readable = _text_contrast(link)
        assert readable["contrast"] >= 4.5, readable
        link.click()
        page.wait_for_function("window.__testJourney === 'history'")
        assert page.locator(".ui-utility-toggle").get_attribute("aria-expanded") == "false"
    finally:
        page.close()


def test_primary_navigation_alignment_overflow_and_vertical_wheel(navigation_browser):
    page = navigation_browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content(_primary_navigation_document(), wait_until="domcontentloaded")
        page.wait_for_function("document.querySelector('.ui-liquid-water')?.width > 0")
        page.wait_for_function("document.querySelector('.ui-request-loader')?.hidden === true")
        social_tab = page.locator('.ui-primary-nav [data-ui-journey="collection-social"]')
        social_tab.locator('.ui-nav-status').evaluate("element => element.textContent = '正在执行'")
        social_tab.evaluate("element => { element.dataset.working = 'true'; element.dataset.navState = 'working'; }")
        page.wait_for_timeout(50)
        metrics = page.locator(".ui-primary-nav").evaluate("""nav => {
      const scroller = nav.querySelector('.ui-primary-scroll');
      const track = nav.querySelector('.ui-primary-track');
      const links = [...track.querySelectorAll('.ui-nav-link')];
      const current = nav.querySelector('[aria-current="page"]');
      const centerY = element => {
        const rect = element.getBoundingClientRect();
        return rect.top + rect.height / 2;
      };
      const navRect = nav.getBoundingClientRect();
      const canvasRect = nav.querySelector('.ui-liquid-water').getBoundingClientRect();
      return {
        navOverflowX: getComputedStyle(nav).overflowX,
        navOverflowY: getComputedStyle(nav).overflowY,
        scrollOverflowY: getComputedStyle(scroller).overflowY,
        groupCenter: (links[0].getBoundingClientRect().left + links.at(-1).getBoundingClientRect().right) / 2,
        viewportCenter: scroller.getBoundingClientRect().left + scroller.clientWidth / 2,
        iconLabelOffset: Math.abs(centerY(current.querySelector('.ui-nav-icon')) - centerY(current.querySelector('.ui-nav-label'))),
        canvasInset: [navRect.left - canvasRect.left, canvasRect.right - navRect.right, navRect.top - canvasRect.top, canvasRect.bottom - navRect.bottom],
      };
        }""")
        assert metrics["navOverflowX"] == "visible"
        assert metrics["navOverflowY"] == "visible"
        assert metrics["scrollOverflowY"] == "hidden"
        assert abs(metrics["groupCenter"] - metrics["viewportCenter"]) <= 1
        assert metrics["iconLabelOffset"] <= 1
        assert all(abs(inset - 14) <= 1 for inset in metrics["canvasInset"])

        nav = page.locator(".ui-primary-nav")
        scroller = page.locator(".ui-primary-scroll")
        nav_bounds = nav.bounding_box()
        page.mouse.move(nav_bounds["x"] + nav_bounds["width"] / 2, nav_bounds["y"] + nav_bounds["height"] / 2)
        page_scroll_y = page.evaluate("window.scrollY")
        page.mouse.wheel(0, 240)
        page.wait_for_timeout(50)
        assert nav.evaluate("element => element.scrollTop") == 0
        assert scroller.evaluate("element => element.scrollTop") == 0
        assert page.evaluate("window.scrollY") == page_scroll_y

        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(100)
        scroller.evaluate("element => element.scrollLeft = 0")
        assert social_tab.evaluate("element => element.getBoundingClientRect().left") >= scroller.bounding_box()["x"]
        rail_bounds = scroller.bounding_box()
        page.mouse.move(rail_bounds["x"] + rail_bounds["width"] / 2, rail_bounds["y"] + rail_bounds["height"] / 2)
        page.mouse.wheel(160, 0)
        scroller.evaluate("element => element.scrollLeft = element.scrollWidth")
        last = page.locator('.ui-primary-nav [data-ui-journey="discussion"]').bounding_box()
        viewport = scroller.bounding_box()
        assert last["x"] + last["width"] <= viewport["x"] + viewport["width"] + 1
        assert not errors
    finally:
        page.close()


def _setup_run(confirmed=False):
    scope = {
        "status": "confirmed" if confirmed else "pending", "original_request": "文创",
        "category": "博物馆文创", "description": "具有博物馆或文物来源的实体衍生品",
        "geography": "全国", "exclusions": ["普通无文化来源商品"],
    }
    if not confirmed:
        scope["ai_options"] = {
            "category": [{
                "value": scope["category"], "reason": "文化来源可核对",
                "recommended_scope": {key: scope[key] for key in ("description", "geography", "exclusions")},
            }],
            "description": [], "geography": [], "exclusions": [],
        }
    return {
        "id": "setup-run", "project_id": 11, "category": scope["category"] if confirmed else "文创",
        "mode": "live", "status": "created" if confirmed else "waiting_category_confirmation",
        "category_scope": scope, "results": {}, "stages": [], "events": [], "artifacts": [],
    }


class SetupState(NavigationState):
    def __init__(self):
        super().__init__()
        self.runs.clear()
        self.stage_indexes.clear()
        self.writes = []


def _setup_handler(state):
    class Handler(_navigation_handler(state)):
        def do_POST(self):
            path = urlsplit(self.path).path
            match = re.fullmatch(r"/api/v1/research/runs(?:/([^/]+)/(scope|start|collection-keywords))?", path)
            if path == "/api/v1/projects/active":
                return _response(self, {"project": {"id": json.loads(self.read_body())["project_id"]}})
            if match is None:
                return super().do_POST()
            run_id, operation = match.groups()
            body = json.loads(self.read_body() or b"{}")
            with state.lock:
                state.writes.append((path, body))
                if operation is None:
                    project_id = body["project_id"]
                    run_id = "setup-run" if not state.runs else f"setup-run-{len(state.runs) + 1}"
                    run = _setup_run()
                    run.update(id=run_id, project_id=project_id, category=body["category"], settings=body["settings"])
                    state.runs[run_id] = run
                    state.stage_indexes[run_id] = []
                elif operation == "collection-keywords":
                    subject = body.get("category") or body.get("selected")
                    return _response(self, {"draft_id": "d" * 32, "keywords": [subject],
                                            "context": {"wave": body.get("wave", 1), "category": subject, "scope": body},
                                            "generation": {"source": "deepseek"}})
                elif operation == "scope":
                    run = state.runs[run_id]
                    run["status"] = "created"
                    run["category"] = body["category"]
                    run["category_scope"] = {**body, "status": "confirmed"}
                else:
                    run = state.runs[run_id]
                    run["status"] = "running"
                    run["stages"] = [{"key": "collection_wave1", "title": "第一波采集", "status": "running"}]
                result = copy.deepcopy(state.runs[run_id])
            return _response(self, {"run": result})

    return Handler


@pytest.fixture
def setup_page(navigation_browser):
    """All reads and writes stay in an ephemeral server's in-memory fixture."""
    state = SetupState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _setup_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    context = navigation_browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        page.goto(base + "/research#journey-brief", wait_until="domcontentloaded")
        page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'brief' && document.querySelector('.ui-request-loader')?.hidden === true")
        yield state, page
        assert not errors
    finally:
        context.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _open_setup_run(mock, page, run, journey="brief"):
    with mock.lock:
        mock.runs[run["id"]] = copy.deepcopy(run)
        mock.stage_indexes[run["id"]] = []
    page.goto(page.url.split("/research", 1)[0] + f"/research?run={run['id']}#journey-{journey}", wait_until="domcontentloaded")
    page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'setup-run' && document.querySelector('.ui-request-loader')?.hidden === true")


@pytest.mark.parametrize("width,height,from_commerce", [(1920, 1080, False), (1366, 768, True)])
def test_merged_setup_creates_then_confirms_on_one_page_and_starts_once(setup_page, width, height, from_commerce):
    mock, page = setup_page
    page.set_viewport_size({"width": width, "height": height})
    assert page.evaluate("window.__workbenchJourneySnapshot().runId") is None
    assert page.locator('#ui-utility-panel [data-ui-journey="brief"]').count() == 1
    assert page.locator('[data-ui-journey="scope"], [data-ui-journey-pane="scope"]').count() == 0
    page.evaluate("window.__setupPane = document.querySelector('[data-ui-journey-pane=brief]')")
    if from_commerce:
        _navigate(page, "collection-commerce")
        commerce = page.locator("#wb-collection-page-commerce")
        commerce.locator("input[type=search]").fill("文创")
        commerce.get_by_role("button", name="开始采集").click()
        page.locator("#category").wait_for()
        assert page.locator("#category").input_value() == "文创"
    else:
        page.locator("#category").fill("文创")
    page.locator("#createRun").click()
    page.locator("#scopeSuggestions input").wait_for(state="visible")
    page.wait_for_function("!state.mutating && document.querySelector('.ui-request-loader')?.hidden === true")
    assert page.evaluate("window.__workbenchJourneySnapshot().key") == "brief"
    assert page.evaluate("document.getElementById('scopePanel').closest('[data-ui-journey-pane]') === window.__setupPane")
    assert [path for path, _body in mock.writes] == ["/api/v1/research/runs"]
    assert mock.writes[0][1]["category"] == "文创"
    assert mock.writes[0][1]["project_id"] == 11
    assert mock.writes[0][1]["settings"]["survey_enabled"] is False
    assert mock.writes[0][1].get("survey_path") is None
    assert page.locator("#ui-new-research").count() == 0
    assert not page.locator("#createRun").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#scopeSuggestions input").check()
    page.wait_for_function("state.collectionKeywordDrafts[1]?.draft_id && !state.collectionKeywordRequests[1]")
    page.locator("#scopeConfirm").click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'collection' && state.run?.status === 'running' && !state.mutating")
    destination = "collection-commerce" if from_commerce else "collection-social"
    page.wait_for_function("route => window.__workbenchJourneySnapshot?.().route === route", arg=destination)
    assert [path for path, _body in mock.writes] == [
        "/api/v1/research/runs", "/api/v1/research/runs/setup-run/collection-keywords",
        "/api/v1/research/runs/setup-run/scope",
        "/api/v1/research/runs/setup-run/start",
    ]
    scope = mock.writes[2][1]
    assert {key: value for key, value in scope.items() if key != "collection_plan"} == {
        "category": "博物馆文创", "description": "具有博物馆或文物来源的实体衍生品",
        "geography": "全国", "exclusions": ["普通无文化来源商品"],
    }
    assert scope["collection_plan"]["keywords"] == ["博物馆文创"]
    assert page.evaluate("document.querySelector('[data-ui-journey-pane=brief]') === window.__setupPane")


@pytest.mark.parametrize("queued", [False, True])
def test_confirmed_created_setup_restores_start_and_blocks_queued_dispatch(setup_page, queued):
    mock, page = setup_page
    run = _setup_run(confirmed=True)
    if queued:
        run["agent_dispatch"] = {"status": "queued", "operation": "start"}
    _open_setup_run(mock, page, run)
    start = page.locator('[data-ui-scope-start="true"]')
    start.wait_for(state="visible")
    assert "博物馆文创" in page.locator("#ui-scope-summary").inner_text()
    assert start.is_disabled() is queued
    assert page.locator("#start").is_disabled() is queued
    assert not mock.writes
    if queued:
        # Native disabled activation and the proxy both retain the original guard.
        start.evaluate("button => button.click()")
        assert not mock.writes
    else:
        start.click()
        page.wait_for_function("state.run?.status === 'running' && !state.mutating")
        assert [path for path, _body in mock.writes] == ["/api/v1/research/runs/setup-run/start"]


def test_legacy_scope_hash_and_navigation_alias_resolve_to_merged_brief(setup_page):
    mock, page = setup_page
    _open_setup_run(mock, page, _setup_run(), journey="scope")
    page.wait_for_function("location.hash === '#journey-brief' && window.__workbenchJourneySnapshot().key === 'brief'")
    page.evaluate("location.hash = 'journey-scope'")
    page.wait_for_function("location.hash === '#journey-brief'")
    _navigate(page, "collection")
    page.evaluate("window.__workbenchJourneyNavigate('scope')")
    page.wait_for_function("location.hash === '#journey-brief' && window.__workbenchJourneySnapshot().key === 'brief'")
    assert page.locator('[data-ui-journey-pane="brief"]').get_attribute("data-active") == "true"
    assert page.locator('[data-ui-journey-pane="scope"]').count() == 0
    assert not mock.writes


def test_scope_stage_failure_appears_on_merged_setup_navigation(setup_page):
    mock, page = setup_page
    run = _setup_run()
    run["status"] = "failed"
    run["stages"] = [{"key": "scope", "title": "研究范围", "status": "failed", "error": "Fixture scope failure"}]
    _open_setup_run(mock, page, run)
    guide = page.locator('[data-ui-step-guide="brief"]')
    guide.get_by_text("Fixture scope failure", exact=False).wait_for()
    assert not mock.writes


def test_review_link_tracks_selected_run_without_loading_an_embedded_page(navigation_page):
    state, page = navigation_page
    for run_id in ("nav-run", "other-run"):
        page.evaluate("async id => { await loadRun(id); }", run_id)
        link = page.locator("#reviewGalaxy").get_attribute("href")
        assert parse_qs(urlsplit(link).query)["run_id"] == [run_id]
    assert page.locator('iframe[src*="/review.html"]').count() == 0
    assert state.request_count("/review.html") == 0


@pytest.mark.parametrize("width", [1440, 390])
def test_brief_keeps_research_creation_and_history_separate(navigation_page, width):
    _state, page = navigation_page
    page.set_viewport_size({"width": width, "height": 900})
    _navigate(page, "brief")

    brief = page.locator(".ui-journey-pane[data-ui-journey-pane='brief']")
    assert brief.locator(".ui-brief-history").count() == 0
    assert brief.locator("#runs").count() == 0
    assert page.locator("#ui-new-research").count() == 0
    assert not page.locator("#createRun").is_visible()
    assert brief.evaluate("el => el.scrollWidth <= el.clientWidth")

    page.evaluate("window.__workbenchJourneyNavigate('history')")
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'history'")
    assert page.locator(".ui-journey-pane[data-ui-journey-pane='history'] #runs").count() == 1
    page.locator(".ui-journey-pane[data-ui-journey-pane='history'] .run").nth(1).click()
    page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'other-run'")


def test_opening_stage_reuses_downloaded_summary_snapshot(navigation_page):
    state, page = navigation_page
    path = "/api/v1/research/runs/nav-run/stages/wave1"
    assert state.request_count(path) <= 1
    _navigate(page, "decision")
    page.wait_for_function("state.tab === 'wave1' && state.stageDetails.wave1?.snapshot_id === 'nav-run-wave1-v1'")
    assert state.request_count(path) == 1
    _navigate(page, "collection")
    _navigate(page, "decision")
    assert state.request_count(path) == 1
    assert page.locator("#result").get_by_text("阶段完整明细", exact=True).count() == 1


def test_large_closed_result_builds_all_rows_once_when_opened(navigation_page):
    _state, page = navigation_page
    _navigate(page, "decision")
    detail = page.locator("#result > details").filter(has=page.get_by_text("阶段完整明细", exact=True))
    detail.wait_for(state="visible")
    assert detail.locator("table").count() == 0
    detail.locator(":scope > summary").click()
    detail.locator("tbody tr").last.wait_for(state="attached")
    assert detail.locator("tbody tr").count() == 2500
    assert detail.locator("tbody tr").last.inner_text() == "evidence-2499\tSource comment 2499"
    detail.locator("table").evaluate("table => { window.__openedResultTable = table; }")
    detail.locator(":scope > summary").click()
    detail.locator(":scope > summary").click()
    assert detail.locator("table").evaluate("table => table === window.__openedResultTable")
    assert detail.locator("tbody tr").count() == 2500


@pytest.mark.parametrize("width", [1440, 390])
def test_nav_changes_once_without_smooth_scroll(navigation_page, width):
    _state, page = navigation_page
    page.set_viewport_size({"width": width, "height": 900})
    assert page.locator("#ui-journey-hero").count() == 0
    assert page.get_by_role("heading", name="文物文创 · 商品研究").count() == 0
    page.evaluate("""() => {
      window.__journeyEvents = []; window.__navScrolls = []; window.__navIntoView = [];
      addEventListener('workbench:journey', event => window.__journeyEvents.push(event.detail.key));
      const scrollTo = window.scrollTo.bind(window);
      window.scrollTo = (...args) => { window.__navScrolls.push(args); return scrollTo(...args); };
      const intoView = Element.prototype.scrollIntoView;
      Element.prototype.scrollIntoView = function(...args) {
        window.__navIntoView.push(args); return intoView.apply(this, args);
      };
    }""")
    for key in ("brief", "collection", "decision", "brief"):
        _navigate(page, key)
        assert page.locator(f'[data-ui-journey-pane="{key}"]').evaluate("pane => getComputedStyle(pane).animationName") == "none"
    assert page.evaluate("window.__journeyEvents") == ["brief", "collection", "decision", "brief"]
    assert page.evaluate("window.__navScrolls.every(args => typeof args[0] !== 'object' || args[0].behavior !== 'smooth')")
    assert page.evaluate("window.__navIntoView") == []


def test_manual_pane_switch_fades_old_and_new_views(navigation_page):
    _state, page = navigation_page
    page.evaluate("""() => {
      window.__journeyPaneAnimations = [];
      const animate = Element.prototype.animate;
      Element.prototype.animate = function(frames, options) {
        if (this.matches('.ui-journey-pane')) {
          window.__journeyPaneAnimations.push({
            pane:this.dataset.uiJourneyPane,
                frames:frames.map(frame => ({opacity:Number(frame.opacity),transform:frame.transform})),
            duration:options.duration,
            visiblePanes:[...document.querySelectorAll('.ui-journey-pane')].filter(pane => getComputedStyle(pane).display !== 'none').length
          });
        }
        return animate.call(this, frames, options);
      };
    }""")
    _navigate(page, "brief")
    animations = page.evaluate("window.__journeyPaneAnimations")
    assert [item["pane"] for item in animations] == ["collection", "brief"]
    assert animations[0]["frames"] == [{"opacity": 1, "transform": None}, {"opacity": 0, "transform": None}]
    assert animations[1]["frames"] == [{"opacity": 0, "transform": None}, {"opacity": 1, "transform": None}]
    assert [item["duration"] for item in animations] == [100, 180]
    assert all(item["visiblePanes"] == 1 for item in animations)
    assert page.locator('[data-ui-journey-pane="collection"]').evaluate("element => getComputedStyle(element).display") == "none"
    assert page.locator('[data-ui-journey-pane="brief"]').evaluate(
        "element => element.getAnimations().some(animation => animation.effect.getComputedTiming().progress < 1)"
    )


def test_rapid_pane_switch_commits_only_the_last_selection(navigation_page):
    _state, page = navigation_page
    page.evaluate("""() => {
      window.__journeyEvents = [];
      addEventListener('workbench:journey', event => window.__journeyEvents.push(event.detail.key));
      window.__workbenchJourneyNavigate('brief');
      window.__workbenchJourneyNavigate('decision');
    }""")
    page.wait_for_function("window.__workbenchJourneySnapshot?.().key === 'decision'")
    page.wait_for_timeout(220)
    assert page.evaluate("window.__journeyEvents") == ["decision"]
    assert page.locator('.ui-journey-pane[data-active="true"]').count() == 1
    assert page.locator('[data-ui-journey-pane="decision"]').is_visible()


def test_reduced_motion_skips_journey_pane_animation(navigation_page):
    _state, page = navigation_page
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("""() => {
      window.__journeyPaneAnimationCalls = 0;
      const animate = Element.prototype.animate;
      Element.prototype.animate = function(frames, options) {
        if (this.matches('.ui-journey-pane')) window.__journeyPaneAnimationCalls += 1;
        return animate.call(this, frames, options);
      };
    }""")
    _navigate(page, "brief")
    assert page.evaluate("window.__journeyPaneAnimationCalls") == 0
    assert page.locator('[data-ui-journey-pane="brief"]').evaluate("element => element.getAnimations().length") == 0


@pytest.mark.parametrize("width", [1440, 971, 390])
def test_header_controls_fit_when_switching_collection_channels(navigation_page, width):
    _state, page = navigation_page
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(reduced_motion="reduce")
    for route in ("collection-social", "collection-commerce"):
        _navigate(page, route)
        assert page.locator('.ui-primary-nav [aria-current="page"]').get_attribute("data-ui-journey") == route
        geometry = page.evaluate("""() => {
          const header = document.querySelector('.ui-sidebar').getBoundingClientRect();
          const controls = [...document.querySelectorAll('.ui-project-trigger,.ui-utility-toggle,.ui-run-nav-menu > summary')];
          return {viewport:innerWidth, scroll:document.documentElement.scrollWidth,
            visible:controls.every(element => {
              const bounds = element.getBoundingClientRect();
              return bounds.width > 0 && bounds.left >= header.left - 1 && bounds.right <= header.right + 1;
            })};
        }""")
        assert geometry["scroll"] <= geometry["viewport"] + 2
        assert geometry["visible"]


def _refresh_navigation_run(mock, page, *, status, stages):
    """Publish actual stage changes through the normal run loader."""
    with mock.lock:
        mock.runs["nav-run"]["status"] = status
        mock.runs["nav-run"]["stages"] = copy.deepcopy(stages)
        for stage in stages:
            key = stage.get("key") or stage.get("stage")
            entry = next((item for item in mock.stage_indexes["nav-run"] if item["stage"] == key), None)
            if entry:
                entry["status"] = stage["status"]
                entry["result_available"] = stage["status"] in {"completed", "completed_with_gaps"}
    page.evaluate("async () => { await loadRun('nav-run'); }")


def _assert_selection_state(page, value):
    page.wait_for_function(
        "value => window.__workbenchLiquidSnapshot?.().selectionState === value",
        arg=value,
    )
    assert page.locator('.ui-primary-nav [aria-current="page"]').get_attribute("data-nav-state") == value


def test_selected_stage_updates_glass_state_and_stops_sheen_when_finished(navigation_page):
    mock, page = navigation_page
    page.evaluate("window.__navDocumentToken = 'same-document'")
    _refresh_navigation_run(mock, page, status="running", stages=[
        {"key": "collection_wave1", "title": "采集", "status": "running"},
    ])
    _assert_selection_state(page, "working")
    label = page.locator('.ui-primary-nav [data-ui-journey="collection-social"] .ui-nav-label')
    assert label.evaluate("e => getComputedStyle(e).animationName") == "ui-nav-label-sheen"

    _refresh_navigation_run(mock, page, status="completed", stages=[
        {"key": "collection_wave1", "title": "采集", "status": "completed"},
    ])
    _assert_selection_state(page, "completed")
    assert label.evaluate("e => getComputedStyle(e).animationName") == "none"
    assert page.locator('.ui-primary-nav [aria-current="page"]').get_attribute("data-ui-journey") == "collection-social"
    assert page.evaluate("window.__navDocumentToken") == "same-document"


def test_failed_deep_stage_remains_visible_while_collection_is_running(navigation_page):
    mock, page = navigation_page
    _refresh_navigation_run(mock, page, status="running", stages=[
        {"key": "collection_wave1", "title": "第一波采集", "status": "completed"},
        {"key": "collection_wave2", "title": "第二波采集", "status": "running"},
        {"key": "wave2", "title": "第二波分析", "status": "failed", "error": "Fixture stage failed"},
    ])
    _assert_selection_state(page, "completed")
    _navigate(page, "deep")
    page.locator('[data-ui-step-guide="deep"] .ui-step-message').get_by_text("Fixture stage failed", exact=False).wait_for()
    _navigate(page, "collection")
    _assert_selection_state(page, "completed")


def test_pending_workflow_does_not_inherit_run_completion(navigation_page):
    mock, page = navigation_page
    _refresh_navigation_run(mock, page, status="completed", stages=[
        {"key": "collection_wave1", "title": "未执行的采集", "status": "pending"},
    ])
    _assert_selection_state(page, "idle")
    assert page.locator('.ui-primary-nav [data-ui-journey="collection-social"] .ui-nav-label').evaluate(
        "e => getComputedStyle(e).animationName"
    ) == "none"


def test_chat_glass_state_survives_research_poll_and_clears_for_another_run(navigation_page):
    _mock, page = navigation_page
    _navigate(page, "discussion")
    page.wait_for_function("window.WorkbenchChat?.snapshot().loading === false")
    page.evaluate("""() => {
      window.dispatchEvent(new CustomEvent('workbench:chat-activity', {detail:{
        runId:'nav-run',conversationId:'state-fixture',busy:true,status:'running',navState:'working'
      }}));
      window.dispatchEvent(new CustomEvent('workbench:journey-status', {detail:{
        runId:'nav-run',discussion:'多轮对话',working:{discussion:false},states:{discussion:'idle'}
      }}));
    }""")
    _assert_selection_state(page, "working")
    page.evaluate("""() => {
      window.dispatchEvent(new CustomEvent('workbench:chat-activity', {detail:{
        runId:'nav-run',conversationId:'state-fixture',busy:false,status:'completed',navState:'completed'
      }}));
      window.dispatchEvent(new CustomEvent('workbench:journey-status', {detail:{
        runId:'nav-run',discussion:'多轮对话',working:{discussion:false},states:{discussion:'idle'}
      }}));
    }""")
    _assert_selection_state(page, "completed")
    page.evaluate("""() => window.dispatchEvent(new CustomEvent('workbench:chat-activity', {detail:{
      runId:'nav-run',conversationId:'state-fixture',busy:false,status:'failed',navState:'error'
    }}))""")
    _assert_selection_state(page, "error")
    page.evaluate("async () => { await loadRun('other-run'); }")
    _assert_selection_state(page, "idle")
    page.evaluate("""() => window.dispatchEvent(new CustomEvent('workbench:chat-activity', {detail:{
      runId:'nav-run',conversationId:'state-fixture',busy:true,status:'running',navState:'working'
    }}))""")
    _assert_selection_state(page, "idle")


def test_real_chat_turn_drives_working_then_completed_glass(navigation_page):
    mock, page = navigation_page
    mock.hold_events = True
    try:
        _navigate(page, "discussion")
        page.wait_for_function("window.WorkbenchChat?.snapshot().loading === false")
        page.locator(".chat-composer textarea").fill("请核对当前研究证据")
        page.get_by_role("button", name="发送消息", exact=True).click()
        _assert_selection_state(page, "working")
        assert page.locator('.ui-primary-nav [data-ui-journey="discussion"] .ui-nav-label').evaluate(
            "e => getComputedStyle(e).animationName"
        ) == "ui-nav-label-sheen"
        mock.release_events.set()
        page.wait_for_function("window.WorkbenchChat?.snapshot().activeTurn === null")
        _assert_selection_state(page, "completed")
        assert page.locator('.ui-primary-nav [data-ui-journey="discussion"] .ui-nav-label').evaluate(
            "e => getComputedStyle(e).animationName"
        ) == "none"
    finally:
        mock.release_events.set()


def test_category_and_product_research_are_submitted_to_their_own_projects(setup_page):
    mock, page = setup_page
    tracks = page.locator('input[name="researchTrack"]')
    assert tracks.evaluate_all("inputs => inputs.map(input => input.value)") == ["category", "product"]

    page.locator("#category").fill("办公文具")
    page.locator("#createRun").click()
    page.wait_for_function("window.__workbenchJourneySnapshot()?.runId === 'setup-run' && !state.mutating")

    page.locator(".ui-project-trigger").click()
    page.get_by_role("option", name="评论导入示例", exact=True).click()
    page.wait_for_function("document.getElementById('project').value === '17' && !state.mutating")
    assert page.evaluate("window.__workbenchJourneySnapshot()?.runId") is None
    page.locator('input[name="researchTrack"][value="product"]').check()
    assert page.locator("#researchSubjectLabel").inner_text() == "具体商品"
    page.locator("#category").fill("可叠放笔筒")
    page.locator("#createRun").click()
    page.wait_for_function("window.__workbenchJourneySnapshot()?.runId === 'setup-run-2' && !state.mutating")

    creations = [body for path, body in mock.writes if path == "/api/v1/research/runs"]
    assert [(body["project_id"], body["category"], body["settings"]["research_track"]) for body in creations] == [
        (11, "办公文具", "category"), (17, "可叠放笔筒", "product"),
    ]
    assert all(body.get("survey_path") is None for body in creations)
    assert all(not body["settings"]["survey_enabled"] and not body["settings"]["survey_enabled_wave2"] for body in creations)


def test_deep_record_keeps_its_panel_and_collapses_without_overflow(navigation_page):
    mock, page = navigation_page
    with mock.lock:
        mock.runs['nav-run']['selection_decision'] = {
            'selected': '冰箱贴', 'actor': 'user',
            'authorization': '用户确认此产品，继续第二波研究',
            'time': '2026-11-12T00:15:00+08:00',
        }
        mock.runs['nav-run']['collection_progress'] = {
            'wave1': {'douyin': {
                'platform': 'douyin', 'phase': 'comments_complete', 'actual_comments': 64,
                'message': 'WAVE1_PROGRESS_MARKER',
            }},
            'wave2': {'douyin': {
                'platform': 'douyin', 'phase': 'comments_complete', 'actual_comments': 128,
                'message': 'WAVE2_PROGRESS_MARKER',
            }},
        }
    page.evaluate("async () => { await loadRun('nav-run'); }")
    assert page.evaluate("window.__workbenchJourneyGateForRun(state.run)") == "deep"
    _navigate(page, 'collection')
    wave1 = page.locator('#collectionProgress > [data-ui-wave="wave1"]')
    wave2 = page.locator('#collectionProgress > [data-ui-wave="wave2"]')
    assert wave1.is_visible() and 'WAVE1_PROGRESS_MARKER' in wave1.inner_text()
    assert not wave2.is_visible()
    _navigate(page, 'deep')
    progress = page.locator('#ui-deep-progress')
    progress.locator(':scope > summary').click()
    wave2.wait_for(state='visible')
    assert wave2.is_visible() and 'WAVE2_PROGRESS_MARKER' in wave2.inner_text()
    assert not wave1.is_visible()
    stage = wave2.locator('.stage')
    stage.wait_for(state='visible')
    assert stage.bounding_box()['width'] >= progress.locator('#collectionProgress').bounding_box()['width'] - 2
    progress.locator(':scope > summary').click()
    _navigate(page, 'collection')
    assert wave1.is_visible() and 'WAVE1_PROGRESS_MARKER' in wave1.inner_text()
    assert not wave2.is_visible()
    _navigate(page, 'deep')
    progress.locator(':scope > summary').click()
    wave2.wait_for(state='visible')
    record = page.locator('#ui-selection-record')
    panel = page.locator('#selectionDecisionPanel')
    assert panel.count() == 1
    assert record.locator('#selectionDecisionPanel').count() == 1
    assert not panel.is_visible()
    record.locator(':scope > summary').click()
    panel.wait_for(state='visible')
    assert '用户确认此产品，继续第二波研究' in panel.inner_text()
    assert not record.evaluate("e => [...e.childNodes].some(n => n.nodeType === Node.TEXT_NODE && n.textContent.trim() === 'null')")
    record.locator(':scope > summary').click()
    panel.wait_for(state='hidden')
    record.locator(':scope > summary').focus()
    page.keyboard.press('Enter')
    panel.wait_for(state='visible')
    page.set_viewport_size({'width': 390, 'height': 844})
    for selector in ('#ui-deep-progress', '#ui-selection-record'):
        assert page.locator(selector).evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    with mock.lock:
        mock.runs['nav-run'].pop('selection_decision')
    page.evaluate("async () => { await loadRun('nav-run'); }")
    assert not record.is_visible()


def test_selected_product_routes_to_deep_while_wave2_collection_is_pending(navigation_page):
    _mock, page = navigation_page
    run = {
        "selected": "冰箱贴", "status": "running", "results": {},
        "stages": [{"key": "collection_wave2", "status": "running"}],
    }
    assert page.evaluate("run => window.__workbenchJourneyGateForRun(run)", run) == "deep"
    _navigate(page, "collection")
    assert "社交媒体数据抓取" in page.locator(
        '[data-ui-journey-pane="collection"] .ui-journey-head h2'
    ).inner_text()
    _navigate(page, "deep")
    assert page.locator("#ui-deep-overview").is_visible()
    assert page.locator("#ui-deep-progress").count() == 1


def _set_distinct_wave_records(mock):
    with mock.lock:
        mock.runs["nav-run"]["results"].update({
            "collection_wave1": {"product_count": 101, "comment_count": 201, "sources": [{
                "source_id": "source-wave1", "platform": "douyin", "kind": "comment",
                "record_count": 201, "status": "success", "wave_marker": "WAVE1_SOURCE_MARKER",
            }]},
            "collection_wave2": {"product_count": 12, "comment_count": 22, "sources": [{
                "source_id": "source-wave2", "platform": "bilibili", "kind": "comment",
                "record_count": 22, "status": "success", "wave_marker": "WAVE2_SOURCE_MARKER",
            }]},
            "cleaning_wave1": {"input_count": 201, "retained_count": 161, "removed_count": 39,
                               "semantic_pending_count": 1},
            "cleaning": {"input_count": 22, "retained_count": 17, "removed_count": 5,
                         "semantic_pending_count": 0},
        })


def test_wave_sources_cleaning_and_result_metrics_stay_with_their_view(navigation_page):
    mock, page = navigation_page
    _set_distinct_wave_records(mock)
    page.evaluate("async () => { await loadRun('nav-run'); }")
    for key, wave, expected in (("collection", "wave1", ["201", "161", "39", "1"]),
                                ("deep", "wave2", ["22", "17", "5", "0"]),
                                ("collection", "wave1", ["201", "161", "39", "1"])):
        _navigate(page, key)
        if key == "deep":
            page.locator("#ui-deep-progress").evaluate("e => e.open = true")
        group = page.locator(f'#dataQuality [data-ui-wave="{wave}"]')
        group.wait_for(state="visible")
        assert group.locator(".ui-quality-summary strong").all_text_contents() == expected
        other = "wave2" if wave == "wave1" else "wave1"
        assert not page.locator(f'#dataQuality [data-ui-wave="{other}"]').is_visible()
        assert ("品类" if wave == "wave1" else "单品") in page.locator("#dataQualityPanel h2").inner_text()
        group.locator(":scope > details").evaluate("e => e.open = true")
        group.locator(".ui-source-technical").evaluate("e => e.open = true")
        group.get_by_text(f'wave_marker：{wave.upper()}_SOURCE_MARKER', exact=True).wait_for(state="visible")
        assert f'{wave.upper()}_SOURCE_MARKER' in group.inner_text()
        assert f'{other.upper()}_SOURCE_MARKER' not in group.inner_text()

    for key, expected in (("decision", ["101", "201", "161", "1"]),
                          ("deep", ["12", "22", "17", "0"]),
                          ("decision", ["101", "201", "161", "1"])):
        _navigate(page, key)
        page.wait_for_function("key => state.tab === (key === 'deep' ? 'wave2' : 'wave1')", arg=key)
        assert page.locator("#metrics [data-ui-sample-metric] b").all_text_contents() == expected
        # A business render must be correct before the journey observer's next frame.
        assert page.evaluate("() => {renderResults();return [...document.querySelectorAll('#metrics [data-ui-sample-metric] b')].map(e=>e.textContent)}") == expected


def test_missing_wave2_records_do_not_fall_back_to_wave1(navigation_page):
    mock, page = navigation_page
    _set_distinct_wave_records(mock)
    with mock.lock:
        mock.runs["nav-run"]["results"].pop("collection_wave2")
        mock.runs["nav-run"]["results"].pop("cleaning")
    page.evaluate("async () => { await loadRun('nav-run'); }")
    _navigate(page, "deep")
    page.wait_for_function("state.tab === 'wave2'")
    assert page.locator("#metrics [data-ui-sample-metric]").count() == 0
    assert page.locator("#dataQualityPanel").get_attribute("hidden") is not None
    assert "201" not in page.locator("#ui-deep-overview").inner_text()
    _navigate(page, "decision")
    page.wait_for_function("state.tab === 'wave1'")
    assert page.locator("#metrics [data-ui-sample-metric] b").all_text_contents() == ["101", "201", "161", "1"]


@pytest.mark.parametrize(
    ("source_status", "content_count", "approved_count", "expected_title", "expected_detail"),
    [
        ("action_required", 0, 0, "采集会话未就绪", "专用 CDP 中未发现目标平台页面"),
        ("action_required", 3, 0, "采集会话未就绪", "已保留 3 条候选内容"),
        ("failed", 0, 0, "平台采集失败", "没有取得可审核内容"),
        ("empty", 0, 0, "检索无结果", "没有返回内容"),
        ("success", 8, 0, "内容审核后无对象放行", "已检索到 8 条内容"),
    ],
)
def test_social_comment_skip_explains_the_actual_blocking_stage(
    navigation_page, source_status, content_count, approved_count, expected_title, expected_detail,
):
    mock, page = navigation_page
    diagnostics = {
        "action_required": ("专用 CDP 中未发现目标平台页面，不操作其他浏览器标签。", ""),
        "failed": ("平台请求失败，未记录原始会话或敏感参数。", "ValueError"),
    }
    source_message, source_error_type = diagnostics.get(source_status, ("", ""))
    with mock.lock:
        mock.runs["nav-run"]["collection_progress"] = {"wave1": {"douyin": {
            "platform": "douyin", "phase": "comments_skipped", "target": 10,
            "actual_comments": 0, "content_count": content_count,
            "approved_count": approved_count, "source_status": source_status,
            "source_message": source_message, "source_error_type": source_error_type,
            "reviews": [], "message": "无对象通过内容相关性审核，软件未请求评论",
        }}}
    page.evaluate("async () => { await loadRun('nav-run'); }")
    text = page.locator("#collectionProgress .stage").first.inner_text()
    assert "抖音 · " + expected_title in text
    assert expected_detail in text
    if source_error_type:
        assert source_error_type in text
    assert "未放行 不采评论" not in text
