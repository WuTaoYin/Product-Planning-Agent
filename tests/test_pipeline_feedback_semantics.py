"""Offline semantic-contract regression; no live model, DB, or demand backtest."""
import copy
import json

import pytest

from mvp.pipeline import analysis, expectations
from mvp.services import llm_client
from _feedback_audit_fixture import audit_response, reviewed_row


def configure(monkeypatch, pain, *, audit=None):
    calls = []
    def model(system, prompt, **kwargs):
        request = json.loads(prompt)
        calls.append(request)
        reviewed = audit_response(prompt)
        if reviewed is not None:
            return audit(request, reviewed) if audit else reviewed
        return {"rows": [{"id": r["id"], "evidence_id": r["evidence_id"], "keep": True,
            "reason": "合成首次提议", "themes": [], "pain_points": pain if isinstance(pain, list) else [pain],
            "sentiment": "mixed", "confidence": .9, "severity": 2} for r in request["inputs"]]}
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "offline-fixture"})
    monkeypatch.setattr(llm_client, "chat_json", model)
    return calls


@pytest.mark.parametrize("text,pain", [
    ("出差带着很好用，没有掉色", "掉色"),
    ("如果包装破损就麻烦了，不过我这次收到的是完好的", "包装破损导致内容物撒漏"),
    ("如果能把容量做大一些就更好了，现在这款还没有试用", "容量不足"),
    ("希望以后能出大码，目前这款我没有买过", "缺少大码可选"),
    ("这件没有异味", "异味"),
    ("这款会不会掉色", "掉色"),
    ("听说别家产品会掉色，我这款很好", "掉色"),
    ("以前掉色，换了新款已经不掉色", "掉色"),
])
def test_model_agreement_cannot_override_source_context(monkeypatch, text, pain):
    configure(monkeypatch, pain)
    result = analysis.clean_comments([{"id": "one", "text": text, "platform": "douyin"}])
    row = result["rows"][0]
    assert row["text"] == text and row["keep"]
    assert row["pain_points_proposed"] == [pain] and row["pain_points"] == []
    assert row["pain_claim_audit"][0]["model_decision"] == "supported"
    assert not row["pain_claim_audit"][0]["publishable"]


def test_mixed_row_keeps_only_the_asserted_aspect(monkeypatch):
    configure(monkeypatch, ["异味", "缝线开裂"])
    result = analysis.clean_comments([{"id": "one", "text": "没有异味，但是缝线开了", "platform": "douyin"}])
    row = result["rows"][0]
    assert result["semantic_status"] == "completed"
    assert row["pain_points"] == ["缝线开裂"]
    assert row["pain_points_raw"] == ["异味", "缝线开裂"]
    assert analysis._reviewed_pains(row) == (["缝线开裂"], None)


@pytest.mark.parametrize("corrupt", ["quote", "identity", "omitted", "transport"])
def test_audit_failure_preserves_proposals_and_cannot_publish_or_cache(monkeypatch, tmp_path, corrupt):
    def invalid(request, response):
        if corrupt == "transport":
            raise RuntimeError("fixture transport failure")
        if corrupt == "quote": response["rows"][0]["evidence_quote"] = "伪造的异味"
        if corrupt == "identity": response["rows"][0]["evidence_id"] = "invented"
        if corrupt == "omitted": response["rows"] = []
        return response
    configure(monkeypatch, "掉色", audit=invalid)
    result = analysis.clean_comments([{"id": "one", "text": "使用后掉色"}], batch_cache_dir=tmp_path)
    row = result["rows"][0]
    assert result["semantic_status"] == "failed" and row["analysis_method"] == "pending"
    assert row["pain_points_proposed"] == ["掉色"] and row["pain_points"] == []
    assert row["pain_semantic_status"] == "failed"
    assert not list(tmp_path.glob("*.json"))


def test_unknown_claim_is_pending_instead_of_confirmed_or_silently_dropped(monkeypatch, tmp_path):
    calls = configure(monkeypatch, "结构困扰")
    inputs = [{"id": "one", "text": "这个结构让我困扰"}]
    result = analysis.clean_comments(inputs, batch_cache_dir=tmp_path)
    row = result["rows"][0]
    assert result["semantic_status"] == "completed_with_pending_pain_review" and row["keep"]
    assert result["summary"]["semantic_pending_count"] == 0
    assert result["summary"]["semantic_completed_count"] == 1
    assert result["summary"]["pain_pending_review_comment_count"] == 1
    assert row["pain_semantic_status"] == "needs_review"
    assert row["pain_points"] == [] and row["pain_points_proposed"] == ["结构困扰"]
    assert analysis._reviewed_pains(row) == ([], "pain_semantic_pending_review")
    repeated = analysis.clean_comments(inputs, batch_cache_dir=tmp_path)
    assert repeated["semantic_status"] == "completed_with_pending_pain_review"
    assert repeated["summary"]["cache_reused_count"] == 1 and len(calls) == 2


def test_cache_envelope_revalidates_audit_and_rejects_old_cache(monkeypatch, tmp_path):
    calls = configure(monkeypatch, "掉色")
    rows = [{"id": "one", "text": "用了以后掉色"}]
    first = analysis.clean_comments(rows, batch_cache_dir=tmp_path)
    second = analysis.clean_comments(rows, batch_cache_dir=tmp_path)
    assert len(calls) == 2 and second["summary"]["cache_reused_count"] == 1
    path = next(tmp_path.glob("*.json"))
    envelope = json.loads(path.read_text("utf-8"))
    assert envelope["pain_semantic_policy"] == analysis.PAIN_SEMANTIC_POLICY
    path.write_text(json.dumps(envelope["extraction"]), "utf-8")
    third = analysis.clean_comments(rows, batch_cache_dir=tmp_path)
    assert len(calls) == 4 and third["summary"]["cache_reused_count"] == 0
    assert first["rows"][0]["pain_points"] == third["rows"][0]["pain_points"] == ["掉色"]


@pytest.mark.parametrize("mutation", ["source", "label", "audit", "publish", "parent"])
def test_fresh_aggregation_revalidates_persisted_source_claim_binding(mutation):
    row = reviewed_row({"id": "one", "evidence_id": "c:one", "text": "使用后掉色", "keep": True,
        "analysis_method": "llm_semantic_cleaning", "pain_points": ["掉色"]})
    assert analysis._reviewed_pains(row) == (["掉色"], None)
    if mutation == "source": row["text"] += "，但后来已经不掉色了"
    if mutation == "label": row["pain_points_proposed"] = ["价格"]
    if mutation == "audit": row["pain_claim_audit"] = []
    if mutation == "publish": row["pain_points"].append("价格")
    if mutation == "parent": row["research_parent_context"] = [{"source_text": "另一个产品"}]
    assert analysis._reviewed_pains(row)[0] == []
    assert analysis._reviewed_pains(row)[1].startswith("pain_semantic_review_")


def test_new_wave2_cannot_promote_legacy_extraction_without_review():
    row = {"id": "one", "evidence_id": "c:one", "text": "用了掉色", "platform": "douyin", "product_id": "v1",
        "category": "帆布包", "keep": True, "analysis_method": "llm_semantic_cleaning", "context_relevance": "direct",
        "pain_points": ["掉色"], "severity": 3}
    result = analysis.analyze_wave2({"comments": [row]}, {"categories": ["帆布包"]}, "帆布包", use_llm=False)
    assert result["pain_ranking"] == []
    assert result["comment_scope_audit"]["excluded_comment_counts"] == {"pain_semantic_review_missing": 1}
    assert row["pain_points"] == ["掉色"]  # input/historical data was not rewritten


def test_inferred_expectation_cannot_rewrite_praise_as_a_problem():
    proposed = {"id": "one", "original_text": "质量很好，没有异味",
        "proposed": {"dimension": "质量耐用", "kind": "inferred_from_pain", "desired_outcome": "减少异味"}}
    raw = {"rows": [{"id": "one", "decision": "confirmed_expectation", "reason": "模型错误地同意",
        "kind": "inferred_from_pain", "dimension": "质量耐用", "desired_outcome": "减少异味",
        "evidence_quote": "质量很好，没有异味"}]}
    checked = expectations._validate_audit(raw, {"one": proposed})["one"]
    assert checked["decision"] == "insufficient_evidence"
    assert checked["model_decision"] == "confirmed_expectation"
    assert raw["rows"][0]["decision"] == "confirmed_expectation"


def test_explicit_untried_wish_remains_a_demand_signal():
    text = "希望以后能出大码，目前这款我没有买过"
    checked = expectations._validate_audit({"rows": [{"id": "one", "decision": "confirmed_expectation",
        "reason": "明确但未试用的愿望，不证明现有规格", "kind": "explicit", "dimension": "功能实用",
        "desired_outcome": "希望有大码可选", "evidence_quote": text}]}, {"one": {"original_text": text}})
    assert checked["one"]["decision"] == "confirmed_expectation"


@pytest.mark.parametrize("text,outcome", [("出差带着很好用，携带也方便", "希望携带更方便"), ("真好看", "希望外观更美")])
def test_explicit_label_cannot_turn_praise_into_an_improvement_request(text, outcome):
    checked = expectations._validate_audit({"rows": [{"id": "one", "decision": "confirmed_expectation",
        "reason": "模型再次附和错误的诉求", "kind": "explicit", "dimension": "场景便利",
        "desired_outcome": outcome, "evidence_quote": text}]}, {"one": {"original_text": text}})
    assert checked["one"]["decision"] == "preference_only"
    assert checked["one"]["model_decision"] == "confirmed_expectation"


def test_pending_claim_does_not_hide_an_independently_supported_claim(monkeypatch):
    configure(monkeypatch, ["掉色", "结构困扰"])
    pending = analysis.clean_comments([{"id": "pending", "text": "用了以后掉色，结构让我困扰",
        "category": "帆布包", "platform": "douyin", "product_id": "video-pending"}])["rows"][0]
    pending["context_relevance"] = "direct"
    assert pending["pain_points"] == ["掉色"]  # passed claim remains in the audit detail
    assert analysis._reviewed_pains(pending) == (["掉色"], None)
    assert analysis._reviewed_pains(pending, allow_mixed_review=False) == ([], "pain_semantic_pending_review")
    assert pending["pain_semantic_status"] == "needs_review"
    good = reviewed_row({"id": "good", "evidence_id": "c:good", "text": "使用后掉色", "keep": True,
        "analysis_method": "llm_semantic_cleaning", "pain_points": ["掉色"], "severity": 2,
        "category": "帆布包", "platform": "douyin", "product_id": "video-good", "context_relevance": "direct"})
    neutral = reviewed_row({**good, "id": "neutral", "evidence_id": "c:neutral", "text": "真好看",
        "product_id": "video-neutral", "pain_points": []})
    bundle = {"comments": [pending, good, neutral]}
    original = copy.deepcopy(bundle)
    first = analysis.analyze_wave1(bundle, {"categories": ["帆布包"]}, use_llm=False)
    assert first["pain_aggregation_policy"] == analysis.PAIN_AGGREGATION_POLICY
    assert first["ranking"][0]["metrics"]["unmet_need"] == pytest.approx(200 / 3)
    assert first["ranking"][0]["raw_metrics"]["semantic_comment_count"] == 3
    assert first["ranking"][0]["raw_metrics"]["pain_semantic_excluded_comment_counts"] == {}
    second = analysis.analyze_wave2(bundle, {"categories": ["帆布包"]}, "帆布包", use_llm=False)
    assert second["pain_aggregation_policy"] == analysis.PAIN_AGGREGATION_POLICY
    assert [item["pain"] for item in second["pain_ranking"]] == ["掉色"]
    assert second["pain_ranking"][0]["share"] == .666667
    assert second["pain_ranking"][0]["comment_denominator"] == 3
    assert second["comment_scope_audit"]["excluded_comment_counts"] == {}
    assert second["pain_semantic_review"]["status"] == "needs_review"
    assert second["pain_semantic_review"]["pending_claim_count"] == 1
    assert bundle == original


def test_mixed_claim_row_still_rejects_a_pending_label_inserted_into_published_pains(monkeypatch):
    configure(monkeypatch, ["掉色", "结构困扰"])
    row = analysis.clean_comments([{"id": "mixed", "text": "用了以后掉色，结构让我困扰"}])["rows"][0]
    assert analysis._reviewed_pains(row) == (["掉色"], None)
    row["pain_points"].append("结构困扰")
    assert analysis._reviewed_pains(row) == ([], "pain_semantic_review_mismatch")


@pytest.mark.parametrize("status,can_continue", [
    ("completed_with_pending_pain_review", True), ("failed", False), ("partial", False), ("pending", False)])
def test_engine_continues_only_structurally_complete_pending_reviews(monkeypatch, tmp_path, status, can_continue):
    from mvp.pipeline import engine
    product_path = tmp_path / "products_cleaning_w1.json"
    product_path.write_text(json.dumps({"rows": []}), "utf-8")
    state = {"status": "running", "settings": {"use_llm": True, "analyze_expectations": False},
        "category": "文创", "results": {"products_cleaning_wave1": {}, "brief": {"categories": ["帆布包"]}},
        "stages": [{"key": "cleaning_wave1", "status": "pending"}]}
    summary = {"semantic_status": status, "pain_pending_review_comment_count": 1,
               "semantic_completed_count": 1, "semantic_pending_count": 0}
    cleaned = {"rows": [], "summary": summary, "semantic_status": status}
    monkeypatch.setattr(engine, "_check", lambda run_id: state)
    monkeypatch.setattr(engine, "_report", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine.store, "run_dir", lambda run_id: tmp_path)
    def stage(run_id, key, new_status, message="", result=None):
        state["stages"][0].update(status=new_status, message=message)
        if result is not None:
            state["results"][key] = result
    monkeypatch.setattr(engine, "_stage", stage)
    monkeypatch.setattr(analysis, "clean_comments", lambda *args, **kwargs: copy.deepcopy(cleaned))
    if can_continue:
        result = engine._clean("isolated-fixture", 1, {"products": [], "comments": []})
        assert result["cleaning"]["semantic_status"] == status
        assert state["stages"][0]["status"] == "completed"
        assert "待核" in state["stages"][0]["message"] and "不纳入" in state["stages"][0]["message"]
    else:
        with pytest.raises(RuntimeError, match="未完整完成"):
            engine._clean("isolated-fixture", 1, {"products": [], "comments": []})
        assert state["stages"][0]["status"] != "completed"
