"""Offline sampling contracts, not a demand forecast or optimal-budget backtest."""
from copy import deepcopy
import json
import socket

import pytest

from mvp.pipeline import analysis, evidence_analysis
from mvp.services import llm_client
from _feedback_audit_fixture import reviewed_row


POLICY = "adaptive_evidence_v1"
BRIEF = {"category": "文创", "categories": ["冰箱贴"]}


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Sampling evidence tests must not use the network or a model")
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "chat_json", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def feedback(key, *, platform="douyin", parent=None, stream="general", pain=False, **extra):
    row = {"id": key, "native_comment_id": key, "evidence_id": "c:" + key,
           "category": "冰箱贴", "platform": platform, "product_id": parent or "parent-" + key,
           "text": "使用后掉色" if pain else "使用体验不错", "keep": True,
           "analysis_method": "llm_semantic_cleaning", "context_relevance": "direct",
           "pain_points": ["掉色"] if pain else [], "severity": 3, "synthetic": True,
           **extra}
    if stream is not None:
        row["sampling_stream"] = stream
    return reviewed_row(row)


def product(key="one", **extra):
    return {"id": "import-" + key, "native_product_id": key, "evidence_id": "p:" + key,
            "name": "合成冰箱贴", "category": "冰箱贴", "platform": "jd", "price": 20,
            "currency": "CNY", "sales": 100, "sales_unit": "units", "sales_window": "30d",
            "collected_at": "2026-11-01T12:00:00+08:00", "keep": True, "synthetic": True, **extra}


def bundle(comments=(), **extra):
    return {"products": [product()], "comments": list(comments), "videos": [], "sources": [],
            "sampling_policy": POLICY, "synthetic": True, **extra}


def wave2(data, **kwargs):
    return analysis.analyze_wave2(data, BRIEF, "冰箱贴", use_llm=False, evidence_only=True, **kwargs)


def test_general_social_and_diagnostic_commerce_do_not_form_pooled_rate():
    data = bundle([feedback("a"), feedback("b", platform="jd", stream="diagnostic", pain=True)])
    before = deepcopy(data)
    result = wave2(data)
    pain = result["pain_ranking"][0]
    assert data == before
    assert pain["content_count"] == 1 and pain["content_denominator"] == 2
    assert pain["share"] is None and pain["frequency_by_content_percent"] is None
    assert pain["metrics"]["frequency"] is None
    assert pain["rate_status"] == "mixed_sampling_strata_not_pooled"
    strata = {(r["platform"], r["sampling_stream"]): r for r in pain["frequency_by_sampling_stratum"]}
    assert strata[("douyin", "general")]["share"] == 0
    assert strata[("jd", "diagnostic")]["share"] == 1
    assert strata[("jd", "diagnostic")]["evidence_ids"] == ["c:b"]
    assert all("not_buyer_or_market_prevalence" in r["status"] for r in strata.values())


@pytest.mark.parametrize("stream", [None, "diagnostic"])
def test_unknown_or_diagnostic_provenance_cannot_become_general_rate(stream):
    result = wave2(bundle([feedback("a", stream=stream, pain=True)]))
    pain = result["pain_ranking"][0]
    assert pain["share"] is None and pain["frequency_by_platform"][0]["share"] is None
    assert result["feedback_strata"][0]["sampling_stream"] == (stream or "unspecified")
    assert pain["frequency_by_sampling_stratum"][0]["share"] == 1
    assert result["feedback_rate_status"] == "diagnostic_or_unspecified_stream_not_population_rate"


def test_single_explicit_general_stratum_has_only_descriptive_parent_rate():
    result = wave2(bundle([feedback("a", pain=True), feedback("b")]))
    pain = result["pain_ranking"][0]
    assert pain["share"] == .5 and pain["metrics"]["frequency"] == 50
    assert pain["frequency_by_platform"][0]["share"] == .5
    assert pain["rate_status"] == "single_general_stratum_descriptive_only"
    assert pain["score"] is None and pain["rank"] is None


def test_different_general_platforms_stay_separate():
    result = wave2(bundle([feedback("a", pain=True), feedback("b", platform="jd")]))
    pain = result["pain_ranking"][0]
    assert pain["share"] is None
    assert {r["platform"]: r["share"] for r in pain["frequency_by_platform"]} == {"douyin": 1, "jd": 0}
    assert len(result["feedback_strata"]) == 2


def test_mixed_streams_within_one_platform_also_withhold_platform_rate():
    data = bundle([feedback("a"), feedback("b", stream="diagnostic", pain=True),
                   feedback("c", stream=None)])
    result = wave2(data)
    pain = result["pain_ranking"][0]
    assert pain["share"] is None and pain["frequency_by_platform"][0]["share"] is None
    strata = {r["sampling_stream"]: r for r in pain["frequency_by_sampling_stratum"]}
    assert set(strata) == {"general", "diagnostic", "unspecified"}
    assert strata["diagnostic"]["content_denominator"] == 1
    assert strata["diagnostic"]["share"] == 1


def test_empty_evidence_remains_pending_without_division_or_model_errors():
    result = wave2(bundle(products=[]))
    assert result["pain_ranking"] == [] and result["feedback_strata"] == []
    assert result["semantic_comment_count"] == 0
    assert all(item["status"] == "pending" and item["passed"] is None
               for item in result["decision_evidence"].values())
    assert result["cross_wave_evidence_audit"] == {"status": "not_assessed"}


def test_source_stream_and_url_platform_are_used_consistently():
    data = bundle([feedback("a", platform="淘宝天猫", stream=None, source_id="s:one", pain=True,
                            source_url="https://detail.tmall.com/item.htm?id=123")],
                  sources=[{"source_id": "s:one", "sampling_stream": "general"}])
    result = wave2(data)
    assert result["feedback_strata"][0]["platform"] == "tmall"
    assert result["feedback_strata"][0]["sampling_stream"] == "general"
    assert result["pain_ranking"][0]["frequency_by_platform"][0]["share"] == 1
    assert result["pain_ranking"][0]["parent_content_ids"] == ["tmall|parent-a"]


def test_wave1_exposes_commerce_feedback_and_weibo_separately():
    data = bundle([feedback("a", platform="微博"), feedback("b", platform="jd", stream="diagnostic", pain=True)])
    result = evidence_analysis.analyze_wave1(data, BRIEF, use_llm=False)
    candidate = result["ranking"][0]
    assert candidate["raw_metrics"]["comment_count"] == 2
    assert candidate["social_evidence"]["reviewed_comment_count"] == 1
    assert candidate["commerce_feedback_evidence"]["reviewed_comment_count"] == 1
    assert candidate["commerce_feedback_evidence"]["evidence_ids"] == ["c:b"]
    assert {(r["platform"], r["source_kind"]) for r in result["feedback_strata"]} == {("weibo", "social"), ("jd", "ecommerce")}
    assert candidate["potential_score"] is None and result["weights"] == {}


def test_adaptive_streams_do_not_bypass_existing_context_and_semantic_gates():
    unreviewed = feedback("unreviewed", pain=True)
    unreviewed.pop("pain_semantic_policy")
    rows = [feedback("ok", pain=True), unreviewed,
            feedback("off", context_relevance="off_topic"), feedback("drop", keep=False),
            feedback("no-parent", product_id=None),
            feedback("forged", context_relevance="contextual", parent_evidence_id="v:missing",
                     parent_product_relevance="selected_product", parent_quote="伪造文案")]
    result = wave2(bundle(rows))
    audit = result["comment_scope_audit"]
    assert audit["eligible_evidence_ids"] == ["c:ok"]
    assert sum(audit["excluded_comment_counts"].values()) == 5
    assert result["feedback_strata"][0]["reviewed_comment_count"] == 1
    assert result["pain_ranking"][0]["comment_denominator"] == 1


def test_identical_text_with_distinct_native_ids_is_not_silently_dropped():
    result = wave2(bundle([feedback("a", parent="one", pain=True), feedback("b", parent="one", pain=True)]))
    pain = result["pain_ranking"][0]
    assert pain["comment_count"] == 2 and pain["content_count"] == 1
    assert pain["evidence_ids"] == ["c:a", "c:b"]
    assert result["feedback_strata"][0]["observed_parent_count"] == 1


def test_no_policy_and_non_evidence_provider_keep_their_legacy_contract():
    data = bundle([feedback("a"), feedback("b", platform="jd", stream="diagnostic", pain=True)])
    legacy = analysis.analyze_wave2(data, BRIEF, "冰箱贴", use_llm=False, evidence_only=False)
    no_policy = {k: v for k, v in data.items() if k != "sampling_policy"}
    old_evidence = wave2(no_policy)
    for result in (legacy, old_evidence):
        assert result["pain_ranking"][0]["share"] == .5
        assert "sampling_policy" not in result and "feedback_strata" not in result
    old_wave1 = evidence_analysis.analyze_wave1(no_policy, BRIEF, use_llm=False)
    assert "feedback_strata" not in old_wave1
    assert "commerce_feedback_evidence" not in old_wave1["ranking"][0]


def test_plan_version_also_activates_the_policy():
    data = bundle([feedback("a", pain=True)])
    data.pop("sampling_policy")
    data["sampling_plan"] = {"version": POLICY}
    assert wave2(data)["sampling_policy"] == POLICY
    assert evidence_analysis.analyze_wave1(data, BRIEF)["sampling_policy"] == POLICY


def test_three_commercial_evidence_checks_never_become_automatic_passes():
    data = bundle([feedback("a", platform="jd", stream="diagnostic", pain=True)])
    outputs = [wave2(data)["decision_evidence"],
               evidence_analysis.analyze_wave1(data, BRIEF)["ranking"][0]["decision_evidence"]]
    for evidence in outputs:
        assert evidence["demand"]["status"] == "observed"
        assert evidence["unmet_need"]["status"] == "observed"
        assert evidence["differentiation"]["status"] == "pending"
        assert evidence["differentiation"]["evidence_ids"] == []
        assert evidence["differentiation"]["observed_product_evidence_ids"] == ["p:one"]
        assert all(item["passed"] is None for item in evidence.values())
    pending = wave2(bundle([feedback("a")], products=[product(sales_window="cumulative")]))
    assert pending["decision_evidence"]["demand"]["status"] == "pending"
    assert pending["decision_evidence"]["unmet_need"]["status"] == "pending"
    assert pending["signal_validation"]["predictive_backtest_completed"] is False


def test_llm_gets_strata_cross_wave_limits_and_no_pooled_frequency(monkeypatch):
    calls = []
    def model(system, user, **kwargs):
        calls.append(json.loads(user))
        return {"band_id": None, "rationale": "根据已观察反馈提出待验证方案", "evidence_ids": ["c:b"],
                "numeric_claims": [], "concept": {"name": "冰箱贴改善候选", "value_proposition": "改善使用体验，等待验证",
                "features": ["改进材料"], "validation_plan": ["开展概念验证"]}}
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", model)
    audit = {"status": "observed_raw_reuse", "reused_raw_count": 1}
    data = bundle([feedback("a"), feedback("b", platform="jd", stream="diagnostic", pain=True)],
                  cross_wave_evidence_audit=audit)
    result = analysis.analyze_wave2(data, BRIEF, "冰箱贴", use_llm=True, evidence_only=True)
    assert result["concept"]["llm_status"] == "completed"
    assert len(calls) == 1
    payload = calls[0]
    assert payload["sampling_policy"] == POLICY and len(payload["feedback_strata"]) == 2
    assert payload["cross_wave_evidence_audit"] == audit
    assert payload["decision_evidence"]["differentiation"]["passed"] is None
    generic = payload["numeric_reference"]["pain:掉色"]["metrics"]
    assert "frequency" not in generic and "share" not in generic and "score" not in generic
    strata = [value for key, value in payload["numeric_reference"].items() if key.startswith("pain_stratum:")]
    assert len(strata) == 2 and len({row["group"] for row in strata}) == 2
    assert {row["sampling_stream"] for row in strata} == {"general", "diagnostic"}
    assert result["cross_wave_evidence_audit"] == audit
