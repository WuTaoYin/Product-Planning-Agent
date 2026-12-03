"""Offline integration regressions for source-bound pain interpretation.

Model responses below are deliberate test doubles, not a semantic benchmark or
evidence that review assertions are true in the real world.
"""
import copy
import json
import sqlite3

import pytest
from sqlalchemy import event, inspect

from mvp import db
from mvp.services import consumer_analysis, dashboard, llm_client, project, review_rules, upload, voc
from mvp.services.feedback_semantics import POLICY_VERSION
from mvp.services.review_rules import problem_mentions


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'semantic.db'}")
    monkeypatch.setenv("MVP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload, "UPLOAD_ROOT", str(tmp_path / "uploads"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "offline-test-double"})
    def forbidden(*args, **kwargs):
        raise AssertionError("This regression must not make a real model call")
    monkeypatch.setattr(llm_client, "chat_json", forbidden)
    yield
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def uploaded(texts):
    pid = project.create_project("语义守卫独立测试")["id"]
    content = "评论编号,评价内容\n" + "\n".join(f"r{i},{text}" for i, text in enumerate(texts))
    did = upload.upload_dataset("context.csv", content.encode("utf-8-sig"), "reviews", project_id=pid)["id"]
    db.set_dataset_active(did, True)
    return pid, did


def model_with_topics(monkeypatch, topics, audit_transform=None):
    calls = []
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    def fake(system_prompt, user_prompt, **kwargs):
        calls.append(user_prompt)
        if "proposed_pain" not in user_prompt:
            return {"requirement_categories": [], "pain_points": topics, "scenarios": [], "attribute_sentiments": []}
        inputs = json.loads(user_prompt)["inputs"]
        rows = [{"id": claim["id"], "evidence_id": claim["evidence_id"],
            "decision": "supported", "statement_type": "observed_problem", "target": "product",
            "evidence_quote": claim["original_text"], "reason": "故意附和初次提取的测试复核响应"} for claim in inputs]
        return audit_transform(rows) if audit_transform else {"rows": rows}
    monkeypatch.setattr(llm_client, "chat_json", fake)
    return calls


@pytest.mark.parametrize("text", [
    "如果包装破损就麻烦了，不过我这次收到的是完好的",
    "希望以后不要掉色，目前还没有买过",
    "这个会不会起球？我没买过",
    "听说包装破损，我还没有试用",
    "别家包装破损，这款包装完整",
    "视频包装破损的文案不合适",
    "以前有异味，现在已经没有异味了",
    "如果容量不足就不好办了",
    "希望以后不要结块，现在没有买过",
    "请问会不会发霉？",
])
def test_rule_fallback_does_not_publish_non_asserted_problem(text):
    assert problem_mentions(text) == []
    result = voc._rule_semantics([{"text": text, "evidence_id": "a"}])
    assert result["pain_points"] == []
    assert result["feedback_signals"]


@pytest.mark.parametrize("text,pain", [
    ("没有异味，但包装破损", "破损"),
    ("包装完好，但是价格太贵，还没买过", "价格偏高"),
    ("收到的食品已经结块", "结块"),
    ("收到时发现发霉", "发霉"),
    ("已经过期", "过期"),
    ("穿着有点勒", "勒"),
    ("有明显线头", "线头"),
    ("图案太满，希望以后更简洁", "太满"),
    ("领口变形，建议加强做工", "变形"),
    ("不实用", "不好用"),
])
def test_rule_guard_keeps_actual_mixed_or_implicit_subject_problem(text, pain):
    assert pain in {row["pain"] for row in problem_mentions(text)}


def test_rule_taxonomy_gap_stays_pending_instead_of_discarded(monkeypatch):
    monkeypatch.setattr(review_rules, "local_evidence_gate", lambda claim: {
        "status": "not_supported", "reasons": ["claimed_problem_expression_not_supported"],
        "statement_type_hint": "uncertain", "target_hint": "uncertain", "policy_version": POLICY_VERSION})
    value = voc._rule_semantics([{"text": "包装破损", "evidence_id": "a"}])
    assert value["pain_points"] == []
    assert value["pending_pain_points"][0]["pain"] == "破损"
    assert value["semantic_review"]["pending_claim_count"] == 1
    assert value["feedback_signals"][0]["decision"] == "needs_review"


def test_two_model_steps_cannot_promote_known_hypothetical_and_wishes(isolated, monkeypatch):
    texts = ["如果包装破损就麻烦了，不过我这次收到的是完好的",
        "如果能把容量做大一些就更好了，现在这款还没有试用",
        "希望以后能出大码，目前这款我没有买过",
        "包装完好，但价格太贵，标价999还没买过",
        "独立小包装很方便，适合出差旅行带着吃"]
    pid, did = uploaded(texts)
    topics = [{"pain": pain, "evidence": [f"[r{i}] {texts[i]}"]} for i, pain in enumerate(
        ["包装破损", "容量不足", "缺少大码", "价格偏高", "体验差"])]
    calls = model_with_topics(monkeypatch, topics)
    result = consumer_analysis.analyze_consumer(did, force_llm=True, project_id=pid)
    assert len(calls) == 2
    assert [topic["pain"] for topic in result["pain_points"]] == ["价格偏高"]
    review = result["semantic_review"]
    assert review["published_claim_count"] == 1
    # Unmapped paraphrases are not evidence of falsity. They stay pending
    # instead of being published or counted as conclusively disproven.
    assert review["rejected_claim_count"] + review["pending_claim_count"] == 4
    assert review["pending_claim_count"] >= 1
    signals = {row["review_id"]: row for row in result["feedback_signals"]}
    assert signals["r0"]["statement_type"] == "hypothetical"
    assert signals["r1"]["statement_type"] == signals["r2"]["statement_type"] == "explicit_expectation"
    before = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    monkeypatch.setattr(llm_client, "chat_json", lambda **kwargs: pytest.fail("GET called model"))
    cached = voc.get_latest_voc(pid)["voc"]
    assert [topic["pain"] for topic in cached["core_pain_points"]] == ["价格偏高"]
    assert cached["semantic_review"] == review
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == before


@pytest.mark.parametrize("bad", ["missing", "invalid", "exception"])
def test_failed_or_incomplete_review_stays_pending_without_rule_reclassification(isolated, monkeypatch, bad):
    pid, did = uploaded(["包装破损"])
    def transform(rows):
        if bad == "missing":
            return {"rows": []}
        if bad == "invalid":
            return {"rows": [{**rows[0], "evidence_quote": "伪造原文"}]}
        raise TimeoutError("offline simulated failure")
    model_with_topics(monkeypatch, [{"pain": "包装破损", "evidence": ["[r0] 包装破损"]}], transform)
    value = consumer_analysis.analyze_consumer(did, force_llm=True, project_id=pid)
    assert value["method"] == "llm" and value["status"] == "pending_review"
    assert value["pain_points"] == []
    assert value["pending_pain_points"][0]["count"] == 1
    assert value["pending_pain_points"][0]["ratio"] is None
    assert value["analysis_metadata"]["semantic_audit"]["batch_errors"]
    assert voc.get_latest_voc(pid)["voc"]["core_pain_points"] == []


def test_empty_proposals_still_persist_model_scope_and_review_status(isolated, monkeypatch):
    pid, did = uploaded(["包装很好"])
    calls = model_with_topics(monkeypatch, [])
    value = consumer_analysis.analyze_consumer(did, force_llm=True, project_id=pid)
    assert len(calls) == 1
    assert value["analysis_metadata"]["model_input_coverage"]["input_review_count"] == 1
    assert value["semantic_review"]["status"] == "completed_no_proposed_pains"
    cached = voc.get_latest_voc(pid)["voc"]
    assert cached["model_input_coverage"]["input_review_count"] == 1
    assert cached["semantic_review"]["proposed_claim_count"] == 0


@pytest.mark.parametrize("tamper", ["policy", "source_hash", "source_text", "pain", "decision_identity", "scope", "duplicate_decision"])
def test_saved_audit_cannot_be_reused_after_binding_changes(isolated, monkeypatch, tamper):
    pid, did = uploaded(["包装破损"])
    model_with_topics(monkeypatch, [{"pain": "包装破损", "evidence": ["[r0] 包装破损"]}])
    consumer_analysis.analyze_consumer(did, force_llm=True, project_id=pid)
    saved = copy.deepcopy(db.get_latest_consumer_analysis(project_id=pid).to_dict())
    metadata = saved["analysis_metadata"]
    audit = metadata["semantic_audit"]
    if tamper == "policy":
        audit["policy_version"] = "obsolete"
    elif tamper == "source_hash":
        audit["claims"][0]["source_text_sha256"] = "wrong"
    elif tamper == "source_text":
        audit["claims"][0]["text"] = "包装完好"
    elif tamper == "pain":
        audit["raw_pain_topics"][0]["pain"] = "包装质量差"
    elif tamper == "decision_identity":
        audit["decisions"][0]["evidence_id"] = "another-row"
    elif tamper == "scope":
        metadata.pop("model_input_coverage")
        for topic in audit["raw_pain_topics"]:
            topic.pop("analysis_coverage", None)
        for topic in saved["pain_points"]:
            topic.pop("analysis_coverage", None)
    else:
        audit["decisions"].append(dict(audit["decisions"][0]))
    monkeypatch.setattr(llm_client, "chat_json", lambda **kwargs: pytest.fail("read-only projection called model"))
    value = consumer_analysis.reconstruct_saved_analysis(saved)
    assert value["pain_points"] == []
    assert value["semantic_review"]["pending_claim_count"] == 1
    assert value["read_policy"] == "current_source_and_semantic_guard_no_model_no_storage_write"


def test_historical_raw_analysis_endpoint_projects_old_model_claims_as_pending(isolated):
    pid, did = uploaded(["包装破损"])
    db.add_consumer_analysis(dataset_id=did, project_id=pid, review_count=1,
        pain_points=json.dumps([{"pain": "包装破损", "evidence": ["[r0] 包装破损"]}], ensure_ascii=False),
        model_used="old-model", status="done")
    before = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    result = consumer_analysis.get_latest_analysis(pid)["analysis"]
    assert result["pain_points"] == []
    assert result["pending_pain_points"][0]["pain"] == "包装破损"
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == before


def test_changed_source_cannot_restore_raw_requirements_scenarios_or_attributes(isolated, monkeypatch):
    original = "包装破损，通勤携带方便"
    pid, did = uploaded([original])
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    def fake(system_prompt, user_prompt, **kwargs):
        if "proposed_pain" in user_prompt:
            return {"rows": [{"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
                "statement_type": "observed_problem", "target": "product", "evidence_quote": c["original_text"],
                "reason": "原文明确陈述包装破损"} for c in json.loads(user_prompt)["inputs"]]}
        citation = ["[r0] " + original]
        return {"requirement_categories": [{"category": "包装", "evidence": citation}],
            "pain_points": [{"pain": "包装破损", "evidence": citation}],
            "scenarios": [{"scenario": "通勤", "evidence": citation}],
            "attribute_sentiments": [{"attribute": "包装", "sentiment": "negative", "evidence": citation}]}
    monkeypatch.setattr(llm_client, "chat_json", fake)
    consumer_analysis.analyze_consumer(did, force_llm=True, project_id=pid)
    saved = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    assert all(saved[field] for field in ("requirement_categories", "pain_points", "scenarios", "attribute_sentiments"))
    current = consumer_analysis.reconstruct_saved_analysis(saved)
    assert all(current[field] for field in ("requirement_categories", "pain_points", "scenarios", "attribute_sentiments"))
    changed = [dict(row) for row in voc._load_reviews(did)]
    changed[0].update(text="包装完整，通勤携带方便", original_text="包装完整，通勤携带方便")
    monkeypatch.setattr(voc, "_load_reviews", lambda _: changed)
    monkeypatch.setattr(llm_client, "chat_json", lambda **kwargs: pytest.fail("read-only source check called model"))
    statements = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split(None, 1)[0].upper())
    event.listen(db.get_engine(), "before_cursor_execute", observe)
    try:
        projected = consumer_analysis.reconstruct_saved_analysis(saved)
        dashboard_view = dashboard.get_dashboard_summary(pid)["latest_analysis"]
    finally:
        event.remove(db.get_engine(), "before_cursor_execute", observe)
    for result in (projected, dashboard_view):
        assert all(result[field] == [] for field in ("requirement_categories", "pain_points", "scenarios", "attribute_sentiments"))
        assert result["model_input_coverage"]["current_source_match_status"] == "recorded_input_missing_or_changed"
        assert result["source_validation_audit"]["status"] == "source_input_changed_rejected"
        assert result["analysis_metadata_scope"] == "retained_audit_material_not_published_findings"
        assert result["analysis_metadata"]["model_raw_output"]["requirement_categories"]
    assert not ({"INSERT", "UPDATE", "DELETE", "ALTER", "CREATE"} & set(statements))
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == saved


@pytest.mark.parametrize("source_available", [True, False])
def test_dashboard_projects_saved_pains_safely_without_model_or_database_writes(isolated, monkeypatch, source_available):
    pid, did = uploaded(["如果包装破损就麻烦了，这次包装完好"])
    db.add_consumer_analysis(dataset_id=did, project_id=pid, review_count=1,
        pain_points=json.dumps([{"pain": "包装破损", "evidence": ["[r0] 如果包装破损就麻烦了"]}], ensure_ascii=False),
        model_used="old-model", status="done")
    before = db.get_latest_consumer_analysis(project_id=pid).to_dict()
    if not source_available:
        db.set_dataset_active(did, False)
    monkeypatch.setattr(llm_client, "chat_json", lambda **kwargs: pytest.fail("Dashboard called model"))
    statements = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split(None, 1)[0].upper())
    event.listen(db.get_engine(), "before_cursor_execute", observe)
    try:
        result = dashboard.get_dashboard_summary(pid)
    finally:
        event.remove(db.get_engine(), "before_cursor_execute", observe)
    assert not ({"INSERT", "UPDATE", "DELETE", "ALTER", "CREATE"} & set(statements))
    assert result["project_id"] == pid
    if source_available:
        assert result["latest_analysis"]["pain_points"] == []
        assert result["latest_analysis"]["pending_pain_points"]
        assert result["latest_analysis_availability"] == "available"
    else:
        assert result["latest_analysis"] is None
        assert result["latest_analysis_availability"] == "saved_analysis_source_unavailable"
        assert "停用" in result["latest_analysis_error"]
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == before


def test_nullable_metadata_migration_is_idempotent_and_preserves_old_columns(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE dataset (id INTEGER PRIMARY KEY, project_id INTEGER, is_active BOOLEAN)")
        conn.execute("CREATE TABLE consumer_analysis (id INTEGER PRIMARY KEY, pain_points TEXT, status TEXT)")
        conn.execute("INSERT INTO consumer_analysis VALUES (1, ?, 'done')", ('[{"pain":"旧记录原文"}]',))
        before = conn.execute("SELECT id, pain_points, status FROM consumer_analysis").fetchall()
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{path}")
    db._engine = None
    db._SessionLocal = None
    try:
        db._migrate_schema()
        db._migrate_schema()
        assert "analysis_metadata" in {column["name"] for column in inspect(db.get_engine()).get_columns("consumer_analysis")}
        with sqlite3.connect(path) as conn:
            assert conn.execute("SELECT id, pain_points, status FROM consumer_analysis").fetchall() == before
            assert conn.execute("SELECT analysis_metadata FROM consumer_analysis").fetchone() == (None,)
    finally:
        db.get_engine().dispose()
        db._engine = None
        db._SessionLocal = None
