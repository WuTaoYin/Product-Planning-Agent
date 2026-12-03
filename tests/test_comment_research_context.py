"""A related video does not turn every child comment into selected-product VOC."""
import copy
import json

import pytest

from mvp.pipeline import analysis
from mvp.pipeline.expectations import summarize
from mvp.services import llm_client
from _feedback_audit_fixture import audit_response


def source(key, text, **extra):
    return {"id": key, "evidence_id": "c:" + key, "text": text, "category": "毛绒玩偶", "platform": "bilibili",
            "product_id": "v:one", "source_url": "https://example.test/video", **extra}


def research_context(**overrides):
    return {"category": "文物文创", "selected": "毛绒玩偶", "scope": {"description": "全国博物馆及文物衍生品"},
        "product_forms": ["毛绒玩偶"], "parent_contents": [{"id": "v:one", "evidence_id": "v:evidence",
            "platform": "bilibili", "title": "博物馆文物原型毛绒玩偶挂件介绍", "summary": "展示文物衍生毛绒玩偶的日常使用与挂扣",
            "source_url": "https://example.test/video", "relevance": "relevant", "relevance_model": "deepseek-fixture",
            "content_basis": "video_caption_text_only"}], **overrides}


def response(prompt, decisions):
    req = json.loads(prompt)
    result = []
    for row in req["inputs"]:
        rel, pain = decisions[row["id"]]
        item = {"id": row["id"], "evidence_id": row["evidence_id"], "keep": rel in {"direct", "contextual"},
            "reason": "按评论实际话题与研究上下文判定", "themes": [], "pain_points": pain,
            "sentiment": "negative" if pain else "neutral", "confidence": .9, "severity": 2 if pain else 1,
            "consumer_expectations": []}
        if "research_context" in req:
            parents = row.get("research_parent_context", [])
            parent = parents[0] if parents and rel == "contextual" else None
            item.update(context_relevance=rel, context_reason="评论明确谈本品" if rel == "direct" else "逐条核对实际对象与父产品证据",
                context_quote=row["text"] if rel != "uncertain" else "", parent_evidence_id=parent["evidence_id"] if parent else None,
                parent_quote=parent["source_text"] if parent else "",
                parent_product_relevance="selected_product" if parent else "not_used")
        result.append(item)
    return {"rows": result}


def configure(monkeypatch, model):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "fixture"})
    monkeypatch.setattr(llm_client, "chat_json", lambda system, prompt, **kw:
        audit_response(prompt) or model(system, prompt, **kw))


def test_individual_context_filters_fruit_and_tourism_without_losing_true_plush_pains(monkeypatch):
    rows = [source("dust", "这个毛绒玩偶容易积灰"), source("clasp", "挂扣掉了，我的毛绒挂件丢了"),
            source("fruit", "云南买的人参果又贵又难吃"), source("tourism", "七里山塘游客太多，景区管理混乱"),
            source("pronoun", "这个哪里买"), source("unknown", "这个太贵了", product_id="unlinked", source_url="")]
    decisions = {"dust": ("direct", ["积灰"]), "clasp": ("direct", ["挂扣不牢"]), "fruit": ("off_topic", []),
                 "tourism": ("off_topic", []), "pronoun": ("contextual", []), "unknown": ("uncertain", [])}
    seen = []
    def model(system, prompt, **kwargs):
        seen.append(json.loads(prompt))
        return response(prompt, decisions)
    configure(monkeypatch, model)
    result = analysis.clean_comments(rows, research_context=research_context(), require_expectations=True)
    assert result["semantic_status"] == "completed"
    by_id = {r["id"]: r for r in result["rows"]}
    assert [r["id"] for r in result["rows"] if r["keep"]] == ["dust", "clasp", "pronoun"]
    assert by_id["dust"]["pain_points"] == ["积灰"] and by_id["clasp"]["pain_points"] == ["挂扣不牢"]
    assert by_id["pronoun"]["parent_evidence_id"] == "v:evidence"
    assert not by_id["unknown"]["research_parent_context"]
    assert all(r["original_text"] == original["text"] for r, original in zip(result["rows"], rows))
    assert result["summary"]["context_excluded_count"] == 3
    assert result["research_context_policy"] == analysis.COMMENT_CONTEXT_POLICY
    assert seen[0]["research_context"]["selected"] == "毛绒玩偶"
    assert all(r["inherited_category_is_not_evidence"] for r in seen[0]["inputs"])


def test_missing_comment_rows_retries_only_that_batch_in_halves(monkeypatch, tmp_path):
    rows = [source(f"row-{index}", f"毛绒玩偶体验反馈{index}") for index in range(12)]
    decisions = {row["id"]: ("direct", []) for row in rows}
    input_sizes = []

    def model(system, prompt, **kwargs):
        request = json.loads(prompt)
        input_sizes.append(len(request["inputs"]))
        if len(request["inputs"]) == 12:
            return {"rows": []}
        return response(prompt, decisions)

    configure(monkeypatch, model)
    result = analysis.clean_comments(rows, research_context=research_context(), require_expectations=True,
                                     batch_cache_dir=tmp_path)
    assert result["semantic_status"] == "completed"
    assert result["summary"]["semantic_completed_count"] == 12
    assert input_sizes.count(6) == 2
    assert all(row["keep"] is True for row in result["rows"])
    assert len(list(tmp_path.glob("*.json"))) == 2


def test_missing_rows_recursively_split_until_valid_batch_size(monkeypatch, tmp_path):
    rows = [source(f"row-{index}", f"毛绒玩偶体验反馈{index}") for index in range(12)]
    decisions = {row["id"]: ("direct", []) for row in rows}
    input_sizes = []

    def model(system, prompt, **kwargs):
        request = json.loads(prompt)
        size = len(request["inputs"])
        input_sizes.append(size)
        if size > 3:
            return {"rows": []}
        return response(prompt, decisions)

    configure(monkeypatch, model)
    result = analysis.clean_comments(rows, research_context=research_context(), require_expectations=True,
                                     batch_cache_dir=tmp_path)
    assert result["semantic_status"] == "completed"
    assert result["summary"]["semantic_completed_count"] == 12
    assert input_sizes.count(3) == 4
    assert len(list(tmp_path.glob("*.json"))) == 4


def test_invalid_batch_schema_retries_only_that_batch_in_halves(monkeypatch, tmp_path):
    rows = [source(f"row-{index}", f"毛绒玩偶体验反馈{index}") for index in range(12)]
    decisions = {row["id"]: ("direct", []) for row in rows}
    input_sizes = []

    def model(system, prompt, **kwargs):
        request = json.loads(prompt)
        input_sizes.append(len(request["inputs"]))
        if len(request["inputs"]) == 12:
            return {"invalid": "schema"}
        return response(prompt, decisions)

    configure(monkeypatch, model)
    result = analysis.clean_comments(rows, research_context=research_context(), require_expectations=True,
                                     batch_cache_dir=tmp_path)
    assert result["semantic_status"] == "completed"
    assert result["summary"]["semantic_completed_count"] == 12
    assert input_sizes.count(12) == 4
    assert input_sizes.count(6) == 2
    assert all(row["keep"] is True for row in result["rows"])
    assert len(list(tmp_path.glob("*.json"))) == 2


@pytest.mark.parametrize("corrupt", ["keep", "pain", "wish", "quote", "parent", "parent_quote", "scope_only", "enum", "parent_type"])
def test_invalid_scope_decision_fails_closed_and_is_not_cached(monkeypatch, tmp_path, corrupt):
    row = source("one", "这个哪里买")
    rel = "off_topic" if corrupt in {"keep", "pain", "wish", "quote", "enum"} else "contextual"
    def model(system, prompt, **kwargs):
        data = response(prompt, {"one": (rel, [])})
        item = data["rows"][0]
        if corrupt == "keep": item["keep"] = True
        if corrupt == "pain": item["pain_points"] = ["使用体验"]
        if corrupt == "wish": item["consumer_expectations"] = [{"dimension": "功能实用", "kind": "explicit", "desired_outcome": "耐用", "evidence_quote": "这个哪里买"}]
        if corrupt == "quote": item["context_quote"] = "它用了立刻损坏"
        if corrupt == "parent": item["parent_evidence_id"] = "v:invented"
        if corrupt == "parent_quote": item["parent_quote"] = "实物测试证明工艺稳定"
        if corrupt == "scope_only": item["parent_product_relevance"] = "scope_only"
        if corrupt == "enum": item["context_relevance"] = "parent_category_means_relevant"
        if corrupt == "parent_type": item["parent_quote"] = []
        return data
    configure(monkeypatch, model)
    result = analysis.clean_comments([row], research_context=research_context(), batch_cache_dir=tmp_path, require_expectations=True)
    assert result["semantic_status"] == "failed"
    assert not result["rows"][0]["keep"] and not result["rows"][0]["pain_points"]
    assert not list(tmp_path.glob("*.json"))


def test_unreviewed_or_unlinked_parent_cannot_authorize_contextual_comment(monkeypatch):
    calls = []
    context = research_context()
    context["parent_contents"][0]["relevance_model"] = None
    def model(system, prompt, **kwargs):
        request = json.loads(prompt)
        calls.append(request)
        assert request["inputs"][0]["research_parent_context"] == []
        return response(prompt, {"one": ("uncertain", [])})
    configure(monkeypatch, model)
    result = analysis.clean_comments([source("one", "这个真不错", parent_title="继承的毛绒标题不能证明父内容")], research_context=context)
    assert result["semantic_status"] == "completed" and not result["rows"][0]["keep"]
    assert result["rows"][0]["context_relevance"] == "uncertain"


def test_context_and_parent_content_version_prevent_legacy_cache_reuse(monkeypatch, tmp_path):
    calls = []
    def model(system, prompt, **kwargs):
        calls.append(prompt)
        return response(prompt, {"one": ("direct", ["积灰"])})
    configure(monkeypatch, model)
    rows = [source("one", "毛绒玩偶容易积灰")]
    legacy = analysis.clean_comments(rows, batch_cache_dir=tmp_path)
    context = research_context()
    scoped = analysis.clean_comments(rows, research_context=context, batch_cache_dir=tmp_path)
    again = analysis.clean_comments(rows, research_context=context, batch_cache_dir=tmp_path)
    assert len(calls) == 2 and again["summary"]["cache_reused_count"] == 1
    context["parent_contents"][0]["summary"] += "补充了实际父文案"
    changed = analysis.clean_comments(rows, research_context=context, batch_cache_dir=tmp_path)
    assert len(calls) == 3
    assert legacy["research_context_policy"] is None
    assert scoped["research_context_policy"] == changed["research_context_policy"] == analysis.COMMENT_CONTEXT_POLICY


def test_scope_change_and_selected_product_change_recompute_even_same_comments(monkeypatch, tmp_path):
    calls = []
    configure(monkeypatch, lambda system, prompt, **kw: calls.append(prompt) or response(prompt, {"one": ("direct", [])}))
    rows = [source("one", "毛绒玩偶挺可爱")]
    analysis.clean_comments(rows, research_context=research_context(), batch_cache_dir=tmp_path)
    analysis.clean_comments(rows, research_context=research_context(selected="书签"), batch_cache_dir=tmp_path)
    assert len(calls) == 2


def test_excluded_recleaned_row_does_not_leak_previous_expectation_candidates(monkeypatch):
    previous = {"dimension": "功能实用", "kind": "inferred_from_pain", "desired_outcome": "更好用", "evidence_quote": "七里山塘景区管理混乱"}
    row = source("one", "七里山塘景区管理混乱", consumer_expectations=[previous], consumer_expectation_candidates=[previous])
    configure(monkeypatch, lambda system, prompt, **kw: response(prompt, {"one": ("off_topic", [])}))
    result = analysis.clean_comments([row], research_context=research_context(), require_expectations=True)
    clean = result["rows"][0]
    assert not clean["keep"] and not clean["consumer_expectations"]
    assert "consumer_expectation_candidates" not in clean
    assert clean["previous_semantic_annotations"]["consumer_expectation_candidates"] == [previous]
    assert summarize(result["rows"])["rows"] == []


def test_context_repair_can_keep_valid_rows_and_only_retry_bad_row(monkeypatch):
    calls = []
    def model(system, prompt, **kwargs):
        request = json.loads(prompt)
        calls.append(request)
        result = response(prompt, {"one": ("direct", ["积灰"]), "two": ("off_topic", [])})
        if len(calls) == 1:
            next(r for r in result["rows"] if r["id"] == "two")["keep"] = True
        return result
    configure(monkeypatch, model)
    result = analysis.clean_comments([source("one", "毛绒玩偶积灰"), source("two", "景区管理混乱")], research_context=research_context())
    assert result["semantic_status"] == "completed"
    assert len(calls) == 2 and [r["id"] for r in calls[1]["inputs"]] == ["two"]
    assert result["rows"][0]["keep"] and not result["rows"][1]["keep"]


def test_legacy_signature_does_not_require_new_fields(monkeypatch):
    configure(monkeypatch, lambda system, prompt, **kw: response(prompt, {"one": ("direct", [])}))
    result = analysis.clean_comments([source("one", "这个不错")])
    assert result["semantic_status"] == "completed" and result["rows"][0]["keep"]
    assert result["research_context_policy"] is None
