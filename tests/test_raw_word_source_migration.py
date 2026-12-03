"""A source migration must prove every source-only Word field is unchanged."""
import copy
import json
from pathlib import Path
import uuid

import pytest

from test_raw_word_registration_repair import isolated, digest
from mvp.pipeline.raw_evidence_context import load_raw_evidence_context
from mvp.pipeline.reports import generate_report


def register(backend, stage, payload, rows, directory):
    sid = uuid.uuid4().hex
    (backend.root / "history" / f"{stage}_{sid}.json").write_text(json.dumps({
        "stage": stage, "snapshot_id": sid, "payload": payload, "rows": rows}, ensure_ascii=False), "utf-8")
    # Source creation follows the normal report contract. This fixture never
    # substitutes a current expected SHA for an already broken artifact.
    shadow = copy.deepcopy(backend.state)
    shadow["artifacts"] = [a for a in shadow["artifacts"] if a["stage"] != stage]
    context = load_raw_evidence_context(shadow, backend.root, stage, payload, rows)
    artifacts = generate_report(backend.root / "artifacts" / directory, stage, stage, payload,
                                rows=rows, raw_evidence_context=context, raw_word_cache={})
    for item in artifacts:
        item["snapshot_id"] = sid
    backend.state["artifacts"] = [a for a in backend.state["artifacts"] if a["stage"] != stage] + artifacts
    return context


@pytest.fixture
def migration(isolated):
    module, backend = isolated
    key = "expectations_wave1"
    payload = {"rows": [{"evidence_id": "comment-1", "desired_outcome": "更牢固"}]}
    backend.state["results"][key] = copy.deepcopy(payload)
    register(backend, key, payload, payload["rows"], "expectations_before_audit")
    old_source = next(source for artifact in backend.state["artifacts"] if artifact["stage"] == key
                      for source in artifact.get("raw_evidence_sources", []) if source["kind"] == "report_snapshot")
    old_snapshot = json.loads(Path(old_source["path"]).read_text("utf-8"))
    cleaning = copy.deepcopy(old_snapshot["payload"])
    for row in cleaning["rows"]:
        row["consumer_expectation_audit_status"] = "completed"
        row["consumer_expectation_audit"] = [{"decision": "machine only"}]
        row["consumer_expectations"] = []
    cleaning["summary"]["consumer_expectation_audit_status"] = "completed"
    backend.state["results"]["cleaning_wave1"] = copy.deepcopy(cleaning)
    register(backend, "cleaning_wave1", cleaning, cleaning["rows"], "cleaning_after_audit")
    (backend.root / "cleaning_w1.json").write_text(json.dumps(cleaning, ensure_ascii=False), "utf-8")
    return module, backend, old_source


def run(module, backend, *, enabled=True):
    return module.repair_raw_word_registration(backend.state["id"], ["expectations_wave1"],
        "修复原始Word来源登记在审计报告更新后的漂移", allow_source_rebinding=enabled)


def test_source_only_drift_is_a_valid_explicit_trigger_even_with_no_broken_word(migration):
    module, backend, old_source = migration
    before = copy.deepcopy(backend.state)
    files = [p for p in backend.root.rglob("*") if p.is_file()]
    hashes = {str(p): digest(p) for p in files}
    result = run(module, backend)
    audit = result["repair"]
    assert audit["bad_registrations"] == []
    assert audit["repair_triggers"] == [{"stage": "expectations_wave1", "bad_word_count": 0,
                                          "source_migration_count": 1}]
    migration = audit["reports"][0]["migrations"][0]
    assert migration["old_source"] == old_source
    assert migration["new_source"]["path"] != old_source["path"]
    assert migration["changed_machine_fields"]["_raw_evidence_processing.consumer_expectation_audit_status"] == 2
    assert len(migration["visible_projection_sha256"]) == 64
    for key in before.keys() - {"artifacts", "events", "raw_word_registration_repair_history"}:
        assert result["run"][key] == before[key]
    assert {str(p): digest(p) for p in files} == hashes
    assert [a for a in result["run"]["artifacts"] if a["media_type"] != module.WORD] == [
        a for a in before["artifacts"] if a["media_type"] != module.WORD]
    assert any(item["path"] == old_source["path"] for item in audit["archived_files"])
    assert backend.mutation_count == 1


def test_source_migration_requires_explicit_opt_in(migration):
    module, backend, _ = migration
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): run(module, backend, enabled=False)
    assert backend.state == before and backend.mutation_count == 0


def test_old_source_original_sha_must_still_match_before_migration(migration):
    module, backend, old_source = migration
    Path(old_source["path"]).write_bytes(b"tampered old history")
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError, match="SHA256"): run(module, backend)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize("field,value", [("original_text", "被改过的原文"), ("text", "另一段原文"),
    ("platform", "douyin"), ("published_at", "2020-01-01"), ("source_id", "another-source"),
    ("keep", False), ("source_url", "https://example.test/changed")])
def test_visible_source_or_cleaning_group_changes_are_not_machine_migrations(migration, field, value):
    module, backend, old_source = migration
    old_snapshot = json.loads(Path(old_source["path"]).read_text("utf-8"))
    old_snapshot["payload"]["rows"][0][field] = value
    old_snapshot["rows"][0][field] = value
    # Establish a different but correctly hash-bound historical source; the
    # migration must reject semantic inequality, not merely a bad file hash.
    Path(old_source["path"]).write_text(json.dumps(old_snapshot, ensure_ascii=False), "utf-8")
    old_source["sha256"] = digest(old_source["path"])
    for artifact in backend.state["artifacts"]:
        if artifact["stage"] == "expectations_wave1":
            for source in artifact.get("raw_evidence_sources", []):
                if source["path"] == old_source["path"]:
                    source["sha256"] = old_source["sha256"]
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): run(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_parent_publication_source_projection_is_compared_record_by_record(isolated):
    module, backend = isolated
    bundle = json.loads((backend.root / "bundle_w1.json").read_text("utf-8"))
    base = {"sets": [{"record_type": "comments", "phase": "retained", "records": [bundle["comments"][0]],
                      "parents": bundle["videos"]}]}
    changed = copy.deepcopy(base)
    changed["sets"][0]["parents"][0]["raw"]["description"] = "新的父内容文案"
    assert module._visible_projection("cleaning_wave1", base) != module._visible_projection("cleaning_wave1", changed)
    changed = copy.deepcopy(base)
    changed["sets"][0]["records"][0]["_raw_evidence_processing"] = {"consumer_expectation_audit": ["machine"]}
    assert module._visible_projection("cleaning_wave1", base) == module._visible_projection("cleaning_wave1", changed)


def test_source_file_race_after_projection_still_prevents_publication(migration):
    module, backend, old_source = migration
    before = copy.deepcopy(backend.state)
    backend.before_mutate = lambda state: Path(old_source["path"]).write_bytes(b"changed after projection proof")
    with pytest.raises(ValueError, match="变化"): run(module, backend)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize("sha", [None, "", "not-a-sha", "0" * 64])
def test_old_source_must_have_a_valid_original_sha_binding(migration, sha):
    module, backend, old_source = migration
    for artifact in backend.state["artifacts"]:
        if artifact["stage"] == "expectations_wave1":
            for source in artifact.get("raw_evidence_sources", []):
                if source["path"] == old_source["path"]:
                    source["sha256"] = sha
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): run(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_explicit_null_machine_fields_are_audited_instead_of_treated_as_absent(isolated):
    module, _ = isolated
    before = {"sets": [{"record_type": "comments", "phase": "retained", "records": [
        {"evidence_id": "a", "_raw_evidence_processing": {}}]}]}
    after = copy.deepcopy(before)
    after["sets"][0]["records"][0]["_raw_evidence_processing"]["audit"] = None
    assert module._machine_changes(before, after) == {"_raw_evidence_processing.audit": 1}


def test_missing_to_null_processing_container_is_also_audited(isolated):
    module, _ = isolated
    before = {"sets": [{"record_type": "comments", "phase": "retained", "records": [{"evidence_id": "a"}]}]}
    after = copy.deepcopy(before)
    after["sets"][0]["records"][0]["_raw_evidence_processing"] = None
    assert module._machine_changes(before, after) == {"_raw_evidence_processing": 1}
