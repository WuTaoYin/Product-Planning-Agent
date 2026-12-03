"""Verify that the independent review view renders only its registered run."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from test_workbench_navigation_browser import navigation_browser


STATIC = Path(__file__).resolve().parents[1] / "src" / "mvp" / "static"


def test_review_page_uses_registration_and_filters_evidence(navigation_browser):
    page = navigation_browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        def serve(route):
            url = urlsplit(route.request.url)
            assets = {
                "/review.html": ("review.html", "text/html; charset=utf-8"),
                "/static/review.css": ("review.css", "text/css; charset=utf-8"),
                "/static/review.js": ("review.js", "text/javascript; charset=utf-8"),
            }
            if url.path in assets:
                file, content_type = assets[url.path]
                return route.fulfill(path=STATIC / file, content_type=content_type)
            if url.path == "/api/v1/research/runs":
                return route.fulfill(json={"runs": [{"id": "example-run", "category": "办公收纳"}]})
            if url.path == "/api/v1/research/runs/example-run/voc":
                wave = int(parse_qs(url.query)["wave"][0])
                reviews = [
                    {"evidence_id": "C1", "quote": "隔板容易滑动", "platform_label": "输入样本"},
                    {"evidence_id": "C2", "quote": "尺寸信息很清楚", "platform_label": "输入样本"},
                ]
                source = {"run_id": "example-run", "wave": wave, "category": "办公收纳", "synthetic": True}
                return route.fulfill(json={"data_source": source, "voc": {
                    "typical_quotes": reviews, "review_count": 2, "core_pain_points": [
                        {"pain": "配件稳固性", "count": 1, "statistical_unit": "comment", "reviews": reviews[:1]}
                    ]}})
            return route.fulfill(status=404)

        page.route("http://review.test/**", serve)
        page.goto("http://review.test/review.html?run_id=example-run&wave=1")
        page.get_by_text("尺寸信息很清楚").wait_for()
        assert "模拟数据" in page.locator("#provenance").inner_text()
        page.get_by_role("button", name="配件稳固性 1条评论").click()
        assert page.get_by_text("隔板容易滑动").is_visible()
        assert page.get_by_text("尺寸信息很清楚").is_hidden()
        page.get_by_role("button", name="配件稳固性 1条评论").click()
        page.get_by_role("searchbox").fill("尺寸")
        assert page.get_by_text("隔板容易滑动").is_hidden()
        assert page.get_by_text("尺寸信息很清楚").is_visible()
        assert not errors
    finally:
        page.close()
