"""Offline repair of explicitly identified, corrupted source-only Word entries.

This is deliberately separate from normal report refresh: a damaged registry
must never pass ordinary integrity checks by replacing its expected hash. The
old registry, actual bytes and verified sources are archived before new Word
files are rendered in a unique directory. Analysis and non-Word files stay put.
"""
from __future__ import annotations

import copy
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import uuid

from . import store
from .raw_evidence_context import _IDENTITY_FIELDS, _registered_input, load_raw_evidence_context
from . import raw_evidence_word as word
from .report_refresh import _stage_basis, _title


WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _guard(state):
    if state.get("status") != "waiting_product_confirmation":
        raise ValueError("原始Word登记修复仅接受自然等待人工选品的任务")
    if (state.get("settings") or {}).get("selection_mode") != "manual":
        raise ValueError("原始Word登记修复要求明确的 manual 人工选品模式")
    if any(state.get(key) is not None for key in ("selected", "selection_decision", "decision")):
        raise ValueError("已有选品决定，不能修复未选品阶段的Word登记")
    if (state.get("category_scope") or {}).get("status") != "confirmed":
        raise ValueError("研究范围尚未确认，不能修复Word登记")
    owner = state.get("execution_owner") or {}
    if owner.get("state") != "released" or store.execution_owner_status(owner) != "dead":
        raise ValueError("原执行器须已释放且进程已确认退出，才能修复Word登记")
    dispatch = state.get("agent_dispatch") or {}
    if (dispatch.get("status") in {"pending", "queued", "running", "unknown"}
            or dispatch.get("requires_reconciliation")
            or (dispatch.get("effect") or {}).get("phase") in {"applying", "unknown"}):
        raise ValueError("内部调度仍在执行或待核对，不能修复Word登记")
    if any(stage.get("status") == "running" for stage in state.get("stages", [])):
        raise ValueError("仍有节点在执行，不能修复Word登记")


def _inside(root, path):
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("原始Word修复路径超出当前任务目录")
    return resolved


def _pin(path, root, *, expected=None, external=False):
    declared = Path(path).absolute()
    resolved = declared.resolve() if external else _inside(root, declared)
    if not resolved.is_file():
        raise ValueError("原始Word修复所需原文件缺失")
    data = resolved.read_bytes()
    actual = _hash(data)
    if expected is not None and (not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected)
                                 or actual != expected.lower()):
        raise ValueError("非Word报告或原始来源 SHA256 完整性校验失败")
    return {"declared_path": str(declared), "path": str(resolved), "sha256": actual, "bytes": len(data)}


def _check(item):
    if Path(item["declared_path"]).resolve() != Path(item["path"]):
        raise ValueError("原文件入口身份在Word修复期间变化")
    path = Path(item["path"])
    if not path.is_file() or _hash(path.read_bytes()) != item["sha256"]:
        raise ValueError("原文件或来源在Word修复期间发生变化")


def _exclusive(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(data)
    if _hash(path.read_bytes()) != _hash(data):
        raise RuntimeError("原始Word修复归档副本完整性校验失败")


def _raw_word(item):
    return (item.get("media_type") == WORD and item.get("raw_evidence") is True
            and item.get("word_content") == "raw_source_only"
            and Path(item.get("path", "")).suffix.lower() == ".docx")


def _visible_projection(stage, context):
    """Use the renderer's actual source projection, not counts or AI labels."""
    view = word._sanitize_auth({"_raw_evidence_sets": context.get("sets", [])})
    result = []
    for plan in word.plan_raw_evidence_documents(stage, view):
        kind = plan["record_type"]
        item = {key: copy.deepcopy(plan.get(key)) for key in
                ("phase", "record_type", "set_index", "volume", "volume_count", "total_records",
                 "start_record", "end_record", "headers", "label", "data_scope")}
        if kind == "survey":
            item["identity"] = [[row.get("id"), row.get("evidence_id"), row.get("submitted_at")]
                                for row in plan["records"]]
            item["matrices"] = word.plan_survey_matrices(plan)
        else:
            lookup = word._parent_lookup(plan.get("parents"))
            item["records"] = []
            for row in plan["records"]:
                parent = word._parent_for(row, lookup) if kind == "comments" else None
                item["records"].append({"evidence_id": row.get("evidence_id"), "keep": row.get("keep"),
                    "source_entries": word._source_entries(row, kind),
                    "parent_entries": word._source_entries(parent, "videos") if parent else None})
        result.append(item)
    return result


def _machine_changes(before, after):
    changes = Counter()
    old = {(item["record_type"], item["phase"], i, row.get("evidence_id")): row
           for item in before.get("sets", []) for i, row in enumerate(item["records"])}
    for item in after.get("sets", []):
        for i, row in enumerate(item["records"]):
            previous = old.get((item["record_type"], item["phase"], i, row.get("evidence_id")), {})
            for key in previous.keys() | row.keys():
                if key in previous and key in row and previous[key] == row[key]:
                    continue
                if key == "_raw_evidence_processing":
                    a, b = previous.get(key), row.get(key)
                    if key not in previous or key not in row or not isinstance(a, dict) or not isinstance(b, dict):
                        changes[key] += 1
                    a = a if isinstance(a, dict) else {}
                    b = b if isinstance(b, dict) else {}
                    for field in a.keys() | b.keys():
                        if field not in a or field not in b or a[field] != b[field]:
                            changes[key + "." + field] += 1
                else:
                    changes[key] += 1
    return dict(changes)


def _verified_migrations(state, root, previous, current):
    """Prove changed dependency snapshots have identical visible source rows."""
    plain = lambda sources: {(x["kind"], str(Path(x["path"]).resolve()), x["sha256"])
                             for x in sources if x["kind"] != "report_snapshot"}
    if plain(previous) != plain(current):
        raise ValueError("原文、问卷或冻结采集来源变化，拒绝自动修复Word来源登记")
    def reports(sources):
        found = {}
        for source in sources:
            if source["kind"] != "report_snapshot":
                continue
            snapshot = json.loads(Path(source["path"]).read_bytes())
            stage = snapshot.get("stage") if isinstance(snapshot, dict) else None
            sid = snapshot.get("snapshot_id") if isinstance(snapshot, dict) else None
            if (not isinstance(stage, str) or not re.fullmatch(r"[\w-]{1,70}", stage)
                    or not isinstance(sid, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", sid)
                    or Path(source["path"]).name != f"{stage}_{sid}.json"
                    or not isinstance(snapshot.get("payload"), dict)
                    or snapshot.get("rows") is not None and not isinstance(snapshot["rows"], list)
                    or stage in found):
                raise ValueError("历史原始来源快照身份无效或不唯一")
            found[stage] = (source, snapshot)
        return found
    old, new = reports(previous), reports(current)
    if old.keys() != new.keys():
        raise ValueError("原始Word依赖阶段变化，拒绝自动迁移来源")
    migrations = []
    for stage in old:
        old_source, a = old[stage]
        new_source, b = new[stage]
        if old_source == new_source:
            continue
        registered, binding = _registered_input(state, root, stage)
        if registered != b or binding != new_source:
            raise ValueError("新的Word来源不是当前有效登记JSON与唯一历史快照")
        old_rows = a.get("rows") if a.get("rows") is not None else a["payload"].get("rows", [])
        new_rows = b.get("rows") if b.get("rows") is not None else b["payload"].get("rows", [])
        immutable = _IDENTITY_FIELDS | {"text", "title", "name", "description", "desc", "video_caption",
                                       "published_caption", "original_publication_fields"}
        if (not isinstance(old_rows, list) or not isinstance(new_rows, list) or len(old_rows) != len(new_rows)
                or any(not isinstance(x, dict) or not isinstance(y, dict)
                       or any(x.get(k) != y.get(k) for k in immutable)
                       for x, y in zip(old_rows, new_rows))):
            raise ValueError("旧新来源逐记录原文、身份、时间或平台字段发生变化")
        before = load_raw_evidence_context(state, root, stage, a["payload"], a.get("rows"), verify_existing=True)
        after = load_raw_evidence_context(state, root, stage, b["payload"], b.get("rows"), verify_existing=True)
        old_view, new_view = _visible_projection(stage, before), _visible_projection(stage, after)
        if old_view != new_view:
            raise ValueError("旧新原始Word可见原文、时间、平台、父文案、来源ID或keep分组不等价")
        migrations.append({"stage": stage, "old_source": copy.deepcopy(old_source),
            "new_source": copy.deepcopy(new_source), "visible_projection_sha256": _hash(_json(old_view)),
            "visible_volume_count": len(old_view), "changed_machine_fields": _machine_changes(before, after),
            "policy": "visible_source_records_identical; machine_fields_migrated; full_snapshots_not_claimed_equivalent"})
    return migrations


def _render_raw_words(output, stage, title, payload, rows, context):
    from .reports import _raw_word_exports
    return _raw_word_exports(output, stage, title, payload, rows, context, cache={})


def repair_raw_word_registration(run_id, stages, reason, *, allow_source_rebinding=False):
    """Repair specified damaged source-only Word stages without any analysis."""
    if (not isinstance(stages, list) or not stages
            or any(not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,70}", key) for key in stages)
            or len(stages) != len(set(stages))):
        raise ValueError("必须明确指定非空且不重复的原始Word修复阶段")
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 1500:
        raise ValueError("原始Word修复必须有明确技术原因（5至1500字）")
    if type(allow_source_rebinding) is not bool:
        raise ValueError("来源登记修复选项必须是布尔值")
    state = store.get(run_id)
    _guard(state)
    identity = copy.deepcopy(state)
    declared_root = store.run_dir(run_id).absolute()
    root = declared_root.resolve()
    pins, archive_sources = {}, {}
    def pin(path, *, expected=None, external=False, archive=False):
        item = _pin(path, root, expected=expected, external=external)
        name = item["declared_path"]
        if name in pins and pins[name] != item:
            raise ValueError("原始文件在修复准备期间变化")
        pins[name] = item
        if archive:
            archive_sources[item["path"]] = item
        return item
    bad, groups, target_snapshots = [], {}, {}
    for artifact in state.get("artifacts", []):
        key = artifact.get("stage")
        if not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,70}", key):
            raise ValueError("已登记报告阶段名称无效")
        expected = artifact.get("sha256")
        if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            raise ValueError("旧报告缺少有效登记SHA256，不能伪造修复")
        item = pin(artifact["path"])
        mismatch = item["sha256"] != expected.lower()
        if mismatch:
            if key not in stages or not _raw_word(artifact):
                raise ValueError("非Word、非原始Word或未指定阶段登记损坏，拒绝扩大修复范围")
            archive_sources[item["path"]] = item
            bad.append({"artifact": copy.deepcopy(artifact), "registered_sha256": expected,
                        "actual_sha256": item["sha256"], "actual_file": item})
        groups.setdefault(key, []).append(artifact)
    if any(key not in groups for key in stages):
        raise ValueError("指定阶段没有已登记报告")
    if any(not any(_raw_word(item) for item in groups[key]) for key in stages):
        raise ValueError("指定阶段没有已登记source-only原始Word，不能借修复新增交付")
    old_words = [copy.deepcopy(a) for a in state["artifacts"] if a.get("stage") in stages and _raw_word(a)]
    for artifact in old_words:
        item = pin(artifact["path"], archive=True)
    # Validate every current non-Word registration and every stage's original
    # snapshot, not just the damaged Word's stage. JSON binds payload and rows.
    snapshot_audit = []
    for key, artifacts in groups.items():
        if any(not isinstance(a.get("snapshot_id"), str)
               or not re.fullmatch(r"[a-fA-F0-9]{32}", a["snapshot_id"]) for a in artifacts):
            raise ValueError("当前阶段登记历史快照身份无效")
        ids = {a.get("snapshot_id") for a in artifacts}
        if len(ids) != 1:
            raise ValueError("当前阶段历史快照不唯一")
        snapshot, source = _registered_input(state, root, key)
        if snapshot is None or snapshot.get("snapshot_id") != next(iter(ids)):
            raise ValueError("当前阶段缺少有效登记JSON与唯一历史快照")
        item = pin(source["path"], expected=source["sha256"], archive=key in stages)
        snapshot_audit.append({"stage": key, **item})
        if key in stages:
            _stage_basis(state, key, allow_paused=True)
            target_snapshots[key] = snapshot
    sources = []
    for key in stages:
        snapshot = target_snapshots[key]
        previous = {}
        for artifact in groups[key]:
            for source in artifact.get("raw_evidence_sources", []):
                if (not isinstance(source, dict) or source.get("kind") not in
                        {"bundle", "questionnaire", "report_snapshot", "task_input"}
                        or not isinstance(source.get("sha256"), str)
                        or not re.fullmatch(r"[a-fA-F0-9]{64}", source["sha256"])):
                    raise ValueError("旧Word原始来源登记无效")
                item = pin(source["path"], expected=source.get("sha256"),
                           external=source["kind"] == "questionnaire", archive=True)
                previous[(source["kind"], item["path"])] = {**source, "path": item["path"]}
        context_state = copy.deepcopy(state)
        if allow_source_rebinding:
            for artifact in context_state.get("artifacts", []):
                if artifact.get("stage") == key:
                    artifact.pop("raw_evidence_sources", None)
        context = load_raw_evidence_context(context_state, root, key, snapshot["payload"],
                                            snapshot.get("rows"), verify_existing=True)
        if not context.get("sets") or context.get("missing_dependencies"):
            raise ValueError("原始Word没有完整且可核验的源记录上下文")
        for source in context.get("sources", []):
            pin(source["path"], expected=source["sha256"], external=source["kind"] == "questionnaire")
        migrations = _verified_migrations(state, root, list(previous.values()), context.get("sources", []))
        if migrations and not allow_source_rebinding:
            raise ValueError("原始来源绑定变化，须明确启用来源登记修复")
        if not migrations and not any(item["artifact"]["stage"] == key for item in bad):
            raise ValueError("指定阶段原始Word及来源均健康，没有可证明的修复原因")
        sources.append({"stage": key, "snapshot": snapshot, "context": context,
                        "previous_sources": list(previous.values()), "migrations": migrations})
    repair_id = uuid.uuid4().hex
    archive_entry = root / "history" / f"raw_word_registration_repair_{repair_id}"
    archive = _inside(root, archive_entry)
    archive.mkdir(parents=True, exist_ok=False)
    copies = []
    for i, item in enumerate(archive_sources.values()):
        _check(item)
        target = _inside(root, archive / "files" / f"{i:05d}_{Path(item['path']).name}")
        _exclusive(target, Path(item["path"]).read_bytes())
        copies.append({**item, "archived_path": str(target)})
    baseline = _inside(root, archive / "baseline.json")
    baseline_data = _json({"run": state, "bad_registrations": bad, "archived_files": copies,
        "source_migrations": [{"stage": s["stage"], "previous_sources": s["previous_sources"],
                                "migrations": s["migrations"]} for s in sources]})
    _exclusive(baseline, baseline_data)
    output_entry = root / "artifacts" / f"raw_word_registration_repair_{repair_id}"
    output = _inside(root, output_entry)
    output.mkdir(parents=True, exist_ok=False)
    new_artifacts = []
    created_at = store.utcnow()
    from .reports import REPORT_FORMAT_VERSION
    for source in sources:
        key, snapshot = source["stage"], source["snapshot"]
        stage_output = _inside(root, output / key)
        stage_output.mkdir(exist_ok=False)
        generated = _render_raw_words(stage_output, key, _title(state, key), copy.deepcopy(snapshot["payload"]),
                                      copy.deepcopy(snapshot.get("rows")), copy.deepcopy(source["context"]))
        if not generated:
            raise RuntimeError("原始Word重建未生成完整产物")
        for artifact in generated:
            if not _raw_word(artifact) or not Path(artifact["path"]).resolve().is_relative_to(output):
                raise RuntimeError("重建产物必须是新目录中的source-only原始Word")
            pin(artifact["path"], expected=artifact.get("sha256"))
            artifact.update(stage=key, snapshot_id=snapshot["snapshot_id"], created_at=created_at,
                raw_word_registration_repair_id=repair_id, report_format_version=REPORT_FORMAT_VERSION)
            new_artifacts.append(artifact)
    audit = {"id": repair_id, "reason": reason.strip(), "actor": "system_technical_repair", "created_at": created_at,
        "stages": list(stages), "baseline_path": str(baseline), "baseline_sha256": _hash(baseline_data),
        "allow_source_rebinding": allow_source_rebinding, "bad_registrations": bad,
        "repair_triggers": [{"stage": source["stage"], "bad_word_count": sum(
            item["artifact"]["stage"] == source["stage"] for item in bad),
            "source_migration_count": len(source["migrations"])} for source in sources],
        "replaced_raw_word_registrations": old_words, "archived_files": copies,
        "verified_stage_snapshots": snapshot_audit, "verified_files": list(pins.values()),
        "reports": [{"stage": s["stage"], "snapshot_id": s["snapshot"]["snapshot_id"],
            "previous_sources": s["previous_sources"], "new_sources": s["context"].get("sources", []),
            "migrations": s["migrations"]} for s in sources],
        "new_artifacts": copy.deepcopy(new_artifacts),
        "policy": "repair_source_only_word_registration; preserve_all_nonword_files_analysis_and_human_gate"}
    def publish(current):
        _guard(current)
        if current != identity:
            raise ValueError("任务或报告登记在Word重建期间发生变化，取消发布")
        if (declared_root.resolve() != root or archive_entry.resolve() != archive or output_entry.resolve() != output):
            raise ValueError("任务、归档或输出目录身份在Word重建期间变化")
        for item in pins.values():
            _check(item)
        for item in copies:
            path = _inside(root, item["archived_path"])
            if path != Path(item["archived_path"]) or not path.is_file() or _hash(path.read_bytes()) != item["sha256"]:
                raise ValueError("Word修复归档副本发生变化，取消发布")
        if baseline.resolve() != baseline or _hash(baseline.read_bytes()) != audit["baseline_sha256"]:
            raise ValueError("Word修复原任务快照发生变化，取消发布")
        current["artifacts"] = [a for a in current["artifacts"] if not (a.get("stage") in stages and _raw_word(a))] + new_artifacts
        current.setdefault("raw_word_registration_repair_history", []).append(copy.deepcopy(audit))
        store.event(current, "已修复指定原始Word登记；旧登记、现有字节和来源SHA已归档，未重算分析或改变人工选品",
                    raw_word_registration_repair_id=repair_id, stages=stages)
    updated = store.mutate(run_id, publish)
    return {"run": updated, "repair": audit}
