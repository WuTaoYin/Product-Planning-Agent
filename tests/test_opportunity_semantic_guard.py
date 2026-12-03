"""Pure/in-memory opportunity guard checks; no live model, service, or DB writes."""
import copy
import json
from types import SimpleNamespace

import pytest

from mvp import db
from mvp.services import consumer_analysis, llm_client, opportunity


WISH = "希望以后能出大码，目前这款我没有买过"


def sources(text=WISH):
    return {"project_id": 1, "review_dataset_id": 7,
        "rows": [{"evidence_id": "dataset:7:row:2", "review_id": "r1", "text": text, "original_text": text}],
        "market_facts": {}, "deterministic_fact_texts": {}, "fingerprint": "current-sources-v1", "errors": []}


def proposal():
    return {"title": "针对消费者痛点「缺少大码」的改进方向", "opportunity_type": "改款",
        "consumer_problem": "现商品缺少大码，消费者无法购买", "unmet_need": "现商品大码供给缺口已经证实",
        "target_consumer": "25-40岁消费者", "product_concept": "大码改进款", "price_hypothesis": "999元",
        "confidence": .99, "source_dimensions": ["已证明的商品缺陷"],
        "evidence": [{"review_id": "r1", "text": WISH}],
        "info_layers": {"facts": ["现商品缺少大码"], "inferences": ["大码客户无法购买"], "hypotheses": ["大码可能有需求"]}}


def test_genuine_wish_quote_never_approves_the_proposed_catalog_defect():
    raw = proposal()
    original = copy.deepcopy(raw)
    value = opportunity._safe_opportunity(raw, sources(), origin="model", generation=True)
    assert raw == original
    assert value["status"] == "pending_review" and value["classification"] == "HYPOTHESIS"
    assert "待核假设" in value["structured"]["consumer_problem"]
    assert "consumer_problem" not in value  # no unguarded duplicate at top level
    assert value["structured"]["info_layers"]["facts"] == ["评价原文 [dataset:7:row:2]：" + WISH]
    assert "现商品缺少大码" not in value["structured"]["info_layers"]["facts"]
    assert value["structured"]["interpretation_audit"]["raw_proposal"] == original
    assert value["structured"]["interpretation_audit"]["audit_material_only"] is True
    assert value["structured"]["confidence"] is None and value["price_range"] == "待验证"
    assert "待核假设" in value["target_consumers"]


def test_short_quote_cannot_hide_negation_in_the_published_fact():
    raw = proposal()
    raw["evidence"] = [{"review_id": "r1", "text": "掉色"}]
    value = opportunity._safe_opportunity(raw, sources("没有掉色，出差带着很好用"), origin="model", generation=True)
    assert value["status"] == "pending_review"
    assert value["evidence"][0]["text"] == "没有掉色，出差带着很好用"
    assert value["evidence"][0]["fact_scope"] == "quoted_text_only_not_interpretation"


@pytest.mark.parametrize("bad", ["id", "quote", "missing", "ambiguous", "mixed", "source_unavailable"])
def test_invalid_sources_quarantine_the_entire_candidate(bad):
    raw, current = proposal(), sources()
    if bad == "id": raw["evidence"][0]["review_id"] = "invented"
    if bad == "quote": raw["evidence"][0]["text"] = "现商品缺少大码"
    if bad == "missing": raw["evidence"] = []
    if bad == "ambiguous": current["rows"].append({**current["rows"][0], "evidence_id": "dataset:7:row:3"})
    if bad == "mixed": raw["evidence"].append({"review_id": "invented", "text": WISH})
    if bad == "source_unavailable": current["errors"] = ["review_source_unavailable"]
    value = opportunity._safe_opportunity(raw, current, origin="model", generation=True)
    assert value["status"] == "quarantined"
    assert value["evidence"] == [] and value["structured"]["info_layers"]["facts"] == []
    assert value["source_validation_audit"]["errors"]


def test_saved_current_candidate_requires_the_same_current_sources_on_get():
    stored = opportunity._safe_opportunity(proposal(), sources(), origin="model", generation=True)
    stored.update(id=99, project_id=1)
    before = copy.deepcopy(stored)
    good = opportunity._safe_opportunity(stored, sources())
    assert good["status"] == "pending_review" and good["evidence"]
    changed = sources()
    changed["fingerprint"] = "changed-sources"
    rejected = opportunity._safe_opportunity(stored, changed)
    assert rejected["status"] == "quarantined" and rejected["evidence"] == []
    assert "recorded_opportunity_sources_changed" in rejected["source_validation_audit"]["errors"]
    assert stored == before


def test_legacy_opportunity_has_no_newly_certified_fact_and_is_not_rewritten():
    raw = proposal()
    old = {"id": 1, "status": "open", "title": raw["title"], "evidence": raw["evidence"], "structured": raw}
    original = copy.deepcopy(old)
    value = opportunity._safe_opportunity(old, sources())
    assert value["status"] == "pending_review"
    assert value["semantic_review"]["source_validation_status"] == "historical_input_binding_missing"
    assert value["structured"]["info_layers"]["facts"] == [] and value["evidence"] == []
    assert value["structured"]["interpretation_audit"]["raw_proposal"] == original
    assert old == original


def test_current_rule_candidate_is_a_research_hypothesis_with_quoted_facts():
    raw = proposal()
    current = sources("使用后掉色")
    raw["evidence"][0]["text"] = "使用后掉色"
    value = opportunity._safe_opportunity(raw, current, origin="rule", generation=True)
    assert value["status"] == "open" and value["classification"] == "HYPOTHESIS"
    assert "研究假设" in value["structured"]["consumer_problem"]
    assert value["structured"]["info_layers"]["facts"] == ["评价原文 [dataset:7:row:2]：使用后掉色"]


def test_user_provided_target_is_preserved_without_approving_model_defect_claims():
    raw, current = proposal(), sources()
    current["provided_target_consumer"] = "18-35岁年轻消费者"
    raw["target_consumer"] = "18-35岁年轻消费者"
    value = opportunity._safe_opportunity(raw, current, origin="model", generation=True)
    assert value["target_consumers"] == value["structured"]["target_consumer"] == "18-35岁年轻消费者"
    assert value["field_scopes"]["target_consumer"] == "user_provided_profile_target"
    assert value["status"] == "pending_review"
    assert "待核假设" in value["structured"]["consumer_problem"]
    assert "现商品缺少大码" not in value["structured"]["info_layers"]["facts"]


def test_model_cannot_promote_itself_by_claiming_to_be_a_rule():
    raw = proposal()
    raw["method_hint"] = "rule_based_fallback"
    raw["structured"] = {"interpretation_audit": {
        "policy_version": opportunity.OPPORTUNITY_REVIEW_POLICY, "origin": "rule",
        "source_fingerprint": sources()["fingerprint"], "raw_proposal": proposal()}}
    assert opportunity._safe_opportunity(raw, sources(), origin="model", generation=True)["status"] == "pending_review"


@pytest.mark.parametrize("changed", [False, True])
def test_market_fact_identity_and_statement_must_both_match(changed):
    raw, current = proposal(), sources()
    current["market_facts"] = {"mf:one": {"evidence_id": "mf:one", "statement": "采集样本商品数量为10"}}
    raw["evidence"] = [{"market_fact_id": "mf:one", "text": "采集样本商品数量为100" if changed else "采集样本商品数量为10"}]
    value = opportunity._safe_opportunity(raw, current, origin="model", generation=True)
    assert value["status"] == ("quarantined" if changed else "pending_review")
    if not changed:
        assert value["evidence"][0]["type"] == "市场数据FACT"
        assert value["evidence"][0]["market_estimated"] is True


def stub_generation(monkeypatch, returned):
    saved, superseded = [], []
    monkeypatch.setattr(db, "get_profile", lambda **kw: None)
    monkeypatch.setattr(db, "list_datasets", lambda **kw: [])
    monkeypatch.setattr(db, "get_latest_consumer_analysis", lambda **kw: object())
    monkeypatch.setattr(consumer_analysis, "reconstruct_saved_analysis", lambda obj: {"dataset_id": 7, "pain_points": []})
    monkeypatch.setattr(opportunity, "_load_market_stats", lambda pid: {"available": False})
    monkeypatch.setattr(opportunity, "_opportunity_sources", lambda *a, **kw: sources())
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", lambda **kw: {"opportunities": returned})
    monkeypatch.setattr(db, "supersede_opportunities", lambda **kw: superseded.append(kw))
    monkeypatch.setattr(db, "add_execution_log", lambda *a, **kw: None)
    def add(**kwargs):
        row = {**kwargs, "evidence": json.loads(kwargs["evidence"]), "structured": json.loads(kwargs["structured"])}
        saved.append(row)
        return SimpleNamespace(to_dict=lambda: row)
    monkeypatch.setattr(db, "add_opportunity", add)
    return saved, superseded


def test_pending_model_proposals_cannot_supersede_the_current_open_pool(monkeypatch):
    saved, superseded = stub_generation(monkeypatch, [proposal()])
    value = opportunity.generate_opportunities(project_id=1)
    assert len(value["opportunities"]) == 1 and value["opportunities"][0]["status"] == "pending_review"
    assert not superseded and saved[0]["status"] == "pending_review"
    assert saved[0]["price_range"] == "待验证" and "待核假设" in saved[0]["target_consumers"]
    assert saved[0]["structured"]["interpretation_audit"]["raw_proposal"]["unmet_need"] == proposal()["unmet_need"]


def test_forged_model_evidence_is_isolated_without_superseding(monkeypatch):
    raw = proposal()
    raw["evidence"][0]["review_id"] = "invented"
    saved, superseded = stub_generation(monkeypatch, [raw])
    value = opportunity.generate_opportunities(project_id=1)
    assert value["opportunities"] == [] and len(value["quarantined_opportunities"]) == 1
    assert saved[0]["status"] == "quarantined" and not superseded


def test_pool_and_cards_read_only_apply_the_same_legacy_guard(monkeypatch):
    raw = proposal()
    old = {"id": 1, "status": "open", "title": raw["title"], "evidence": raw["evidence"], "structured": raw}
    before = copy.deepcopy(old)
    monkeypatch.setattr(db, "list_opportunities", lambda **kw: [old])
    monkeypatch.setattr(opportunity, "_opportunity_sources", lambda *a, **kw: sources())
    monkeypatch.setattr(opportunity, "_load_market_stats", lambda pid: {"available": False})
    monkeypatch.setattr(opportunity, "_company_data_flags", lambda pid: {"has_sales": False, "has_cost": False, "has_inventory": False, "has_profile": False})
    monkeypatch.setattr(opportunity, "_n8_method", lambda: "llm")
    def forbidden(*args, **kwargs):
        pytest.fail("Read-only opportunity projection must not call a model or write storage")
    monkeypatch.setattr(llm_client, "chat_json", forbidden)
    for name in ("add_opportunity", "supersede_opportunities", "update_opportunity", "add_execution_log"):
        monkeypatch.setattr(db, name, forbidden)
    pool = opportunity.get_opportunity_pool(project_id=1)["opportunities"][0]
    card = opportunity.get_opportunity_cards(project_id=1)["opportunities"][0]
    assert pool["status"] == card["status"] == "pending_review"
    assert "待核假设" in card["core_need"]
    assert card["structured"]["info_layers"]["facts"] == []
    assert card["semantic_review"] == pool["semantic_review"]
    assert old == before
