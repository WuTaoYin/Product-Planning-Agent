"""Browser smoke tests for the two collection workbench pages."""
from __future__ import annotations

import copy
import sys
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


RUN_ID = "collection-run"
CATEGORIES = [{"label": "帆布包", "count": 55}, {"label": "冰箱贴", "count": 30}]
PRICE_BANDS = ("0–5 元", "5–10 元", "10–20 元", "20–30 元", "30–50 元", "50–100 元", "100 元以上")
PAINS = {
    "core_pain_points": [{"pain": "价格偏高", "comment_count": 4, "count": 4,
                          "review_status": "model_reviewed_not_ground_truth"},
                         {"pain": "我觉得这个款式不好看", "comment_count": 120},
                         {"pain": "包装漏发", "comment_count": 1},
                         {"pain": "到货破损", "comment_count": 90, "review_status": "needs_review"},
                         *({"pain": f"已复核主题 {index}", "comment_count": 26 - index}
                           for index in range(20))],
    "pending_pain_points": [{"pain": "待核主题", "comment_count": 100}],
    "review_count": 222,
}


class CollectionState(NavigationState):
    def __init__(self):
        super().__init__()
        self.run = {
            "id": RUN_ID, "project_id": 11, "category": "文物文创", "selected": None,
            "mode": "live", "status": "completed_with_gaps", "results": {
                "collection_wave1": {"comment_count": 230, "product_count": 85}},
            "stages": [
                {"key": "collection_wave1", "status": "completed"},
                {"key": "cleaning_wave1", "status": "completed"},
                {"key": "wave1", "status": "completed"},
            ],
            "settings": {}, "artifacts": [],
        }
        self.runs = {RUN_ID: self.run}
        self.stage_indexes = {RUN_ID: [
            {"stage": stage, "title": stage, "status": "completed", "result_available": True,
             "snapshot_id": stage + "-v1", "html_available": False}
            for stage in ("collection_wave1", "cleaning_wave1", "wave1", "planning")
        ]}


def _handler(state):
    class Handler(_navigation_handler(state)):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == f"/api/v1/research/runs/{RUN_ID}/collection":
                query = parse_qs(urlsplit(self.path).query)
                if query.get("price_band") == ["0"] and query.get("category") == ["帆布包"]:
                    total = 41
                    rows = [{"name": "帆布包低价样品", "category": "帆布包", "price_display": 4}]
                elif "category" in query:
                    total = 1 if query["category"][0] == "冰箱贴" else 2
                    rows = [{"name": query["category"][0] + "样品", "category": query["category"][0],
                             "price_display": "12 元", "sales_display": "200"}]
                else:
                    total, rows = 85, []
                comments = {
                    "total": 230, "rows": [], "platforms": [
                        {"label": "抖音", "count": 120}, {"label": "小红书", "count": 110}],
                }
                products = {
                    "all_total": 85, "total": total,
                    "rows": rows, "categories": CATEGORIES,
                    "platforms": [{"label": "淘宝", "count": 85}],
                    "price_bands": [{"label": "0–50元", "count": 55}],
                    "charts": {
                        "priced_product_count": 55,
                        "price_bands": [
                            {"label": label, "product_count": count, "product_share": count / 55}
                            for label, count in zip(PRICE_BANDS, (41, 0, 14, 0, 0, 0, 0))
                        ],
                        "category_price_bands": [{
                            "category": "帆布包", "total": 55, "priced_count": 55,
                            "bands": [{"id": index, "label": label, "count": count}
                                      for index, (label, count) in enumerate(zip(PRICE_BANDS, (41, 0, 14, 0, 0, 0, 0)))],
                        }],
                    },
                }
                export = "/products.xlsx"
                if "price_band" in query:
                    export = "/products.xlsx?category=%E5%B8%86%E5%B8%83%E5%8C%85&price_band=" + query["price_band"][0]
                return _response(self, {"run_id": RUN_ID, "available": True, "synthetic": False,
                                   "comment_reference": False, "social": comments, "ecommerce": products,
                                   "downloads": {"comments": "/comments.xlsx", "products": export}})
            if path.endswith("/voc"):
                return _response(self, {"voc": copy.deepcopy(PAINS), "data_source": {"availability": "available"}})
            return super().do_GET()

    return Handler


@pytest.fixture
def collection_page(navigation_browser):
    state = CollectionState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    context = navigation_browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run={RUN_ID}#journey-collection-social",
                  wait_until="domcontentloaded")
        page.wait_for_function("runId => window.__workbenchJourneySnapshot?.().runId === runId", arg=RUN_ID)
        yield page
        assert not errors
    finally:
        context.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


@pytest.mark.skipif(sys.platform != "win32", reason="Apple platforms may use installed system fonts")
def test_workbench_renders_its_portable_fonts_on_windows(collection_page):
    page = collection_page
    selectors = {
        '.ui-primary-nav [aria-current="page"] .ui-nav-label': 'NotoSansSC',
        '#wb-collection-page-social .wb-collection-total strong': 'Inter',
    }
    for selector in selectors:
        page.locator(selector).wait_for()
    page.evaluate('document.fonts.ready')
    cdp = page.context.new_cdp_session(page)
    cdp.send('DOM.enable')
    cdp.send('CSS.enable')
    root = cdp.send('DOM.getDocument')['root']['nodeId']
    for selector, family in selectors.items():
        element = cdp.send('DOM.querySelector', {'nodeId': root, 'selector': selector})['nodeId']
        fonts = cdp.send('CSS.getPlatformFontsForNode', {'nodeId': element})['fonts']
        assert any(font['isCustomFont'] and family in font['postScriptName'] for font in fonts), fonts


def test_collection_routes_and_social_pain_charts(collection_page):
    page = collection_page
    nav = page.locator(".ui-primary-nav")
    social = nav.locator('[data-ui-journey="collection-social"]')
    commerce = nav.locator('[data-ui-journey="collection-commerce"]')
    decision = nav.locator('[data-ui-journey="decision"]')
    expect(nav.locator(".ui-nav-label")).to_have_text(["社交媒体数据抓取", "电商平台数据抓取", "选品决策", "结果问答"])
    assert nav.locator('[data-ui-journey="collection-social"] .ui-nav-label').evaluate(
        "element => getComputedStyle(element).fontSize") == "21px"
    page.locator(".wb-collection-metric", has_text="230").wait_for()
    expect(page.locator("#wb-collection-page-social > :first-child input[type=search]")).to_be_visible()
    expect(page.locator(".wb-pain-cloud")).to_be_visible()
    cloud_terms = page.locator(".wb-pain-cloud-term")
    cloud_counts = [int(value) for value in cloud_terms.evaluate_all(
        "terms => terms.map(term => term.dataset.count)")]
    cloud_sizes = [float(value.removesuffix("px")) for value in cloud_terms.evaluate_all(
        "terms => terms.map(term => getComputedStyle(term).fontSize)")]
    assert cloud_counts == list(range(26, 6, -1))
    assert cloud_sizes == sorted(cloud_sizes, reverse=True)
    assert cloud_terms.count() == 20
    expect(page.locator(".wb-social-analysis")).not_to_contain_text("待核")
    expect(page.locator(".wb-social-analysis")).not_to_contain_text("我觉得")
    expect(page.locator(".wb-social-analysis")).not_to_contain_text("包装漏发")
    assert page.locator(".wb-pain-group-title").all_text_contents() == ["主要痛点"]
    sources = page.locator(".wb-platform-breakdown")
    expect(sources.get_by_text("抖音")).to_be_hidden()
    sources.get_by_text("评论来源").click()
    expect(sources.get_by_text("抖音")).to_be_visible()
    assert page.locator(".wb-collection-dialog").count() == 1
    expect(page.locator("#wb-commerce-decision")).to_be_hidden()
    assert page.locator(".wb-collection-pages, .ui-journey-galaxy-frame").count() == 0
    expect(commerce).to_have_css("-webkit-tap-highlight-color", "rgba(0, 0, 0, 0)")
    commerce.click()
    expect(commerce).to_have_attribute("aria-current", "page")
    expect(page.locator("#wb-collection-page-commerce input[type=search]")).to_be_visible()
    expect(page.get_by_role("region", name="选品决策", exact=True)).to_be_hidden()
    decision.click()
    expect(decision).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("region", name="选品决策", exact=True)).to_be_visible()
    expect(page.locator("#wb-collection-page-commerce")).to_be_hidden()
    page.reload(wait_until="domcontentloaded")
    expect(decision).to_have_attribute("aria-current", "page")
    social.click()
    expect(social).to_have_attribute("aria-current", "page")
    assert page.url.endswith("#journey-collection-social")
    page.go_back()
    expect(decision).to_have_attribute("aria-current", "page")
    base = page.url.split("#", 1)[0]
    for old in ("galaxy1", "galaxy2", "collection"):
        page.evaluate("route => { location.hash = 'journey-' + route }", old)
        expect(page).to_have_url(base + "#journey-collection-social")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")
    page.set_viewport_size({"width": 390, "height": 844})
    labels = nav.locator(".ui-nav-label").evaluate_all("""elements => elements.map(element => ({
        text: element.innerText,
        scrollWidth: element.scrollWidth,
        clientWidth: element.clientWidth,
        fontSize: getComputedStyle(element).fontSize,
    }))""")
    assert [item["text"] for item in labels] == ["社交媒体数据抓取", "电商平台数据抓取", "选品决策", "结果问答"]
    assert all(item["scrollWidth"] <= item["clientWidth"] + 1 for item in labels)
    assert all(item["fontSize"] == "16px" for item in labels)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")


def test_ecommerce_category_selection_persists_per_task_and_filters_detail(collection_page):
    page = collection_page
    nav = page.locator(".ui-primary-nav")
    social = nav.locator('[data-ui-journey="collection-social"]')
    commerce = nav.locator('[data-ui-journey="collection-commerce"]')
    commerce.click()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".wb-product-candidate", has_text="冰箱贴").click()
    assert page.locator(".wb-collection-dialog").is_visible()
    page.locator(".wb-collection-dialog-meta", has_text="1 条商品").wait_for()
    assert page.locator(".wb-collection-table tbody tr").count() == 1
    page.locator(".wb-category-filter summary").click()
    menu = page.locator(".wb-category-options").bounding_box()
    dialog = page.locator(".wb-collection-dialog").bounding_box()
    assert dialog["x"] <= menu["x"] and menu["x"] + menu["width"] <= dialog["x"] + dialog["width"]
    page.locator(".wb-category-options button", has_text="冰箱贴").click()
    page.locator(".wb-collection-dialog-actions button", has_text="加入备选").click()
    page.locator(".wb-dialog-close").click()
    page.reload(wait_until="domcontentloaded")
    page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'collection-run'")
    expect(commerce).to_have_attribute("aria-current", "page")
    assert page.locator(".wb-commerce-shortlist h4").inner_text() == "已选备选 · 1"
    assert page.locator(".wb-product-candidate.is-shortlisted", has_text="冰箱贴").count() == 1
    social.click()
    assert not page.locator(".wb-product-candidates").is_visible()
    commerce.click()
    assert page.locator(".wb-product-candidates").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")


def test_ecommerce_heatmap_filters_dialog_and_export_by_category_and_price(collection_page):
    page = collection_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator('.ui-primary-nav [data-ui-journey="collection-commerce"]').click()
    cell = page.get_by_role("button", name="查看帆布包，0–5 元，41 件商品")
    cell.focus()
    cell.press("Enter")
    dialog = page.get_by_role("dialog", name="商品明细")
    expect(dialog.locator(".wb-collection-dialog-meta")).to_have_text("41 条商品")
    expect(dialog.get_by_text("帆布包低价样品")).to_be_visible()
    expect(dialog.get_by_role("link", name="下载 Excel")).to_have_attribute(
        "href", "/products.xlsx?category=%E5%B8%86%E5%B8%83%E5%8C%85&price_band=0"
    )
    with page.expect_request(lambda request: "offset=12" in request.url and "price_band=0" in request.url):
        dialog.get_by_role("button", name="下一页").click()
    dialog.get_by_role("button", name="清除价格带筛选：0–5 元").click()
    expect(dialog.locator(".wb-collection-dialog-meta")).to_have_text("2 条商品")
    expect(dialog.get_by_role("link", name="下载 Excel")).to_have_attribute("href", "/products.xlsx")
    dialog.get_by_role("button", name="关闭数据明细").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2")

