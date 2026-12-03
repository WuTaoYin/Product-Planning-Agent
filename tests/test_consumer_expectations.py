"""Consumer wishes require source evidence; ecommerce reviews never leak in."""
import json

import pytest

from mvp.pipeline import analysis
from mvp.pipeline.expectations import summarize
from mvp.pipeline.feedback_policy import split_comments
from mvp.services import llm_client
from _feedback_audit_fixture import audit_response


def test_product_price_sales_survive_while_ecommerce_feedback_is_excluded():
    product = {"category": "冰箱贴", "price": 59, "sales": 1000}
    bundle = {"products": [product], "sources": [{"source_id": "mall", "channel": "ecommerce"}], "comments": [
        {"id": "jd", "platform": "京东"}, {"id": "mall", "platform": "douyin", "source_id": "mall"},
        {"id": "social", "platform": "douyin", "source_id": "video"}]}
    active, archive = split_comments(bundle, False)
    assert [r["id"] for r in active] == ["social"]
    assert len(archive) == 2 and bundle["products"][0] == product


def test_weibo_expectations_enter_social_denominator_without_ecommerce_reviews():
    rows = [{"evidence_id": "c:" + str(i), "platform": platform, "keep": True,
             "analysis_method": "llm_semantic_cleaning", "text": "希望磁力再强一些",
             "consumer_expectations": [{"dimension": "功能实用", "desired_outcome": "磁力更强",
                 "kind": "explicit", "evidence_quote": "希望磁力再强一些"}]}
            for i, platform in enumerate(["weibo", "微博", "jd"])]
    report = summarize(rows, use_llm=False)
    assert report["summary"]["retained_social_comment_count"] == 2
    assert report["summary"]["comments_with_expectations"] == 2
    assert {r["evidence_id"] for r in report["rows"]} == {"c:0", "c:1"}
    assert report["ranking"][0]["share_of_retained_social_comments"] == 1


def answer(prompt, quote="希望磁力再强一些"):
    rows = json.loads(prompt)["inputs"]
    return {"rows": [{"id": r["id"], "evidence_id": r["evidence_id"], "keep": True,
        # This fixture exercises wishes and quote repair. A request for
        # stronger magnets does not assert an observed magnetic defect.
        "reason": "保留原始反馈与有原文依据的期望", "themes": ["磁力"], "pain_points": [],
        "sentiment": "neutral", "confidence": .9, "severity": 1,
        "consumer_expectations": [{"dimension": "功能实用", "desired_outcome": "磁力更强",
            "kind": "explicit", "evidence_quote": quote}]} for r in rows]}


def configure(monkeypatch, model):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "fixture"})
    monkeypatch.setattr(llm_client, "chat_json", lambda system, prompt, **kw:
        audit_response(prompt) or model(system, prompt, **kw))


def test_expectation_pipeline_outputs_traceable_wishes_and_shared_denominator(monkeypatch, tmp_path):
    configure(monkeypatch, lambda system, prompt, **kw: answer(prompt))
    rows = [{"id": str(i), "text": "希望磁力再强一些", "platform": platform, "product_id": str(i)}
            for i, platform in enumerate(["douyin", "bilibili"])]
    cleaned = analysis.clean_comments(rows, require_expectations=True, batch_cache_dir=tmp_path)
    assert cleaned["semantic_status"] == "completed"
    assert all(row["pain_points"] == [] for row in cleaned["rows"])
    report = summarize(cleaned["rows"])
    assert report["summary"]["comments_with_expectations"] == 2
    rank = report["ranking"][0]
    assert rank["comment_count"] == 2 and rank["platform_count"] == 2
    assert rank["share_of_retained_social_comments"] == 1
    assert all(r["feasibility_status"] == "not_evaluated" for r in report["rows"])


def test_fabricated_expectation_quote_fails_closed_and_is_not_cached(monkeypatch, tmp_path):
    configure(monkeypatch, lambda system, prompt, **kw: answer(prompt, quote="承重达到100公斤"))
    result = analysis.clean_comments([{"id": "1", "text": "希望磁力再强一些", "platform": "douyin"}],
                                    require_expectations=True, batch_cache_dir=tmp_path)
    assert result["semantic_status"] == "failed"
    assert not list(tmp_path.glob("*.json"))
    assert not summarize(result["rows"])["rows"]


def test_expectation_cache_cannot_reuse_older_cleaning_without_expectations(monkeypatch, tmp_path):
    calls = []
    configure(monkeypatch, lambda system, prompt, **kw: calls.append(prompt) or answer(prompt))
    rows = [{"id": "1", "text": "希望磁力再强一些", "platform": "xiaohongshu"}]
    analysis.clean_comments(rows, batch_cache_dir=tmp_path)
    analysis.clean_comments(rows, require_expectations=True, batch_cache_dir=tmp_path)
    assert len(calls) == 2


def test_model_cannot_turn_vague_wish_into_invented_performance_threshold(monkeypatch, tmp_path):
    def model(system, prompt, **kw):
        data = answer(prompt)
        data["rows"][0]["consumer_expectations"][0]["desired_outcome"] = "磁力承重达到100公斤"
        return data
    configure(monkeypatch, model)
    result = analysis.clean_comments([{"id": "1", "text": "希望磁力再强一些", "platform": "douyin"}],
                                    require_expectations=True, batch_cache_dir=tmp_path)
    assert result["semantic_status"] == "failed" and not list(tmp_path.glob("*.json"))


def test_repair_retries_only_invalid_rows_and_never_accepts_fabricated_quote(monkeypatch, tmp_path):
    requests = []
    def model(system, prompt, **kw):
        request = json.loads(prompt)
        requests.append(request)
        result = answer(prompt)
        for row in result["rows"]:
            if row["id"] == "short":
                row["consumer_expectations"] = [] if len(requests) >= 3 else [{
                    "dimension": "外观文化", "desired_outcome": "外观更美",
                    "kind": "inferred_from_pain", "evidence_quote": "美"}]
        return result
    configure(monkeypatch, model)
    result = analysis.clean_comments([
        {"id": "valid", "text": "希望磁力再强一些", "platform": "douyin"},
        {"id": "short", "text": "美", "platform": "douyin"}],
        require_expectations=True, batch_cache_dir=tmp_path)
    assert result["semantic_status"] == "completed"
    assert len(requests) == 3
    assert [r["id"] for r in requests[1]["inputs"]] == ["short"]
    assert [r["id"] for r in requests[2]["inputs"]] == ["short"]
    assert requests[2]["validation_feedback"][0]["validation_code"] == "expectation_source_quote_invalid"
    assert result["rows"][1]["consumer_expectations"] == []


def test_expectation_audit_separates_praise_and_reuses_validated_cache(monkeypatch, tmp_path):
    calls = []
    def model(system, prompt, **kw):
        request = json.loads(prompt)
        calls.append(request)
        return {"rows": [{"id": r["id"], "decision": 'preference_only' if r['original_text'] == '真好看' else 'confirmed_expectation',
            "reason": '仅赞美' if r['original_text'] == '真好看' else '明确改进请求',
            "kind": 'explicit', "dimension": '功能实用', "desired_outcome": '磁力更强',
            "evidence_quote": '希望磁力再强一些'} for r in request['inputs']]}
    configure(monkeypatch, model)
    rows = [{"id": str(i), "evidence_id": 'c:' + str(i), "text": text, "platform": 'douyin',
        "keep": True, "analysis_method": 'llm_semantic_cleaning', "consumer_expectations": [{
            "dimension": '功能实用', "desired_outcome": '磁力更强', "kind": 'explicit', "evidence_quote": text}]}
        for i, text in enumerate(['真好看', '希望磁力再强一些'])]
    first = summarize(rows, use_llm=True, cache_dir=tmp_path)
    second = summarize(rows, use_llm=True, cache_dir=tmp_path)
    assert first['summary']['comments_with_expectations'] == 1
    assert first['audit_summary']['excluded_count'] == 1
    assert first['audit_rows'][0]['audit_decision'] == 'preference_only'
    assert second['audit_summary']['cache_reused_count'] == 2 and len(calls) == 1
    assert all(row['keep'] for row in rows)
    from mvp.pipeline.expectations import apply_audit
    published = apply_audit(rows, first)
    assert published[0]['consumer_expectations'] == []
    assert published[0]['consumer_expectation_candidates']
    assert published[0]['consumer_expectation_audit'][0]['audit_decision'] == 'preference_only'
    assert len(published[1]['consumer_expectations']) == 1
    third = summarize(published, use_llm=True, cache_dir=tmp_path)
    assert third['audit_summary']['input_count'] == 2 and len(calls) == 1
