import pytest

from mvp.pipeline.feedback_policy import is_ecommerce_review, is_social_feedback, split_comments


@pytest.mark.parametrize("platform", ["jd", "JD.com", "淘宝天猫", "电商平台已购用户", "企业电商评价", "京东已购", "taobao.com", "Tmall"])
def test_declared_commerce_aliases_are_archived(platform):
    row = {"id": "r1", "platform": platform, "text": "保留原文"}
    bundle = {"comments": [row], "sources": []}
    active, archived = split_comments(bundle)
    assert active == []
    assert archived == [row]
    assert row["text"] == "保留原文"


def test_only_metadata_is_used_not_social_comment_text():
    row = {"platform": "xiaohongshu", "text": "淘宝和京东有没有卖这个电商同款？", "raw": {"text": "淘宝"}}
    assert not is_ecommerce_review(row, {"sources": []})
    assert split_comments({"comments": [row]}) == ([row], [])


def test_historical_declared_source_and_raw_platform_are_supported():
    row = {"platform": "历史上传", "source_id": "r", "raw": {"数据来源": "电商平台已购用户"}}
    assert is_ecommerce_review(row, {"sources": [{"source_id": "r", "platform": "消费者评价"}]})
    assert is_ecommerce_review({"source_id": "r"}, {"sources": [{"source_id": "r", "platform": "淘宝天猫"}]})


def test_source_identity_must_match_and_empty_ids_never_link():
    assert not is_ecommerce_review({"platform": "bilibili"}, {"sources": [{"channel": "ecommerce"}]})
    assert not is_ecommerce_review({"source_id": "social"}, {"sources": [{"source_id": "commerce", "channel": "ecommerce"}]})


def test_explicit_opt_in_retains_old_supported_review_mode():
    row = {"platform": "jd", "text": "原评价"}
    assert split_comments({"comments": [row]}, True) == ([row], [])


@pytest.mark.parametrize("row", [{"content_kind": "product_review"}, {"channel": "ecommerce"}, {"source_id": "j"}])
def test_explicit_channel_markers(row):
    assert is_ecommerce_review(row, {"sources": [{"source_id": "j", "channel": "ecommerce"}]})


@pytest.mark.parametrize("platform", ["douyin", "抖音", "B站", "哔哩哔哩", "小红书", "微博"])
def test_confirmed_social_platform_aliases_still_match(platform):
    assert is_social_feedback({"platform": platform})


@pytest.mark.parametrize("row", [
    {"platform": "jd"},
    {"platform": "synthetic_fixture", "source_url": "synthetic://demo/comments/1"},
    {"platform": "synthetic_fixture", "synthetic": "true", "source_url": "synthetic://demo/comments/1"},
    {"platform": "synthetic_fixture", "synthetic": 1, "source_url": "synthetic://demo/comments/1"},
    {"platform": "synthetic_fixture", "synthetic": True, "source_url": "https://www.bilibili.com/video/example"},
    {"platform": "synthetic_fixture", "synthetic": True, "source_url": "synthetic:///comments/1"},
    {"platform": "synthetic_fixture", "synthetic": True, "source_url": "synthetic://demo"},
    {"platform": "synthetic_fixture", "synthetic": True, "source_url": "synthetic://demo/comments/ 1"},
    {"platform": "synthetic_fixture", "synthetic": True, "source_url": "synthetic://[demo/comments/1"},
    {"platform": "douyin", "synthetic": True, "source_url": "synthetic://demo/comments/1"},
    {"platform": "weibo", "synthetic": False, "source_url": "synthetic://demo/comments/1"},
])
def test_synthetic_or_non_social_source_cannot_pass_unmarked_or_claim_real_platform(row):
    assert not is_social_feedback(row)


def test_synthetic_source_requires_verifiable_fixture_provenance():
    assert is_social_feedback({"platform": "synthetic_fixture", "synthetic": True,
                               "source_url": "synthetic://demo/comments/1"})
