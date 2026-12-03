"""Browser regressions for the restrained light/dark workbench styling."""
from __future__ import annotations

import pytest

from test_workbench_navigation_browser import navigation_browser, navigation_page
from test_collection_routes_browser import _route_text_contrast


def _add_style_probe(page):
    page.evaluate("""() => {
      const probe = document.createElement('section');
      probe.id = 'ui-restraint-probe';
      probe.className = 'card ui-design-handoff';
      probe.innerHTML = `
        <h2>调研摘要</h2>
        <p>展示筛选后的真实样本和数据来源说明。</p>
        <small>辅助说明</small>
        <div class="ui-stat-strip">
          <div data-ui-metric-kind="text"><strong>样本量</strong><span>总计</span></div>
          <div data-ui-metric-kind="number"><strong>128</strong><span>有效记录</span></div>
        </div>
        <label>设计方向<input value="博物馆文创"></label>
        <details class="ui-design-materials"><summary>设计材料</summary><p>材料说明</p></details>
        <section class="ui-result-home"><div class="detail">结果材料内容</div></section>
        <div class="ui-collection-routes"><label class="ui-collection-route-option">
          <input type="radio" disabled><span><strong>TikHub API</strong><small>已配置</small></span>
        </label></div>
        <button class="primary">保存方案</button>
        <button class="danger">删除方案</button>`;
      document.querySelector('.layout > main.main').prepend(probe);
    }""")


def _set_theme(page, theme):
    page.evaluate("""theme => {
      document.documentElement.dataset.uiTheme = theme;
      document.body.dataset.uiTheme = theme;
    }""", theme)
    page.wait_for_function("theme => document.documentElement.dataset.uiTheme === theme", arg=theme)
    page.wait_for_function("""() => {
      for (let node = document.querySelector('#ui-restraint-probe'); node; node = node.parentElement)
        if (getComputedStyle(node).opacity !== '1') return false;
      return true;
    }""")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_workbench_has_four_type_sizes_and_semantic_action_colors(navigation_page, theme):
    _state, page = navigation_page
    page.set_viewport_size({"width": 971, "height": 883})
    _add_style_probe(page)
    _set_theme(page, theme)

    styles = page.locator("#ui-restraint-probe").evaluate("""root => {
      const read = selector => {
        const node = root.querySelector(selector), style = getComputedStyle(node);
        return {size:parseFloat(style.fontSize), family:style.fontFamily, numeric:style.fontVariantNumeric,
          color:style.color, background:style.backgroundColor, shadow:style.boxShadow,
          backdrop:style.backdropFilter, webkitBackdrop:style.getPropertyValue('-webkit-backdrop-filter')};
      };
      const panel = getComputedStyle(root);
      return {
        panel:{shadow:panel.boxShadow, backdrop:panel.backdropFilter,
          webkitBackdrop:panel.getPropertyValue('-webkit-backdrop-filter')},
        title:read('h2'), body:read('p'), meta:read('small'),
        chineseMetric:read('.ui-stat-strip > div:first-child strong'),
        number:read('.ui-stat-strip > div:nth-child(2) strong'),
        input:read('input:not([type=radio])'), disclosure:read('details'),
        result:read('.ui-result-home'), detail:read('.detail'),
        primary:read('button.primary'), danger:read('button.danger'),
      };
    }""")

    assert styles["title"]["size"] == 20
    assert styles["body"]["size"] == 14
    assert styles["meta"]["size"] == 12
    assert styles["chineseMetric"]["size"] == 14
    assert "mono" not in styles["chineseMetric"]["family"].lower()
    assert styles["number"]["size"] == 28
    assert "tabular-nums" in styles["number"]["numeric"]

    panel_shadow = page.locator("#ui-restraint-probe").evaluate("el => getComputedStyle(el).boxShadow")
    assert panel_shadow != "none" and "inset" not in panel_shadow
    assert "12px" not in panel_shadow and "30px" not in panel_shadow
    assert styles["panel"]["backdrop"] == "none"
    assert styles["panel"]["webkitBackdrop"] in {"", "none"}
    for key in ("input", "disclosure", "result", "detail"):
        assert styles[key]["backdrop"] == "none"
        assert styles[key]["webkitBackdrop"] in {"", "none"}
        assert "inset" not in styles[key]["shadow"]
    for key in ("input", "disclosure", "detail"):
        assert styles[key]["shadow"] == "none"

    assert styles["primary"]["background"] != styles["danger"]["background"]
    assert styles["danger"]["background"] == "rgb(220, 38, 38)"
    if theme == "light":
        assert styles["primary"]["color"] == "rgb(255, 255, 255)"
        assert styles["body"]["color"] == "rgb(28, 28, 30)"
        route_copy = _route_text_contrast(page.locator('#ui-restraint-probe'))
        assert len(route_copy) == 2
        assert all(item['contrast'] >= 4.5 and item['opacity'] == 1 for item in route_copy), route_copy
    else:
        assert styles["primary"]["color"] == "rgb(16, 24, 18)"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_workbench_style_probe_fits_mobile_without_horizontal_overflow(navigation_page, theme):
    _state, page = navigation_page
    page.set_viewport_size({"width": 390, "height": 844})
    _add_style_probe(page)
    _set_theme(page, theme)

    geometry = page.evaluate("""() => {
      const probe = document.querySelector('#ui-restraint-probe');
      const bounds = probe.getBoundingClientRect();
      return {viewport:innerWidth, document:document.documentElement.scrollWidth,
        left:bounds.left, right:bounds.right, width:bounds.width,
        sizes:[probe.querySelector('h2'),probe.querySelector('p'),probe.querySelector('small'),
          probe.querySelector('.ui-stat-strip > div:nth-child(2) strong')]
          .map(node => getComputedStyle(node).fontSize)};
    }""")
    assert geometry["document"] <= geometry["viewport"]
    assert geometry["left"] >= 0
    assert geometry["right"] <= geometry["viewport"]
    assert geometry["sizes"] == ["20px", "16px", "12px", "28px"]
