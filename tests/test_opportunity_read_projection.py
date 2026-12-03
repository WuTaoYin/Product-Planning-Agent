"""Project-scoped, read-only opportunity detail/dashboard regression checks."""
import copy
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import event

from mvp import db
from mvp.app import opportunity_detail
from mvp.services import consumer_analysis, dashboard, llm_client, opportunity, project, upload, voc


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'read-projection.sqlite'}")
    monkeypatch.setenv("MVP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload, "UPLOAD_ROOT", str(tmp_path / "uploads"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    def forbidden(*args, **kwargs):
        pytest.fail("Opportunity GET projection must not call a model")
    monkeypatch.setattr(llm_client, "chat_json", forbidden)
    yield
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def seeded():
    pid = project.create_project("Read projection project A")["id"]
    did = upload.upload_dataset("reviews.csv", "评论编号,评价内容\nr1,包装破损\n".encode("utf-8-sig"),
                                "reviews", project_id=pid)["id"]
    db.set_dataset_active(did, True)
    consumer_analysis.analyze_consumer(did, project_id=pid)
    generated = opportunity.generate_opportunities(project_id=pid)["opportunities"]
    assert len(generated) == 1 and generated[0]["status"] == "open"
    return pid, did, generated[0]["id"]


def pooled(pid, oid):
    pool = opportunity.get_opportunity_pool(pid)
    return next(row for row in pool["opportunities"] + pool["quarantined_opportunities"] if row["id"] == oid)


def add_legacy(pid, did):
    source = voc._load_reviews(did)[0]
    return db.add_opportunity(project_id=pid, title="Unreviewed historical claim", status="open",
        evidence=json.dumps([{"review_id": source["review_id"], "evidence_id": source["evidence_id"], "text": source["text"]}], ensure_ascii=False),
        structured=json.dumps({"consumer_problem": "商品包装破损已经确认", "info_layers": {"facts": ["商品包装破损已经确认"]}}, ensure_ascii=False)).id


def test_detail_uses_active_or_explicit_project_scope_and_hides_foreign_ids(isolated):
    pid, _, oid = seeded()
    other = project.create_project("Read projection project B")["id"]
    project.set_active_project(pid)
    assert opportunity_detail(oid)["opportunity"] == pooled(pid, oid)
    project.set_active_project(other)
    with pytest.raises(HTTPException) as foreign:
        opportunity_detail(oid)
    assert foreign.value.status_code == 404
    assert opportunity_detail(oid, project_id=pid)["opportunity"] == pooled(pid, oid)
    with pytest.raises(HTTPException) as explicit_foreign:
        opportunity_detail(oid, project_id=other)
    assert explicit_foreign.value.status_code == 404


def test_unknown_detail_id_returns_404(isolated):
    pid, _, _ = seeded()
    with pytest.raises(HTTPException) as missing:
        opportunity_detail(9999999, project_id=pid)
    assert missing.value.status_code == 404
    assert missing.value.detail == "候选机会不存在"


def test_detail_cannot_read_all_projects_when_no_active_project(isolated, monkeypatch):
    _, _, oid = seeded()
    monkeypatch.setattr(project, "get_active_project_id", lambda: None)
    with pytest.raises(HTTPException) as no_scope:
        opportunity_detail(oid)
    assert no_scope.value.status_code == 404
    assert dashboard.get_dashboard_summary()["opportunity_count_open"] == 0


def test_legacy_detail_matches_safe_pool_and_does_not_publish_raw_claim(isolated):
    pid, did, _ = seeded()
    oid = add_legacy(pid, did)
    before = copy.deepcopy(db.get_opportunity(oid).to_dict())
    detail = opportunity_detail(oid, project_id=pid)["opportunity"]
    assert detail == pooled(pid, oid)
    assert detail["status"] == "pending_review"
    assert detail["evidence"] == [] and detail["structured"]["info_layers"]["facts"] == []
    assert detail["structured"]["interpretation_audit"]["audit_material_only"] is True
    assert db.get_opportunity(oid).to_dict() == before


def test_changed_source_is_quarantined_consistently_in_detail_and_pool(isolated, monkeypatch):
    pid, did, oid = seeded()
    changed = copy.deepcopy(voc._load_reviews(did))
    changed[0].update(text="包装完整", original_text="包装完整")
    monkeypatch.setattr(voc, "_load_reviews", lambda _: changed)
    detail = opportunity_detail(oid, project_id=pid)["opportunity"]
    assert detail == pooled(pid, oid)
    assert detail["status"] == detail["semantic_review"]["status"] == "quarantined"
    assert detail["evidence"] == [] and detail["structured"]["info_layers"]["facts"] == []
    assert "recorded_opportunity_sources_changed" in detail["semantic_review"]["reasons"]
    assert dashboard.get_dashboard_summary(pid)["opportunity_count_open"] == 0


def test_inactive_source_is_quarantined_without_restoring_historical_claim(isolated):
    pid, did, oid = seeded()
    db.set_dataset_active(did, False)
    detail = opportunity_detail(oid, project_id=pid)["opportunity"]
    assert detail == pooled(pid, oid)
    assert detail["semantic_review"]["status"] == "quarantined"
    assert detail["evidence"] == []
    assert dashboard.get_dashboard_summary(pid)["opportunity_count_open"] == 0


def test_dashboard_counts_current_safe_open_and_excludes_legacy_pending(isolated):
    pid, did, oid = seeded()
    legacy = add_legacy(pid, did)
    assert db.get_opportunity(oid).status == db.get_opportunity(legacy).status == "open"
    assert pooled(pid, oid)["status"] == "open"
    assert pooled(pid, legacy)["status"] == "pending_review"
    summary = dashboard.get_dashboard_summary(pid)
    assert summary["metrics"]["opportunity_count"] == summary["opportunity_count_open"] == 1


def test_read_projections_never_call_model_or_write_database(isolated):
    pid, did, oid = seeded()
    legacy = add_legacy(pid, did)
    saved_opportunities = copy.deepcopy(db.list_opportunities(project_id=pid))
    saved_analysis = copy.deepcopy(db.get_latest_consumer_analysis(project_id=pid).to_dict())
    statements = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split(None, 1)[0].upper())
    event.listen(db.get_engine(), "before_cursor_execute", observe)
    try:
        opportunity_detail(oid, project_id=pid)
        opportunity_detail(legacy, project_id=pid)
        opportunity.get_opportunity_pool(pid)
        opportunity.get_opportunity_cards(pid)
        dashboard.get_dashboard_summary(pid)
    finally:
        event.remove(db.get_engine(), "before_cursor_execute", observe)
    assert not ({"INSERT", "UPDATE", "DELETE", "ALTER", "CREATE"} & set(statements))
    assert db.list_opportunities(project_id=pid) == saved_opportunities
    assert db.get_latest_consumer_analysis(project_id=pid).to_dict() == saved_analysis
