"""Raw Word registry repair uses temp evidence and an isolated MemoryStore."""
import copy
import hashlib
import importlib
import json
from pathlib import Path
import uuid

import pytest

from mvp.pipeline.raw_evidence_context import load_raw_evidence_context
from mvp.pipeline.raw_evidence_word import DOCX_MEDIA_TYPE
from mvp.pipeline.reports import _raw_word_exports, generate_report


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def is_word(artifact):
    return artifact.get("media_type") == DOCX_MEDIA_TYPE


class MemoryStore:
    def __init__(self, root, state):
        self.root, self.state = root, copy.deepcopy(state)
        self.before_mutate = None
        self.after_render = None
        self.render_calls = []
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
        return "2026-11-10T12:00:00+00:00"

    def event(self, state, message, **context):
        state["events"].append({"message": message, **context})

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
    # Import lazily so the parallel implementation can land independently.
    module = importlib.import_module("mvp.pipeline.raw_word_registration_repair")
    root = tmp_path / str(uuid.uuid4())
    root.mkdir()
    (root / "history").mkdir()
    parent = {"id": "post-1", "evidence_id": "parent-1", "platform": "xiaohongshu",
        "source_id": "social-source", "source_url": "https://example.test/post-1",
        "title": "全国博物馆冰箱贴", "published_at": "2026-11-01", "collected_at": "2026-11-09",
        "raw": {"description": "博物馆发布文案原文，保留完整内容。"}, "synthetic": False}
    comments = [{"id": "comment-1", "evidence_id": "comment-1", "platform": "xiaohongshu",
        "source_id": "social-source", "source_url": "https://example.test/post-1",
        "product_id": "post-1", "parent_evidence_id": "parent-1", "text": "希望冰箱贴更牢固",
        "original_text": "希望冰箱贴更牢固", "published_at": "2026-11-02", "collected_at": "2026-11-09",
        "raw": {"content": "希望冰箱贴更牢固", "time": "原始时间值"}, "synthetic": False},
        {"id": "comment-2", "evidence_id": "comment-2", "platform": "xiaohongshu",
        "source_id": "social-source", "source_url": "https://example.test/post-1",
        "product_id": "post-1", "parent_evidence_id": "parent-1", "text": "赞",
        "original_text": "赞", "published_at": "2026-11-03", "collected_at": "2026-11-09",
        "raw": {"content": "赞"}, "synthetic": False}]
    product = {"id": "product-1", "evidence_id": "product-1", "platform": "taobao",
        "source_id": "commerce-source", "title": "某博物馆文物冰箱贴", "price": 39,
        "source_url": "https://example.test/product-1", "collected_at": "2026-11-09",
        "raw": {"title": "某博物馆文物冰箱贴", "sales_text": "已售一百件"}, "synthetic": False}
    bundle = {"products": [product], "comments": comments, "videos": [parent], "synthetic": False}
    bundle_path = root / "bundle_w1.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), "utf-8")
    cleaning = {"summary": {"retained_count": 1, "removed_count": 1},
        "rows": [dict(comments[0], keep=True, reason="保留原文"), dict(comments[1], keep=False, reason="无有效信息")]}
    (root / "cleaning_w1.json").write_text(json.dumps(cleaning, ensure_ascii=False), "utf-8")
    payloads = {"collection_wave1": {"product_count": 1, "comment_count": 2, "video_count": 1},
                "cleaning_wave1": cleaning}
    state = {"id": root.name, "project_id": 17, "category": "文物文创", "mode": "existing",
        "synthetic": False, "status": "waiting_product_confirmation", "selected": None,
        "decision": None, "selection_decision": None,
        "settings": {"selection_mode": "manual", "analysis_provider": "evidence_v2"},
        "category_scope": {"status": "confirmed", "description": "全国博物馆及文物衍生品"},
        "execution_owner": {"state": "released", "pid": 987654321, "instance_id": "dead-temp-worker"},
        "agent_dispatch": {"status": "submitted", "effect": {"phase": "applied"}},
        "stages": [{"key": key, "status": "completed", "title": key} for key in payloads] + [
            {"key": "selection", "status": "waiting", "message": "等待用户选品"}],
        "results": copy.deepcopy(payloads), "artifacts": [], "inputs": [{"id": "original-user-input"}],
        "events": [{"message": "old event"}], "waiting_reason": "请用户选品",
        "analysis_repair_history": [{"id": "old-analysis-repair"}],
        "first_wave_repair_history": [{"id": "old-first-wave-repair"}],
        "raw_word_registration_repair_history": [{"id": "old-word-registry-repair"}]}
    for key, payload in payloads.items():
        rows = [product] if key == "collection_wave1" else cleaning["rows"]
        snapshot_id = uuid.uuid4().hex
        (root / "history" / f"{key}_{snapshot_id}.json").write_text(json.dumps({
            "stage": key, "snapshot_id": snapshot_id, "payload": payload, "rows": rows}, ensure_ascii=False), "utf-8")
        context = load_raw_evidence_context(state, root, key, payload, rows)
        generated = generate_report(root / "artifacts" / key, key, key + " 原报告", payload,
                                    rows=rows, raw_evidence_context=context, raw_word_cache={})
        for artifact in generated:
            artifact["snapshot_id"] = snapshot_id
        state["artifacts"].extend(generated)
    backend = MemoryStore(root, state)
    monkeypatch.setattr(module, "store", backend)
    def render(output, stage, title, payload, rows, context):
        backend.render_calls.append({"output": str(output), "stage": stage})
        generated = _raw_word_exports(Path(output), stage, title, payload, rows, context, cache={})
        if backend.after_render:
            backend.after_render(generated)
        return generated
    monkeypatch.setattr(module, "_render_raw_words", render)
    return module, backend


def corrupt_word(backend, stage="cleaning_wave1"):
    artifact = next(item for item in backend.state["artifacts"] if item["stage"] == stage and is_word(item))
    Path(artifact["path"]).write_bytes(b"damaged raw Word bytes; registry retains its original SHA")
    return artifact


def repair_words(module, backend, stages=None):
    return module.repair_raw_word_registration(backend.state["id"], stages or ["cleaning_wave1"],
                                               "修复原始数据Word当前文件与登记SHA不一致")


def test_bad_raw_word_rebuilt_without_changing_nonword_analysis_or_manual_gate(isolated):
    module, backend = isolated
    broken = copy.deepcopy(corrupt_word(backend))
    actual_bad_sha = digest(broken["path"])
    before = copy.deepcopy(backend.state)
    original_paths = [p for p in backend.root.rglob("*") if p.is_file()]
    old_bytes = {str(p): p.read_bytes() for p in original_paths}
    result = repair_words(module, backend)
    after, audit = result["run"], result["repair"]
    assert backend.mutation_count == 1 and after == backend.state
    for key in before.keys() - {"artifacts", "events", "raw_word_registration_repair_history"}:
        assert after[key] == before[key]
    assert [a for a in after["artifacts"] if not is_word(a)] == [a for a in before["artifacts"] if not is_word(a)]
    assert [a for a in after["artifacts"] if a["stage"] != "cleaning_wave1"] == [
        a for a in before["artifacts"] if a["stage"] != "cleaning_wave1"]
    assert after["raw_word_registration_repair_history"][:-1] == before["raw_word_registration_repair_history"]
    assert after["raw_word_registration_repair_history"][-1] == audit
    assert digest(audit["baseline_path"]) == audit["baseline_sha256"]
    baseline = json.loads(Path(audit["baseline_path"]).read_text("utf-8"))
    assert baseline["run"] == before
    # Both the old claimed SHA and current damaged-byte SHA remain in the audit archive.
    archive_text = json.dumps({"audit": audit, "baseline": baseline}, ensure_ascii=False)
    assert broken["sha256"] in archive_text and actual_bad_sha in archive_text
    assert {str(p): p.read_bytes() for p in original_paths} == old_bytes
    replacements = [a for a in after["artifacts"] if a["stage"] == "cleaning_wave1" and is_word(a)]
    assert replacements and backend.render_calls
    for artifact in replacements:
        assert artifact["raw_evidence"] is True and artifact["word_content"] == "raw_source_only"
        assert digest(artifact["path"]) == artifact["sha256"]
        assert artifact["snapshot_id"] == broken["snapshot_id"]
        assert artifact["path"] not in old_bytes
        assert Path(artifact["path"]).is_relative_to(backend.root)
    assert len(backend.owner_checks) >= 2


@pytest.mark.parametrize("damage_stage,media", [("cleaning_wave1", "application/json"),
    ("collection_wave1", "text/html"), ("collection_wave1", "application/json")])
def test_any_damaged_nonword_registration_rejects_repair(isolated, damage_stage, media):
    module, backend = isolated
    corrupt_word(backend)
    target = next(a for a in backend.state["artifacts"] if a["stage"] == damage_stage and a["media_type"] == media)
    Path(target["path"]).write_bytes(b"damaged nonword original")
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_damaged_nonraw_word_cannot_be_laundered_as_source_word(isolated):
    module, backend = isolated
    corrupt_word(backend)
    path = backend.root / "artifacts" / "legacy_analysis.docx"
    path.write_bytes(b"original prose report")
    snapshot_id = next(a["snapshot_id"] for a in backend.state["artifacts"] if a["stage"] == "cleaning_wave1")
    legacy = {"id": "nonraw", "stage": "cleaning_wave1", "path": str(path), "media_type": DOCX_MEDIA_TYPE,
              "sha256": digest(path), "snapshot_id": snapshot_id, "raw_evidence": False}
    backend.state["artifacts"].append(legacy)
    path.write_bytes(b"bad narrative report")
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_bad_word_in_unspecified_stage_is_not_silently_left_or_repaired(isolated):
    module, backend = isolated
    corrupt_word(backend)
    corrupt_word(backend, "collection_wave1")
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_each_explicit_stage_must_have_a_bad_raw_word(isolated):
    module, backend = isolated
    corrupt_word(backend)
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend, ["cleaning_wave1", "collection_wave1"])
    assert backend.state == before and backend.mutation_count == 0


def test_two_explicit_bad_stages_can_be_repaired_together(isolated):
    module, backend = isolated
    corrupt_word(backend)
    corrupt_word(backend, "collection_wave1")
    before = copy.deepcopy(backend.state)
    result = repair_words(module, backend, ["collection_wave1", "cleaning_wave1"])
    assert backend.mutation_count == 1
    assert {call["stage"] for call in backend.render_calls} == {"collection_wave1", "cleaning_wave1"}
    assert result["run"]["results"] == before["results"] and result["run"]["stages"] == before["stages"]


@pytest.mark.parametrize("status", ["created", "running", "interrupted", "failed", "completed",
                                     "completed_with_gaps", "cancelled", "waiting_sources"])
def test_only_natural_first_wave_pause_allows_raw_word_registry_repair(isolated, status):
    module, backend = isolated
    corrupt_word(backend)
    backend.state["status"] = status
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize("field,value", [("selected", "帆布包"), ("decision", {"selected": "帆布包"}),
    ("selection_decision", {"selected": "帆布包"})])
def test_selection_records_remain_an_absolute_gate(isolated, field, value):
    module, backend = isolated
    corrupt_word(backend)
    backend.state[field] = value
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize("mode", [None, "delegated", "automatic"])
def test_explicit_manual_mode_is_required(isolated, mode):
    module, backend = isolated
    corrupt_word(backend)
    backend.state["settings"]["selection_mode"] = mode
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0


def test_unconfirmed_scope_cannot_be_repaired(isolated):
    module, backend = isolated
    corrupt_word(backend)
    backend.state["category_scope"]["status"] = "pending"
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0


@pytest.mark.parametrize("dispatch", [{"status": "pending"}, {"status": "queued"}, {"status": "running"},
    {"status": "unknown"}, {"status": "submitted", "requires_reconciliation": True},
    {"status": "submitted", "effect": {"phase": "unknown"}}])
def test_active_or_uncertain_dsh_is_rejected(isolated, dispatch):
    module, backend = isolated
    corrupt_word(backend)
    backend.state["agent_dispatch"] = dispatch
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0


@pytest.mark.parametrize("owner", [None, {}, {"state": "running"}, {"state": "dead_recovered"}])
def test_owner_requires_explicit_release(isolated, owner):
    module, backend = isolated
    corrupt_word(backend)
    backend.state["execution_owner"] = owner
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0


@pytest.mark.parametrize("liveness", ["alive", "unknown", "remote"])
def test_released_owner_requires_confirmed_dead_process(isolated, liveness):
    module, backend = isolated
    corrupt_word(backend)
    backend.owner_status = liveness
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0


def test_running_stage_is_rejected_even_when_not_requested(isolated):
    module, backend = isolated
    corrupt_word(backend)
    backend.state["stages"].append({"key": "industrial_wave1", "status": "running"})
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0


@pytest.mark.parametrize("damage", ["snapshot_payload", "snapshot_id", "json_payload", "second_snapshot_id"])
def test_stage_registered_json_and_unique_historical_snapshot_must_agree(isolated, damage):
    module, backend = isolated
    corrupt_word(backend)
    artifacts = [a for a in backend.state["artifacts"] if a["stage"] == "collection_wave1"]
    published = next(a for a in artifacts if a["media_type"] == "application/json")
    snapshot = backend.root / "history" / f"collection_wave1_{published['snapshot_id']}.json"
    if damage.startswith("snapshot_"):
        data = json.loads(snapshot.read_text("utf-8"))
        if damage == "snapshot_payload": data["payload"]["comment_count"] = 999
        else: data["snapshot_id"] = uuid.uuid4().hex
        snapshot.write_text(json.dumps(data), "utf-8")
    elif damage == "json_payload":
        data = json.loads(Path(published["path"]).read_text("utf-8"))
        data["payload"]["comment_count"] = 999
        Path(published["path"]).write_text(json.dumps(data), "utf-8")
        published["sha256"] = digest(published["path"])
    else:
        next(a for a in artifacts if a["media_type"] == "text/html")["snapshot_id"] = uuid.uuid4().hex
    before = copy.deepcopy(backend.state)
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


@pytest.mark.parametrize("race", ["owner_alive", "owner_running", "dispatch", "selected", "decision",
    "stage_running", "scope", "settings", "inputs", "results", "registry", "events", "history", "status"])
def test_full_identity_and_worker_guards_are_rechecked_at_publication(isolated, race):
    module, backend = isolated
    corrupt_word(backend)
    old_history = copy.deepcopy(backend.state["raw_word_registration_repair_history"])
    def concurrent_change(state):
        if race == "owner_alive": backend.owner_status = "alive"
        elif race == "owner_running": state["execution_owner"]["state"] = "running"
        elif race == "dispatch": state["agent_dispatch"]["status"] = "queued"
        elif race == "selected": state["selected"] = "新选品"
        elif race == "decision": state["selection_decision"] = {"selected": "新选品"}
        elif race == "stage_running": state["stages"][0]["status"] = "running"
        elif race == "scope": state["category_scope"]["description"] = "新范围"
        elif race == "settings": state["settings"]["analysis_provider"] = "changed"
        elif race == "inputs": state["inputs"].append({"id": "new"})
        elif race == "results": state["results"]["cleaning_wave1"]["summary"]["retained_count"] = 999
        elif race == "registry": state["artifacts"][0]["id"] = "changed"
        elif race == "events": state["events"].append({"message": "concurrent event"})
        elif race == "history": state["analysis_repair_history"].append({"id": "concurrent"})
        else: state["status"] = "running"
    backend.before_mutate = concurrent_change
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.mutation_count == 0 and backend.state["raw_word_registration_repair_history"] == old_history


@pytest.mark.parametrize("race", ["source", "nonword", "bad_word_bytes", "snapshot", "baseline"])
def test_original_and_archive_file_hashes_are_rechecked_before_registration(isolated, race):
    module, backend = isolated
    broken = corrupt_word(backend)
    before = copy.deepcopy(backend.state)
    def concurrent_change(state):
        if race == "source": path = backend.root / "bundle_w1.json"
        elif race == "nonword": path = Path(next(a["path"] for a in state["artifacts"] if a["media_type"] == "application/json"))
        elif race == "bad_word_bytes": path = Path(broken["path"])
        elif race == "snapshot":
            artifact = state["artifacts"][0]
            path = backend.root / "history" / f"{artifact['stage']}_{artifact['snapshot_id']}.json"
        else:
            paths = list(backend.root.rglob("baseline.json"))
            assert len(paths) == 1
            path = paths[0]
        path.write_bytes(b"file changed between staging and publish")
    backend.before_mutate = concurrent_change
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_generated_word_sha_is_verified_before_publication(isolated):
    module, backend = isolated
    corrupt_word(backend)
    before = copy.deepcopy(backend.state)
    def tamper(generated):
        target = next(a for a in generated if is_word(a))
        Path(target["path"]).write_bytes(b"invalid newly-rendered Word bytes")
    backend.after_render = tamper
    with pytest.raises(ValueError): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0


def test_render_failure_never_publishes_partial_registry(isolated):
    module, backend = isolated
    corrupt_word(backend)
    before = copy.deepcopy(backend.state)
    def fail(_): raise RuntimeError("isolated render failure")
    backend.after_render = fail
    with pytest.raises(RuntimeError, match="isolated render failure"): repair_words(module, backend)
    assert backend.state == before and backend.mutation_count == 0
