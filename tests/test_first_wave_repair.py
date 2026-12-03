"""Offline first-wave repair never touches a real run or starts an executor."""
import copy
import hashlib
import json
from pathlib import Path
import uuid

import pytest

from mvp.pipeline import first_wave_repair as repair


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class MemoryStore:
    def __init__(self, root, state):
        self.root, self.state = root, copy.deepcopy(state)
        self.before_mutate = None
        self.mutation_count = 0
        self.owner_status = "dead"
        self.owner_checks = []

    def get(self, run_id):
        assert run_id == self.state["id"]
        return copy.deepcopy(self.state)

    def run_dir(self, run_id):
        assert run_id == self.state["id"]
        return self.root

    def execution_owner_status(self, owner):
        self.owner_checks.append(copy.deepcopy(owner))
        return self.owner_status

    def utcnow(self):
        return "2026-11-10T10:00:00+00:00"

    def event(self, state, message, **details):
        state["events"].append({"message": message, **details})

    def mutate(self, run_id, change):
        assert run_id == self.state["id"]
        if self.before_mutate:
            self.before_mutate(self.state)
        candidate = copy.deepcopy(self.state)
        change(candidate)
        self.state = candidate
        self.mutation_count += 1
        return copy.deepcopy(candidate)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    root = tmp_path / str(uuid.uuid4())
    root.mkdir()
    (root / "artifacts").mkdir()
    (root / "history").mkdir()
    survey = tmp_path / "frozen_questionnaire.xlsx"
    survey.write_bytes(b"original questionnaire bytes")
    for name in repair.PRESERVED_NAMES:
        (root / name).write_text(json.dumps({"name": name, "rows": []}), encoding="utf-8")
    for name in ("industrial_w1.json", "analysis_input_w1.json"):
        (root / name).write_text(json.dumps({"previous": name}), encoding="utf-8")
    stages = sorted(repair.REQUIRED_COMPLETED | repair.REOPENED_STAGES | {"expectations_wave1"})
    state = {"id": root.name, "project_id": 123, "category": "文物文创", "mode": "existing",
        "synthetic": False, "status": "waiting_product_confirmation", "selected": None,
        "selection_decision": None, "decision": None,
        "settings": {"selection_mode": "manual", "analysis_provider": "evidence_v2", "weights": {"a": 1}},
        "category_scope": {"status": "confirmed", "description": "全国博物馆及文物衍生品"},
        "execution_owner": {"state": "released", "pid": 987654321, "instance_id": "exited-test-worker"},
        "agent_dispatch": {"status": "submitted", "effect": {"phase": "applied"}},
        "survey_path": str(survey), "inputs": [{"id": "fixed-source", "sha256": "f" * 64}],
        "results": {key: {"original_result": key} for key in stages},
        "stages": [{"key": key, "status": "completed", "title": key,
                    "started_at": "before", "finished_at": "after"} for key in stages] + [
                        {"key": "selection", "status": "waiting", "message": "请用户选品"},
                        {"key": "collection_wave2", "status": "pending"}],
        "artifacts": [], "events": [{"message": "old event"}],
        "waiting_reason": "请先人工选品", "sample_import": {"manifest_sha256": "c" * 64},
        "cleaning_progress": {"wave1": {"semantic_completed_count": 42}},
        "expectation_progress": {"wave1": {"completed_count": 3}},
        "analysis_repair_history": [{"id": "unrelated-existing-analysis-repair"}],
        "first_wave_repair_history": [{"id": "earlier-first-wave-repair"}]}
    state["results"]["products_cleaning_wave1"] = {"semantic_status": "completed", "input_count": 2}
    (root / "products_cleaning_w1.json").write_text(
        json.dumps({"summary": state["results"]["products_cleaning_wave1"], "rows": []}), "utf-8")
    for key in [*sorted(repair.REOPENED_STAGES), "evidence_wave1", "survey", "products_cleaning_wave1"]:
        path = root / "artifacts" / f"{key}.docx"
        path.write_bytes((key + " original report").encode())
        snapshot_id = uuid.uuid4().hex
        payload = {"summary": state["results"][key]} if key == "products_cleaning_wave1" else state["results"][key]
        (root / "history" / f"{key}_{snapshot_id}.json").write_text(
            json.dumps({"snapshot_id": snapshot_id, "stage": key, "payload": payload}), "utf-8")
        state["artifacts"].append({"id": key, "stage": key, "path": str(path),
                                   "sha256": digest(path), "snapshot_id": snapshot_id})
    backend = MemoryStore(root, state)
    monkeypatch.setattr(repair, "store", backend)
    return backend


def prepare(backend):
    return repair.prepare_first_wave_repair(backend.state["id"], "修复工业对照未应用父内容审核门槛")


def test_success_preserves_inputs_evidence_manual_gate_and_all_other_state(isolated):
    backend = isolated
    before = copy.deepcopy(backend.state)
    paths = [p for p in backend.root.rglob("*") if p.is_file()] + [Path(before["survey_path"])]
    old_hashes = {str(p): digest(p) for p in paths}
    result = prepare(backend)
    assert result["status"] == "interrupted"
    for key in before.keys() - {"status", "results", "artifacts", "stages", "events", "first_wave_repair_history"}:
        assert result[key] == before[key]
    assert result["results"] == {key: value for key, value in before["results"].items()
                                 if key not in repair.REOPENED_STAGES}
    assert result["artifacts"] == [a for a in before["artifacts"] if a["stage"] not in repair.REOPENED_STAGES]
    for old, new in zip(before["stages"], result["stages"], strict=True):
        if old["key"] in repair.REOPENED_STAGES:
            assert new["status"] == "pending" and new["started_at"] is None and new["finished_at"] is None
        else:
            assert new == old
    assert {str(p): digest(p) for p in paths} == old_hashes
    assert len(backend.owner_checks) == 2 and backend.mutation_count == 1
    assert result["analysis_repair_history"] == before["analysis_repair_history"]
    assert result["first_wave_repair_history"][:-1] == before["first_wave_repair_history"]
    audit = result["first_wave_repair_history"][-1]
    assert digest(audit["baseline_path"]) == audit["baseline_sha256"]
    baseline = json.loads(Path(audit["baseline_path"]).read_text("utf-8"))
    assert baseline["run"] == before
    assert {p["kind"] for p in audit["preserved_files"]} == {
        "collection", "comment_cleaning", "product_cleaning", "questionnaire",
        "product_cleaning_report", "product_cleaning_report_snapshot"}
    assert {p["path"] for p in audit["cleaning_files"]} == {
        str(backend.root / "cleaning_w1.json"), str(backend.root / "products_cleaning_w1.json")}
    assert len(audit["affected_files"]) == 8  # Two current files, three artifacts and three snapshots.
    for item in audit["affected_files"]:
        assert digest(item["path"]) == item["sha256"] == digest(item["archived_path"])
        assert Path(item["archived_path"]).is_relative_to(Path(audit["baseline_path"]).parent)


@pytest.mark.parametrize("status", ["created", "running", "interrupted", "failed", "completed",
                                     "completed_with_gaps", "cancelled", "waiting_sources"])
def test_only_natural_first_wave_pause_is_eligible(isolated, status):
    isolated.state["status"] = status
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError):
        prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0


@pytest.mark.parametrize("field,value", [("selected", "帆布包"), ("selected", ""),
    ("decision", {"selected": "帆布包"}), ("decision", {}),
    ("selection_decision", {"selected": "帆布包"}), ("selection_decision", {})])
def test_any_nonnull_selection_record_is_rejected(isolated, field, value):
    isolated.state[field] = value
    with pytest.raises(ValueError, match="选品或选品决定"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("mode", [None, "delegated", "automatic"])
def test_manual_selection_mode_is_explicit(isolated, mode):
    isolated.state["settings"]["selection_mode"] = mode
    with pytest.raises(ValueError, match="manual"):
        prepare(isolated)
    assert isolated.mutation_count == 0


def test_scope_must_already_be_confirmed(isolated):
    isolated.state["category_scope"]["status"] = "pending"
    with pytest.raises(ValueError, match="研究范围"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("dispatch", [{"status": "pending"}, {"status": "queued"},
    {"status": "running"}, {"status": "unknown"}, {"status": "submitted", "requires_reconciliation": True},
    {"status": "failed", "effect": {"phase": "applying"}},
    {"status": "submitted", "effect": {"phase": "unknown"}}])
def test_active_or_uncertain_dsh_is_rejected(isolated, dispatch):
    isolated.state["agent_dispatch"] = dispatch
    with pytest.raises(ValueError, match="内部调度"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("owner", [None, {}, {"state": "running"}, {"state": "dead_recovered"}])
def test_owner_must_be_explicitly_released(isolated, owner):
    isolated.state["execution_owner"] = owner
    with pytest.raises(ValueError, match="已释放"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("liveness", ["alive", "unknown", "remote"])
def test_released_owner_process_must_be_confirmed_dead(isolated, liveness):
    isolated.owner_status = liveness
    with pytest.raises(ValueError, match="进程已确认退出"):
        prepare(isolated)
    assert isolated.mutation_count == 0 and len(isolated.owner_checks) == 1


def test_any_running_stage_is_rejected(isolated):
    isolated.state["stages"].append({"key": "unrelated", "status": "running"})
    with pytest.raises(ValueError, match="仍有节点"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("key", sorted(repair.REQUIRED_COMPLETED - {"products_cleaning_wave1"}))
@pytest.mark.parametrize("change", ["pending", "missing", "duplicate"])
def test_completed_support_nodes_are_required_and_unique(isolated, key, change):
    stage = next(s for s in isolated.state["stages"] if s["key"] == key)
    if change == "missing":
        isolated.state["stages"].remove(stage)
    elif change == "duplicate":
        isolated.state["stages"].append(copy.deepcopy(stage))
    else:
        stage["status"] = change
    with pytest.raises(ValueError, match="节点"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("name", sorted(repair.PRESERVED_NAMES))
def test_original_collection_and_cleaning_files_are_mandatory(isolated, name):
    (isolated.root / name).unlink()
    with pytest.raises(ValueError, match="原文件缺失"):
        prepare(isolated)
    assert isolated.mutation_count == 0


@pytest.mark.parametrize("damage", ["bytes", "sha_missing", "outside", "snapshot_missing", "snapshot_id"])
def test_affected_report_integrity_is_checked_before_publish(isolated, damage, tmp_path):
    artifact = next(a for a in isolated.state["artifacts"] if a["stage"] == "wave1")
    if damage == "bytes":
        Path(artifact["path"]).write_bytes(b"tampered")
    elif damage == "sha_missing":
        artifact.pop("sha256")
    elif damage == "outside":
        path = tmp_path / "outside-report.docx"
        path.write_bytes(b"outside")
        artifact.update(path=str(path), sha256=digest(path))
    elif damage == "snapshot_missing":
        (isolated.root / "history" / f"wave1_{artifact['snapshot_id']}.json").unlink()
    else:
        artifact["snapshot_id"] = "../outside"
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError):
        prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0


@pytest.mark.parametrize("race", ["owner_alive", "owner_running", "dispatch", "selected", "decision",
    "scope", "stage_running", "support_pending", "settings", "input", "survey", "results",
    "registry", "event", "existing_history", "status", "manifest"])
def test_full_state_and_worker_authorization_are_rechecked_inside_mutation(isolated, race):
    def race_change(state):
        if race == "owner_alive": isolated.owner_status = "alive"
        elif race == "owner_running": state["execution_owner"]["state"] = "running"
        elif race == "dispatch": state["agent_dispatch"]["status"] = "queued"
        elif race == "selected": state["selected"] = "用户刚选的产品"
        elif race == "decision": state["decision"] = {"selected": "用户刚选的产品"}
        elif race == "scope": state["category_scope"]["description"] = "new scope"
        elif race == "stage_running": state["stages"][-1]["status"] = "running"
        elif race == "support_pending": next(s for s in state["stages"] if s["key"] == "survey")["status"] = "pending"
        elif race == "settings": state["settings"]["weights"]["a"] = 2
        elif race == "input": state["inputs"].append({"id": "new"})
        elif race == "survey": state["survey_path"] += ".new"
        elif race == "results": state["results"]["evidence_wave1"] = {"changed": True}
        elif race == "registry": state["artifacts"][0]["id"] = "changed"
        elif race == "event": state["events"].append({"message": "another operation"})
        elif race == "existing_history": state["analysis_repair_history"].append({"id": "other"})
        elif race == "status": state["status"] = "running"
        else: state["sample_import"]["manifest_sha256"] = "a" * 64
    isolated.before_mutate = race_change
    with pytest.raises(ValueError):
        prepare(isolated)
    assert isolated.mutation_count == 0
    assert isolated.state["first_wave_repair_history"] == [{"id": "earlier-first-wave-repair"}]
    assert "wave1" in isolated.state["results"]


@pytest.mark.parametrize("race", ["collection", "comment_cleaning", "product_cleaning", "questionnaire",
    "current_file", "artifact", "snapshot", "new_optional_file", "archive", "baseline"])
def test_source_sha_and_archive_sha_are_rechecked_at_publish(isolated, race):
    before = copy.deepcopy(isolated.state)
    def race_change(state):
        paths = {"collection": isolated.root / "bundle_w1.json", "comment_cleaning": isolated.root / "cleaning_w1.json",
            "product_cleaning": isolated.root / "products_cleaning_w1.json", "questionnaire": Path(state["survey_path"]),
            "current_file": isolated.root / "industrial_w1.json", "artifact": Path(state["artifacts"][0]["path"])}
        if race == "snapshot":
            artifact = state["artifacts"][0]
            target = isolated.root / "history" / f"{artifact['stage']}_{artifact['snapshot_id']}.json"
        elif race == "new_optional_file": target = isolated.root / "external_result_w1.json"
        elif race == "archive": target = next((isolated.root / "history").glob("first_wave_repair_*/files/artifacts/*"))
        elif race == "baseline": target = next((isolated.root / "history").glob("first_wave_repair_*/baseline.json"))
        else: target = paths[race]
        target.write_bytes(b"changed during backup")
    isolated.before_mutate = race_change
    with pytest.raises(ValueError, match="变化|完整性"):
        prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0


def test_archives_use_unique_directories_and_never_overwrite_previous_attempt(isolated):
    original = copy.deepcopy(isolated.state)
    first = prepare(isolated)["first_wave_repair_history"][-1]
    first_bytes = Path(first["baseline_path"]).read_bytes()
    isolated.state = original
    isolated.state["first_wave_repair_history"].append(first)
    second = prepare(isolated)["first_wave_repair_history"][-1]
    assert first["id"] != second["id"] and first["baseline_path"] != second["baseline_path"]
    assert Path(first["baseline_path"]).read_bytes() == first_bytes


@pytest.mark.parametrize("reason", [None, "", " ", "短", "x" * 1501])
def test_concrete_reason_is_required_without_touching_registry(isolated, reason):
    with pytest.raises(ValueError, match="技术原因"):
        repair.prepare_first_wave_repair(isolated.state["id"], reason)
    assert isolated.mutation_count == 0 and isolated.owner_checks == []


def test_product_cleaning_production_auxiliary_report_does_not_need_a_workflow_node(isolated):
    isolated.state["stages"] = [s for s in isolated.state["stages"] if s["key"] != "products_cleaning_wave1"]
    before = copy.deepcopy(isolated.state)
    result = prepare(isolated)
    assert result["results"]["products_cleaning_wave1"] == before["results"]["products_cleaning_wave1"]
    assert not any(s["key"] == "products_cleaning_wave1" for s in result["stages"])


@pytest.mark.parametrize("damage", ["node_pending", "node_duplicate", "result_partial", "file_summary",
    "no_report", "report_bytes", "snapshot_missing", "snapshot_payload", "snapshot_id"])
def test_auxiliary_product_cleaning_requires_complete_bound_evidence(isolated, damage):
    key = "products_cleaning_wave1"
    artifact = next(a for a in isolated.state["artifacts"] if a["stage"] == key)
    if damage == "node_pending": next(s for s in isolated.state["stages"] if s["key"] == key)["status"] = "pending"
    elif damage == "node_duplicate": isolated.state["stages"].append({"key": key, "status": "completed"})
    elif damage == "result_partial": isolated.state["results"][key]["semantic_status"] = "partial"
    elif damage == "file_summary": (isolated.root / "products_cleaning_w1.json").write_text('{"summary":{}}', "utf-8")
    elif damage == "no_report": isolated.state["artifacts"].remove(artifact)
    elif damage == "report_bytes": Path(artifact["path"]).write_bytes(b"modified auxiliary report")
    elif damage == "snapshot_id": artifact["snapshot_id"] = None
    else:
        path = isolated.root / "history" / f"{key}_{artifact['snapshot_id']}.json"
        if damage == "snapshot_missing": path.unlink()
        else:
            data = json.loads(path.read_text("utf-8"))
            data["payload"]["summary"]["semantic_status"] = "partial"
            path.write_text(json.dumps(data), "utf-8")
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError): prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0


@pytest.fixture
def failed_scoring(isolated):
    isolated.state.update(status="failed", error="ImportError: _count_number")
    for stage in isolated.state["stages"]:
        if stage["key"] == "scoring_wave1": stage["status"] = "failed"
        elif stage["key"] == "wave1": stage["status"] = "running"
        elif stage["key"] == "selection": stage["status"] = "pending"
    return isolated


@pytest.mark.parametrize("parent_status", ["running", "failed"])
def test_dead_worker_derived_failure_is_archived_without_faking_a_pause(failed_scoring, parent_status):
    backend = failed_scoring
    next(s for s in backend.state["stages"] if s["key"] == "wave1")["status"] = parent_status
    before = copy.deepcopy(backend.state)
    result = prepare(backend)
    assert result["status"] == "interrupted" and result["error"] == before["error"]
    assert result["selected"] is None and result["decision"] is None and result["selection_decision"] is None
    assert next(s for s in result["stages"] if s["key"] == "selection") == next(
        s for s in before["stages"] if s["key"] == "selection")
    for key in repair.REQUIRED_COMPLETED - {"wave1"}:
        assert result["results"][key] == before["results"][key]
    audit = result["first_wave_repair_history"][-1]
    assert audit["previous_status"] == "failed"
    assert json.loads(Path(audit["baseline_path"]).read_text("utf-8"))["run"] == before
    assert len(backend.owner_checks) == 2


@pytest.mark.parametrize("key,status", [("industrial_wave1", "failed"), ("industrial_wave1", "running"),
    ("scoring_wave1", "completed"), ("scoring_wave1", "running"), ("wave1", "pending"),
    ("wave1", "completed"), ("collection_wave2", "running"), ("cleaning_wave1", "failed")])
def test_failure_repair_does_not_whitelist_other_failure_or_running_shapes(failed_scoring, key, status):
    next(s for s in failed_scoring.state["stages"] if s["key"] == key)["status"] = status
    before = copy.deepcopy(failed_scoring.state)
    with pytest.raises(ValueError): prepare(failed_scoring)
    assert failed_scoring.state == before and failed_scoring.mutation_count == 0


@pytest.mark.parametrize("liveness", ["alive", "unknown", "remote"])
def test_hanging_parent_does_not_waive_worker_death(failed_scoring, liveness):
    failed_scoring.owner_status = liveness
    with pytest.raises(ValueError, match="进程已确认退出"): prepare(failed_scoring)
    assert failed_scoring.mutation_count == 0


def _link_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as error:
        pytest.skip("This host cannot create test symlinks: " + str(error))


@pytest.mark.parametrize("kind", ["collection", "artifact"])
def test_original_path_entry_cannot_retarget_while_old_resolved_file_stays_intact(isolated, kind):
    if kind == "collection": declared = isolated.root / "bundle_w1.json"
    else: declared = Path(next(a for a in isolated.state["artifacts"] if a["stage"] == "wave1")["path"])
    original = declared.with_name("actual_" + declared.name)
    declared.rename(original)
    _link_or_skip(declared, original)
    replacement = declared.with_name("replacement_" + declared.name)
    replacement.write_bytes(original.read_bytes())  # Equal bytes do not make a new entry the same identity.
    original_hash = digest(original)
    def race_change(state):
        declared.unlink()
        declared.symlink_to(replacement)
    isolated.before_mutate = race_change
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError, match="入口路径"): prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0
    assert digest(original) == original_hash


def test_history_cannot_route_archives_outside_the_run(isolated, tmp_path):
    history = isolated.root / "history"
    actual = isolated.root / "actual_history"
    history.rename(actual)
    outside = tmp_path / "outside_history"
    outside.mkdir()
    _link_or_skip(history, outside, directory=True)
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError, match="路径超出"): prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("kind", ["collection", "artifact"])
def test_entry_binding_recheck_is_independent_of_windows_symlink_privileges(isolated, monkeypatch, kind):
    declared = isolated.root / "bundle_w1.json" if kind == "collection" else Path(
        next(a for a in isolated.state["artifacts"] if a["stage"] == "wave1")["path"])
    original = declared.with_name("resolved_original_" + declared.name)
    replacement = declared.with_name("resolved_replacement_" + declared.name)
    original.write_bytes(declared.read_bytes())
    replacement.write_bytes(declared.read_bytes())
    actual_resolve = Path.resolve
    route = {"target": original}
    def controlled_resolve(path, *args, **kwargs):
        if path == declared:
            return actual_resolve(route["target"], *args, **kwargs)
        return actual_resolve(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", controlled_resolve)
    isolated.before_mutate = lambda state: route.update(target=replacement)
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError, match="入口路径"): prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0


def test_archive_path_containment_is_independent_of_windows_symlink_privileges(isolated, tmp_path, monkeypatch):
    outside = tmp_path / "outside_archive"
    outside.mkdir()
    actual_resolve = Path.resolve
    def controlled_resolve(path, *args, **kwargs):
        if path.name.startswith("first_wave_repair_") and path.parent == isolated.root / "history":
            return outside / path.name
        return actual_resolve(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", controlled_resolve)
    before = copy.deepcopy(isolated.state)
    with pytest.raises(ValueError, match="路径超出"): prepare(isolated)
    assert isolated.state == before and isolated.mutation_count == 0
    assert list(outside.iterdir()) == []
