"""Offline contracts for the observed ordinary Taobao/Tmall search anchors."""
from types import SimpleNamespace

import pytest

from mvp.pipeline import taobao_visible as t


KEYWORD = "文创 测评"
TMALL_ID = "877278592136"
TAOBAO_ID = "733045699568"
TMALL_URL = f"https://detail.tmall.com/item.htm?id={TMALL_ID}"
TAOBAO_URL = f"https://item.taobao.com/item.htm?id={TAOBAO_ID}"
TMALL_TEXT = ("故宫文创汝窑功夫茶具套装茶杯实用礼盒\n品牌新客补贴，当日有效\n"
              "老年人/长辈适用\n可定制\n茶具礼盒\n¥\n71\n.8\n首单价\n4000+人付款\n福建\n泉州\n官方立减15%")
ROW = {"href": TMALL_URL+"&spm=tracking&skuId=123", "title_attribute": "", "card_text": TMALL_TEXT,
       "visible": True, "source_position": 3}


class SearchPage:
    def __init__(self, rows=None, url=None, blocked=False, redirect=None):
        self.rows = rows or []
        self.url = url or t._search_url(KEYWORD, "tmall")
        self.blocked = blocked
        self.redirect = redirect
        self.closed = False
        self.brought_to_front = False
        self.goto_urls = []
        self.dom_reads = 0
        self.waits = []

    def locator(self, selector):
        assert selector in t._ANCHOR_SELECTORS.values()
        page = self

        class Anchors:
            def evaluate_all(self, script, limit):
                assert "getBoundingClientRect" in script and "getComputedStyle" in script
                assert "getAttribute('title')" in script and "el.innerText" in script
                assert "rows.length<limit" in script
                assert 1 <= limit <= 100
                page.dom_reads += 1
                return page.rows[:limit]
        return Anchors()

    def set_default_timeout(self, milliseconds):
        self.default_timeout = milliseconds

    def goto(self, url, **kwargs):
        self.url = self.redirect or url
        self.goto_urls.append((url, kwargs))

    def close(self, **kwargs):
        assert kwargs == {"run_before_unload": False}
        self.closed = True

    def bring_to_front(self):
        self.brought_to_front = True

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)


def run_page(monkeypatch, page, platform="tmall", limit=1):
    ticks = iter(index/100 for index in range(200))
    monkeypatch.setattr(t.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(t, "_blocking_reason", lambda page: "visible_verification_control" if page.blocked else None)
    return t._read_search_page(page, KEYWORD, platform, limit, .08, {"status": "unavailable", "items": []})


def fake_browser(monkeypatch, page, existing_urls=None, connect=None):
    import playwright.sync_api as api
    existing_urls = [["https://www.taobao.com/"]] if existing_urls is None else existing_urls
    old_pages = []
    calls = []
    contexts = []
    for urls in existing_urls:
        pages = [SearchPage(url=url) for url in urls]
        old_pages.extend(pages)

        def new_page():
            calls.append("new_page")
            return page
        contexts.append(SimpleNamespace(pages=pages, new_page=new_page))
    # Deliberately omit browser.close; an accidental global close will fail.
    browser = SimpleNamespace(contexts=contexts)

    def connect_over_cdp(url, **kwargs):
        calls.append((url, kwargs))
        return connect(browser) if connect else browser

    runtime = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect_over_cdp))

    class Runtime:
        def __enter__(self):
            return runtime

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(api, "sync_playwright", Runtime)
    monkeypatch.setattr(t, "_blocking_reason", lambda page: "visible_verification_control" if page.blocked else None)
    return old_pages, calls


def test_observed_tmall_anchor_splits_title_and_preserves_full_card(monkeypatch):
    result = run_page(monkeypatch, SearchPage([ROW]))
    assert result["status"] == "available"
    item, = result["items"]
    assert item["id"] == TMALL_ID and item["url"] == TMALL_URL
    assert item["platform"] == "tmall" and item["title"] == TMALL_TEXT.splitlines()[0]
    assert item["card_text"] == TMALL_TEXT and item["title_basis"] == "first_line_of_visible_anchor_text"
    assert item["search_rank"] == 1 and item["source_position"] == 3
    assert item["search_keyword"] == KEYWORD and item["source_basis"] == "official_rendered_product_anchor"
    assert item["content_basis"] == "product_listing_copy_only" and item["synthetic"] is False
    assert not {"comments", "summary", "original_price", "author"}.intersection(item)


def test_explicit_title_attribute_wins_without_replacing_card_text():
    item, = t._search_items([dict(ROW, title_attribute="真实商品标题")], KEYWORD, "search", "tmall", 1)
    assert item["title"] == "真实商品标题" and item["card_text"] == TMALL_TEXT
    assert item["title_basis"] == "visible_anchor_title_attribute"


@pytest.mark.parametrize("platform,url,expected", [
    ("tmall", TMALL_URL+"&spm=abc#sku", (TMALL_ID, TMALL_URL)),
    ("taobao", TAOBAO_URL+"&skuId=987", (TAOBAO_ID, TAOBAO_URL)),
    ("tmall", TAOBAO_URL, None), ("taobao", TMALL_URL, None),
    ("tmall", "https://detail.tmall.com.evil.example/item.htm?id=1", None),
    ("tmall", "https://detail.tmall.com@evil.example/item.htm?id=1", None),
    ("tmall", "https://evil.example@detail.tmall.com/item.htm?id=1", None),
    ("tmall", "https://detail.tmall.com:9443/item.htm?id=1", None),
    ("tmall", "http://detail.tmall.com/item.htm?id=1", None),
    ("tmall", "//detail.tmall.com/item.htm?id=1", None),
    ("tmall", "https://detail.tmall.com/other?id=1", None),
    ("tmall", "https://evil.example/?url=https://detail.tmall.com/item.htm&id=1", None),
    ("tmall", TMALL_URL+"&id=1", None), ("tmall", "https://detail.tmall.com/item.htm?id=", None),
    ("tmall", "https://detail.tmall.com/item.htm?id=abc", None),
    ("tmall", "https://detail.tmall.com/item.htm?id="+"1"*25, None),
])
def test_product_identity_is_exact_official_platform_and_id_only(platform, url, expected):
    assert t._canonical_product_url(url, platform) == expected


@pytest.mark.parametrize("text,price,condition", [
    (TMALL_TEXT, 71.8, "首单价"),
    ("香薰\n¥\n28\n.98\n7000+人付款", 28.98, None),
    ("茶具\n¥\n191\n.96\n巅峰价\n1000+人付款", 191.96, "巅峰价"),
    ("书签 ¥12 75人付款", 12, None), ("礼盒 ￥1,299.00\n会员价", 1299, "会员价"),
    ("袋子\n预估到手价\n¥ 29.90", 29.9, "预估到手价"),
])
def test_only_explicit_yuan_amount_is_parsed_and_conditions_retained(text, price, condition):
    fields = t._price_fields(text)
    assert fields["price"] == price and fields["price_currency"] == "CNY"
    assert fields["price_basis"] == "explicit_visible_yuan_amount"
    assert fields["price_is_conditional"] is bool(condition)
    assert fields["price_conditions"] == ([condition] if condition else [])
    assert fields["price_checkout_verified"] is False and fields["price_raw"].lstrip().startswith(("¥", "￥"))


@pytest.mark.parametrize("text", [
    "文创 28.98元", "文创 7000+人付款", "文创 $29.90", "文创 ¥", "文创 ¥12.345",
    "文创 ¥1,29", "文创 ¥12 ¥10", "文创 ¥20-30", "文创 ¥20至30", "文创 ¥20起",
    "文创 ¥20/件", "文创 ¥\n71\n8\n付款", "文创 ¥"+"9"*1000,
])
def test_missing_ambiguous_or_oversized_prices_remain_unknown(text):
    fields = t._price_fields(text)
    assert fields["price"] is None and not fields["price_checkout_verified"]


@pytest.mark.parametrize("text,raw,count,lower_bound,approximate", [
    (TMALL_TEXT, "4000+人付款", 4000, 4000, False),
    ("75人付款", "75人付款", 75, None, False),
    ("1.2万+人付款", "1.2万+人付款", 12000, 12000, True),
    ("2 万 ＋ 人付款", "2 万 ＋ 人付款", 20000, 20000, True),
    ("1.2万人付款", "1.2万人付款", 12000, None, True),
])
def test_only_explicit_purchaser_labels_are_sales(text, raw, count, lower_bound, approximate):
    fields = t._sales_fields(text)
    assert fields["sales"] == fields["sales_raw"] == raw
    assert fields["sales_count"] == count and fields["sales_lower_bound"] == lower_bound
    assert fields["sales_is_lower_bound"] is (lower_bound is not None)
    assert fields["sales_is_approximate"] is approximate
    assert fields["sales_metric"] == "purchasers_display" and fields["sales_window"] == "unspecified"


@pytest.mark.parametrize("text", ["9人看过", "2万人浏览", "销量100", "已售2万+", "1.2人付款", "75人付款 30人付款", "9"*1000+"人付款"])
def test_views_unspecified_sales_and_ambiguous_counts_are_not_invented(text):
    fields = t._sales_fields(text)
    assert fields["sales"] is None and fields["sales_count"] is None and fields["sales_lower_bound"] is None


def test_limit_deduplicates_and_keeps_platforms_separate(monkeypatch):
    rows = [dict(ROW, href=TAOBAO_URL), ROW, ROW, dict(ROW, href=TMALL_URL.replace(TMALL_ID, "1041654168993"))]
    page = SearchPage(rows)
    result = run_page(monkeypatch, page, limit=2)
    assert result["status"] == "available" and len(result["items"]) == 2
    assert [item["id"] for item in result["items"]] == [TMALL_ID, "1041654168993"]
    assert page.waits == [] and page.dom_reads == 1


def test_one_official_page_can_return_more_than_twenty_visible_items(monkeypatch):
    rows = [dict(ROW, href=f"https://detail.tmall.com/item.htm?id={100000+i}", source_position=i+1)
            for i in range(30)]
    result = run_page(monkeypatch, SearchPage(rows), limit=40)
    assert result["status"] == "partial" and len(result["items"]) == 30


def test_short_sample_is_partial_without_filling_or_scrolling(monkeypatch):
    result = run_page(monkeypatch, SearchPage([ROW]), limit=3)
    assert result["status"] == "partial" and len(result["items"]) == 1
    assert result["reason"] == "first_rendered_cards_only"


def test_hidden_invalid_or_oversized_cards_are_not_accepted(monkeypatch):
    rows = [dict(ROW, visible=False), dict(ROW, visible="true"), dict(ROW, href=123),
            dict(ROW, card_text=""), dict(ROW, card_text="x"*20001), dict(ROW, title_attribute=None),
            dict(ROW, title_attribute="x"*2001), None]
    result = run_page(monkeypatch, SearchPage(rows))
    assert result["status"] == "unavailable" and result["items"] == []


@pytest.mark.parametrize("url,platform,valid", [
    (t._search_url(KEYWORD, "tmall"), "tmall", True),
    (t._search_url(KEYWORD, "taobao"), "tmall", True),
    (t._search_url(KEYWORD, "taobao")+"&spm=tracking", "taobao", True),
    (t._search_url(KEYWORD.replace(" ", "+"), "taobao"), "taobao", True),
    (t._search_url(KEYWORD, "tmall"), "taobao", False),
    ("https://s.taobao.com/search?q=other", "tmall", False),
    (t._search_url(KEYWORD, "taobao")+"&q=other", "tmall", False),
    ("https://s.taobao.com.evil.example/search?q=文创+测评", "tmall", False),
    ("https://evil.example@s.taobao.com/search?q=文创+测评", "tmall", False),
    ("http://s.taobao.com/search?q=文创+测评", "tmall", False),
    ("https://s.taobao.com:9443/search?q=文创+测评", "tmall", False),
    ("https://s.taobao.com/other?q=文创+测评", "tmall", False),
])
def test_search_navigation_validates_exact_origin_path_and_keyword(url, platform, valid):
    assert t._search_url_matches(url, KEYWORD, platform) is valid


def test_tmall_official_redirect_is_accepted_without_tracking_parameters(monkeypatch):
    url = t._search_url(KEYWORD, "taobao")+"&spm=tracking&opaque=must_not_be_exported"
    result = run_page(monkeypatch, SearchPage([ROW], url=url))
    assert result["status"] == "available"
    assert result["observed_search_url"] == t._search_url(KEYWORD, "taobao")
    assert result["items"][0]["search_url"] == result["observed_search_url"]
    assert "must_not_be_exported" not in str(result)


@pytest.mark.parametrize("url,blocked,status,reason", [
    (t._search_url(KEYWORD, "tmall"), True, "needs_human", "official_page_login_or_verification"),
    ("https://login.taobao.com/member/login.jhtml?secret=session", False, "needs_human", "official_page_login_or_verification"),
    ("https://evil.example/search?secret=session", False, "unavailable", "unexpected_navigation"),
])
def test_login_challenge_or_unexpected_navigation_stops_before_cards(monkeypatch, url, blocked, status, reason):
    page = SearchPage([ROW], url=url, blocked=blocked)
    result = run_page(monkeypatch, page)
    assert result["status"] == status and result["reason"] == reason and page.dom_reads == 0
    assert "session" not in str(result) and not result["items"]


class VisibleElement:
    def __init__(self, text="", visible=True):
        self.text, self.visible = text, visible

    def count(self):
        return 1

    def nth(self, index):
        return self

    def is_visible(self):
        return self.visible

    def get_by_text(self, pattern):
        return VisibleElement(self.text, self.visible and bool(pattern.search(self.text)))


class DetectionPage(SearchPage):
    def __init__(self, text="", captcha=False, dialog_text="", dialog_visible=False, **kwargs):
        super().__init__([ROW], **kwargs)
        self.text, self.captcha = text, captcha
        self.dialog_text, self.dialog_visible = dialog_text, dialog_visible

    def locator(self, selector):
        if selector == t._VERIFICATION_CONTROLS:
            return VisibleElement(visible=self.captcha)
        if selector == t._LOGIN_DIALOGS:
            return VisibleElement(self.dialog_text, self.dialog_visible)
        return super().locator(selector)

    def get_by_text(self, pattern):
        return VisibleElement(self.text, bool(pattern.search(self.text)))


@pytest.mark.parametrize("text", ["你好，请登录", "请先登录", "扫码登录", "验证码登录"])
def test_generic_navigation_login_words_do_not_block_rendered_product_cards(monkeypatch, text):
    page = DetectionPage(text=text)
    ticks = iter(index/100 for index in range(200))
    monkeypatch.setattr(t.time, "monotonic", lambda: next(ticks))
    result = t._read_search_page(page, KEYWORD, "tmall", 1, .08, {"items": []})
    assert result["status"] == "available" and len(result["items"]) == 1
    assert page.dom_reads == 1 and t._blocking_reason(page) is None


@pytest.mark.parametrize("page,signal", [
    (DetectionPage(url="https://login.taobao.com/member/login.jhtml?secret=not_exported"), "official_login_url"),
    (DetectionPage(captcha=True), "visible_verification_control"),
    (DetectionPage(text="请完成安全验证"), "visible_verification_prompt"),
    (DetectionPage(text="拖动滑块完成验证"), "visible_verification_prompt"),
    (DetectionPage(dialog_text="请先登录，扫码登录", dialog_visible=True), "visible_login_dialog"),
])
def test_strong_login_or_verification_stops_before_any_cards(monkeypatch, page, signal):
    ticks = iter(index/100 for index in range(200))
    monkeypatch.setattr(t.time, "monotonic", lambda: next(ticks))
    result = t._read_search_page(page, KEYWORD, "tmall", 1, .08, {"items": []})
    assert result["status"] == "needs_human" and result["block_signal"] == signal
    assert result["items"] == [] and page.dom_reads == 0
    assert "not_exported" not in str(result)


def test_hidden_login_dialog_is_not_treated_as_visible_block(monkeypatch):
    page = DetectionPage(dialog_text="请先登录，扫码登录", dialog_visible=False)
    ticks = iter(index/100 for index in range(200))
    monkeypatch.setattr(t.time, "monotonic", lambda: next(ticks))
    result = t._read_search_page(page, KEYWORD, "tmall", 1, .08, {"items": []})
    assert result["status"] == "available" and t._blocking_reason(page) is None


def test_deadline_polling_is_bounded(monkeypatch):
    page = SearchPage()
    result = run_page(monkeypatch, page)
    assert result["reason"] == "timeout_no_rendered_cards" and not result["items"]
    assert page.dom_reads < 10 and all(0 < value <= 250 for value in page.waits)


@pytest.mark.parametrize("platform", ["taobao", "tmall"])
def test_reader_closes_only_its_new_page_and_preserves_user_tabs(monkeypatch, platform):
    row = dict(ROW, href=TAOBAO_URL) if platform == "taobao" else ROW
    page = SearchPage([row], redirect=t._search_url(KEYWORD, "taobao"))
    existing, calls = fake_browser(monkeypatch, page)
    result = t.read_ecommerce_search(KEYWORD, platform=platform, limit=1)
    assert result["status"] == "available" and result["platform"] == platform
    assert page.closed and result["temporary_page_status"] == "closed"
    assert all(not tab.closed and not tab.goto_urls for tab in existing)
    assert calls[0][0] == "http://127.0.0.1:9252" and calls.count("new_page") == 1
    assert page.goto_urls[0][0] == t._search_url(KEYWORD, platform)
    assert 0 < page.goto_urls[0][1]["timeout"] <= 30000
    assert result["elapsed_seconds"] >= 0 and not result["summary_or_comments_collected"]


def test_reader_keeps_verification_page_open_and_brings_it_forward(monkeypatch):
    page = SearchPage(blocked=True)
    existing, calls = fake_browser(monkeypatch, page)
    result = t.read_ecommerce_search(KEYWORD, "taobao", limit=1)
    assert result["status"] == "needs_human"
    assert result["temporary_page_status"] == "retained_for_human"
    assert page.brought_to_front and not page.closed
    assert all(not tab.closed and not tab.goto_urls for tab in existing)
    assert calls.count("new_page") == 1


def test_reader_keeps_verification_page_if_bring_to_front_fails(monkeypatch):
    page = SearchPage(blocked=True)
    fake_browser(monkeypatch, page)

    def fail():
        raise RuntimeError("must not escape")

    page.bring_to_front = fail
    result = t.read_ecommerce_search(KEYWORD, "taobao", limit=1)
    assert result["status"] == "needs_human"
    assert result["temporary_page_status"] == "retained_bring_to_front_failed"
    assert not page.closed and "must not escape" not in str(result)


@pytest.mark.parametrize("urls,status", [
    ([], "needs_human"), ([["https://evil.example/"]], "needs_human"),
    ([["https://taobao.com.evil.example/"]], "needs_human"),
    ([["https://evil.example@taobao.com/"]], "needs_human"),
    ([["https://www.taobao.com/"], ["https://www.tmall.com/"]], "configuration_error"),
])
def test_exactly_one_prepared_alibaba_context_is_required(monkeypatch, urls, status):
    page = SearchPage([ROW])
    existing, calls = fake_browser(monkeypatch, page, existing_urls=urls)
    result = t.read_ecommerce_search(KEYWORD, "tmall", limit=1)
    assert result["status"] == status and not result["items"]
    assert "new_page" not in calls and not page.closed and not page.goto_urls
    assert all(not tab.closed and not tab.goto_urls for tab in existing)


def test_transport_time_is_deducted_from_navigation_and_owns_cleanup(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(t.time, "monotonic", lambda: now[0])

    def connect(browser):
        now[0] = 8.0
        return browser

    page = SearchPage([ROW])
    fake_browser(monkeypatch, page, connect=connect)
    result = t.read_ecommerce_search(KEYWORD, "tmall", limit=1, timeout_seconds=10)
    assert result["status"] == "available" and page.goto_urls[0][1]["timeout"] == 2000
    assert page.default_timeout == 2000 and page.closed


def test_elapsed_connect_deadline_does_not_create_page(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(t.time, "monotonic", lambda: now[0])

    def connect(browser):
        now[0] = 11.0
        return browser

    page = SearchPage([ROW])
    _, calls = fake_browser(monkeypatch, page, connect=connect)
    result = t.read_ecommerce_search(KEYWORD, "tmall", limit=1, timeout_seconds=10)
    assert result["reason"] == "timeout_before_navigation" and "new_page" not in calls


@pytest.mark.parametrize("stage", ["goto", "locator"])
def test_reader_closes_owned_page_on_failure_without_raw_error(monkeypatch, stage):
    page = SearchPage([ROW])
    existing, _ = fake_browser(monkeypatch, page)

    class TimeoutError(Exception):
        pass

    def fail(*args, **kwargs):
        raise TimeoutError("cookies and security URL must not escape")

    setattr(page, stage, fail)
    result = t.read_ecommerce_search(KEYWORD, "tmall", limit=1)
    assert result["reason"] == "timeout" and result["status"] == "unavailable"
    assert page.closed and result["temporary_page_status"] == "closed"
    assert "cookies" not in str(result) and "security URL" not in str(result)
    assert all(not tab.closed for tab in existing)


def test_cleanup_failure_is_visible_without_overwriting_collected_data(monkeypatch):
    page = SearchPage([ROW])
    fake_browser(monkeypatch, page)

    def fail(**kwargs):
        raise RuntimeError("secret cleanup detail")

    page.close = fail
    result = t.read_ecommerce_search(KEYWORD, "tmall", limit=1)
    assert result["status"] == "available" and result["items"]
    assert result["temporary_page_status"] == "close_failed" and "secret" not in str(result)


@pytest.mark.parametrize("keyword,platform,port,limit,timeout", [
    ("", "tmall", 9252, 1, 30), ("x\ny", "tmall", 9252, 1, 30), ("x"*101, "tmall", 9252, 1, 30),
    (KEYWORD, "jd", 9252, 1, 30), (KEYWORD, [], 9252, 1, 30),
    (KEYWORD, "tmall", True, 1, 30), (KEYWORD, "tmall", 80, 1, 30),
    (KEYWORD, "tmall", 9252, True, 30), (KEYWORD, "tmall", 9252, 0, 30),
    (KEYWORD, "tmall", 9252, 41, 30), (KEYWORD, "tmall", 9252, 1, True),
    (KEYWORD, "tmall", 9252, 1, 0), (KEYWORD, "tmall", 9252, 1, 91),
    (KEYWORD, "tmall", 9252, 1, float("nan")), (KEYWORD, "tmall", 9252, 1, float("inf")),
])
def test_invalid_inputs_do_not_connect(monkeypatch, keyword, platform, port, limit, timeout):
    import playwright.sync_api as api
    monkeypatch.setattr(api, "sync_playwright", lambda: pytest.fail("must not connect"))
    with pytest.raises(ValueError):
        t.read_ecommerce_search(keyword, platform, port, limit, timeout)
