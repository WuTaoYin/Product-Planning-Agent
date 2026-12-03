from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from mvp.pipeline import bilibili_free_comments as b


def _row(comment_id, text, *, replies=0, parent=None, timestamp=1_700_000_000):
    return {"rpid": comment_id, "root": parent or 0, "parent": parent or 0,
            "content": {"message": text}, "ctime": timestamp, "like": 3,
            "rcount": replies, "member": {"mid": 123, "uname": "private-name"}}


def test_wbi_signs_sorted_encoded_query_and_filters_reserved_characters():
    query = b._signed_query({"z": "two words", "a": "!*()'"}, "m" * 32, timestamp=123)
    pairs = parse_qs(query)
    canonical = "a=&wts=123&z=two+words"
    assert query.startswith(canonical + "&w_rid=")
    assert pairs["w_rid"] == [hashlib.md5((canonical + "m" * 32).encode()).hexdigest()]


def test_collect_uses_official_pagination_replies_and_preserves_public_evidence(monkeypatch):
    monkeypatch.setenv("BILI_COOKIE", "SESSDATA=test-session")
    monkeypatch.setattr(b.time, "sleep", lambda _seconds: None)
    calls = []

    def fake_json(url, cookie, timeout):
        calls.append((url, cookie, timeout))
        parsed = urlsplit(url)
        if parsed.path.endswith("/x/web-interface/view"):
            return {"code": 0, "data": {"aid": 99}}
        if parsed.path.endswith("/x/web-interface/nav"):
            return {"code": 0, "data": {"wbi_img": {
                "img_url": "https://i0.hdslb.com/bfs/wbi/" + "a" * 64 + ".png",
                "sub_url": "https://i0.hdslb.com/bfs/wbi/" + "b" * 64 + ".png"}}}
        if parsed.path.endswith("/x/v2/reply/wbi/main"):
            pagination = json.loads(parse_qs(parsed.query)["pagination_str"][0])
            if not pagination["offset"]:
                return {"code": 0, "data": {"replies": [_row(101, "一级评论", replies=2), _row(102, "第二条")],
                    "cursor": {"is_end": False, "pagination_reply": {"next_offset": {"offset": "next"}}}}}
            return {"code": 0, "data": {"replies": [_row(103, "第三条")],
                "cursor": {"is_end": True, "pagination_reply": {}}}}
        if parsed.path.endswith("/x/v2/reply/reply"):
            assert parse_qs(parsed.query)["root"] == ["101"]
            return {"code": 0, "data": {"replies": [_row(201, "楼中楼", parent=101)]}}
        raise AssertionError(parsed.path)

    monkeypatch.setattr(b, "_http_json", fake_json)
    item = {"id": "BV1234567890", "source_url": "https://www.bilibili.com/video/BV1234567890",
            "is_video": True, "summary": "审核后的内容", "summary_origin": "bilibili_native_ai_summary",
            "content_basis": "platform_native_summary_basis_unverified", "relevance": "relevant",
            "relevance_model": "test-model"}
    result = b.collect({"items": [item], "limit": 4}, b.time.monotonic() + 30, {}, lambda *_: True)

    assert result["status"] == "success"
    assert result["acquisition"] == "bilibili_official_wbi"
    assert [row["native_comment_id"] for row in result["comments"]] == ["101", "102", "103", "201"]
    assert [row["comment_level"] for row in result["comments"]] == [1, 1, 1, 2]
    assert result["comments"][3]["parent_comment_id"] == "101"
    assert result["comments"][0]["text"] == result["comments"][0]["original_text_raw"] == "一级评论"
    assert "member" not in result["comments"][0]["raw_provider_comment"]
    assert all(cookie == "SESSDATA=test-session" for _, cookie, _ in calls)
    assert sum(urlsplit(url).path.endswith("/x/v2/reply/wbi/main") for url, _, _ in calls) == 2


def test_collect_rejects_missing_cookie_before_network(monkeypatch):
    monkeypatch.delenv("BILI_COOKIE", raising=False)
    monkeypatch.setattr(b, "_http_json", lambda *_: (_ for _ in ()).throw(AssertionError("network must not run")))
    result = b.collect({"items": [{"id": "BV1234567890"}]}, b.time.monotonic() + 30, {}, lambda *_: True)
    assert result["status"] == "action_required"
    assert result["error_type"] == "BilibiliSessionMissing"


def test_collect_reports_session_rejection_without_retry(monkeypatch):
    monkeypatch.setenv("BILI_COOKIE", "SESSDATA=test-session")
    calls = []

    def rejected(url, cookie, timeout):
        calls.append(url)
        return {"code": -403, "message": "private provider text"}

    monkeypatch.setattr(b, "_http_json", rejected)
    result = b.collect({"items": [{"id": "BV1234567890"}]}, b.time.monotonic() + 30, {}, lambda *_: True)
    assert result["status"] == "action_required"
    assert result["item_states"][0]["platform_error_code"] == -403
    assert calls == ["https://api.bilibili.com/x/web-interface/view?bvid=BV1234567890"]
