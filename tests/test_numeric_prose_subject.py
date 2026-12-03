"""Comparative objects must not hijack the subject of later numeric claims."""
import copy
import json

import pytest

from mvp.pipeline import analysis


REFERENCE = {
    "毛绒玩偶": {"group": "candidates", "metrics": {"potential_score": 79.525, "hot_score": 75.43, "sales_signal": 100., "product_count": 2, "rank": 1}},
    "帆布包": {"group": "candidates", "metrics": {"potential_score": 11.7936, "hot_score": 14.1523, "sales_signal": 0., "product_count": 64, "rank": 2}},
}
CLAIMS = [{"object_id": "毛绒玩偶", "metric": metric, "comparison": comparison, "value": value}
          for metric, comparison, value in (("potential_score", "equal", 79.525), ("potential_score", "rank", 1),
                                             ("hot_score", "equal", 75.43), ("hot_score", "rank", 1), ("rank", "equal", 1))]
LIVE_EQUIVALENT = (
    "在现有两个候选中，毛绒玩偶的潜力分（potential_score）为79.525，高于帆布包的11.7936，且其潜力分在候选中排名第1；"
    "热度分（hot_score）为75.43，同样高于帆布包的14.1523，排名第1。其销量信号（sales_signal）为100.0，"
    "样本供给缺口（sample_supply_gap）为100.0，均高于帆布包的0.0。但需注意：毛绒玩偶的product_count仅为2，"
    "样本量很小，不能据此推断真实市场竞争小；comment_count、semantic_comment_count、video_count均为0，"
    "社交关注度（social_attention）与未满足需求（unmet_need）缺失，覆盖率（hot_coverage、potential_coverage）均为0.75，"
    "因此结论存在不确定性。该分数仅代表样本筛选优先级，不代表盈利或收益。")


def test_actual_equivalent_correct_prose_keeps_recommendation_subject():
    checked = analysis._validate_numeric_claims({"rationale": LIVE_EQUIVALENT, "numeric_claims": CLAIMS},
                                               REFERENCE, "毛绒玩偶", "potential_score")
    assertions = checked["numeric_validation"]["prose_assertions_checked"]
    assert {a["object_id"] for a in assertions if a["comparison"] == "rank"} == {"毛绒玩偶"}
    assert any(a["metric"] == "potential_score" and a["comparison"] == "rank" and a["value"] == 1 for a in assertions)


@pytest.mark.parametrize("lead", ["高于", "同样高于", "且高于", "亦高于", "并且优于", "还超过", "但高于"])
def test_comparison_only_clause_does_not_change_continued_subject(lead):
    rationale = f"毛绒玩偶潜力得分79.525，{lead}帆布包的11.7936，且其潜力排名第1。"
    checked = analysis._check_numeric_prose(rationale, REFERENCE, "毛绒玩偶", "potential_score")
    assert checked[-1] == {"object_id": "毛绒玩偶", "metric": "potential_score", "value": 1, "comparison": "rank", "source": "rationale"}


def test_pronoun_does_not_override_the_actual_explicit_nonselected_subject():
    checked = analysis._check_numeric_prose("帆布包潜力得分11.7936，低于毛绒玩偶的79.525，其潜力排名第2。",
                                            REFERENCE, "毛绒玩偶", "potential_score")
    assert checked[-1]["object_id"] == "帆布包" and checked[-1]["value"] == 2
    with pytest.raises(analysis.NumericConsistencyError, match="actual rank 2"):
        analysis._check_numeric_prose("帆布包潜力得分11.7936，低于毛绒玩偶的79.525，其潜力排名第1。",
                                      REFERENCE, "毛绒玩偶", "potential_score")


def test_explicit_comparison_object_metric_is_still_checked_locally():
    checked = analysis._check_numeric_prose("毛绒玩偶潜力得分79.525，高于帆布包潜力得分11.7936，其潜力排名第1。",
                                            REFERENCE, "毛绒玩偶", "potential_score")
    assert any(a["object_id"] == "帆布包" and a["value"] == 11.7936 for a in checked)
    assert checked[-1]["object_id"] == "毛绒玩偶"
    with pytest.raises(analysis.NumericConsistencyError, match="Value mismatch: 帆布包"):
        analysis._check_numeric_prose("毛绒玩偶潜力得分79.525，高于帆布包潜力得分999，其潜力排名第1。",
                                      REFERENCE, "毛绒玩偶", "potential_score")


def test_named_new_subject_still_changes_discourse_context():
    checked = analysis._check_numeric_prose("帆布包潜力得分11.7936，毛绒玩偶潜力得分79.525，其潜力排名第1。",
                                            REFERENCE, "帆布包", "potential_score")
    assert checked[-1]["object_id"] == "毛绒玩偶"


@pytest.mark.parametrize("false_text", ["毛绒玩偶潜力得分999，高于帆布包的11.7936，其潜力排名第1。",
                                       "帆布包潜力排名第一，高于毛绒玩偶的79.525。",
                                       "帆布包潜力得分最高，低于毛绒玩偶的79.525。"])
def test_existing_false_values_and_false_rankings_remain_blocked(false_text):
    with pytest.raises(analysis.NumericConsistencyError):
        analysis._validate_numeric_claims({"rationale": false_text, "numeric_claims": CLAIMS}, REFERENCE,
                                          "毛绒玩偶", "potential_score")


def test_numeric_repair_prompt_demands_new_explicit_single_object_statements(monkeypatch):
    requests = []
    response = {"rationale": "帆布包潜力排名第一。", "numeric_claims": copy.deepcopy(CLAIMS)}
    def model(system, prompt, **kwargs):
        requests.append(json.loads(prompt))
        if len(requests) == 1:
            return copy.deepcopy(response)
        correction = requests[-1]["correction_required"]
        assert "不得原样重复" in correction["instruction"]
        assert any("完整写出" in rule and "禁止使用其" in rule for rule in correction["rationale_format"])
        assert any("独立分句" in rule for rule in correction["rationale_format"])
        return {"rationale": "毛绒玩偶potential_score为79.525。毛绒玩偶potential_score排名第1。帆布包potential_score为11.7936。", "numeric_claims": copy.deepcopy(CLAIMS)}
    monkeypatch.setattr(analysis.llm_client, "chat_json", model)
    validator = lambda data: analysis._validate_numeric_claims(data, REFERENCE, "毛绒玩偶", "potential_score")
    validated, audit, error = analysis._validated_model_call({"numeric_reference": REFERENCE}, validator, 1200)
    assert error is None and validated and len(requests) == 2
    assert [attempt["status"] for attempt in audit] == ["rejected", "accepted"]


def test_repeating_false_prose_after_correction_still_fails_closed(monkeypatch):
    monkeypatch.setattr(analysis.llm_client, "chat_json", lambda *a, **k: {"rationale": "帆布包潜力排名第一。", "numeric_claims": CLAIMS})
    validator = lambda data: analysis._validate_numeric_claims(data, REFERENCE, "毛绒玩偶", "potential_score")
    validated, audit, error = analysis._validated_model_call({"numeric_reference": REFERENCE}, validator, 1200)
    assert validated is None and isinstance(error, analysis.NumericConsistencyError)
    assert [attempt["status"] for attempt in audit] == ["rejected", "rejected"]
