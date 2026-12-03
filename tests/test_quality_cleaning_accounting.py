"""Pending model batches must stay outside the resolved-exclusion count."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis


def _decision(row, keep):
    return {"id": row["id"], "evidence_id": row["evidence_id"], "keep": keep,
            "reason": "有研究信息" if keep else "不属于研究范围", "themes": [], "pain_points": [],
            "sentiment": "neutral", "confidence": 0.9, "severity": 1,
            "context_relevance": "direct", "context_reason": "评论涉及研究范围",
            "context_quote": row["text"], "parent_evidence_id": None,
            "parent_quote": "", "parent_product_relevance": "not_used"}


@pytest.mark.parametrize("failure", ["missing_row", "transport_error"])
def test_pending_batch_is_not_counted_as_semantically_removed(monkeypatch, failure):
    monkeypatch.setattr(analysis.llm_client, "check_configured", lambda: True)

    def respond(_system, prompt, **_kwargs):
        request = json.loads(prompt)
        inputs = request["inputs"]
        if len(inputs) == 1:
            if failure == "transport_error":
                raise TimeoutError("mock transport failure")
            return {"rows": []}
        return {"rows": [_decision(item, keep=index == 0) for index, item in enumerate(inputs)]}

    monkeypatch.setattr(analysis.llm_client, "chat_json", respond)
    comments = [{"id": f"c{i}", "evidence_id": f"e{i}", "platform": "douyin",
                 "product_id": "p1", "text": f"原始评论{i}"} for i in range(25)]

    result = analysis.clean_comments(comments, research_context={"category": "文创", "selected": None,
                                                                  "scope": {"category": "文创"}, "product_forms": []})
    summary = result["summary"]

    assert summary["semantic_completed_count"] == 24
    assert summary["semantic_pending_count"] == 1
    unresolved = next(row for row in result["rows"] if row["id"] == "c24")
    assert unresolved["analysis_method"] == "pending"
    assert unresolved["keep"] is False
    # The first completed batch contains one retained and 23 reviewed excludes.
    # The failed/incomplete final input must not inflate resolved removals.
    assert summary["removed_count"] == 23
    assert summary["retained_count"] == 1
    assert summary["resolved_count"] == 24
    assert summary["excluded_count"] == 23
    assert summary["unresolved_count"] == 1
    assert summary["input_count"] == summary["retained_count"] + summary["removed_count"] + summary["unresolved_count"]
    assert len(summary["errors"]) == 1


def test_unconfigured_semantic_cleaner_does_not_count_candidates_as_retained(monkeypatch):
    monkeypatch.setattr(analysis.llm_client, "check_configured", lambda: False)
    result = analysis.clean_comments([{"id": "c1", "evidence_id": "e1", "platform": "douyin", "text": "还没做语义审核"}])
    summary = result["summary"]

    assert summary["semantic_pending_count"] == 1
    assert summary["retained_count"] == 0
    assert summary["removed_count"] == 0
    assert summary["resolved_count"] == 0
    assert summary["unresolved_count"] == 1
    assert summary["input_count"] == summary["retained_count"] + summary["removed_count"] + summary["unresolved_count"]
    assert result["rows"][0]["analysis_method"] == "pending"


def test_cleaning_wave_audit_blocks_policy_mismatch_and_exact_reuse():
    v1 = {"summary": {"pain_semantic_policy": "feedback_assertion_guard_v1"},
          "rows": [{"evidence_id": "e1", "text": "冰箱贴太贵"}, {"evidence_id": "e2", "text": "掉色"}]}
    v2 = {"summary": {"pain_semantic_policy": "feedback_assertion_guard_v2"},
          "rows": [{"evidence_id": "e1", "text": "冰箱贴太贵"}, {"evidence_id": "e2", "text": "掉色"}]}

    audit = analysis.audit_cleaning_wave_comparability(v1, v2)
    assert audit["status"] == "policy_mismatch"
    assert audit["policy_match"] is False
    assert audit["overlapping_evidence_id_count"] == 2
    assert audit["exact_id_and_text_overlap_count"] == 2
    assert audit["wave_change_inference_allowed"] is False


def test_cleaning_wave_audit_does_not_call_disjoint_same_policy_samples_independent_truth():
    wave1 = {"summary": {"pain_semantic_policy": "feedback_assertion_guard_v2"},
             "rows": [{"evidence_id": "e1", "text": "冰箱贴太贵"}]}
    wave2 = {"summary": {"pain_semantic_policy": "feedback_assertion_guard_v2"},
             "rows": [{"evidence_id": "e2", "text": "吸不住"}]}

    audit = analysis.audit_cleaning_wave_comparability(wave1, wave2)
    assert audit["status"] == "policy_aligned_no_id_overlap"
    assert audit["policy_match"] is True
    assert audit["wave_change_inference_allowed"] is False
