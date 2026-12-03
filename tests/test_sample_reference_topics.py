import copy

import pytest

from mvp.services.sample_reference_topics import VERSION, build_reference_topics


def comment(text, identity="e-1", **extra):
    return {"id": identity, "evidence_id": identity, "text": text, "original_text": text,
            "platform": "douyin", "source_url": "https://example.test/post", **extra}


def find(topics, text):
    return next(row for row in topics if text in row["label"])


def test_single_source_is_enough_and_text_source_and_whitespace_are_exact():
    original = "  请问在哪里买？\n这个颜色好看  "
    row = comment(original, published_at="昨天", parent_title="太贵又掉色")
    before = copy.deepcopy(row)
    requirements, pains = build_reference_topics([row])
    assert find(requirements, "购买渠道")["count"] == 1
    evidence = find(requirements, "购买渠道")["reviews"][0]
    assert evidence["text"] == evidence["original_text"] == original
    assert evidence["evidence_id"] == "e-1"
    assert evidence["source_url"] == row["source_url"] and evidence["platform"] == "douyin"
    assert evidence["published_at"] == "昨天"
    assert evidence["review_status"] == "not_reviewed" and evidence["usable_as_research_finding"] is False
    assert pains == []  # Parent wording cannot manufacture a comment problem.
    assert row == before


def test_reference_topic_preserves_display_label_only_for_synthetic_fixture():
    sample = comment("这个颜色好看", "sim", synthetic=True, platform="synthetic_fixture",
                     platform_label="B站", source_url="synthetic://demo/comment/sim")
    real = comment("这个款式也好看", "real", platform_label="B站")
    requirements, _ = build_reference_topics([sample, real])
    reviews = {row["evidence_id"]: row for row in find(requirements, "外观")["reviews"]}

    assert reviews["sim"]["platform_label"] == "B站"
    assert reviews["sim"]["platform"] == "synthetic_fixture" and reviews["sim"]["synthetic"] is True
    assert "platform_label" not in reviews["real"] and reviews["real"]["platform"] == "douyin"


@pytest.mark.parametrize("text", ["多少钱？", "希望便宜一点", "这个不贵", "没有掉色", "质量不差", "色差不大", "价格不高", "价格不算太贵"])
def test_price_questions_wishes_and_negated_problems_are_not_negative_pains(text):
    requirements, pains = build_reference_topics([comment(text)])
    assert requirements
    assert not any("负面表达" in item["label"] for item in pains)


@pytest.mark.parametrize("text,kind", [
    ("担心掉落", "风险担忧"),
    ("会不会掉色？", "风险担忧"),
    ("这个掉色吗？", "问题询问"),
    ("希望不要掉色", "改进期待"),
    ("听说这款掉色", "转述线索"),
    ("掉色的问题已经解决了", "已解决情况"),
])
def test_nonactual_problem_cues_remain_visible_with_their_own_labels(text, kind):
    _, pains = build_reference_topics([comment(text)])
    assert pains and any(kind in item["label"] for item in pains)
    assert not any("负面表达" in item["label"] for item in pains)
    assert all(item["is_confirmed_product_problem"] is False for item in pains)


def test_actual_negative_wording_remains_reference_and_does_not_gain_a_score():
    _, pains = build_reference_topics([comment("我买的磁吸挂件吸不住，太贵了")])
    assert find(pains, "价格与预算 · 负面表达")["count"] == 1
    assert find(pains, "功能与适配 · 负面表达")["count"] == 1
    for topic in pains:
        assert topic["denominator"] == 1 and topic["ratio"] == 1
        assert topic["observation_method"] == VERSION
        assert topic["usable_as_research_finding"] is False
        assert "score" not in topic
        assert topic["reviews"][0]["matched_text"]
        assert topic["reviews"][0]["reason"]


def test_no_minimum_counts_no_parent_leak_and_no_fabricated_empty_themes():
    requirements, pains = build_reference_topics([
        comment("这个好看", "e-1"),
        comment("想买来送礼", "e-2"),
        comment("嗯嗯", "e-3", parent_title="太贵了，掉色、缺货"),
    ])
    assert find(requirements, "外观")["count"] == 1
    assert find(requirements, "送礼")["count"] == 1
    assert all(topic["denominator"] == 3 for topic in requirements)
    assert not any("价格" in topic["label"] for topic in requirements)
    assert not pains
    assert build_reference_topics([]) == ([], [])
    assert build_reference_topics([comment("嗯嗯")]) == ([], [])


def test_identity_dedup_and_conflicts_never_multiply_counts_or_choose_one_claim():
    first = comment("好看且想买", "same")
    requirements, _ = build_reference_topics([first, copy.deepcopy(first), comment("好看", "other")])
    appearance = find(requirements, "外观")
    assert appearance["count"] == appearance["denominator"] == 2
    assert set(appearance["evidence_ids"]) == {"same", "other"}
    assert build_reference_topics([first, comment("太贵", "same")]) == ([], [])


def test_one_comment_can_have_multiple_reference_memberships_with_original_evidence():
    text = "这款好看，想买给朋友当礼物，哪里买？"
    requirements, _ = build_reference_topics([comment(text)])
    assert len(requirements) >= 4
    assert all(topic["evidence_ids"] == ["e-1"] for topic in requirements)
    assert all(topic["reviews"][0]["text"] == text for topic in requirements)
    assert all(topic["ratio"] == 1 for topic in requirements)
    assert all(topic["is_confirmed_requirement"] is False for topic in requirements)


def test_original_text_wins_over_cleaned_rewrite_and_unidentified_text_is_not_evidence():
    requirements, pains = build_reference_topics([comment("太贵", original_text="价格很划算")])
    assert requirements and not pains
    assert all(item["reviews"][0]["text"] == "价格很划算" for item in requirements)
    assert build_reference_topics([{"text": "好看又便宜"}, comment("  ")]) == ([], [])


def test_username_words_are_not_product_issues_or_topic_membership():
    requirements, pains = build_reference_topics([comment("@抱紧限量小妍 我心动了，")])
    assert not pains
    assert not any("尺寸" in topic["label"] or "库存" in topic["label"] for topic in requirements)
    assert find(requirements, "喜好")["count"] == 1


def test_reported_question_is_not_authors_asserted_negative_experience():
    _, pains = build_reference_topics([comment("为什么都在说看时间不方便，我觉得很方便，不是有个箭头指着吗")])
    assert pains and all("转述线索" in topic["label"] for topic in pains)
    assert not any("负面表达" in topic["label"] for topic in pains)


def test_non_price_words_with_gui_character_do_not_generate_price_concern():
    requirements, _ = build_reference_topics([comment("贵州博物馆的贵妃文物很珍贵")])
    assert not any("价格" in topic["label"] for topic in requirements)


def test_thoughtful_introduction_is_not_product_usability_or_liking_evidence():
    requirements, pains = build_reference_topics([comment("谢谢大大好用心的介绍")])
    assert not any("功能" in topic["label"] or "喜好" in topic["label"] for topic in requirements)
    assert not pains


def test_exhibit_location_is_not_a_purchase_channel_but_buying_location_is():
    requirements, _ = build_reference_topics([comment("这件文物在哪里展出？")])
    assert not any("购买渠道" in topic["label"] for topic in requirements)
    for text in ("在哪里买", "哪里有卖", "上哪买"):
        assert find(build_reference_topics([comment(text)])[0], "购买渠道")["count"] == 1
