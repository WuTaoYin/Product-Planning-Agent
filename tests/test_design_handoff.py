"""Design handoff tests use isolated files; no model, network or live database."""
import copy
import hashlib
import json
import uuid

import pytest

from mvp.pipeline import design_handoff as handoff


def state():
    return {"id": str(uuid.uuid4()), "project_id": 7, "category": "全国博物馆文物文创",
            "selected": "帆布包", "synthetic": False, "status": "completed_with_gaps",
            "stages": [{"key": key, "status": "completed"} for key in
                       ("wave1", "wave2", "cleaning", "industrial_wave2")],
            "results": {}, "artifacts": [], "inputs": [], "events": []}


def direction():
    return {"culture_ip": "几何图案", "product": "旅行收纳袋", "style": "现代简约"}


def test_pure_projection_preserves_research_and_distinguishes_direction_from_evidence():
    current = state()
    current["design_direction"] = direction()
    current["results"] = {"wave1": {"ranking": [{"category": "帆布包", "score": 13}]},
                          "wave2": {"selected": "帆布包", "pain_ranking": [{"pain": "挂扣易断", "count": 2,
                          "evidence_ids": ["comment-1"], "representative_comments": [{"text": "挂扣断了", "evidence_id": "comment-1"}]}]},
                          "industrial_wave2": {"rows": [{"need": "挂扣耐用", "technical_requirement": "对比连接结构",
                          "evidence_ids": ["comment-1"]}], "source_register": [{"id": "public-method", "title": "公开方法"}]}}
    before = copy.deepcopy(current)
    result = handoff.build_design_brief(current)
    assert current == before
    assert result["direction"]["origin"] == "user_proposed"
    assert result["direction"]["product"] == "旅行收纳袋"
    assert result["research_selected"] == "帆布包"
    assert result["conflicts"][0]["type"] == "selected_product_differs"
    assert result["evidence_mapping"][0]["evidence_ids"] == ["comment-1"]
    assert result["evidence_mapping"][0]["verification_status"] == "pending"
    assert result["prototype"] is None
    assert [step["id"] for group in result["workflow"] for step in group["steps"]] == [
        "1.1", "1.2", "1.3", "2.1", "2.2", "2.3", "2.4", "2.5", "2.6", "3.1", "3.2", "3.3", "3.4", "4"]
    assert all(step["status"] == "pending" for group in result["workflow"][1:] for step in group["steps"])
    assert result["workflow"][0]["steps"][2]["status"] == "pending"


def test_available_materials_do_not_claim_missing_and_empty_cleaning_is_zero():
    current = state()
    current["results"] = {"wave1": {"ranking": [{"category": "帆布包"}]},
                          "cleaning": {"summary": {"retained_count": 0}, "rows": []}}
    result = handoff.build_design_brief(current)
    materials = {item["source_stage"]: item for item in result["research_inputs"]}
    assert materials["wave1"]["status"] == "available"
    assert materials["wave1"]["gap"] == ""
    assert materials["wave1"]["usage_note"]
    assert materials["cleaning"]["observations"]["retained_count"] == 0
    assert materials["cleaning"]["status"] == "available" and materials["cleaning"]["gap"] == ""
    assert materials["wave2"]["status"] == "missing" and materials["wave2"]["gap"]


def test_missing_evidence_does_not_manufacture_support_and_needs_direction():
    current = state()
    result = handoff.build_design_brief(current)
    assert result["availability"] == "waiting_research"
    assert result["evidence_mapping"] == []
    assert all(item["status"] == "missing" for item in result["research_inputs"])
    assert result["direction"]["status"] == "needs_direction"
    assert result["direction"]["culture_ip"] == ""
    assert result["prototype"] is None and result["image_prompt"] == ""


def test_pending_wave_cannot_republish_old_nested_planning_results():
    current = state()
    current["stages"] += [{"key": "planning", "status": "completed"}]
    next(item for item in current["stages"] if item["key"] == "wave2")["status"] = "running"
    current["results"] = {"wave1": {"ranking": []}, "wave2": {"pain_ranking": [{"pain": "STALE_PAIN_SHOULD_BE_HIDDEN"}]},
                          "planning": {"wave2": {"pain_ranking": [{"pain": "STALE_PAIN_SHOULD_BE_HIDDEN"}]}}}
    result = handoff.build_design_brief(current)
    assert result["availability"] == "partial"
    assert result["evidence_mapping"] == []
    assert "STALE_PAIN_SHOULD_BE_HIDDEN" not in json.dumps(result, ensure_ascii=False)
    current["agent_dispatch"] = {"status": "unknown"}
    result = handoff.build_design_brief(current)
    assert result["availability"] == "requires_reconciliation"
    assert result["evidence_mapping"] == []


@pytest.fixture
def registered(tmp_path, monkeypatch):
    current = state()
    current["stages"] = [{"key": key, "status": "completed"} for key in ("wave1", "wave2")]
    root = tmp_path / current["id"]
    (root / "history").mkdir(parents=True)
    (root / "artifacts").mkdir()
    def report(stage, payload):
        snapshot_id = uuid.uuid4().hex
        payload = {"run_id": current["id"], "project_id": current["project_id"], **copy.deepcopy(payload)}
        snapshot = {"stage": stage, "snapshot_id": snapshot_id, "payload": payload, "rows": None}
        (root / "history" / f"{stage}_{snapshot_id}.json").write_text(json.dumps(snapshot), encoding="utf-8")
        path = root / "artifacts" / f"{stage}.json"
        path.write_text(json.dumps({"stage": stage, "payload": payload, "rows": None}), encoding="utf-8")
        current["artifacts"].append({"id": stage + "-json", "stage": stage, "snapshot_id": snapshot_id,
             "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "media_type": "application/json"})
        current["results"][stage] = {key: value for key, value in payload.items() if key not in {"run_id", "project_id"}}
        return path
    report("wave1", {"ranking": []})
    report("wave2", {"selected": current["selected"], "pain_ranking": [{"pain": "褪色", "evidence_ids": ["comment-2"]}]})
    monkeypatch.setattr(handoff.store, "get", lambda _: copy.deepcopy(current))
    monkeypatch.setattr(handoff.store, "root_dir", lambda: tmp_path)
    monkeypatch.setattr(handoff.store, "run_dir", lambda _: pytest.fail("GET must not create run directories"))
    def mutate(_, callback):
        callback(current)
        return copy.deepcopy(current)
    monkeypatch.setattr(handoff.store, "mutate", mutate)
    return current, root, report


def test_get_uses_registered_snapshots_without_writes(registered):
    current, root, _ = registered
    before = copy.deepcopy(current)
    files = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    result = handoff.get_design_brief(current["id"])
    assert result["availability"] == "available"
    assert len(result["source_register"]) == 2
    assert result["evidence_mapping"][0]["evidence_ids"] == ["comment-2"]
    assert current == before
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == files


@pytest.mark.parametrize("damage", ["hash", "identity", "selected", "snapshot"])
def test_get_rejects_corrupt_or_wrong_identity(registered, damage):
    current, root, _ = registered
    artifact = next(row for row in current["artifacts"] if row["stage"] == "wave2")
    path = root / "artifacts" / "wave2.json"
    if damage == "hash":
        path.write_text("{}", encoding="utf-8")
    elif damage == "selected":
        current["selected"] = "书签"
    else:
        original = json.loads(path.read_text("utf-8"))
        history_path = root / "history" / f"wave2_{artifact['snapshot_id']}.json"
        history = json.loads(history_path.read_text("utf-8"))
        if damage == "identity":
            original["payload"]["run_id"] = history["payload"]["run_id"] = str(uuid.uuid4())
        else:
            history["snapshot_id"] = uuid.uuid4().hex
        path.write_text(json.dumps(original), encoding="utf-8")
        history_path.write_text(json.dumps(history), encoding="utf-8")
        artifact["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        handoff.get_design_brief(current["id"])


def test_get_missing_registered_wave_uses_no_unpublished_results(registered):
    current, _, _ = registered
    current["artifacts"] = [row for row in current["artifacts"] if row["stage"] != "wave2"]
    result = handoff.get_design_brief(current["id"])
    assert result["availability"] == "partial"
    assert result["evidence_mapping"] == []


def test_save_preserves_raw_user_input_and_never_changes_research(registered):
    current, root, _ = registered
    protected = {key: copy.deepcopy(current[key]) for key in ("selected", "results", "stages", "artifacts", "status")}
    proposed = {**direction(), "notes": "  拉链须易于开合  ", "original_text": "  我要旅行收纳袋  "}
    result = handoff.save_design_direction(current["id"], proposed)
    assert {key: current[key] for key in protected} == protected
    assert result["direction"]["notes"] == "拉链须易于开合"
    footprint = current["inputs"][-1]
    assert footprint["kind"] == "design_direction"
    path = root / "inputs" / "design_direction" / f"{footprint['id']}.json"
    record = json.loads(path.read_text("utf-8"))
    assert record["original_input"] == proposed
    assert record["research_results_changed"] is False
    assert hashlib.sha256(path.read_bytes()).hexdigest() == footprint["sha256"]
    assert result["input_footprints"][-1]["id"] == footprint["id"]
    with pytest.raises(ValueError):
        handoff.save_design_direction(current["id"], {**proposed, "selected": "偷偷改选品"})
