"""Comment product-form labels require unique text or a single reviewed parent."""
from copy import deepcopy

from mvp.pipeline.taxonomy import classify_bundle


def brief():
    return {"category": "文物文创", "categories": ["冰箱贴", "书签", "帆布包", "马克杯"]}


def classify(comment, videos=None):
    return classify_bundle({"products": [], "videos": videos or [], "comments": [comment]}, brief())["comments"][0]


def test_unique_literal_form_in_comment_survives_parent_collection_without_form():
    row = {"id": "c1", "platform": "xiaohongshu", "product_id": "post1",
           "text": "请问国博线下的闹蛾冠冰箱贴多少米呀", "category": None}
    result = classify(row, [{"id": "post1", "platform": "xiaohongshu", "title": "故宫国博文创合集"}])
    assert result["category"] == "冰箱贴"
    assert result["category_assignment"] == {"method": "product_form_v3", "status": "direct_comment_text", "matched_forms": ["冰箱贴"]}


def test_original_comment_text_is_not_mutated_and_source_category_is_preserved():
    row = {"id": "c1", "platform": "douyin", "text": "第二个鹿角金步摇流沙冰箱贴，在哪里买呀？", "category": "文物文创"}
    original = deepcopy(row)
    result = classify(row)
    assert row == original
    assert result["source_category"] == "文物文创"
    assert result["category"] == "冰箱贴"


def test_multiple_literal_forms_remain_ambiguous_instead_of_first_match_winning():
    row = {"id": "c1", "platform": "douyin", "text": "冰箱贴和书签都在哪里买？"}
    result = classify(row)
    assert result["category"] is None
    assert result["category_assignment"]["status"] == "ambiguous_comment_text"
    assert result["category_assignment"]["matched_forms"] == ["冰箱贴", "书签"]


def test_comment_without_form_may_inherit_only_a_single_reviewed_parent_form():
    row = {"id": "c1", "platform": "douyin", "product_id": "v1", "text": "在哪买？"}
    parent = {"id": "v1", "platform": "douyin", "title": "故宫冰箱贴开箱", "category": "文物文创"}
    assert classify(row, [parent])["category"] == "冰箱贴"


def test_ambiguous_parent_and_missing_parent_do_not_assign_a_form():
    row = {"id": "c1", "platform": "douyin", "product_id": "v1", "text": "在哪买？"}
    parent = {"id": "v1", "platform": "douyin", "title": "故宫冰箱贴和书签开箱", "category": "文物文创"}
    assert classify(row, [parent])["category"] is None
    assert classify({**row, "product_id": "missing"}, [parent])["category"] is None


def test_off_topic_comment_shape_assignment_does_not_change_comment_text_or_override_scope_gate():
    row = {"id": "c1", "platform": "douyin", "text": "我的冰箱贴评论区都在吵架", "context_relevance": "off_topic", "keep": False}
    result = classify(row)
    assert result["category"] == "冰箱贴"
    assert result["context_relevance"] == "off_topic" and result["keep"] is False


def test_broad_category_label_is_not_inherited_as_a_product_form():
    row = {"id": "c1", "platform": "jd", "product_id": "p1", "text": "确实不错", "category": "文物文创"}
    result = classify(row, [{"id": "p1", "platform": "jd", "title": "文创精选好物", "category": "文物文创"}])
    assert result["category"] is None
    assert result["source_category"] == "文物文创"
