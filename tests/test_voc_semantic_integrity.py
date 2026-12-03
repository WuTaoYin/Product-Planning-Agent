"""Offline regressions for generic uploaded-review VOC evidence integrity.

These tests validate deterministic contracts and source identities, not the
semantic accuracy of an LLM, a market prevalence estimate, or forecasting.
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

from _retail_fixture import retail_csv

from mvp import db
from mvp.services import consumer_analysis, llm_client, project, upload, voc
from mvp.services.review_rules import problem_mentions, verified_representative_topic


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'integrity.db'}")
    monkeypatch.setenv("MVP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload, "UPLOAD_ROOT", str(tmp_path / "uploads"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    def forbidden(*args, **kwargs):
        raise AssertionError("Test must not make a real model/network call")
    monkeypatch.setattr(llm_client, "chat_json", forbidden)
    yield
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def uploaded(content, filename="source.csv", pid=None):
    pid = pid or project.create_project("独立证据回归项目")["id"]
    data = content.encode("utf-8-sig") if isinstance(content, str) else content
    did = upload.upload_dataset(filename, data, "reviews", source="企业上传文件", project_id=pid)["id"]
    db.set_dataset_active(did, True)
    return pid, did


def row(text, identity="a", **kwargs):
    return {"text": text, "original_text": text, "evidence_id": identity, "review_id": identity, **kwargs}


def test_missing_pain_component_is_not_completed_as_zero_pains(isolated, monkeypatch):
    pid, did = uploaded("评论编号,评价内容\nR001,包装破损了\n")
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "offline-fixture"})
    monkeypatch.setattr(consumer_analysis, "_market_aux_context", lambda _: "")
    monkeypatch.setattr(llm_client, "chat_json", lambda **_: {
        "requirement_categories": [], "scenarios": [], "attribute_sentiments": []})
    with pytest.raises(ValueError, match="omitted required pain_points"):
        consumer_analysis.analyze_consumer(did, project_id=pid, force_llm=True)
    assert db.get_latest_consumer_analysis(project_id=pid) is None
    fallback = consumer_analysis.analyze_consumer(did, project_id=pid)
    assert fallback["method"].startswith("rule_based_fallback (llm_error:")
    assert fallback["model_input_coverage"]["status"] == "model_failed_rule_fallback"
    assert fallback["semantic_review"]["status"] != "completed_no_proposed_pains"


@pytest.mark.parametrize("text", [
    "出差旅行带着吃很方便", "适合差旅", "温差比较大", "差不多", "质量差不多", "质量差别不大",
    "不差", "没坏", "没有坏掉", "无异味", "不贵", "不太贵", "价格不太贵", "不漏水",
    "色差不大", "没有瑕疵和线头", "没有掉色、起球和缩水", "没有任何异味或破损",
    "没发现瑕疵以及线头", "没有包装破损", "差评不存在",
])
def test_problem_rules_do_not_treat_travel_or_explicit_absence_as_complaint(text):
    assert problem_mentions(text) == []
    assert voc._sentiment_of(text) != "negative"
    assert consumer_analysis._sentiment_label_of("", text) != "negative"


@pytest.mark.parametrize("text,label", [
    ("包装破损了，粉撒了一箱子，物流体验差", "破损"),
    ("方便，但分量太少", "分量不足"),
    ("并非没有破损", "破损"), ("不是没有异味", "异味"),
    ("破损不严重", "破损"), ("破损没有解决", "破损"),
    ("没有掉色，但是起球严重", "起球"),
])
def test_explicit_mixed_or_double_negative_problem_cues_remain(text, label):
    assert label in {m["pain"] for m in problem_mentions(text)}


def test_synthetic_reviews_retain_observed_issue_and_exclude_positive_travel(isolated):
    raw = retail_csv("reviews.csv")
    _, did = uploaded(raw, "screenshot-source.csv")
    rows = voc._load_reviews(did)
    assert len(rows) == 32
    result = voc._rule_semantics(rows)
    assert "差" not in {t["pain"] for t in result["pain_points"]}
    members = [r for topic in result["pain_points"] for r in topic["reviews"]]
    assert not any("出差旅行携带方便" in r["text"] for r in members)
    assert any("包装破损了" in r["text"] for r in members)
    mixed = next(t for t in result["pain_points"] if t["pain"] == "分量不足")
    assert any("分量太少" in r["text"] for r in mixed["reviews"])


def test_membership_counts_unique_rows_not_unique_wording_or_representative_limit():
    rows = [row("包装破损", f"dataset:5:row:{i}") for i in range(2, 9)]
    result = voc._rule_semantics(rows + [dict(rows[0])])
    topic, = result["pain_points"]
    assert topic["count"] == topic["denominator"] == 7
    assert topic["ratio"] == 1
    assert len(topic["evidence"]) == 3
    assert len(topic["reviews"]) == len(topic["evidence_ids"]) == 7
    assert all(r["matched_text"] == "破损" and r["membership_basis"] == "rule_phrase_match" for r in topic["reviews"])
    assert result["identity_audit"]["repeated_identity_count"] == 1
    conflict = voc._rule_semantics([row("破损", "same"), row("方便", "same")])
    assert conflict["identity_audit"]["conflicting_identity_ids"] == ["same"]
    assert conflict["pain_points"] == []


def test_upload_provenance_original_whitespace_and_missing_platform(isolated):
    pid, did = uploaded('评论编号,平台,评论链接,评论日期,评价内容\na,京东,https://example.test/review/a,2026-11-01,"  包装 破损\n原文  "\nb,,,,出差方便\n')
    rows = voc._load_reviews(did)
    first, second = rows
    assert first["original_text"] == "  包装 破损\n原文  "
    assert first["text"] == "包装 破损 原文"
    assert first["platform"] == "京东"
    assert first["source_url"] == "https://example.test/review/a"
    assert first["review_date"] == "2026-11-01"
    assert first["review_id"] == "a" and first["source_row"] == 2
    assert second["platform"] is None
    result = voc.build_voc(did, project_id=pid)
    assert result["evidence_chain"]["record_identity"] == "dataset_id_and_standardized_dataset_row"
    assert rows[0]["source_row_basis"] == "standardized_dataset_row_header_is_one"
    assert all(r["source"] is None for r in result["typical_quotes"] if r["review_id"] == "b")
    analysis = consumer_analysis.analyze_consumer(did, project_id=pid)
    records = [r for t in analysis["requirement_categories"] for r in t.get("reviews", [])]
    assert any(r["text"] == first["original_text"] for r in records)


def test_verified_representatives_require_unique_contiguous_source_identity():
    rows = [row("包装破损，物流体验差", "a"), row("出差方便", "b"), row("出差方便", "c")]
    topic = verified_representative_topic({"pain": "包装破损", "evidence": ["[a] 包装破损", "[a] 物流体验差"]}, "pain", rows)
    assert topic["count"] == 1 and topic["ratio"] is None and topic["denominator"] is None
    assert topic["statistical_unit"] == "verified_evidence"
    assert topic["reviews"][0]["membership_basis"] == "verified_llm_quote"
    assert topic["reviews"][0]["match_basis"][0]["theme_semantic_validity"] == "not_independently_verified"
    for bad in ("不存在的文案", "出差方便", "[a] 出差方便", "[a] 包装……差"):
        with pytest.raises(ValueError, match="missing_or_ambiguous"):
            verified_representative_topic({"pain": "伪造或不唯一", "evidence": [bad]}, "pain", rows)


def test_attribute_count_includes_neutral_rows_and_retains_full_members():
    rows = [row("包装规范", f"r{i}", sentiment_label="neutral") for i in range(8)]
    topic, = voc._rule_attribute_sentiments(rows)
    assert topic["count"] == 8
    assert len(topic["reviews"]) == 8 and len(topic["evidence"]) == 5
    assert topic["sentiment_basis"] == "whole_review_tendency_not_aspect_sentiment"
    assert topic["statistical_unit"] == "comment"


def test_model_subset_coverage_representatives_and_read_only_reconstruction(isolated, monkeypatch):
    pid, did = uploaded("评论编号,评价内容\n" + "\n".join(f"r{i},包装破损第{i}条" for i in range(160)))
    calls = []
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "stubbed-offline-model"})
    def fake(system_prompt, user_prompt, **kwargs):
        calls.append(user_prompt)
        if "proposed_pain" in user_prompt:
            inputs = json.loads(user_prompt)["inputs"]
            return {"rows": [{"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
                "statement_type": "observed_problem", "target": "product", "evidence_quote": c["original_text"],
                "reason": "完整原文明确陈述包装破损"} for c in inputs]}
        assert f"[dataset:{did}:row:151]" in user_prompt
        assert f"[dataset:{did}:row:152]" not in user_prompt
        return {"requirement_categories": [], "pain_points": [{"pain": "包装破损", "count": 999,
            "evidence": [f"[dataset:{did}:row:2] 包装破损第0条"]}], "scenarios": []}
    monkeypatch.setattr(llm_client, "chat_json", fake)
    built = voc.build_voc(did, project_id=pid)
    assert len(calls) == 2 and built["review_count"] == 160
    assert built["model_input_coverage"]["input_review_count"] == 150
    assert built["model_input_coverage"]["current_source_match_status"] == "recorded_input_matches_current_rows"
    theme, = built["core_pain_points"]
    assert theme["count"] == 1 and theme["ratio"] is None and theme["denominator"] is None
    before = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    monkeypatch.setattr(llm_client, "chat_json", lambda **kwargs: pytest.fail("GET reran model"))
    latest = voc.get_latest_voc(pid)["voc"]
    assert latest["model_input_coverage"]["input_review_count"] == 150
    assert latest["method_provenance"]["result_origin"] == "read_only_reconstruction"
    assert latest["method_provenance"]["model_execution_policy"] == "read_only_no_model_call"
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == before
    assert len(calls) == 2


def test_historical_scope_unknown_and_recorded_changed_input_blocks_model_topics(isolated):
    _, did = uploaded("评论编号,评价内容\na,包装破损\nb,出差方便\n")
    rows = voc._load_reviews(did)
    items = [{"pain": "破损", "evidence": ["[a] 包装破损"]}]
    old = voc._assemble_voc(rows, did, True, "llm", llm_pain=items, log_execution=False)
    assert old["model_input_coverage"]["status"] == "historical_input_scope_not_recorded"
    assert old["model_input_coverage"]["input_review_count"] is None
    assert old["core_pain_points"] == []
    assert old["pending_pain_points"][0]["ratio"] is None
    assert old["semantic_review"]["pending_claim_count"] == 1
    recorded = [{"evidence_id": r["evidence_id"], "text": r["text"]} for r in rows]
    coverage = {"status": "recorded_input_subset", "input_evidence_ids": [r["evidence_id"] for r in rows],
        "input_text_sha256": hashlib.sha256(json.dumps(recorded, ensure_ascii=False, sort_keys=True).encode()).hexdigest()}
    changed = [dict(r) for r in rows]
    changed[1]["text"] += "已修改"
    value = voc._assemble_voc(changed, did, True, "llm", llm_pain=items, log_execution=False,
                              model_input_coverage=coverage)
    assert value["core_pain_points"] == []
    assert value["source_validation_audit"]["status"] == "source_input_changed_rejected"
    assert value["source_validation_audit"]["rejected_topics"][0]["reason"] == "recorded_model_input_missing_or_changed"


def test_saved_analysis_rejects_inactive_or_cross_project_before_loading(isolated, monkeypatch):
    pid, did = uploaded("评价内容\n包装破损\n")
    consumer_analysis.analyze_consumer(did, project_id=pid)
    db.set_dataset_active(did, False)
    monkeypatch.setattr(voc, "_load_reviews", lambda _: pytest.fail("Must validate active/project before data load"))
    value = voc.get_latest_voc(pid)
    assert value["voc"] is None and "停用" in value["error"]
    assert value["availability"] == "saved_analysis_source_unavailable"
    other = project.create_project("另一项目")["id"]
    db.add_consumer_analysis(dataset_id=did, project_id=other, review_count=1,
                            requirement_categories="[]", pain_points="[]", scenarios="[]", model_used="historical")
    crossed = voc.get_latest_voc(other)
    assert crossed["voc"] is None and "不属于当前项目" in crossed["error"]


def test_rule_analysis_really_covers_more_than_old_2000_row_limit(isolated):
    pid, did = uploaded("评论编号,评价内容\n" + "\n".join(f"r{i},包装破损第{i}条" for i in range(2001)))
    value = consumer_analysis.analyze_consumer(did, project_id=pid)
    assert value["review_count"] == 2001
    topic = next(t for t in value["pain_points"] if t["pain"] == "破损")
    assert topic["count"] == topic["denominator"] == 2001
    assert len(topic["reviews"]) == 2001
    assert topic["reviews"][-1]["evidence_id"] == f"dataset:{did}:row:2002"
    assert value["model_input_coverage"]["extraction_limit"] is None
