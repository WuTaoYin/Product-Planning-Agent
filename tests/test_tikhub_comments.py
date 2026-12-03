from __future__ import annotations

import time
import sys
from types import ModuleType
from types import SimpleNamespace

import pytest

from mvp.pipeline import collectors as c
from mvp.pipeline import tikhub_comments as t


@pytest.mark.parametrize(
    "platform,resource,method,item,response,expected,text_key",
    [
        ("douyin", "douyin_web", "fetch_video_comments", {"id": "aweme-1", "source_url": "https://www.douyin.com/video/aweme-1"},
         {"code": 200, "data": {"comments": [{"cid": "d-1", "text": "视频评论"}], "has_more": False}},
         {"aweme_id": "aweme-1", "cursor": 0, "count": 20}, "视频评论"),
        ("xiaohongshu", "xiaohongshu_app_v2", "get_note_comments", {"id": "note-1", "source_url": "https://www.xiaohongshu.com/explore/note-1"},
         {"code": 200, "data": {"comments": [{"id": "x-1", "content": "笔记评论"}], "has_more": False}},
         {"note_id": "note-1", "cursor": "", "index": 0,
          "pageArea": "UNFOLDED", "sort_strategy": "latest_v2"}, "笔记评论"),
        ("bilibili", "bilibili_web", "fetch_video_comments", {"id": "BVtest", "source_url": "https://www.bilibili.com/video/BVtest"},
         {"code": 200, "data": {"replies": [{"rpid": "b-1", "content": {"message": "视频回复"}}], "page": {"count": 1, "num": 1, "size": 20}}},
         {"bv_id": "BVtest", "pn": 1}, "视频回复"),
        ("weibo", "weibo_app", "fetch_status_comments", {"id": "status-1", "source_url": "https://weibo.com/123/status-1"},
         {"code": 200, "data": {"comments": [{"id": "w-1", "text_raw": "微博评论"}], "max_id": 0}},
         {"status_id": "status-1", "max_id": None, "sort_type": "1"}, "微博评论"),
    ],
)
def test_platform_contract_maps_comments_and_preserves_parent_source(
    monkeypatch, platform, resource, method, item, response, expected, text_key
):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []

    class FakeClient:
        def __init__(self):
            setattr(self, resource, SimpleNamespace(**{method: lambda **kwargs: calls.append(kwargs) or response}))
            self.closed = False

        def close(self):
            self.closed = True

    client = FakeClient()
    result = t.collect({"items": [{**item, "is_video": platform in {"douyin", "bilibili"}, "summary": "已审核文案",
                                        "summary_origin": "bilibili_native_ai_summary" if platform == "bilibili" else "douyin_native_ai_chapters" if platform == "douyin" else "source_text_not_video_summary",
                                    "content_basis": "platform_native_summary_basis_unverified", "relevance": "relevant",
                                    "relevance_model": "test-model"}], "limit": 5}, platform,
                       time.monotonic() + 30, c._content_gate_passed,
                       client_factory=lambda api_key, timeout: client)

    assert calls == [expected]
    assert client.closed
    assert result["status"] == "success"
    row = result["comments"][0]
    assert row["text"] == text_key
    assert row["native_comment_id"]
    assert row["product_id"] == item["id"]
    assert row["source_url"] == item["source_url"]
    assert row["platform"] == platform
    assert result["acquisition"] == "tikhub_sdk"
    normalized = c._normalize(row, "comment", "文创", {}, {"source_id": "source", "platform": platform}, 0)
    assert normalized["native_comment_id"] == row["native_comment_id"]
    assert normalized["product_id"] == item["id"]
    assert normalized["source_url"] == item["source_url"]
    assert normalized["original_text"] == normalized["text"]


def test_douyin_uses_returned_cursor_and_stops_at_platform_end(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []
    responses = [
        {"code": 200, "data": {"comments": [{"cid": "d1", "text": "第一条"}], "cursor": 11, "has_more": True}},
        {"code": 200, "data": {"comments": [{"cid": "d2", "text": "第二条"}], "cursor": 0, "has_more": False}},
    ]
    fake = SimpleNamespace(douyin_web=SimpleNamespace(
        fetch_video_comments=lambda **kwargs: calls.append(kwargs) or responses[len(calls) - 1]))
    result = t.collect({"items": [{"id": "a1", "is_video": True, "summary": "已审核", "summary_origin": "douyin_native_ai_summary",
                                  "relevance": "relevant", "relevance_model": "test"}], "limit": 5},
                       "douyin", time.monotonic() + 30, c._content_gate_passed,
                       client_factory=lambda *_: fake)
    assert [call["cursor"] for call in calls] == [0, 11]
    assert [row["native_comment_id"] for row in result["comments"]] == ["d1", "d2"]
    assert result["status"] == "success"


def test_xhs_uses_returned_cursor_and_index(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []
    responses = [
        {"code": 200, "data": {"comments": [{"id": "x1", "content": "第一条"}],
                                "cursor": {"cursor": "", "index": 4}, "has_more": True}},
        {"code": 200, "data": {"comments": [{"id": "x2", "content": "第二条"}],
                                "cursor": {"cursor": "", "index": 5}, "has_more": False}},
    ]
    fake = SimpleNamespace(xiaohongshu_app_v2=SimpleNamespace(
        get_note_comments=lambda **kwargs: calls.append(kwargs) or responses[len(calls) - 1]))
    result = t.collect({"items": [{"id": "note-1", "is_video": False, "summary": "已审核",
                                  "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
                                  "relevance_model": "test"}], "limit": 5},
                       "xiaohongshu", time.monotonic() + 30, c._content_gate_passed,
                       client_factory=lambda *_: fake)
    assert [(call["cursor"], call["index"], call["pageArea"], call["sort_strategy"]) for call in calls] == [
        ("", 0, "UNFOLDED", "latest_v2"), ("", 4, "UNFOLDED", "latest_v2")]
    assert [row["native_comment_id"] for row in result["comments"]] == ["x1", "x2"]
    assert result["status"] == "success"


def test_xhs_reply_pagination_uses_index_when_cursor_is_unchanged(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []
    root = {"id": "root-1", "content": "一级", "sub_comment_count": 2}
    replies = [
        {"code": 200, "data": {"data": {"comments": [{"id": "reply-1", "content": "回复一"}],
                                          "cursor": {"cursor": "", "index": 2}}}},
        {"code": 200, "data": {"data": {"comments": [{"id": "reply-2", "content": "回复二"}],
                                          "cursor": {"cursor": "", "index": 2}}}},
    ]

    def get_replies(**kwargs):
        calls.append(kwargs)
        return replies[len(calls) - 1]

    fake = SimpleNamespace(xiaohongshu_app_v2=SimpleNamespace(
        get_note_comments=lambda **kwargs: {"code": 200, "data": {"comments": [root], "has_more": False}},
        get_note_sub_comments=get_replies,
    ))
    approved = {"id": "note-1", "is_video": False, "summary": "已审核",
                "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
                "relevance_model": "test"}
    result = t.collect({"items": [approved], "limit": 10}, "xiaohongshu",
                       time.monotonic() + 30, c._content_gate_passed,
                       client_factory=lambda *_: fake)

    assert [(call["cursor"], call["index"]) for call in calls] == [("", 1), ("", 2)]
    assert [row["native_comment_id"] for row in result["comments"]] == ["root-1", "reply-1", "reply-2"]
    assert [row["comment_level"] for row in result["comments"]] == [1, 2, 2]
    assert result["status"] == "success"


@pytest.mark.parametrize("platform,resource,method,item,responses,expected_calls", [
    ("bilibili", "bilibili_web", "fetch_video_comments", {"id": "BV1"},
     [{"code": 200, "data": {"replies": [{"rpid": "b1", "content": "第一条"}], "page": {"count": 21, "num": 1, "size": 20}}},
      {"code": 200, "data": {"replies": [{"rpid": "b2", "content": "第二条"}], "page": {"count": 21, "num": 2, "size": 20}}}],
     [{"bv_id": "BV1", "pn": 1}, {"bv_id": "BV1", "pn": 2}]),
    ("weibo", "weibo_app", "fetch_status_comments", {"id": "status-1"},
     [{"code": 200, "data": {"comments": [{"id": "w1", "text_raw": "第一条"}], "max_id": "next"}},
      {"code": 200, "data": {"comments": [{"id": "w2", "text_raw": "第二条"}], "max_id": 0}}],
     [{"status_id": "status-1", "max_id": None, "sort_type": "1"},
      {"status_id": "status-1", "max_id": "next", "sort_type": "1"}]),
])
def test_bilibili_and_weibo_continue_until_provider_end(monkeypatch, platform, resource, method,
                                                         item, responses, expected_calls):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []
    fake = SimpleNamespace(**{resource: SimpleNamespace(
        **{method: lambda **kwargs: calls.append(kwargs) or responses[len(calls) - 1]})})
    approved = {**item, "is_video": platform == "bilibili", "summary": "已审核",
                "summary_origin": "bilibili_native_ai_summary" if platform == "bilibili" else "source_text_not_video_summary",
                "content_basis": "platform_native_summary_basis_unverified", "relevance": "relevant",
                "relevance_model": "test"}
    result = t.collect({"items": [approved], "limit": 5}, platform, time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)
    assert calls == expected_calls
    assert [row["native_comment_id"] for row in result["comments"]] == (["b1", "b2"] if platform == "bilibili" else ["w1", "w2"])
    assert result["status"] == "success"


@pytest.mark.parametrize(
    "platform,root_resource,root_method,reply_resource,reply_method,item,root_response,reply_response,expected_root,expected_reply",
    [
        ("douyin", "douyin_web", "fetch_video_comments", "douyin_web", "fetch_video_comment_replies",
         {"id": "aweme-1", "url": "https://www.douyin.com/video/aweme-1"},
         {"code": 200, "data": {"comments": [{"cid": "root-1", "text": "一级", "reply_count": 1}], "has_more": False}},
         {"code": 200, "data": {"comments": [{"cid": "reply-1", "text": "二级"}], "has_more": False}},
         {"aweme_id": "aweme-1", "cursor": 0, "count": 20},
         {"item_id": "aweme-1", "comment_id": "root-1", "cursor": 0, "count": 20}),
        ("xiaohongshu", "xiaohongshu_app_v2", "get_note_comments", "xiaohongshu_app_v2", "get_note_sub_comments",
         {"id": "note-1", "url": "https://www.xiaohongshu.com/explore/note-1"},
         {"code": 200, "data": {"comments": [{"id": "root-1", "content": "一级", "sub_comment_count": 1}], "has_more": False}},
         {"code": 200, "data": {"comments": [{"id": "reply-1", "content": "二级"}], "has_more": False}},
         {"note_id": "note-1", "cursor": "", "index": 0, "pageArea": "UNFOLDED", "sort_strategy": "latest_v2"},
         {"note_id": "note-1", "comment_id": "root-1", "cursor": "", "index": 1}),
        ("bilibili", "bilibili_web", "fetch_video_comments", "bilibili_web", "fetch_comment_reply",
         {"id": "BVtest", "url": "https://www.bilibili.com/video/BVtest"},
         {"code": 200, "data": {"replies": [{"rpid": "root-1", "content": {"message": "一级"}, "rcount": 1}], "page": {"count": 1, "num": 1, "size": 20}}},
         {"code": 200, "data": {"replies": [{"rpid": "reply-1", "content": {"message": "二级"}}], "page": {"count": 1, "num": 1, "size": 20}}},
         {"bv_id": "BVtest", "pn": 1}, {"bv_id": "BVtest", "rpid": "root-1", "pn": 1}),
        ("weibo", "weibo_app", "fetch_status_comments", "weibo_web_v2", "fetch_post_sub_comments",
         {"id": "status-1", "url": "https://weibo.com/123/status-1"},
         {"code": 200, "data": {"comments": [{"id": "root-1", "text_raw": "一级", "reply_count": 1}], "max_id": 0}},
         {"code": 200, "data": {"comments": [{"id": "reply-1", "text_raw": "二级"}], "max_id": 0}},
         {"status_id": "status-1", "max_id": None, "sort_type": "1"},
         {"id": "root-1", "count": 20, "max_id": None}),
    ],
)
def test_all_platforms_collect_and_link_replies(monkeypatch, platform, root_resource, root_method,
        reply_resource, reply_method, item, root_response, reply_response, expected_root, expected_reply):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []
    resources = {}
    resources[root_resource] = SimpleNamespace(**{root_method: lambda **kwargs: calls.append(("root", kwargs)) or root_response})
    if reply_resource not in resources:
        resources[reply_resource] = SimpleNamespace()
    setattr(resources[reply_resource], reply_method,
            lambda **kwargs: calls.append(("reply", kwargs)) or reply_response)
    fake = SimpleNamespace(**resources)
    approved = {**item, "is_video": platform in {"douyin", "bilibili"}, "summary": "内容已审",
                "summary_origin": "douyin_native_ai_chapters" if platform == "douyin" else
                    "bilibili_native_ai_summary" if platform == "bilibili" else "source_text_not_video_summary",
                "content_basis": "platform_native_summary_basis_unverified", "relevance": "relevant",
                "relevance_model": "test-model"}
    result = t.collect({"items": [approved], "limit": 10}, platform, time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)
    assert calls == [("root", expected_root), ("reply", expected_reply)]
    assert result["status"] == "success"
    assert [(row["text"], row["comment_level"], row["parent_comment_id"]) for row in result["comments"]] == [
        ("一级", 1, None), ("二级", 2, "root-1")]


def test_api_error_is_not_retried_or_misreported_as_empty(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    monkeypatch.setattr(t, "_weibo_native_fallback", lambda *args: None)
    calls = []
    fake = SimpleNamespace(weibo_app=SimpleNamespace(
        fetch_status_comments=lambda **kwargs: calls.append(kwargs) or {"code": 403, "data": None}))
    result = t.collect({"items": [{"id": "status-1", "is_video": False, "summary": "已审核",
                                  "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
                                  "relevance_model": "test"}]}, "weibo", time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)
    assert len(calls) == 1
    assert result["status"] == "blocked"
    assert result["stop_source"] is True
    assert result["item_states"][0]["status"] == "failed"
    assert result["item_states"][0]["error_reason"] == "api_rejected"


def test_weibo_fatal_error_stops_provider_and_later_posts(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    calls = []
    web_calls = []
    fallback_calls = []

    def fetch_status_comments(**kwargs):
        calls.append(kwargs["status_id"])
        return {"code": 403, "data": None}

    fake = SimpleNamespace(
        weibo_app=SimpleNamespace(fetch_status_comments=fetch_status_comments),
        weibo_web_v2=SimpleNamespace(fetch_post_comments=lambda **kwargs: web_calls.append(kwargs)),
    )
    monkeypatch.setattr(t, "_weibo_native_fallback", lambda *args: fallback_calls.append(args) or None)
    items = [
        {"id": post_id, "is_video": False, "summary": "已审核",
         "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
         "relevance_model": "test"}
        for post_id in ("post-1", "post-2")
    ]

    result = t.collect({"items": items, "limit": 10}, "weibo", time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)

    assert calls == ["post-1"]
    assert web_calls == []
    assert fallback_calls == []
    assert result["status"] == "blocked"
    assert result["stop_source"] is True


def test_weibo_uses_web_v2_after_app_rejection(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    app_calls, web_calls = [], []
    fake = SimpleNamespace(
        weibo_app=SimpleNamespace(
            fetch_status_comments=lambda **kwargs: app_calls.append(kwargs) or {"code": 400, "data": None}
        ),
        weibo_web_v2=SimpleNamespace(
            fetch_post_comments=lambda **kwargs: web_calls.append(kwargs) or {
                "code": 200,
                "data": {"comments": [{"id": "w-web-1", "text_raw": "Web V2 评论"}], "max_id": 0},
            },
            fetch_post_sub_comments=lambda **kwargs: {"code": 200, "data": {"comments": [], "max_id": 0}},
        ),
    )
    item = {"id": "5362541635306541", "source_url": "https://weibo.com/123/RqeZBmgtn",
            "is_video": False, "summary": "已审核", "summary_origin": "source_text_not_video_summary",
            "relevance": "relevant", "relevance_model": "test"}
    result = t.collect({"items": [item], "limit": 10}, "weibo", time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)
    assert app_calls == [{"status_id": "5362541635306541", "max_id": None, "sort_type": "1"}]
    assert web_calls == [{"id": "5362541635306541", "count": 20, "max_id": ""}]
    assert result["status"] == "success"
    assert result["comments"][0]["native_comment_id"] == "w-web-1"
    assert result["item_states"][0]["tikhub_app_status"] == "failed"


def test_weibo_continues_to_next_post_after_recoverable_400(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    monkeypatch.setattr(t, "_weibo_native_fallback", lambda *args: None)
    calls = []

    def fetch_status_comments(**kwargs):
        calls.append(kwargs["status_id"])
        if kwargs["status_id"] == "post-1":
            return {"code": 400, "data": None}
        return {"code": 200, "data": {"comments": [{"id": "w2", "text_raw": "第二条微博评论"}], "max_id": 0}}

    fake = SimpleNamespace(weibo_app=SimpleNamespace(fetch_status_comments=fetch_status_comments))
    items = [
        {"id": post_id, "is_video": False, "summary": "已审核",
         "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
         "relevance_model": "test"}
        for post_id in ("post-1", "post-2")
    ]

    result = t.collect({"items": items, "limit": 10}, "weibo", time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)

    assert calls == ["post-1", "post-2"]
    assert [row["native_comment_id"] for row in result["comments"]] == ["w2"]
    assert result["status"] == "partial"
    assert result["item_states"][0]["stop_source"] is False


def test_weibo_maps_nested_tikhub_item_data(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    reply_calls = []
    fake = SimpleNamespace(
        weibo_app=SimpleNamespace(
            fetch_status_comments=lambda **kwargs: {
                "code": 200,
                "data": {
                    "items": [{"data": {"id": "nested-w1", "text_raw": "包装层里的微博评论",
                                         "created_at": "2026-11-11", "like_count": 7,
                                         "reply_count": 1}}],
                    "max_id": 0,
                },
            }
        ),
        weibo_web_v2=SimpleNamespace(
            fetch_post_sub_comments=lambda **kwargs: reply_calls.append(kwargs) or {
                "code": 200,
                "data": {"comments": [{"id": "nested-r1", "text_raw": "包装层里的回复"}], "max_id": 0},
            }
        ),
    )
    item = {"id": "post-1", "is_video": False, "summary": "已审核",
            "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
            "relevance_model": "test"}

    result = t.collect({"items": [item], "limit": 10}, "weibo", time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)

    assert result["status"] == "success"
    assert len(result["comments"]) == 2
    comment, reply = result["comments"]
    assert comment["native_comment_id"] == "nested-w1"
    assert comment["text"] == "包装层里的微博评论"
    assert comment["created_at"] == "2026-11-11"
    assert comment["likes"] == 7
    assert comment["raw_provider_comment"]["data"]["text_raw"] == "包装层里的微博评论"
    assert reply_calls == [{"id": "nested-w1", "count": 20, "max_id": None}]
    assert reply["native_comment_id"] == "nested-r1"
    assert reply["parent_comment_id"] == "nested-w1"
    assert reply["comment_level"] == 2


def test_unreviewed_parent_never_constructs_client(monkeypatch):
    monkeypatch.delenv("TIKHUB_API_KEY", raising=False)
    result = t.collect({"items": [{"id": "pending", "is_video": True, "summary": "内容",
                                  "summary_origin": "douyin_native_ai_summary", "relevance": "pending_ai_screening"}]},
                       "douyin", time.monotonic() + 30, c._content_gate_passed,
                       client_factory=lambda *_: pytest.fail("TikHub client must not be created for unreviewed content"))
    assert result["status"] == "blocked"
    assert result["item_states"] == [{"id": "pending", "status": "content_gate_blocked"}]


def test_sdk_constructor_disables_automatic_retry(monkeypatch):
    calls = []
    monkeypatch.setitem(__import__("sys").modules, "tikhub", SimpleNamespace(TikHub=lambda **kwargs: calls.append(kwargs) or object()))
    t._new_client("test-key", 7)
    assert calls == [{"api_key": "test-key", "timeout": 7, "max_retries": 0}]


def test_weibo_native_id_converts_public_base62_bid():
    assert t._weibo_native_id({"source_url": "https://weibo.com/123/Pabc123xyz"})
    assert t._weibo_native_id({"source_url": "https://weibo.com/status/5364044791546758"}) == "5364044791546758"
    assert t._weibo_native_id({"source_url": "https://weibo.com/123/Pabc123xyz", "id": "5364044791546758"}) == "5364044791546758"


def test_weibo_tikhub_parent_uses_numeric_id_not_url_bid():
    item = {"id": "5362541635306541", "source_url": "https://weibo.com/2673596471/RqeZBmgtn"}
    assert t._parent_id(item, "weibo") == "5362541635306541"


def test_weibo_native_fallback_uses_workspace_engine_and_paginates(monkeypatch):
    calls = []

    class FakeEngine:
        def __init__(self, **kwargs):
            assert kwargs["cookies_path"].endswith(".local\\cookies\\weibo.json") or kwargs["cookies_path"].endswith(".local/cookies/weibo.json")

        def get_comments(self, mid, limit, max_id=None):
            calls.append((mid, limit, max_id))
            if max_id is None:
                return {"comments": [{"id": "w1", "content": "第一页"}], "next_max_id": "next"}
            return {"comments": [{"id": "w2", "content": "第二页"}], "next_max_id": ""}

    package = ModuleType("cn_scraper_mcp")
    engines = ModuleType("cn_scraper_mcp.engines")
    weibo = ModuleType("cn_scraper_mcp.engines.weibo")
    weibo.WeiboEngine = FakeEngine
    monkeypatch.setitem(sys.modules, "cn_scraper_mcp", package)
    monkeypatch.setitem(sys.modules, "cn_scraper_mcp.engines", engines)
    monkeypatch.setitem(sys.modules, "cn_scraper_mcp.engines.weibo", weibo)

    result = t._weibo_native_fallback(
        {"id": "5364044791546758", "source_url": "https://weibo.com/123/Pabc123xyz"},
        10,
        time.monotonic() + 30,
    )
    assert calls == [("5364044791546758", 10, None), ("5364044791546758", 9, "next")]
    assert [row["native_comment_id"] for row in result["comments"]] == ["w1", "w2"]
    assert all(row["provider"] == "cn-scraper-mcp" for row in result["comments"])
    assert result["fallback_provider"] == "cn-scraper-mcp"


def test_weibo_tikhub_failure_records_local_fallback_source(monkeypatch):
    monkeypatch.setenv("TIKHUB_API_KEY", "test-key")
    fake = SimpleNamespace(weibo_app=SimpleNamespace(
        fetch_status_comments=lambda **kwargs: {"code": 400, "data": None}))
    monkeypatch.setattr(t, "_weibo_native_fallback", lambda *args: {
        "status": "partial", "comments": [{"native_comment_id": "w1", "text": "本地评论"}],
        "fallback_provider": "cn-scraper-mcp", "page_states": [{"page": 1, "status": "native_success"}],
    })
    item = {"id": "5362541635306541", "source_url": "https://weibo.com/123/RqeZBmgtn",
            "is_video": False, "summary": "已审核", "summary_origin": "source_text_not_video_summary",
            "relevance": "relevant", "relevance_model": "test"}
    result = t.collect({"items": [item], "limit": 10}, "weibo", time.monotonic() + 30,
                       c._content_gate_passed, client_factory=lambda *_: fake)
    assert result["acquisition"] == "tikhub_sdk_with_cn_scraper_mcp_fallback"
    assert result["fallback_providers"] == ["cn-scraper-mcp"]
    assert result["status"] == "partial"
    assert result["comments"][0]["provider"] == "cn-scraper-mcp"
    assert result["item_states"][0]["tikhub_error_type"] == "TikHubResponseError"


def test_worker_routes_weibo_comments_to_tikhub_without_browser_or_oss(monkeypatch):
    item = {"id": "note-1", "is_video": False, "summary": "笔记原文", "summary_origin": "source_text_not_video_summary",
            "relevance": "relevant", "relevance_model": "test"}
    monkeypatch.setattr(c, "_session_options", lambda *_: pytest.fail("TikHub comment requests do not use browser sessions"))
    monkeypatch.setattr(t, "collect", lambda request, platform, deadline, gate: {"status": "success", "platform": platform})
    result = c._worker_execute({"action": "comments", "platform": {"id": "weibo"}, "items": [item]})
    assert result == {"status": "success", "platform": "weibo"}


@pytest.mark.parametrize("platform", ["douyin", "xiaohongshu", "bilibili", "weibo"])
def test_worker_routes_explicit_social_api_comments_to_tikhub(monkeypatch, platform):
    item = {"id": "item-1", "is_video": platform == "bilibili", "summary": "已审核内容",
            "summary_origin": "source_text_not_video_summary", "relevance": "relevant",
            "relevance_model": "test"}
    monkeypatch.setattr(c, "_session_options", lambda *_: pytest.fail("TikHub comment requests do not use browser sessions"))
    monkeypatch.setattr(t, "collect", lambda request, wanted, deadline, gate: {
        "status": "success", "platform": wanted})
    result = c._worker_execute({"action": "comments", "platform": {"id": platform}, "items": [item],
                               "collection_routes": {platform: "api"}})
    assert result == {"status": "success", "platform": platform}
