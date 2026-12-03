"""Read-only run galaxy API tests; no application startup, DB, or network."""
import copy
import hashlib
import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mvp.pipeline import api, run_voc
from mvp.pipeline.analysis import COMMENT_CONTEXT_POLICY, analyze_wave2
from mvp.pipeline.analysis_gateway import input_snapshot
from _feedback_audit_fixture import reviewed_row


def digest(content):
    return hashlib.sha256(content).hexdigest()


@pytest.mark.parametrize("platform", ["weibo", "微博", " WEIBO "])
def test_weibo_source_mapping_includes_row_and_source_fallback(platform):
    assert run_voc._source({"platform": platform}, {}) == "weibo"
    assert run_voc._source({"source_id": "wb"}, {
        "sources": [{"source_id": "wb", "platform": platform}]}) == "weibo"


@pytest.fixture
def registered(tmp_path, monkeypatch):
    rid = str(uuid.uuid4())
    root = tmp_path / rid
    root.mkdir()
    (root / "history").mkdir()
    (root / "artifacts" / "report_refresh_fixture").mkdir(parents=True)
    state = {"id": rid, "project_id": 17, "category": "文物文创", "selected": "毛绒玩偶",
        "mode": "live", "synthetic": False, "status": "completed_with_gaps", "results": {}, "events": [],
        "stages": [{"key": key, "status": "completed"} for key in ("cleaning_wave1", "wave1", "cleaning", "wave2")],
        "artifacts": [], "agent_dispatch": {"status": "submitted", "requires_reconciliation": False}}
    parent = {"id": "video-1", "evidence_id": "video:e1", "platform": "bilibili", "title": "博物馆毛绒玩偶挂件展示",
              "summary": "介绍挂扣和玩偶外形", "relevance": "relevant", "relevance_model": "fixture",
              "content_basis": "video_caption_text_only", "source_url": "https://example.test/video-1"}
    def row(key, text, pains, **extra):
        return {"id": key, "evidence_id": "comment:" + key, "text": text, "original_text": text,
            "source_url": "https://example.test/video-1", "platform": "bilibili", "product_id": "video-1",
            "category": "毛绒玩偶", "keep": True, "reason": "确实在讨论产品", "analysis_method": "llm_semantic_cleaning",
            "pain_points": pains, "sentiment": "negative" if pains else "neutral",
            "research_context_policy": COMMENT_CONTEXT_POLICY, "context_relevance": "direct",
            "context_reason": "原文谈文物衍生玩偶", "context_quote": text, "parent_evidence_id": None,
            "parent_quote": "", "parent_product_relevance": "not_used", **extra}
    def expectation(dimension, outcome, quote, kind="explicit"):
        accepted = {"dimension": dimension, "desired_outcome": outcome,
                    "kind": kind, "evidence_quote": quote}
        audit = {"desired_outcome": outcome, "evidence_quote": quote,
                 "audit_decision": "confirmed_expectation"}
        return {"consumer_expectations": [accepted], "consumer_expectation_audit": [audit],
                "consumer_expectation_audit_status": "completed"}
    rows = [row("dust", "这个博物馆毛绒玩偶容易积灰", ["积灰"],
                **expectation("功能实用", "希望更容易清理", "容易积灰", "inferred_from_pain")),
            row("clasp", "这个挂扣掉了", ["挂扣不牢"], context_relevance="contextual",
                parent_evidence_id=parent["evidence_id"], parent_quote=parent["title"], parent_product_relevance="selected_product",
                **expectation("质量耐用", "挂扣更牢固", "挂扣掉了")),
            row("neutral", "这个博物馆毛绒玩偶很好看", [],
                consumer_expectations=[{"dimension": "外观文化", "desired_outcome": "保持文化风格",
                    "kind": "explicit", "evidence_quote": "很好看"}], consumer_expectation_audit_status="pending"),
            row("other", "博物馆帆布包容易破损", ["耐用性"], category="帆布包",
                **expectation("功能实用", "帆布包更耐用", "容易破损", "inferred_from_pain")),
            row("fruit", "云南人参果又贵又难吃", [], keep=False, context_relevance="off_topic"),
            row("commerce", "玩偶太贵了", ["价格"], platform="京东", content_kind="product_review")]
    def report(stage, payload, records=None):
        sid = uuid.uuid4().hex
        history = {"stage": stage, "snapshot_id": sid, "payload": payload, "rows": records}
        (root / "history" / f"{stage}_{sid}.json").write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
        path = root / "artifacts" / "report_refresh_fixture" / (stage + ".json")
        content = json.dumps({"stage": stage, "payload": payload, "rows": records}, ensure_ascii=False).encode("utf-8")
        path.write_bytes(content)
        state["artifacts"].append({"id": stage + "-json", "stage": stage, "snapshot_id": sid,
                                   "path": str(path), "sha256": digest(content), "media_type": "application/json"})
    def publish(wave):
        comments = copy.deepcopy(rows)
        if wave == 1:
            comments[1]["parent_product_relevance"] = "in_scope_product"
        bundle = {"comments": comments, "videos": [parent], "sources": []}
        snapshot = input_snapshot(bundle, {"categories": ["毛绒玩偶", "帆布包"]}, wave,
                                  "毛绒玩偶" if wave == 2 else None)
        (root / f"analysis_input_w{wave}.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        result = {"analysis_provider": {"id": "legacy", "input_snapshot_id": snapshot["input_snapshot_id"]},
                  "caveats": ["样本不代表全市场"]}
        if wave == 2:
            result["pain_ranking"] = [{"pain": pain, "count": 1, "denominator": 3, "share": .333333,
                 "evidence_ids": ["comment:" + key], "score": score, "rank": rank, "coverage": .8}
                 for pain, key, score, rank in (("积灰", "dust", 72.5, 1), ("挂扣不牢", "clasp", 68.25, 2))]
        else:
            result["ranking"] = [{"category": "毛绒玩偶", "potential_score": 51.25}]
        state["results"][f"wave{wave}"] = copy.deepcopy(result)
        report("cleaning_wave1" if wave == 1 else "cleaning", {"rows": comments, "summary": {"semantic_status": "completed"}}, comments)
        report(f"wave{wave}", result)
    publish(1)
    publish(2)
    class MemoryStore:
        def __init__(self):
            self.reads = 0
            self.on_read = None
        def get(self, run_id):
            self.reads += 1
            if run_id != rid:
                raise KeyError("调研任务不存在")
            if self.on_read:
                self.on_read(self.reads, state)
            return copy.deepcopy(state)
        def root_dir(self):
            return tmp_path
    backend = MemoryStore()
    monkeypatch.setattr(run_voc, "store", backend)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, state, root, backend


def url(state, wave=None):
    suffix = "" if wave is None else f"?wave={wave}"
    return f"/api/v1/research/runs/{state['id']}/voc" + suffix


def rewrite_report(state, root, stage, transform):
    artifact = next(a for a in state["artifacts"] if a["stage"] == stage)
    history = root / "history" / f"{stage}_{artifact['snapshot_id']}.json"
    snapshot = json.loads(history.read_text("utf-8"))
    transform(snapshot)
    history.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    exported = {"stage": stage, "payload": snapshot["payload"], "rows": snapshot["rows"]}
    content = json.dumps(exported, ensure_ascii=False).encode("utf-8")
    from pathlib import Path
    Path(artifact["path"]).write_bytes(content)
    artifact["sha256"] = digest(content)
    return snapshot


def rewrite_bound_comment(state, root, index, transform):
    def change(snapshot):
        transform(snapshot["payload"]["rows"][index])
        transform(snapshot["rows"][index])
    rewrite_report(state, root, "cleaning", change)
    path = root / "analysis_input_w2.json"
    snapshot = json.loads(path.read_text("utf-8"))
    transform(snapshot["bundle"]["comments"][index])
    body = {key: value for key, value in snapshot.items() if key != "input_snapshot_id"}
    snapshot["input_snapshot_id"] = digest(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str,
                                                      allow_nan=False).encode("utf-8"))
    path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    rewrite_report(state, root, "wave2", lambda report: report["payload"]["analysis_provider"].update(
        input_snapshot_id=snapshot["input_snapshot_id"]))
    state["results"]["wave2"]["analysis_provider"]["input_snapshot_id"] = snapshot["input_snapshot_id"]


def test_default_wave2_is_traceable_selected_product_only_and_read_only(registered):
    client, state, root, _ = registered
    before = copy.deepcopy(state)
    files = {str(path): digest(path.read_bytes()) for path in root.rglob("*") if path.is_file()}
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    data = response.json()
    voc, source = data["voc"], data["data_source"]
    assert source["wave"] == 2 and source["status"] == "completed_with_gaps"
    assert voc["review_count"] == 3 and [p["score"] for p in voc["core_pain_points"]] == [72.5, 68.25]
    assert [p["count"] for p in voc["core_pain_points"]] == [1, 1]
    assert all(p["ratio"] == .333333 and p["denominator"] == 3 for p in voc["core_pain_points"])
    assert [r["evidence_id"] for r in voc["typical_quotes"]] == ["comment:dust", "comment:clasp", "comment:neutral"]
    assert voc["typical_quotes"][1]["quote"] == "这个挂扣掉了"
    assert voc["typical_quotes"][1]["parent_evidence_id"] == "video:e1"
    assert voc["typical_quotes"][0]["source_url"] == "https://example.test/video-1"
    assert source["excluded_counts"] == {"other_product_category": 1, "not_retained": 1, "ecommerce_review": 1}
    assert voc["unclassified"]["no_pain_tag_count"] == 1
    requirements = {row["category"]: row for row in voc["core_requirements"]}
    assert set(requirements) == {"功能实用", "质量耐用"}
    assert requirements["功能实用"]["count"] == 1
    assert requirements["功能实用"]["denominator"] == 3
    assert requirements["功能实用"]["ratio"] == requirements["功能实用"]["share"] == .333333
    assert requirements["功能实用"]["evidence_ids"] == ["comment:dust"]
    assert requirements["功能实用"]["reviews"][0]["consumer_expectations"][0]["evidence_quote"] == "容易积灰"
    assert requirements["功能实用"]["reviews"][0]["membership_basis"] == "verified_llm_quote"
    assert "不代表消费者总体比例" in voc["requirements_denominator_note"]
    assert voc["semantic_method"] == "llm_semantic_cleaning"
    assert len(voc["evidence_chain"]["reports"]) == 2 and not voc["synthetic"]
    assert state == before and files == {str(p): digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def test_wave1_counts_existing_tags_without_new_scores_or_single_product_filter(registered):
    client, state, root, _ = registered
    (root / "artifacts" / "unregistered_fake.json").write_text('{"pain":"fake"}', encoding="utf-8")
    data = client.get(url(state, 1)).json()
    assert data["voc"]["review_count"] == 4
    assert {p["pain"] for p in data["voc"]["core_pain_points"]} == {"积灰", "挂扣不牢", "耐用性"}
    assert all("score" not in p and p["ratio"] == .25 for p in data["voc"]["core_pain_points"])
    requirements = {row["category"]: row for row in data["voc"]["core_requirements"]}
    assert set(requirements) == {"功能实用", "质量耐用"}
    assert requirements["功能实用"]["count"] == 2
    assert requirements["功能实用"]["denominator"] == 4
    assert set(requirements["功能实用"]["evidence_ids"]) == {"comment:dust", "comment:other"}
    assert data["data_source"]["selected"] is None


def test_empty_eligible_wave_returns_stable_empty_topic_schema(registered, monkeypatch):
    client, state, root, _ = registered
    snapshot = json.loads((root / "analysis_input_w1.json").read_text("utf-8"))
    empty_bundle = copy.deepcopy(snapshot["bundle"])
    empty_bundle["comments"] = [{**row, "keep": False} for row in empty_bundle["comments"]]
    monkeypatch.setattr(run_voc, "_analysis_input", lambda *_args: (empty_bundle, "empty-input"))

    response = client.get(url(state, 1))
    assert response.status_code == 200, response.text
    voc = response.json()["voc"]
    assert voc["core_pain_points"] == voc["core_requirements"] == voc["typical_quotes"] == []
    assert voc["review_count"] == 0
    assert voc["requirements_denominator"] == {"count": 0, "unit": "eligible_social_comment",
        "note": "只统计本波合格社媒评论，不含电商评论。"}
    assert response.json()["data_source"]["availability"] == "no_eligible_social_comments"


@pytest.mark.parametrize("stage,status", [("cleaning", "pending"), ("wave2", "running"), ("wave2", "waiting")])
def test_incomplete_current_stage_never_reuses_old_registered_results(registered, stage, status):
    client, state, _, _ = registered
    next(s for s in state["stages"] if s["key"] == stage)["status"] = status
    state["status"] = "running"
    data = client.get(url(state)).json()
    assert data["voc"] is None and data["data_source"]["status"] == "running"
    assert data["data_source"]["availability"] == "waiting_current_wave_completion"


@pytest.mark.parametrize("change", ["unknown", "requires_reconciliation"])
def test_uncertain_dispatch_is_preserved_without_publishing_old_data(registered, change):
    client, state, _, _ = registered
    if change == "unknown":
        state["agent_dispatch"]["status"] = "unknown"
    else:
        state["agent_dispatch"]["requires_reconciliation"] = True
    data = client.get(url(state)).json()
    assert data["voc"] is None
    assert data["data_source"]["dispatch_status"] == state["agent_dispatch"]["status"]
    assert data["data_source"]["requires_reconciliation"] == state["agent_dispatch"]["requires_reconciliation"]


def test_synthetic_label_never_disappears_for_backtest(registered):
    client, state, _, _ = registered
    state.update(synthetic=True, mode="backtest")
    data = client.get(url(state)).json()
    assert data["voc"]["synthetic"] and data["data_source"]["synthetic"]
    assert not data["voc"]["usable_as_real_finding"] and not data["data_source"]["usable_as_real_finding"]


@pytest.mark.parametrize("damage", ["hash", "history", "unregistered", "outside", "input_hash", "input_wave", "results"])
def test_integrity_failures_never_publish_a_galaxy(registered, damage, tmp_path):
    client, state, root, _ = registered
    artifact = next(a for a in state["artifacts"] if a["stage"] == "cleaning")
    if damage == "hash":
        artifact["sha256"] = "0" * 64
    elif damage == "history":
        path = root / "history" / f"cleaning_{artifact['snapshot_id']}.json"
        content = json.loads(path.read_text("utf-8")); content["payload"]["rows"][0]["text"] = "forged"
        path.write_text(json.dumps(content), encoding="utf-8")
    elif damage == "unregistered":
        state["artifacts"] = [a for a in state["artifacts"] if a["stage"] != "cleaning"]
    elif damage == "outside":
        external = tmp_path / "outside.json"; external.write_text("{}", encoding="utf-8")
        artifact.update(path=str(external), sha256=digest(external.read_bytes()))
    elif damage in {"input_hash", "input_wave"}:
        path = root / "analysis_input_w2.json"
        content = json.loads(path.read_text("utf-8"))
        content["wave"] = 1 if damage == "input_wave" else 2
        content["bundle"]["comments"][0]["text"] = "changed"
        path.write_text(json.dumps(content), encoding="utf-8")
    else:
        state["results"]["wave2"]["pain_ranking"][0]["count"] = 99
    response = client.get(url(state))
    assert response.status_code == 400 and "voc" not in response.json()


def test_concurrent_repair_invalidation_refuses_stale_projection(registered):
    client, state, _, backend = registered
    def invalidate(reads, current):
        if reads == 2:
            next(s for s in current["stages"] if s["key"] == "wave2")["status"] = "pending"
    backend.on_read = invalidate
    response = client.get(url(state))
    assert response.status_code == 400 and "读取期间" in response.json()["detail"]


@pytest.mark.parametrize("damage", ["parent_quote", "parent_id", "parent_link", "direct_quote", "uncertain", "missing_policy"])
def test_rehashed_context_corruption_still_cannot_support_selected_pain(registered, damage):
    client, state, root, _ = registered
    index = 0 if damage == "direct_quote" else 1
    def change(row):
        if damage == "parent_quote": row["parent_quote"] = "不存在的父内容引文"
        elif damage == "parent_id": row["parent_evidence_id"] = "video:invented"
        elif damage == "parent_link": row.update(product_id="wrong-video", source_url="https://example.test/wrong")
        elif damage == "direct_quote": row["context_quote"] = "评论中没有这个引文"
        elif damage == "uncertain": row["context_relevance"] = "uncertain"
        else: row.pop("research_context_policy", None)
    rewrite_bound_comment(state, root, index, change)
    response = client.get(url(state))
    assert response.status_code == 400 and "voc" not in response.json()


@pytest.mark.parametrize("field,value", [("count", 2), ("denominator", 8), ("share", .9), ("evidence_ids", ["comment:other"])])
def test_registered_but_wrong_pain_count_or_evidence_is_not_silently_recomputed(registered, field, value):
    client, state, root, _ = registered
    rewrite_report(state, root, "wave2", lambda report: report["payload"]["pain_ranking"][0].update({field: value}))
    state["results"]["wave2"]["pain_ranking"][0][field] = value
    response = client.get(url(state))
    assert response.status_code == 400 and "计数" in response.json()["detail"]


@pytest.mark.parametrize("wave", [0, 3, "bad", "1.5"])
def test_invalid_wave_query_is_rejected(registered, wave):
    client, state, _, _ = registered
    assert client.get(url(state, wave)).status_code == 422


def test_unknown_run_returns_not_found(registered):
    client, _, _, _ = registered
    assert client.get(f"/api/v1/research/runs/{uuid.uuid4()}/voc").status_code == 404


def publish_evidence_v2(state, root, *, include_ecommerce=False, pending_review=False):
    """Publish a real new-method snapshot into the isolated fixture only."""
    path = root / "analysis_input_w2.json"
    previous = json.loads(path.read_text("utf-8"))
    bundle = previous["bundle"]
    if not include_ecommerce:
        bundle["comments"] = [row for row in bundle["comments"] if row["platform"] != "京东"]
    else:
        commerce = next(row for row in bundle["comments"] if row["platform"] == "京东")
        accepted = {"dimension": "功能实用", "desired_outcome": "电商评价不计入社媒需求主题",
                    "kind": "explicit", "evidence_quote": commerce["text"]}
        commerce.update(consumer_expectations=[accepted], consumer_expectation_audit=[{
            "desired_outcome": accepted["desired_outcome"], "evidence_quote": accepted["evidence_quote"],
            "audit_decision": "confirmed_expectation"}], consumer_expectation_audit_status="completed")
    # Two pain mentions in the same native parent must remain one content hit.
    bundle["comments"][1]["pain_points"] = ["积灰", "挂扣不牢"]
    bundle["comments"][1].update(text="这个毛绒玩偶容易积灰，挂扣也掉了", original_text="这个毛绒玩偶容易积灰，挂扣也掉了",
                                  context_quote="这个毛绒玩偶容易积灰，挂扣也掉了")
    bundle["comments"][2].update(product_id="video-2", source_url="https://example.test/video-2")
    if pending_review:
        bundle["comments"][2].update(text="这个结构让我困扰", original_text="这个结构让我困扰",
            context_quote="这个结构让我困扰", pain_points=["结构困扰"])
    bundle["videos"].append({**bundle["videos"][0], "id": "video-2", "evidence_id": "video:e2",
                              "source_url": "https://example.test/video-2"})
    bundle["comments"] = [reviewed_row(row) for row in bundle["comments"]]
    snapshot = input_snapshot(bundle, previous["brief"], 2, state["selected"])
    path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    def clean(report):
        report["payload"]["rows"] = copy.deepcopy(bundle["comments"])
        report["rows"] = copy.deepcopy(bundle["comments"])
    rewrite_report(state, root, "cleaning", clean)
    result = analyze_wave2(bundle, snapshot["brief"], state["selected"], use_llm=False, evidence_only=True)
    result.update(logic_version="evidence_v2.0", analysis_provider={"id": "evidence_v2",
                  "input_snapshot_id": snapshot["input_snapshot_id"]})
    rewrite_report(state, root, "wave2", lambda report: report.update(payload=copy.deepcopy(result)))
    state["results"]["wave2"] = copy.deepcopy(result)
    return result


def test_pending_review_records_are_disclosed_and_excluded_from_run_voc_ratios(registered):
    client, state, root, _ = registered
    result = publish_evidence_v2(state, root, pending_review=True)
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    voc, source = response.json()["voc"], response.json()["data_source"]
    assert voc["review_count"] == 2 and voc["parent_content_count"] == 1
    assert all(pain["ratio"] == 1 for pain in voc["core_pain_points"])
    assert source["excluded_counts"]["pain_semantic_pending_review"] == 1
    assert source["pain_semantic_review"]["pending_claim_count"] == 1
    assert voc["pain_semantic_review"]["status"] == "needs_review"
    assert result["comment_scope_audit"]["eligible_comment_count"] == 2


def test_historical_snapshot_is_explicitly_unreviewed_and_remains_unchanged(registered):
    client, state, root, _ = registered
    before = {str(path): digest(path.read_bytes()) for path in root.rglob("*") if path.is_file()}
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["data_source"]["pain_semantic_review"]["status"] == "legacy_unreviewed"
    assert payload["voc"]["pain_semantic_review"]["validation_scope"] == "historical_snapshot_not_reaudited"
    assert before == {str(path): digest(path.read_bytes()) for path in root.rglob("*") if path.is_file()}


def test_evidence_v2_counts_parent_content_and_preserves_comment_evidence(registered):
    client, state, root, _ = registered
    publish_evidence_v2(state, root)
    before = {str(path): digest(path.read_bytes()) for path in root.rglob("*") if path.is_file()}
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    voc, source = response.json()["voc"], response.json()["data_source"]
    pain = next(row for row in voc["core_pain_points"] if row["pain"] == "积灰")
    assert (pain["count"], pain["denominator"], pain["ratio"]) == (1, 2, .5)
    assert (pain["comment_count"], pain["comment_denominator"]) == (2, 3)
    assert len(pain["reviews"]) == 2 and len(pain["parent_content_ids"]) == 1
    assert pain["score"] is None and pain["rank"] is None
    assert voc["review_count"] == 3 and voc["parent_content_count"] == 2
    assert voc["statistical_unit"] == source["statistical_unit"] == "parent_content"
    assert source["logic_version"] == "evidence_v2.0"
    assert voc["signal_validation"]["predictive_backtest_completed"] is False
    assert "权重仍待验证" in voc["denominator_note"]
    assert before == {str(path): digest(path.read_bytes()) for path in root.rglob("*") if path.is_file()}


def test_unscored_evidence_v2_allows_a_withheld_descriptive_share(registered):
    client, state, root, _ = registered
    result = publish_evidence_v2(state, root)
    assert result["pain_scoring_status"] == "not_scored_unvalidated_weights"
    rewrite_report(state, root, "wave2", lambda report: report["payload"]["pain_ranking"][0].update(share=None))
    state["results"]["wave2"]["pain_ranking"][0]["share"] = None
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    pain = next(row for row in response.json()["voc"]["core_pain_points"] if row["pain"] == "积灰")
    assert pain["ratio"] == .5
    assert pain["score"] is None and pain["rank"] is None


def test_evidence_v2_explicit_ecommerce_comments_keep_whole_analysis_denominator(registered):
    client, state, root, _ = registered
    result = publish_evidence_v2(state, root, include_ecommerce=True)
    response = client.get(url(state))
    assert response.status_code == 200, response.text
    voc, source = response.json()["voc"], response.json()["data_source"]
    assert source["projection_scope"] == voc["projection_scope"] == "all_eligible_comments"
    assert voc["review_count"] == result["comment_scope_audit"]["eligible_comment_count"] == 4
    assert voc["parent_content_count"] == 3
    assert any(row["platform"] == "jd" for row in voc["typical_quotes"])
    assert {pain["denominator"] for pain in voc["core_pain_points"]} == {3}
    assert {pain["pain"] for pain in voc["core_pain_points"]} == {"积灰", "挂扣不牢", "价格"}
    requirement = next(row for row in voc["core_requirements"] if row["category"] == "功能实用")
    assert voc["review_count"] == 4 and requirement["count"] == 1
    assert requirement["denominator"] == voc["requirements_denominator"]["count"] == 3
    assert requirement["evidence_ids"] == ["comment:dust"]
    assert "不含电商评论" in voc["requirements_denominator_note"]


@pytest.mark.parametrize("field,value", [("content_count", 2), ("content_denominator", 8),
    ("comment_count", 99), ("share", .9), ("parent_content_ids", ["bilibili|invented"]),
    ("evidence_ids", ["comment:other"]), ("score", 72), ("rank", 1)])
def test_evidence_v2_damaged_registered_statistics_are_rejected(registered, field, value):
    client, state, root, _ = registered
    publish_evidence_v2(state, root)
    rewrite_report(state, root, "wave2", lambda report: report["payload"]["pain_ranking"][0].update({field: value}))
    state["results"]["wave2"]["pain_ranking"][0][field] = value
    response = client.get(url(state))
    assert response.status_code == 400 and "父内容计数" in response.json()["detail"]


def test_evidence_v2_damaged_eligible_scope_audit_is_rejected(registered):
    client, state, root, _ = registered
    publish_evidence_v2(state, root)
    rewrite_report(state, root, "wave2", lambda report: report["payload"]["comment_scope_audit"].update(eligible_evidence_ids=[]))
    state["results"]["wave2"]["comment_scope_audit"]["eligible_evidence_ids"] = []
    response = client.get(url(state))
    assert response.status_code == 400 and "合格评论范围" in response.json()["detail"]


def test_synthetic_fixture_source_is_separate_from_real_social_platforms():
    from mvp.pipeline.run_voc import _source

    row = {"synthetic": True, "platform": "synthetic_fixture", "source_url": "synthetic://demo/SYN-C-1",
           "source_id": "fixture-comments", "original_text_basis": "synthetic_authored_demo_text"}
    bundle = {"sources": [{"source_id": "fixture-comments", "platform": "synthetic_fixture",
                           "source_url": "synthetic://demo/comments.json", "synthetic": True}]}
    assert _source(row, bundle) is None
    assert _source(row, bundle, allow_synthetic=True) == "synthetic_fixture"
    assert _source({**row, "source_url": "https://example.test/comment/1"}, bundle,
                   allow_synthetic=True) is None
    assert _source({**row, "synthetic": False}, bundle, allow_synthetic=True) is None
