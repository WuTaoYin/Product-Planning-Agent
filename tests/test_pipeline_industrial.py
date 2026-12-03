"""Industrial hypotheses stay traceable and separate from measured validation."""
import json

import pytest

from mvp.pipeline.industrial import build_industrial_analysis, load_source_register
from mvp.services import llm_client


def inputs():
    cleaning = {"rows": [
        {"evidence_id": "c:one", "platform": "douyin", "category": "冰箱贴", "keep": True,
         "original_text": "这个陶瓷冰箱贴摔坏了，希望更耐摔", "source_url": "https://example.test/one"},
        {"evidence_id": "c:two", "platform": "bilibili", "category": "冰箱贴", "keep": True,
         "original_text": "希望更耐摔，现在掉地上会碎", "source_url": "https://example.test/two"},
        {"evidence_id": "c:excluded", "platform": "douyin", "category": "冰箱贴", "keep": False,
         "original_text": "广告"},
        {"evidence_id": "c:mall", "platform": "京东", "category": "冰箱贴", "keep": True,
         "original_text": "希望更耐摔"}]}
    expectations = {"rows": [{"evidence_id": eid, "dimension": "质量耐用", "kind": "explicit",
        "desired_outcome": "更耐摔", "evidence_quote": "希望更耐摔", "audit_decision": "confirmed_expectation"}
        for eid in ("c:one", "c:two", "c:mall")]}
    return {"scope": {"category": "文物文创"}}, {"products": [{"category": "冰箱贴"}]}, cleaning, expectations


def valid_response(prompt):
    request = json.loads(prompt)
    return {"rows": [{"requirement_id": r["requirement_id"], "evidence_ids": r["evidence_ids"],
        "source_ids": ["method:qfd", "method:fmea"],
        "technical_requirement": "建议比较材料和防护结构以改善意外跌落后的完整性，待验证",
        "measurable_characteristic": "拟测跌落后外观完整性与功能保持情况",
        "process_options": ["比较包覆防护与材料替代方案，待样品确认"],
        "risks": ["材料替代可能影响文化表达与重量，需验证"],
        "validation_method": "先确定实际使用场景，再与供应商制定跌落对比试验并记录损伤"}
        for r in request["inputs"]]}


def configure(monkeypatch, callback):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "fixture"})
    monkeypatch.setattr(llm_client, "chat_json", callback)


def test_source_register_states_method_scope_not_product_certification():
    sources = load_source_register()
    assert {s["id"] for s in sources} >= {"method:qfd", "method:fmea", "method:dfma"}
    assert all(s["product_compliance_status"] == "not_assessed" for s in sources)
    assert next(s for s in sources if s["id"] == "method:qfd")["version"] == "2021"


def test_rule_scaffolding_groups_need_without_erasing_independent_comments(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: pytest.fail("rules-only must not read model configuration"))
    result = build_industrial_analysis(*inputs(), use_llm=False)
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert row["evidence_ids"] == ["c:one", "c:two"]
    assert row["comment_count"] == 2 and len(row["evidence_quotes"]) == 2
    assert row["target_value"] is None and row["verification_status"] == "not_tested"
    assert result["llm_status"] == "not_requested"
    assert result["summary"]["evidence_comment_count"] == 2


def test_selected_filter_does_not_attribute_unknown_category_to_selected():
    brief, bundle, cleaning, expectations = inputs()
    cleaning["rows"][1]["category"] = None
    result = build_industrial_analysis(brief, bundle, cleaning, expectations, selected="冰箱贴", use_llm=False)
    assert result["rows"][0]["evidence_ids"] == ["c:one"]
    result = build_industrial_analysis(brief, bundle, cleaning, expectations, selected="书签", use_llm=False)
    assert result["rows"] == [] and result["llm_status"] == "not_applicable_no_evidence"


def test_invalid_quote_is_rejected_without_inventing_demand():
    brief, bundle, cleaning, expectations = inputs()
    expectations["rows"][0]["evidence_quote"] = "这个产品导致严重伤害"
    expectations["rows"] = expectations["rows"][:1]
    result = build_industrial_analysis(brief, bundle, cleaning, expectations, use_llm=False)
    assert not result["rows"]
    assert result["summary"]["rejected_input_count"] == 1


def test_success_enriches_hypotheses_but_never_claims_tested(monkeypatch):
    configure(monkeypatch, lambda system, prompt, **kw: valid_response(prompt))
    result = build_industrial_analysis(*inputs())
    assert result["llm_status"] == "completed"
    row = result["rows"][0]
    assert row["engineering_status"] == "hypothesis_requires_validation"
    assert row["verification_status"] == "not_tested" and row["target_value"] is None
    assert "待验证" in row["technical_requirement"]
    assert not any("score" in key or "rank" in key for key in row)


@pytest.mark.parametrize("bad_field,bad_value", [
    ("technical_requirement", "从1米跌落必须完好"),
    ("technical_requirement", "已经验证耐摔"),
    ("evidence_ids", ["c:invented"]),
    ("source_ids", ["invented:standard"]),
    ("process_options", []),
])
def test_invalid_model_claims_fail_closed(monkeypatch, bad_field, bad_value):
    calls = []
    def model(system, prompt, **kw):
        calls.append(prompt)
        response = valid_response(prompt)
        response["rows"][0][bad_field] = bad_value
        return response
    configure(monkeypatch, model)
    result = build_industrial_analysis(*inputs())
    assert len(calls) == 2
    assert result["llm_status"] == "failed" and result["errors"]
    row = result["rows"][0]
    assert row["technical_requirement"] is None
    assert row["engineering_status"] == "needs_engineering_review"


def test_invalid_output_can_be_repaired_once(monkeypatch):
    calls = []
    def model(system, prompt, **kw):
        calls.append(json.loads(prompt))
        response = valid_response(prompt)
        if len(calls) == 1:
            response["rows"][0]["technical_requirement"] = "耐受100次跌落"
        return response
    configure(monkeypatch, model)
    result = build_industrial_analysis(*inputs())
    assert result["llm_status"] == "completed"
    assert len(calls) == 2 and "validation_feedback" in calls[1]


def test_validated_cache_reused_but_corrupt_cache_never_accepted(monkeypatch, tmp_path):
    calls = []
    configure(monkeypatch, lambda system, prompt, **kw: calls.append(prompt) or valid_response(prompt))
    first = build_industrial_analysis(*inputs(), cache_dir=tmp_path)
    second = build_industrial_analysis(*inputs(), cache_dir=tmp_path)
    assert first["llm_status"] == second["llm_status"] == "completed"
    assert len(calls) == 1 and second["summary"]["cache_reused_count"] == 1
    path = next(tmp_path.glob("*.json"))
    cached = json.loads(path.read_text(encoding="utf-8"))
    cached["rows"][0]["evidence_ids"] = ["not:a:source"]
    path.write_text(json.dumps(cached), encoding="utf-8")
    third = build_industrial_analysis(*inputs(), cache_dir=tmp_path)
    assert len(calls) == 2 and third["llm_status"] == "completed"


def test_missing_model_configuration_is_explicit_not_fake_success(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    result = build_industrial_analysis(*inputs())
    assert result["llm_status"] == "failed"
    assert result["errors"][0]["error"] == "LLMNotConfiguredError"


def test_cancellation_propagates_outside_llm_failure_handler(monkeypatch):
    configure(monkeypatch, lambda system, prompt, **kw: valid_response(prompt))
    calls = []
    class Cancelled(Exception):
        pass
    def checkpoint():
        calls.append(1)
        if len(calls) == 2:
            raise Cancelled()
    with pytest.raises(Cancelled):
        build_industrial_analysis(*inputs(), checkpoint=checkpoint)


def test_pain_without_explicit_expectation_is_labeled_inferred():
    brief, bundle, cleaning, _ = inputs()
    cleaning["rows"][0]["pain_points"] = ["陶瓷易碎"]
    result = build_industrial_analysis(brief, bundle, cleaning, {"rows": []}, use_llm=False)
    assert result["rows"][0]["demand_kind"] == "inferred_from_pain"
    assert result["rows"][0]["input_basis"] == "cleaned_pain_hypothesis"
    assert result["rows"][0]["evidence_quotes"][0]["quote"] == cleaning["rows"][0]["original_text"]


def test_parent_gate_scope_excludes_retained_cleaning_from_pain_fallback():
    brief, bundle, cleaning, expectations = inputs()
    cleaning["rows"][1]["pain_points"] = ["陶瓷易碎"]
    bundle["comments"] = [cleaning["rows"][0]]
    result = build_industrial_analysis(brief, bundle, cleaning, expectations, use_llm=False)
    assert result["source_scope_policy"] == "parent_gated_bundle_comments_v1"
    assert result["summary"]["eligible_social_comment_count"] == 1
    assert result["summary"]["scope_excluded_comment_count"] == 1
    assert result["excluded_comment_evidence_ids"] == ["c:two"]
    assert {eid for row in result["rows"] for eid in row["evidence_ids"]} == {"c:one"}
    assert len(cleaning["rows"]) == 4 and cleaning["rows"][1]["keep"] is True


def test_explicit_empty_analysis_scope_cannot_fall_back_to_full_cleaning(monkeypatch):
    brief, bundle, cleaning, expectations = inputs()
    cleaning["rows"][0]["pain_points"] = ["陶瓷易碎"]
    bundle["comments"] = []
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **k: pytest.fail("empty scope must not call model"))
    result = build_industrial_analysis(brief, bundle, cleaning, expectations, use_llm=True)
    assert result["rows"] == [] and result["llm_status"] == "not_applicable_no_evidence"
    assert result["summary"]["scope_excluded_comment_count"] == 2


@pytest.mark.parametrize("scope", [None, {}, ["c:one"], [{}]])
def test_malformed_explicit_analysis_scope_fails_closed(scope):
    brief, bundle, cleaning, expectations = inputs()
    bundle["comments"] = scope
    with pytest.raises(ValueError, match="evidence scope"):
        build_industrial_analysis(brief, bundle, cleaning, expectations, use_llm=False)


def test_duplicate_or_omitted_requirement_ids_are_not_accepted(monkeypatch):
    configure(monkeypatch, lambda system, prompt, **kw: {"rows": []})
    result = build_industrial_analysis(*inputs())
    assert result["llm_status"] == "failed" and result["rows"][0]["technical_requirement"] is None
