"""Attribute-sentiment provenance and resumable generation; no network."""
import copy
import json

import pytest

from mvp.pipeline import comment_sentiment as sentiment
from mvp.pipeline.analysis import COMMENT_CONTEXT_POLICY


def comment(key, text, **changes):
    return {"id": key, "evidence_id": key, "text": text, "original_text": text,
        "category": "冰箱贴", "platform": "bilibili", "keep": True,
        "source_url": "https://example.test/video", "product_id": "video",
        "research_context_policy": COMMENT_CONTEXT_POLICY, "context_relevance": "direct",
        "context_reason": "原文评价文创商品", "context_quote": text,
        "parent_evidence_id": None, "parent_quote": "", "parent_product_relevance": "not_used",
        "analysis_method": "llm_semantic_cleaning", "pain_semantic_status": "needs_review", **changes}


def stored_for(bundle, output, *, wave=1, selected=None):
    rows = sentiment.eligible_comments(bundle, wave, selected)
    identity = sentiment._scope_identity(rows, wave, selected, "a" * 64)
    return {**identity, "rows": output}


def result(key, *aspects, kind="evaluation"):
    return {"evidence_id": key, "feedback_kind": kind, "aspects": [
        {"aspect": name, "sentiment": polarity, "evidence_quote": quote}
        for name, polarity, quote in aspects]}


def test_mixed_comment_has_separate_price_and_workmanship_polarity_not_row_polarity():
    text = "这个冰箱贴虽然贵，但是做工精细"
    bundle = {"comments": [comment("mixed", text, sentiment="mixed")]}
    saved = stored_for(bundle, [result("mixed", ("价格", "negative", "虽然贵"),
                                     ("做工", "positive", "做工精细"))])
    before = copy.deepcopy(bundle)
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    topics = {t["label"]: t for t in projection["topics"]}
    assert set(topics) == {"价格偏贵", "做工好"}
    assert topics["价格偏贵"]["count"] == topics["做工好"]["count"] == 1
    assert topics["做工好"]["reviews"][0]["text"] == text
    assert topics["做工好"]["reviews"][0]["evidence_quote"] == "做工精细"
    assert projection["summary"]["classified_comment_count"] == 1
    assert projection["summary"]["sentiment_counts"] == {"positive": 1, "negative": 1, "neutral": 0, "mixed": 0}
    assert bundle == before


def test_non_expensive_phrase_uses_positive_price_and_pending_pain_does_not_hide_it():
    text = "做工这么细致我真觉得39不贵"
    bundle = {"comments": [comment("fine", text)]}
    saved = stored_for(bundle, [result("fine", ("做工", "positive", "做工这么细致"),
                                     ("价格", "positive", "我真觉得39不贵"))])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    assert {t["label"] for t in projection["topics"]} == {"做工好", "价格合适"}
    _, prompt = sentiment.build_prompt(sentiment.eligible_comments(bundle))
    assert "不贵" in prompt and "不能把整条评论的情感复制给所有属性" in prompt


def test_questions_and_hopes_stay_separate_from_negative_evaluation():
    bundle = {"comments": [comment("q", "这个冰箱贴贵不贵？"), comment("wish", "希望冰箱贴能出大码") ]}
    saved = stored_for(bundle, [result("q", kind="question"), result("wish", kind="expectation")])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    assert projection["topics"] == []
    assert projection["summary"]["analyzed_comment_count"] == 2
    assert projection["summary"]["feedback_kind_counts"]["question"] == 1
    rows = sentiment.eligible_comments(bundle)
    with pytest.raises(ValueError, match="非评价"):
        sentiment.validate_rows({"rows": [result("q", ("价格", "negative", "贵不贵"), kind="question")]}, rows, allow_partial=True)


def test_rhetorical_problem_is_an_evaluation_but_pure_question_has_no_attributes():
    bundle = {"comments": [comment("problem", "为什么我的吸不住"), comment("query", "吸不吸得住？")]}
    saved = stored_for(bundle, [result("problem", ("磁吸兼容", "negative", "为什么我的吸不住")),
                              result("query", kind="question")])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    assert projection["topics"][0]["label"] == "磁吸不牢或不兼容"
    assert projection["topics"][0]["evidence_ids"] == ["problem"]
    assert projection["summary"]["feedback_kind_counts"]["question"] == 1
    _, prompt = sentiment.build_prompt(sentiment.eligible_comments(bundle))
    assert "‘为什么我的吸不住’已经陈述自己的商品吸不住" in prompt
    assert "aspects必须严格返回空数组[]" in prompt


def test_same_attribute_mixed_polarity_is_one_topic_and_exact_duplicate_polarity_fails_with_code():
    text = "冰箱贴做工精细但是毛边很多"
    bundle = {"comments": [comment("mixed", text)]}
    saved = stored_for(bundle, [result("mixed", ("做工", "mixed", text))])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    assert len(projection["topics"]) == 1
    assert projection["topics"][0]["label"] == "做工评价有褒有贬"
    rows = sentiment.eligible_comments(bundle)
    with pytest.raises(sentiment.SentimentValidationError) as error:
        sentiment.validate_rows({"rows": [result("mixed", ("做工", "positive", "做工精细"),
                                                   ("做工", "positive", "做工精细"))]}, rows)
    assert error.value.code == "duplicate_attribute"
    _, prompt = sentiment.build_prompt(rows)
    assert "相同aspect与sentiment的组合只能出现一次" in prompt and "合为一项mixed" in prompt


def test_comparative_comment_preserves_independent_opposite_sentiments_and_overlapping_counts():
    text = "故宫冰箱贴定价太贵，但大英冰箱贴不贵"
    bundle = {"comments": [comment("comparison", text)]}
    saved = stored_for(bundle, [result("comparison", ("价格", "negative", "故宫冰箱贴定价太贵"),
        ("价格", "positive", "但大英冰箱贴不贵"))])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    topics = {topic["label"]: topic for topic in projection["topics"]}
    assert set(topics) == {"价格偏贵", "价格合适"}
    assert topics["价格偏贵"]["evidence_ids"] == topics["价格合适"]["evidence_ids"] == ["comparison"]
    assert topics["价格偏贵"]["reviews"][0]["evidence_quote"] == "故宫冰箱贴定价太贵"
    assert topics["价格合适"]["reviews"][0]["evidence_quote"] == "但大英冰箱贴不贵"
    assert sum(topic["comment_count"] for topic in topics.values()) == 2
    assert projection["summary"]["classified_comment_count"] == 1
    assert projection["summary"]["sentiment_counts"]["positive"] == 1
    assert projection["summary"]["sentiment_counts"]["negative"] == 1
    assert "多标签可重叠" in projection["note"]
    _, prompt = sentiment.build_prompt(sentiment.eligible_comments(bundle))
    assert "不能把其他商品的好评或差评套给当前研究单品" in prompt


def test_opposite_appearance_comparison_keeps_two_source_bound_quotes():
    text = "这个盲盒好看，旁边那个盲盒太丑了"
    bundle = {"comments": [comment("appearance", text, category="盲盒")]}
    saved = stored_for(bundle, [result("appearance", ("外观设计", "positive", "这个盲盒好看"),
        ("外观设计", "negative", "旁边那个盲盒太丑了"))])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    assert {topic["label"] for topic in projection["topics"]} == {"外观好看", "外观不满意"}
    assert all(topic["count"] == 1 and topic["product_categories"] == ["盲盒"] for topic in projection["topics"])


def test_complete_single_word_price_comment_is_valid_without_allowing_negation_to_be_clipped():
    rows = sentiment.eligible_comments({"comments": [comment("word", "贵")]})
    accepted = sentiment.validate_rows({"rows": [result("word", ("价格", "negative", "贵"))]}, rows)
    assert accepted["word"]["aspects"][0]["evidence_quote"] == "贵"
    for original in ["不贵", "我不觉得贵", "虽然贵但是做工好"]:
        longer = sentiment.eligible_comments({"comments": [comment("longer", original)]})
        with pytest.raises(sentiment.SentimentValidationError) as error:
            sentiment.validate_rows({"rows": [result("longer", ("价格", "negative", "贵"))]}, longer)
        assert error.value.code == "source_quote_too_short"


def test_failed_schema_row_logs_only_bounded_error_code_and_source_id(tmp_path):
    secret_like_original = "冰箱贴贵不贵? sensitive-comment-marker"
    rows = sentiment.eligible_comments({"comments": [comment("q", secret_like_original)]})
    def chat(*_args, **_kwargs):
        return {"rows": [result("q", ("价格", "negative", "贵不贵"), kind="question")]}
    manifest = sentiment.materialize_rows(rows, tmp_path, input_snapshot_id="a" * 64,
                                         workers=1, chat=chat)
    assert manifest["status"] == "partial"
    assert manifest["errors"] == [{"evidence_id": "q", "error_type": "SentimentValidationError",
                                    "error_code": "non_evaluation_has_attributes"}]
    assert "sensitive-comment-marker" not in json.dumps(manifest["errors"])


@pytest.mark.parametrize("change", ["quote", "identity", "duplicate", "aspect", "polarity", "missing"])
def test_model_output_rejects_foreign_quote_identity_and_invalid_membership(change):
    rows = sentiment.eligible_comments({"comments": [comment("a", "冰箱贴做工好")]})
    data = {"rows": [result("a", ("做工", "positive", "做工好"))]}
    if change == "quote": data["rows"][0]["aspects"][0]["evidence_quote"] = "假的引文"
    if change == "identity": data["rows"][0]["evidence_id"] = "foreign"
    if change == "duplicate": data["rows"].append(copy.deepcopy(data["rows"][0]))
    if change == "aspect": data["rows"][0]["aspects"][0]["aspect"] = "invented"
    if change == "polarity": data["rows"][0]["aspects"][0]["sentiment"] = "good"
    if change == "missing": data["rows"] = []
    with pytest.raises(ValueError): sentiment.validate_rows(data, rows)


@pytest.mark.parametrize("field", ["evidence_id", "feedback_kind", "aspect", "sentiment"])
def test_structured_schema_mistakes_return_validation_codes_instead_of_transport_failure(field):
    rows = sentiment.eligible_comments({"comments": [comment("a", "冰箱贴做工好")]})
    data = {"rows": [result("a", ("做工", "positive", "做工好"))]}
    target = data["rows"][0] if field in {"evidence_id", "feedback_kind"} else data["rows"][0]["aspects"][0]
    target[field] = []
    with pytest.raises(sentiment.SentimentValidationError) as error:
        sentiment.validate_rows(data, rows)
    assert error.value.code in {"source_identity_mismatch", "invalid_feedback_kind", "invalid_attribute", "invalid_polarity"}


def test_scope_and_single_product_filters_do_not_borrow_unassigned_or_out_of_scope_rows():
    bundle = {"comments": [comment("valid", "冰箱贴做工好"),
        comment("unassigned", "做工好", category=None),
        comment("excluded", "视频好看", keep=False, context_relevance="off_topic"),
        comment("uncertain", "好看", context_relevance="uncertain"),
        comment("old", "冰箱贴好看", research_context_policy="old")]}
    assert [r["evidence_id"] for r in sentiment.eligible_comments(bundle)] == ["valid", "unassigned"]
    assert [r["evidence_id"] for r in sentiment.eligible_comments(bundle, 2, "冰箱贴")] == ["valid"]


def test_read_only_projection_does_not_accept_stale_source_or_call_model(tmp_path, monkeypatch):
    bundle = {"comments": [comment("a", "冰箱贴做工好")]}
    saved = stored_for(bundle, [result("a", ("做工", "positive", "做工好"))])
    folder = sentiment.sidecar_directory(tmp_path, "a" * 64)
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "chat_json", lambda *_a, **_kw: pytest.fail("GET must not invoke model"))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert sentiment.read_comment_sentiment(tmp_path, bundle, 1, None, "a" * 64)["topics"]
    bundle["comments"][0].update(text="冰箱贴价格贵", original_text="冰箱贴价格贵", context_quote="冰箱贴价格贵")
    changed = sentiment.read_comment_sentiment(tmp_path, bundle, 1, None, "a" * 64)
    assert changed["topics"] == [] and changed["status"] == "not_materialized"
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("input_id", ["empty-input", "../outside", None])
def test_optional_sidecar_invalid_input_id_does_not_break_formal_read(tmp_path, input_id):
    projection = sentiment.read_comment_sentiment(tmp_path, {"comments": []}, 1, None, input_id)
    assert projection["status"] == "not_materialized"
    assert projection["topics"] == []
    assert projection["input_snapshot_id"] == input_id
    assert list(tmp_path.iterdir()) == []


def test_resumable_materializer_splits_missing_rows_and_reuses_exact_source_cache(tmp_path):
    rows = sentiment.eligible_comments({"comments": [comment(str(i), "冰箱贴做工好") for i in range(5)]})
    calls = []
    def chat(_system, prompt, **_kwargs):
        source = json.loads(prompt)["inputs"]
        calls.append([r["evidence_id"] for r in source])
        if len(source) > 2:
            return {"rows": []}
        return {"rows": [result(r["evidence_id"], ("做工", "positive", "做工好")) for r in source]}
    manifest = sentiment.materialize_rows(rows, tmp_path, input_snapshot_id="a" * 64,
                                         batch_size=5, workers=1, chat=chat)
    assert manifest["status"] == "completed" and len(manifest["rows"]) == 5
    assert len(calls) > 1 and manifest["errors"] == []
    calls.clear()
    again = sentiment.materialize_rows(rows, tmp_path, input_snapshot_id="a" * 64,
                                      batch_size=5, workers=1, chat=chat)
    assert again["rows"] == manifest["rows"]
    assert calls == []
    assert not (tmp_path / "materializer.lock").exists()


def test_content_only_feedback_has_no_product_evaluation_and_exact_source_is_required():
    bundle = {"comments": [comment("content", "这个视频剪得好看"), comment("other", "冰箱贴做工好")]}
    saved = stored_for(bundle, [result("content", kind="content_only"),
        result("other", ("做工", "positive", "做工好"))])
    projection = sentiment.project_comment_sentiment(bundle, stored=saved, input_snapshot_id="a" * 64)
    assert len(projection["topics"]) == 1
    assert projection["topics"][0]["evidence_ids"] == ["other"]
    assert projection["summary"]["feedback_kind_counts"]["content_only"] == 1
    _, prompt = sentiment.build_prompt(sentiment.eligible_comments(bundle))
    assert "不把别的商品的评价附会为当前商品" in prompt


def test_pipeline_bundle_wrapper_reuses_source_bound_sidecar_on_resume(tmp_path):
    bundle = {"comments": [comment("a", "冰箱贴做工好")]}
    calls = []
    def chat(_system, _prompt, **_kwargs):
        calls.append(1)
        return {"rows": [result("a", ("做工", "positive", "做工好"))]}
    first = sentiment.materialize_bundle(tmp_path, bundle, 1, None, "a" * 64, chat=chat)
    second = sentiment.materialize_bundle(tmp_path, bundle, 1, None, "a" * 64, chat=chat)
    assert first["status"] == second["status"] == "completed"
    assert first["summary"]["analyzed_comment_count"] == 1
    assert first["topic_count"] == 1 and len(calls) == 1


def test_read_prefers_reviewed_attribute_target_without_changing_source_category(tmp_path, monkeypatch):
    from mvp.pipeline import sentiment_quality
    bundle = {"comments": [comment("a", "玉壶春瓶做工真好")]}
    saved = stored_for(bundle, [result("a", ("做工", "positive", "做工真好"))])
    folder = sentiment.sidecar_directory(tmp_path, "a" * 64)
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    source_before = copy.deepcopy(bundle)
    corrected = {"policy": "sentiment_target_quality_v1", "status": "completed", "source_sha256": "review-source",
        "input_snapshot_id": "a" * 64, "summary": {"analyzed_comment_count": 1},
        "topics": [{"label": "做工好", "reviews": [{"evidence_id": "a", "category": None,
                    "source_category": "冰箱贴", "text": "玉壶春瓶做工真好"}]}]}
    def read(root, rows, base, wave, selected, input_id):
        assert root == tmp_path and rows[0]["text"] == bundle["comments"][0]["text"]
        assert base == saved and (wave, selected, input_id) == (1, None, "a" * 64)
        return corrected
    monkeypatch.setattr(sentiment_quality, "read_quality", read)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    projection = sentiment.read_comment_sentiment(tmp_path, bundle, 1, None, "a" * 64)
    assert projection["topics"][0]["reviews"][0]["category"] is None
    assert projection["quality_review"]["status"] == "completed"
    assert projection["base_source_sha256"] == saved["source_sha256"]
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert bundle == source_before


def test_automatic_bundle_requires_complete_independent_quality_review(tmp_path, monkeypatch):
    from mvp.pipeline import sentiment_quality
    base = {"status": "completed", "policy": sentiment.POLICY_VERSION,
            "input_snapshot_id": "a" * 64, "summary": {"analyzed_comment_count": 2}}
    monkeypatch.setattr(sentiment, "materialize_bundle", lambda *args, **kwargs: base)
    monkeypatch.setattr(sentiment_quality, "materialize_quality_bundle", lambda *args, **kwargs: {
        "policy": "sentiment_target_quality_v1", "status": "partial", "topics": [],
        "summary": {"analyzed_comment_count": 1, "pending_comment_count": 1}})
    reviewed = sentiment.materialize_reviewed_bundle(tmp_path, {"comments": []}, 1, None, "a" * 64)
    assert reviewed["status"] == reviewed["quality_review"]["status"] == "partial"
    assert reviewed["summary"]["pending_comment_count"] == 1
    assert reviewed["input_snapshot_id"] == "a" * 64


def test_provider_failure_does_not_recursively_multiply_billable_calls(tmp_path):
    rows = sentiment.eligible_comments({"comments": [comment(str(i), "冰箱贴做工好") for i in range(5)]})
    calls = []
    def fail(*_args, **_kwargs):
        calls.append(1)
        raise RuntimeError("LLM service HTTP 402")
    with pytest.raises(RuntimeError):
        sentiment.materialize_rows(rows, tmp_path, input_snapshot_id="a" * 64,
                                   batch_size=5, workers=1, chat=fail)
    assert len(calls) == 1
    assert json.loads((tmp_path / "manifest.json").read_text("utf-8"))["status"] == "partial"
    assert not (tmp_path / "materializer.lock").exists()
