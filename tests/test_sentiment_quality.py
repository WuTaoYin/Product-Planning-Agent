"""Independent target/attribute review: provenance, semantics, resume; no network."""
import copy
import json
from pathlib import Path

import pytest

from mvp.pipeline import comment_sentiment as base
from mvp.pipeline import sentiment_quality as quality

INPUT_ID = "a" * 64


def source(key, text, **changes):
    return {"evidence_id": key, "text": text, "platform": "bilibili", "category": "冰箱贴",
        "source_url": "https://example.test/video", "parent_evidence_id": None,
        "product_id": "video", "context_relevance": "direct", "parent_context": [],
        "wave": 1, "synthetic": False, "historical": False, **changes}


def base_row(key, *attrs, kind="evaluation"):
    return {"evidence_id": key, "feedback_kind": kind, "aspects": [
        {"aspect": aspect, "sentiment": sentiment, "evidence_quote": quote}
        for aspect, sentiment, quote in attrs]}


def base_manifest(rows, output=None, *, wave=1, selected=None, input_id=INPUT_ID, status="completed"):
    return {**base._scope_identity(rows, wave, selected, input_id), "status": status,
        "rows": output if output is not None else [base_row(row["evidence_id"], kind="other") for row in rows]}


def attr(aspect="做工", sentiment="positive", quote="做工好", target="冰箱贴", *,
         basis="comment_explicit", target_quote="冰箱贴", parent_id=None):
    return {"aspect": aspect, "sentiment": sentiment, "evidence_quote": quote,
        "target_category": target, "target_basis": basis, "target_quote": target_quote,
        "parent_evidence_id": parent_id, "reason": "对应评论原文明确支持此项属性、情感和评价对象。"}


def decision(key, *attrs, kind="evaluation"):
    return {"evidence_id": key, "feedback_kind": kind, "aspects": list(attrs)}


def prepared(rows, manifest=None, *, wave=1, selected=None, input_id=INPUT_ID):
    return quality._inputs(rows, manifest or base_manifest(rows, wave=wave, selected=selected, input_id=input_id),
                           wave, selected, input_id)[0]


def run(tmp_path, rows, chat, *, manifest=None, wave=1, selected=None, input_id=INPUT_ID, **kwargs):
    return quality.materialize_quality_rows(tmp_path, rows,
        manifest or base_manifest(rows, wave=wave, selected=selected, input_id=input_id),
        wave, selected, input_id, workers=1, chat=chat, **kwargs)


def responding(output, calls=None):
    def chat(_system, prompt, **_kwargs):
        items = json.loads(prompt)["inputs"]
        if calls is not None:
            calls.append([item["evidence_id"] for item in items])
        return {"rows": [output[item["evidence_id"]] for item in items]}
    return chat


def stored_manifest(tmp_path, input_id=INPUT_ID):
    return json.loads((quality.sidecar_directory(tmp_path, input_id) / "manifest.json").read_bytes())


def test_full_review_recovers_old_empty_and_question_and_does_not_change_inputs(tmp_path):
    rows = [source("empty", "冰箱贴做工好"), source("question", "为什么我的冰箱贴吸不住")]
    original = base_manifest(rows, [base_row("empty", kind="other"), base_row("question", kind="question")])
    before = copy.deepcopy((rows, original))
    output = {"empty": decision("empty", attr()), "question": decision("question",
        attr("磁吸兼容", "negative", "为什么我的冰箱贴吸不住"))}
    result = run(tmp_path, rows, responding(output), manifest=original)
    assert result["status"] == "completed"
    assert {topic["label"] for topic in result["topics"]} == {"做工好", "磁吸不牢或不兼容"}
    assert result["summary"]["reviewed_comment_count"] == result["summary"]["classified_comment_count"] == 2
    assert result["summary"]["changed_comment_count"] == 2
    assert (rows, original) == before
    assert all(row["text"] == row["source"]["text"] for row in result["rows"])


def test_all_reviews_cannot_report_completed_while_base_is_partial(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    manifest = base_manifest(rows, [], status="partial")
    result = run(tmp_path, rows, responding({"a": decision("a", attr())}), manifest=manifest)
    assert result["status"] == "partial"
    assert result["summary"]["pending_comment_count"] == 0
    assert result["base_complete"] is False


@pytest.mark.parametrize("text,attribute,code", [
    ("太全了", attr("尺寸容量", "positive", "太全了", None, basis="generic", target_quote=""), "collection_completeness_is_not_capacity"),
    ("一个60，质量很好", attr("价格", "negative", "一个60", None, basis="uncertain", target_quote=""), "numeric_price_has_no_polarity"),
    ("带草种，可以种草", attr("功能实用", "positive", "带草种，可以种草", None, basis="uncertain", target_quote=""), "feature_description_is_not_usefulness_praise"),
    ("购买凤冠送老师", attr("文化创意", "positive", "购买凤冠送老师", None, basis="uncertain", target_quote=""), "purchase_gift_is_not_creativity_praise"),
    ("这个玉壶春瓶可以插花", attr("功能实用", "neutral", "玉壶春瓶可以插花", "冰箱贴", basis="parent_specific", parent_id="p"), "target_parent_conflicts_with_comment_product"),
])
def test_confirmed_semantic_counterexamples_are_rejected(text, attribute, code):
    rows = [source("a", text, parent_context=[{"evidence_id": "p", "source_text": "这是冰箱贴"}])]
    with pytest.raises(quality.QualityValidationError) as error:
        quality.validate_rows({"rows": [decision("a", attribute)]}, prepared(rows))
    assert error.value.code == code


def test_numeric_price_stays_neutral_while_quality_is_positive(tmp_path):
    rows = [source("a", "一个60，质量很好", parent_context=[{"evidence_id": "p", "source_text": "这个冰箱贴"}])]
    binding = {"basis": "parent_specific", "parent_id": "p", "target_quote": "冰箱贴"}
    response = decision("a", attr("价格", "neutral", "一个60", **binding),
        attr("耐用质量", "positive", "质量很好", **binding))
    result = run(tmp_path, rows, responding({"a": response}))
    assert {topic["label"] for topic in result["topics"]} == {"价格讨论", "质量耐用"}


def test_mixed_product_and_generic_attributes_keep_independent_targets(tmp_path):
    text = "我喜欢文创，冰箱贴太贵，但雪糕好看"
    rows = [source("a", text)]
    response = decision("a", attr("情绪喜爱", "positive", "我喜欢文创", None, basis="generic", target_quote=""),
        attr("价格", "negative", "冰箱贴太贵"), attr("外观设计", "positive", "雪糕好看", "雪糕", target_quote="雪糕"))
    result = run(tmp_path, rows, responding({"a": response}))
    topics = {t["label"]: t for t in result["topics"]}
    assert topics["喜欢想买"]["reviews"][0]["category"] is None
    assert topics["外观好看"]["reviews"][0]["category"] == "雪糕"
    assert topics["外观好看"]["reviews"][0]["source_category"] == "冰箱贴"
    assert topics["价格偏贵"]["reviews"][0]["category"] == "冰箱贴"
    assert result["summary"]["classified_comment_count"] == 1
    assert result["summary"]["rebound_comment_count"] == 1


def test_wave2_topics_and_sentiment_counts_only_include_selected_corrected_targets(tmp_path):
    rows = [source("mixed", "冰箱贴太贵但雪糕好看", wave=2),
            source("wrong", "雪糕太甜了", wave=2), source("generic", "我喜欢文创", wave=2)]
    output = {"mixed": decision("mixed", attr("价格", "negative", "冰箱贴太贵"),
        attr("外观设计", "positive", "雪糕好看", "雪糕", target_quote="雪糕")),
        "wrong": decision("wrong", attr("其他", "negative", "雪糕太甜了", "雪糕", target_quote="雪糕")),
        "generic": decision("generic", attr("情绪喜爱", "positive", "我喜欢文创", None, basis="generic", target_quote=""))}
    result = run(tmp_path, rows, responding(output), wave=2, selected="冰箱贴")
    assert [topic["label"] for topic in result["topics"]] == ["价格偏贵"]
    assert result["summary"]["reviewed_comment_count"] == 3
    assert result["summary"]["classified_comment_count"] == 1
    assert result["summary"]["sentiment_counts"] == {"positive": 0, "negative": 1, "neutral": 0, "mixed": 0}
    assert len(result["rows"]) == 3
    assert len(result["rows"][0]["aspects"]) == 2
    assert result["status"] == "completed"


@pytest.mark.parametrize("change,code", [
    ("quote", "source_quote_mismatch"), ("target_quote", "target_comment_quote_mismatch"),
    ("parent", "target_parent_conflicts_with_comment_product"), ("hashtag", "hashtag_is_not_target_binding"),
    ("unbound", "unassigned_target_must_stay_unbound"),
])
def test_original_comment_and_actual_parent_evidence_are_required(change, code):
    rows = [source("a", "冰箱贴做工好", parent_context=[{"evidence_id": "p", "source_text": "这是雪糕"}])]
    attribute = attr()
    if change == "quote": attribute["evidence_quote"] = "虚构评价"
    if change == "target_quote": attribute["target_quote"] = "冰箱贴价格"
    if change == "parent": attribute.update(target_basis="parent_specific", parent_evidence_id="p")
    if change == "hashtag":
        rows[0]["text"] = "做工好 #冰箱贴"
        attribute["target_quote"] = "#冰箱贴"
    if change == "unbound": attribute["target_category"] = None
    with pytest.raises(quality.QualityValidationError) as error:
        quality.validate_rows({"rows": [decision("a", attribute)]}, prepared(rows))
    assert error.value.code == code


@pytest.mark.parametrize("field", ["evidence_id", "feedback_kind", "aspect", "sentiment", "target_category", "target_basis", "parent_evidence_id"])
@pytest.mark.parametrize("bad", [[], {}])
def test_structured_model_schema_mistakes_are_validation_errors(field, bad):
    rows = [source("a", "冰箱贴做工好")]
    value = decision("a", attr())
    target = value if field in {"evidence_id", "feedback_kind"} else value["aspects"][0]
    target[field] = bad
    with pytest.raises(quality.QualityValidationError):
        quality.validate_rows({"rows": [value]}, prepared(rows))


@pytest.mark.parametrize("change", ["text", "parent", "category", "base"])
def test_changed_source_or_original_result_cannot_reuse_quality_manifest_or_row_cache(tmp_path, change):
    rows = [source("a", "冰箱贴做工好")]
    original = base_manifest(rows)
    calls = []
    chat = responding({"a": decision("a", attr())}, calls)
    run(tmp_path, rows, chat, manifest=original)
    if change == "text": rows[0]["text"] += "呀"
    if change == "parent": rows[0]["parent_context"] = [{"evidence_id": "p", "source_text": "新父文案"}]
    if change == "category": rows[0]["category"] = "雪糕"
    updated = base_manifest(rows)
    if change == "base": updated["rows"] = [base_row("a", ("做工", "positive", "做工好"))]
    assert quality.read_quality(tmp_path, rows, updated, 1, None, INPUT_ID)["status"] == "not_materialized"
    calls.clear()
    run(tmp_path, rows, chat, manifest=updated)
    assert calls == [["a"]]


def test_read_quality_is_offline_and_corruption_is_unavailable(tmp_path, monkeypatch):
    rows = [source("a", "冰箱贴做工好")]
    original = base_manifest(rows)
    run(tmp_path, rows, responding({"a": decision("a", attr())}), manifest=original)
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "chat_json", lambda *_a, **_kw: pytest.fail("read must not call a model"))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert quality.read_quality(tmp_path, rows, original, 1, None, INPUT_ID)["status"] == "completed"
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    path = quality.sidecar_directory(tmp_path, INPUT_ID) / "manifest.json"
    path.write_text("{broken", encoding="utf-8")
    assert quality.read_quality(tmp_path, rows, original, 1, None, INPUT_ID)["topics"] == []


def test_manifest_is_bound_to_base_input_wave_and_selection(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    original = base_manifest(rows)
    for field, value in (("wave", 2), ("selected", "雪糕"), ("input_snapshot_id", "b" * 64), ("source_sha256", "x" * 64)):
        changed = {**original, field: value}
        with pytest.raises(ValueError, match="不匹配"):
            quality.read_quality(tmp_path, rows, changed, 1, None, INPUT_ID)
    assert list(tmp_path.iterdir()) == []


def test_exact_crosswave_row_cache_is_reused_but_manifest_is_rebound(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    original = base_manifest(rows)
    run(tmp_path, rows, responding({"a": decision("a", attr())}), manifest=original)
    rows2 = [{**rows[0], "wave": 2}]
    manifest2 = base_manifest(rows2, wave=2, selected="冰箱贴", input_id="b" * 64)
    result = run(tmp_path, rows2, lambda *_a, **_kw: pytest.fail("unchanged exact source should be reused"),
                 manifest=manifest2, wave=2, selected="冰箱贴", input_id="b" * 64)
    assert result["status"] == "completed"
    assert result["input_snapshot_id"] == "b" * 64 and result["selected"] == "冰箱贴"
    assert stored_manifest(tmp_path, "b" * 64)["base_source_sha256"] == manifest2["source_sha256"]


def test_partial_output_is_saved_then_only_missing_rows_are_retried(tmp_path):
    rows = [source(str(i), "冰箱贴做工好") for i in range(3)]
    calls = []
    def chat(_system, prompt, **_kwargs):
        items = json.loads(prompt)["inputs"]
        keys = [item["evidence_id"] for item in items]; calls.append(keys)
        if len(calls) == 1:
            return {"rows": [decision(keys[0], attr())]}
        raise RuntimeError("quota key=secret-do-not-log")
    partial = run(tmp_path, rows, chat, batch_size=3)
    assert partial["status"] == "partial" and partial["summary"]["reviewed_comment_count"] == 1
    assert calls == [["0", "1", "2"], ["1"]]
    saved = stored_manifest(tmp_path)
    assert len(saved["rows"]) == 1
    assert "secret-do-not-log" not in json.dumps(saved["errors"])
    resumed_calls = []
    result = run(tmp_path, rows, responding({str(i): decision(str(i), attr()) for i in range(3)}, resumed_calls))
    assert result["status"] == "completed" and resumed_calls == [["1", "2"]]
    assert stored_manifest(tmp_path)["errors"] == []


@pytest.mark.parametrize("failure", ["schema", "json", "llm_json"])
def test_schema_json_errors_get_one_informed_single_row_repair(tmp_path, failure):
    rows = [source(str(i), "冰箱贴做工好") for i in range(4)]
    calls = []
    def chat(_system, prompt, **_kwargs):
        items = json.loads(prompt)["inputs"]
        keys = [item["evidence_id"] for item in items]; calls.append(keys)
        if len(keys) > 1:
            if failure == "json": raise json.JSONDecodeError("broken", "", 0)
            if failure == "llm_json": raise ValueError("LLM JSON output truncated; reduce batch size")
            return {"rows": []}
        assert json.loads(prompt)["repair_feedback"][0]["evidence_id"] == keys[0]
        return {"rows": [decision(keys[0], attr())]}
    result = run(tmp_path, rows, chat, batch_size=4)
    assert result["status"] == "completed" and len(calls) == 5
    assert stored_manifest(tmp_path)["model_attempt_counts"] == {str(i): 2 for i in range(4)}
    assert stored_manifest(tmp_path)["errors"] == []


@pytest.mark.parametrize("exception", [RuntimeError("quota/credential"), ValueError("bad provider configuration")])
def test_transport_failure_is_not_recursively_amplified_and_defers_new_batches(tmp_path, exception):
    rows = [source(str(i), "冰箱贴做工好") for i in range(6)]
    calls = []
    def chat(*_args, **_kwargs):
        calls.append(True)
        raise exception
    result = run(tmp_path, rows, chat, batch_size=2)
    assert result["status"] == "partial" and len(calls) == 1
    errors = stored_manifest(tmp_path)["errors"]
    assert sum(e["error_code"] == "provider_transport_error" for e in errors) == 2
    assert sum(e["error_code"] == "provider_failure_deferred" for e in errors) == 4
    assert "quota/credential" not in json.dumps(errors)


def test_existing_lock_is_not_deleted_and_replaced_owner_lock_is_preserved(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    directory = quality.sidecar_directory(tmp_path, INPUT_ID); directory.mkdir(parents=True)
    lock = directory / "materializer.lock"; lock.write_text("existing-owner", encoding="utf-8")
    with pytest.raises(FileExistsError):
        run(tmp_path, rows, lambda *_a, **_kw: pytest.fail("locked"))
    assert lock.read_text("utf-8") == "existing-owner"
    lock.unlink()
    def chat(*_args, **_kwargs):
        lock.unlink(); lock.write_text("replacement-owner", encoding="utf-8")
        return {"rows": [decision("a", attr())]}
    assert run(tmp_path, rows, chat)["status"] == "completed"
    assert lock.read_text("utf-8") == "replacement-owner"


def test_prompt_excludes_old_results_source_category_and_all_parent_opinions():
    rows = [source("a", "冰箱贴好看", category="旧分类哨兵", parent_context=[
        {"evidence_id": "p", "source_text": "美得惊天地泣鬼神的磁贴 #手表 #文创"}])]
    original = base_manifest(rows, [base_row("a", ("其他", "negative", "冰箱贴好看"))])
    _system, prompt = quality.build_prompt(prepared(rows, original))
    decoded = json.loads(prompt)
    item = decoded["inputs"][0]
    assert set(item) == {"evidence_id", "text", "parent_references"}
    assert item["text"] == rows[0]["text"]
    assert item["parent_references"] == [{"parent_evidence_id": "p", "product_references": [
        {"category": "冰箱贴", "quote": "磁贴"}], "single_named_product": True}]
    assert "旧分类哨兵" not in prompt and "美得惊天地泣鬼神" not in prompt
    assert "base_row" not in prompt and "original_attributes" not in prompt
    assert "每个属性单独确定target_category" in prompt


@pytest.mark.parametrize("text,parent,expected", [
    ("磁贴做工好", None, "冰箱贴"),
    ("玉壶春瓶可以插花", None, "花瓶"),
    ("瓶子可以装水", None, "花瓶"),
    ("做工好", "这个漂亮的磁贴", "冰箱贴"),
])
def test_literal_shape_aliases_support_target_without_exact_canonical_name(text, parent, expected):
    source_row = source("a", text, parent_context=[{"evidence_id": "p", "source_text": parent}] if parent else [])
    quote = "磁贴" if expected == "冰箱贴" else "玉壶春瓶" if "玉壶春瓶" in text else "瓶子"
    response = attr("做工" if expected == "冰箱贴" else "功能实用", "positive" if expected == "冰箱贴" else "neutral",
        text, expected, target_quote=quote, basis="parent_specific" if parent else "comment_explicit",
        parent_id="p" if parent else None)
    parsed = quality.validate_rows({"rows": [decision("a", response)]}, prepared([source_row]))
    assert parsed["a"]["aspects"][0]["target_category"] == expected


@pytest.mark.parametrize("parent", ["#冰箱贴 #文创", "好看的冰箱贴和手表"])
def test_parent_specific_rejects_tag_only_or_multiple_literal_product_forms(parent):
    rows = [source("a", "做工好", parent_context=[{"evidence_id": "p", "source_text": parent}])]
    with pytest.raises(quality.QualityValidationError) as error:
        quality.validate_rows({"rows": [decision("a", attr(basis="parent_specific", target_quote="冰箱贴", parent_id="p"))]}, prepared(rows))
    assert error.value.code == "target_parent_not_single_product"


def test_parent_product_cannot_override_an_explicit_comment_product():
    rows = [source("a", "雪糕好看", parent_context=[{"evidence_id": "p", "source_text": "一枚冰箱贴"}])]
    with pytest.raises(quality.QualityValidationError) as error:
        quality.validate_rows({"rows": [decision("a", attr("外观设计", "positive", "雪糕好看",
            "冰箱贴", basis="parent_specific", target_quote="冰箱贴", parent_id="p"))]}, prepared(rows))
    assert error.value.code == "target_parent_conflicts_with_comment_product"


def test_longer_aliases_do_not_create_spurious_multiple_parent_products():
    hints = quality._parent_references(source("a", "好看", parent_context=[
        {"evidence_id": "p", "source_text": "新出的考古盲盒很棒"}]))
    assert hints == [{"parent_evidence_id": "p", "product_references": [
        {"category": "考古盲盒", "quote": "考古盲盒"}], "single_named_product": True}]


@pytest.mark.parametrize("parent", ["这个不是冰箱贴，而是一个文创香炉", "这个像冰箱贴，其实是一个文创香炉", "可能是冰箱贴吧"])
def test_parent_names_in_negation_comparison_or_uncertainty_cannot_ground_target(parent):
    rows = [source("a", "不好用", parent_context=[{"evidence_id": "p", "source_text": parent}])]
    hint = quality._parent_references(rows[0])[0]
    assert hint["single_named_product"] is False
    with pytest.raises(quality.QualityValidationError, match="target_parent_not_single_product"):
        quality.validate_rows({"rows": [decision("a", attr("功能实用", "negative", "不好用",
            basis="parent_specific", target_quote="冰箱贴", parent_id="p"))]}, prepared(rows))


def test_same_category_parent_list_and_repeated_caption_are_distinguished():
    listed = quality._parent_references(source("a", "做工好", parent_context=[
        {"evidence_id": "p", "source_text": "这个磁贴和另一个磁贴都很好看"}]))[0]
    duplicate_caption = quality._parent_references(source("a", "做工好", parent_context=[
        {"evidence_id": "p", "source_text": "这枚磁贴\n这枚磁贴"}]))[0]
    assert listed["single_named_product"] is False
    assert duplicate_caption["single_named_product"] is True


@pytest.mark.parametrize("text,attribute,code", [
    ("是故宫的桃花锦鲤手表 有箭头可以看到时间", attr("外观设计", "positive", "是故宫的桃花锦鲤手表", "手表", target_quote="手表"), "product_name_is_not_appearance_praise"),
    ("是故宫的桃花锦鲤手表 有箭头可以看到时间", attr("功能实用", "positive", "有箭头可以看到时间", "手表", target_quote="手表"), "feature_description_is_not_usefulness_praise"),
    ("人家是青绿山水画啦[捂脸]被说成蓝不蓝绿不绿@", attr("外观设计", "negative", "被说成蓝不蓝绿不绿", None, basis="uncertain", target_quote=""), "reported_speech_is_not_author_stance"),
    ("一个观赏性为主的商品呀，，不要计较真实用性了", attr("功能实用", "negative", "一个观赏性为主的商品呀，，不要计较真实用性了", None, basis="uncertain", target_quote=""), "ornamental_positioning_is_not_function_defect"),
    ("主作用是观赏副作用才是看时间呀", attr("功能实用", "mixed", "主作用是观赏副作用才是看时间呀", None, basis="uncertain", target_quote=""), "ornamental_positioning_is_not_function_defect"),
    ("最关键的不是她能画出来，而是她能做出来", attr("做工", "positive", "最关键的不是她能画出来，而是她能做出来", None, basis="uncertain", target_quote=""), "creator_capability_is_not_workmanship_praise"),
    ("整体视频风格都有模仿 姐妹 设计的很好看 但是不要学别人", attr("文化创意", "negative", "整体视频风格都有模仿", None, basis="uncertain", target_quote=""), "video_style_is_not_product_creativity"),
    ("这真的不好看，还是原作好看...", attr("文化创意", "negative", "还是原作好看...", None, basis="uncertain", target_quote=""), "aesthetic_comparison_is_not_creativity"),
    ("普通做工的冰箱贴卖68", attr("做工", "negative", "普通做工的冰箱贴卖68"), "ordinary_workmanship_is_not_rough"),
    ("可以精细，贵了不买账", attr("做工", "positive", "可以精细", None, basis="uncertain", target_quote=""), "conditional_precision_is_not_existing_praise"),
])
def test_observed_semantic_errors_cannot_pass_v2_validation(text, attribute, code):
    with pytest.raises(quality.QualityValidationError) as error:
        quality.validate_rows({"rows": [decision("a", attribute)]}, prepared([source("a", text)]))
    assert error.value.code == code


def test_parent_author_praise_cannot_be_borrowed_in_semantic_reason():
    rows = [source("a", "手表可以看到时间")]
    attribute = attr("外观设计", "positive", "手表", "手表", target_quote="手表")
    attribute["reason"] = "结合父文案好美的，可支持对外观的正面评价。"
    with pytest.raises(quality.QualityValidationError) as error:
        quality.validate_rows({"rows": [decision("a", attribute)]}, prepared(rows))
    assert error.value.code == "parent_opinion_is_not_comment_sentiment"


@pytest.mark.parametrize("text", ["今天才知道这个可以发光", "用小程序扫是可以动的", "居然能开盖…"])
def test_plain_feature_information_can_be_neutral_without_becoming_praise(text):
    rows = [source("a", text)]
    attribute = attr("功能实用", "neutral", text, None, basis="uncertain", target_quote="")
    assert quality.validate_rows({"rows": [decision("a", attribute)]}, prepared(rows))
    attribute["sentiment"] = "positive"
    with pytest.raises(quality.QualityValidationError, match="feature_description"):
        quality.validate_rows({"rows": [decision("a", attribute)]}, prepared(rows))


def test_legal_rows_survive_bad_peer_and_repair_receives_specific_error_code(tmp_path):
    rows = [source("good", "冰箱贴做工好"), source("bad", "为什么我的冰箱贴吸不住")]
    calls = []
    bad_attribute = attr("磁吸兼容", "negative", "为什么我的冰箱贴吸不住")
    def chat(_system, prompt, **_kwargs):
        data = json.loads(prompt); keys = [item["evidence_id"] for item in data["inputs"]]; calls.append(keys)
        if len(keys) == 2:
            return {"rows": [decision("good", attr()), decision("bad", bad_attribute, kind="question")]}
        assert keys == ["bad"]
        assert data["repair_feedback"][0]["error_code"] == "non_evaluation_has_attributes"
        assert "feedback_kind改evaluation" in data["repair_feedback"][0]["instruction"]
        return {"rows": [decision("bad", bad_attribute)]}
    result = run(tmp_path, rows, chat)
    assert result["status"] == "completed" and calls == [["good", "bad"], ["bad"]]
    assert stored_manifest(tmp_path)["model_attempt_counts"] == {"good": 1, "bad": 2}
    assert len(list((quality.sidecar_directory(tmp_path, INPUT_ID) / "rows").glob("*.json"))) == 2


def test_schema_budget_is_bounded_and_persisted_across_resume(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    calls = []
    def bad(*_args, **_kwargs):
        calls.append(True)
        return {"rows": [decision("a", attr(), kind="question")]}
    result = run(tmp_path, rows, bad)
    assert result["status"] == "partial" and len(calls) == 2
    saved = stored_manifest(tmp_path)
    assert saved["schema_failure_counts"] == {"a": 2}
    assert saved["errors"][0]["error_code"] == "non_evaluation_has_attributes"
    assert saved["errors"][0]["retry_exhausted"] is True
    again = run(tmp_path, rows, lambda *_a, **_kw: pytest.fail("same-policy exhausted row cannot trigger more charges"))
    assert again["status"] == "partial"
    assert stored_manifest(tmp_path)["model_attempt_counts"] == {"a": 2}


def test_atomic_manifest_replace_retries_transient_windows_lock(tmp_path, monkeypatch):
    path = tmp_path / "manifest.json"
    original_replace = Path.replace
    attempts = []

    def transient_lock(source, target):
        attempts.append(True)
        if len(attempts) < 3:
            raise PermissionError("transient reader lock")
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", transient_lock)
    quality._atomic_json(path, {"status": "running"})
    assert json.loads(path.read_text("utf-8")) == {"status": "running"}
    assert len(attempts) == 3


def test_specific_schema_feedback_survives_transport_and_repeated_interruption(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    calls = []
    def first(_system, prompt, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            return {"rows": [decision("a", attr(), kind="question")]}
        raise RuntimeError("temporary transport failure")
    assert run(tmp_path, rows, first)["status"] == "partial"
    saved = stored_manifest(tmp_path)
    assert saved["last_schema_codes"] == {"a": "non_evaluation_has_attributes"}
    assert saved["schema_failure_counts"] == {"a": 1}
    def interrupted_progress(*_args):
        raise RuntimeError("simulated interruption after publishing resumed running status")
    with pytest.raises(RuntimeError, match="simulated interruption"):
        run(tmp_path, rows, lambda *_a, **_kw: pytest.fail("must interrupt before new model work"), progress=interrupted_progress)
    assert stored_manifest(tmp_path)["errors"] == []
    assert stored_manifest(tmp_path)["last_schema_codes"] == {"a": "non_evaluation_has_attributes"}
    def fixed(_system, prompt, **_kwargs):
        assert json.loads(prompt)["repair_feedback"][0]["error_code"] == "non_evaluation_has_attributes"
        return {"rows": [decision("a", attr())]}
    assert run(tmp_path, rows, fixed)["status"] == "completed"


def test_unresolvable_target_can_be_repaired_to_null_without_losing_other_attributes(tmp_path):
    rows = [source("a", "做工好", parent_context=[{"evidence_id": "p", "source_text": "#冰箱贴 #文创"}])]
    calls = []
    def chat(_system, prompt, **_kwargs):
        data = json.loads(prompt); calls.append(data)
        if len(calls) == 1:
            return {"rows": [decision("a", attr(basis="parent_specific", target_quote="冰箱贴", parent_id="p"))]}
        assert data["repair_feedback"][0]["error_code"] == "target_parent_not_single_product"
        return {"rows": [decision("a", attr(target=None, basis="uncertain", target_quote=""))]}
    result = run(tmp_path, rows, chat)
    assert result["status"] == "completed" and len(calls) == 2
    assert result["topics"][0]["reviews"][0]["category"] is None
    assert result["topics"][0]["label"] == "做工好"


def test_v1_quality_manifests_and_locks_are_never_loaded_or_modified_by_v2(tmp_path):
    rows = [source("a", "冰箱贴做工好")]
    old = tmp_path / "presentation_sentiment" / INPUT_ID / "sentiment_target_quality_v1"
    old.mkdir(parents=True)
    (old / "manifest.json").write_text('{"status":"running"}', encoding="utf-8")
    (old / "materializer.lock").write_text("original-owner", encoding="utf-8")
    before = {p: p.read_bytes() for p in old.rglob("*") if p.is_file()}
    calls = []
    assert run(tmp_path, rows, responding({"a": decision("a", attr())}, calls))["status"] == "completed"
    assert calls == [["a"]]
    assert before == {p: p.read_bytes() for p in old.rglob("*") if p.is_file()}
    assert quality.POLICY_VERSION == "sentiment_target_quality_v2"
