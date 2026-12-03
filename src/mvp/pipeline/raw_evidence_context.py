"""Read verified, complete source records for human-readable evidence exports.

This module has no database, workflow, model, or filesystem-write dependency.
The caller owns snapshot publication.  ``counts`` uses ``record_type.phase``
keys; explicit sets follow the raw_evidence_word renderer's input contract.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re

from .survey import _read_xlsx


_STAGES = {
    "collection_wave1": (1, "collection"), "collection_wave2": (2, "collection"),
    "videos_wave1": (1, "videos"), "videos_wave2": (2, "videos"),
    "products_cleaning_wave1": (1, "products"), "products_cleaning_wave2": (2, "products"),
    "cleaning_wave1": (1, "comments"), "cleaning": (2, "comments"), "cleaning_wave2": (2, "comments"),
}
_PLATFORMS = {"b站": "bilibili", "哔哩哔哩": "bilibili", "抖音": "douyin", "小红书": "xiaohongshu"}
_IDENTITY_FIELDS = {
    "id", "evidence_id", "original_id", "original_text", "raw", "source_id", "source_url", "source_row",
    "source_version", "source_imported_at", "collected_at", "imported_at", "platform", "synthetic", "historical",
    "product_id", "product_name", "native_comment_id", "published_at", "published_at_source_field",
}


def _fail(message):
    raise ValueError("原始证据上下文校验失败：" + message)


def _hash(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-fA-F0-9]{64}", value))


def _path(value, root, *, external=False):
    if not isinstance(value, (str, Path)) or not str(value):
        _fail("缺少明确的来源路径")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not external and not path.is_relative_to(root):
        _fail("来源路径越出当前任务目录")
    return path


def _read(path, expected=None):
    try:
        data = path.read_bytes()
    except OSError:
        _fail("已登记的原始来源文件不存在或不可读")
    digest = hashlib.sha256(data).hexdigest()
    if expected is not None and (not _hash(expected) or digest != expected.lower()):
        _fail("原始来源文件与已登记SHA256不一致")
    return data, digest


def _records(value, label):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        _fail(label + "必须为完整记录列表")
    return value


def _existing_sources(state, stage):
    sources = []
    for artifact in state.get("artifacts", []):
        if not isinstance(artifact, dict) or artifact.get("stage") != stage or "raw_evidence_sources" not in artifact:
            continue
        value = artifact["raw_evidence_sources"]
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            _fail("已有原始证据来源登记格式无效")
        sources.extend(value)
    return sources


def _bundle_binding(state, root, path, wave):
    # The latest repair is the current binding; earlier repairs may legitimately
    # describe a superseded collection. Never read their alternative paths.
    history = state.get("analysis_repair_history", [])
    if not isinstance(history, list):
        _fail("采集来源校验记录格式无效")
    for repair in reversed(history):
        if not isinstance(repair, dict):
            continue
        for source in repair.get("collection_files", []):
            if not isinstance(source, dict):
                _fail("采集来源校验记录格式无效")
            same_wave = str(source.get("wave")) == str(wave)
            candidate = source.get("path")
            if not same_wave and not (isinstance(candidate, str) and Path(candidate).name == path.name):
                continue
            bound = _path(candidate, root)
            if bound != path or not _hash(source.get("sha256")):
                _fail("采集来源登记与当前波次不一致")
            return source["sha256"]
    return None


def _load_bundle(state, root, wave, existing):
    path = _path(root / f"bundle_w{wave}.json", root)
    expected = _bundle_binding(state, root, path, wave)
    if not path.exists():
        if expected is not None or existing:
            _fail("已有来源登记但完整采集文件缺失")
        return None, None
    data, digest = _read(path, expected)
    try:
        bundle = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        _fail("完整采集文件不是有效JSON")
    if not isinstance(bundle, dict):
        _fail("完整采集文件结构无效")
    for key in ("products", "comments", "videos"):
        _records(bundle.get(key), key)
    return bundle, {"path": str(path), "sha256": digest, "kind": "bundle"}


def _platform(row):
    value = str(row.get("platform") or "").strip().lower()
    return _PLATFORMS.get(value, value)


def _parent_ids(parent):
    raw = parent.get("raw") if isinstance(parent.get("raw"), dict) else {}
    return {str(value) for value in (parent.get("id"), raw.get("id"), raw.get("bvid"), raw.get("aweme_id"),
                                   raw.get("note_id"), raw.get("noteId")) if value is not None and value != ""}


def _attach_parent(row, parents, explicit=None):
    evidence_id = explicit or row.get("parent_evidence_id")
    platform = _platform(row)
    is_fixture = row.get("synthetic") is True and platform == "synthetic_fixture"
    parent_id = row.get("parent_post_id") if is_fixture and row.get("parent_post_id") else row.get("product_id")
    if evidence_id:
        matches = [parent for parent in parents if parent.get("evidence_id") == evidence_id]
        if (len(matches) != 1 or _platform(matches[0]) != platform
                or (is_fixture and matches[0].get("synthetic") is not True)):
            _fail("评论父内容证据编号无法核验")
        if parent_id is not None and str(parent_id) not in _parent_ids(matches[0]):
            _fail("评论父内容证据与原始关联ID冲突")
    elif parent_id is not None:
        matches = [parent for parent in parents if _platform(parent) == platform and str(parent_id) in _parent_ids(parent)
                   and (not is_fixture or parent.get("synthetic") is True)]
        if len(matches) > 1:
            _fail("评论父内容关联存在歧义")
    else:
        matches = []
    if matches:
        row["_raw_evidence_parent"] = copy.deepcopy(matches[0])
    return row


def _set(kind, phase, records, *, parents=None, label=None, headers=None):
    value = {"record_type": kind, "phase": phase, "records": copy.deepcopy(records)}
    if parents is not None:
        value["parents"] = copy.deepcopy(parents)
    if label is not None:
        value["label"] = label
    if headers is not None:
        value["headers"] = copy.deepcopy(headers)
    return value


def _clean_sets(kind, bundle, payload, rows):
    original = _records(bundle.get(kind, []), kind)
    current = payload.get("rows") if isinstance(payload.get("rows"), list) else rows
    current = _records(current if current is not None else [], "清洗结果")
    if rows is not None and isinstance(payload.get("rows"), list) and rows != payload["rows"]:
        _fail("两份清洗行数据不一致")
    index = {}
    for record in original:
        key = record.get("evidence_id")
        if not isinstance(key, str) or not key or key in index:
            _fail("原始记录证据编号缺失或重复")
        index[key] = record
    seen, grouped = set(), {"retained": [], "removed": [], "undecided": []}
    parents = bundle.get("videos", [])
    for decision in current:
        key = decision.get("evidence_id")
        if key not in index or key in seen:
            _fail("清洗记录缺失、重复或不属于当前原始输入")
        seen.add(key)
        source = index[key]
        record = copy.deepcopy(source)
        audit = {field: copy.deepcopy(value) for field, value in decision.items()
                 if field not in _IDENTITY_FIELDS and (field not in source or value != source[field])}
        if kind == "comments":
            original_text = source.get("original_text", source.get("text", ""))
            if "original_text" in decision and decision["original_text"] != original_text:
                _fail("清洗记录改写了原文")
            record["original_text"] = original_text
            if decision.get("text") != source.get("text") and "text" in decision:
                audit["cleaned_text"] = copy.deepcopy(decision["text"])
            _attach_parent(record, parents, decision.get("parent_evidence_id"))
        record["keep"] = copy.deepcopy(decision.get("keep"))
        record["_raw_evidence_processing"] = audit
        pending = decision.get("analysis_method") == "pending"
        phase = ("retained" if decision.get("keep") is True else "removed" if decision.get("keep") is False else "undecided")
        grouped["undecided" if pending else phase].append(record)
    if seen != set(index):
        _fail("清洗结果未覆盖全部原始输入")
    return [_set(kind, phase, records, parents=parents if kind == "comments" else None)
            for phase, records in grouped.items() if records or phase != "undecided"]


def _survey_sets(payload, rows, root):
    normalized = payload.get("rows") if isinstance(payload.get("rows"), list) else rows
    normalized = _records(normalized if normalized is not None else [], "规范化问卷")
    sets, sources = [], []
    source = payload.get("source") or {}
    if not isinstance(source, dict):
        _fail("问卷来源登记格式无效")
    # Missing/inapplicable questionnaires are availability reports, not adopted
    # evidence. load_survey deliberately returns no rows or source binding for
    # them; leave the workflow free to wait for a matching questionnaire.
    # Ready inputs and any existing binding still undergo strict verification.
    if (payload.get("status") in {"missing", "not_applicable"}
            and not normalized and not rows and not payload.get("sample_size")
            and not source.get("sha256")):
        return sets, sources
    source_path = source.get("path")
    is_xlsx = isinstance(source_path, str) and Path(source_path).suffix.lower() == ".xlsx"
    if is_xlsx and payload.get("synthetic") is not True:
        if not _hash(source.get("sha256")):
            _fail("原始问卷没有SHA256绑定")
        path = _path(source_path, root, external=True)
        _, digest = _read(path, source["sha256"])
        header, answers = _read_xlsx(path)
        if not isinstance(header, dict):
            _fail("原始问卷表头格式无效")
        _records(answers, "原始问卷")
        if len(answers) != len(normalized):
            _fail("原始问卷与规范化答卷数量不一致")
        columns = list(dict.fromkeys([*header, *(key for answer in answers for key in answer)]))
        # A/B are shown as identity fields; every remaining source column is
        # preserved, including elapsed time, source details and the original IP.
        # These original questionnaire values are not authentication secrets.
        columns = [key for key in columns if key not in {"A", "B"}]
        headers = {key: str(header.get(key) or "未命名原字段") for key in columns}
        records = []
        base_id = source.get("evidence_id") or "survey:" + digest[:16]
        for number, answer in enumerate(answers, 1):
            identifier = answer.get("A")
            evidence_id = f"{base_id}:{identifier}" if identifier not in (None, "") else f"{base_id}:row:{number}"
            record = {"id": copy.deepcopy(identifier), "evidence_id": evidence_id,
                      "submitted_at": copy.deepcopy(answer.get("B")), "source_record": number,
                      "raw": {column: copy.deepcopy(answer.get(column)) for column in columns}, "synthetic": False}
            records.append(record)
        _read(path, digest)  # Reject a source replaced while its XLSX was parsed.
        sets.append(_set("survey", "raw", records, label="原始问卷完整答卷：全部原题代码与原始元信息", headers=headers))
        sources.append({"path": str(path), "sha256": digest, "kind": "questionnaire"})
    # Questionnaire normalization is analysis preparation, not an independently
    # performed cleaning stage. Do not export the derived 15 fields as a second
    # "cleaned questionnaire", or mislabel them as original full answers.
    return sets, sources


def _verify_existing(existing, sources, root):
    current = {source["path"]: source for source in sources}
    for previous in existing:
        if not _hash(previous.get("sha256")) or previous.get("kind") not in {"bundle", "questionnaire", "report_snapshot", "task_input"}:
            _fail("已有原始证据来源校验值无效")
        path = _path(previous.get("path"), root, external=previous.get("kind") == "questionnaire")
        source = current.get(str(path))
        if source is None or source["kind"] != previous["kind"] or source["sha256"] != previous["sha256"].lower():
            _fail("已有原始证据来源已漂移")


def _registered_input(state, root, stage):
    """Read one published input snapshot, bound to its registered JSON hash.

    ``results`` sometimes contains only a summary, and an unregistered cache
    file may be stale. Neither is a substitute for the original input rows.
    """
    registered = [item for item in state.get("artifacts", [])
                  if isinstance(item, dict) and item.get("stage") == stage
                  and item.get("media_type") == "application/json"]
    if not registered:
        return None, None
    if len(registered) != 1:
        _fail("阶段原始输入登记不唯一")
    artifact = registered[0]
    snapshot_id = artifact.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", snapshot_id):
        _fail("阶段原始输入没有有效快照编号")
    artifact_path = _path(artifact.get("path"), root)
    data, _ = _read(artifact_path, artifact.get("sha256"))
    snapshot_path = _path(root / "history" / f"{stage}_{snapshot_id}.json", root)
    snapshot_data, digest = _read(snapshot_path)
    try:
        published = json.loads(data.decode("utf-8-sig"))
        snapshot = json.loads(snapshot_data.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        _fail("阶段原始输入快照不是有效JSON")
    if (not isinstance(snapshot, dict) or not isinstance(published, dict)
            or snapshot.get("snapshot_id") != snapshot_id or snapshot.get("stage") != stage
            or not isinstance(snapshot.get("payload"), dict)
            or published.get("stage") != stage or published.get("payload") != snapshot["payload"]
            or snapshot.get("rows") is not None and published.get("rows") != snapshot["rows"]):
        _fail("阶段原始输入与已登记快照不一致")
    return snapshot, {"path": str(snapshot_path), "sha256": digest, "kind": "report_snapshot"}


def _dependency(stage, *, wave=None, kinds=(), phases=(), role="supporting_raw_inputs", **extra):
    value = {"stage": stage, "record_types": list(kinds), "phases": list(phases), "role": role, **extra}
    if wave is not None:
        value["wave"] = wave
    return value


def _task_input_context(state, root, stage):
    """Actual user inputs/decision events; never generated research prose."""
    sources = []
    if stage == "selection":
        decision = state.get("selection_decision") or state.get("decision")
        records = [{"raw": copy.deepcopy(decision)}] if isinstance(decision, dict) and decision else []
        label = "实际选品操作记录；不含市场样本或分析结论"
    else:
        fields = ("id", "project_id", "category", "mode", "created_at", "synthetic")
        record = {key: copy.deepcopy(state[key]) for key in fields if key in state}
        scope = state.get("category_scope")
        if isinstance(scope, dict):
            allowed = ("original_request", "category", "description", "geography", "exclusions", "confirmed_by", "confirmed_at")
            actual = {key: copy.deepcopy(scope[key]) for key in allowed if key in scope}
            if actual:
                record["category_scope"] = actual
            path = root / "confirmed_scope.json"
            if path.is_file() and scope.get("status") == "confirmed":
                raw, digest = _read(path)
                try:
                    stored = json.loads(raw.decode("utf-8-sig"))
                except (ValueError, UnicodeError):
                    _fail("范围确认原始记录不是有效JSON")
                if stored != scope:
                    _fail("范围确认原始记录与任务输入不一致")
                sources.append({"path": str(path.resolve()), "sha256": digest, "kind": "task_input"})
        records = [{"raw": record}] if record else []
        label = "实际任务输入与范围确认；不含生成的任务书或市场样本"
    item = _set("records", "raw", records, label=label)
    item["data_scope"] = "operation_input"
    return {"sets": [item], "sources": sources, "counts": {"records.raw": len(records)},
            "dependencies": [_dependency(stage, kinds=("records",), phases=("raw",), role="actual_operation_input")],
            "availability": "available" if records else "no_verified_original_inputs",
            "input_scope": "actual_operation_inputs_only"}


def _extended_context(state, root, stage):
    """Hydrate the supporting source pool, separate from an analysis sample.

    The entire raw input pool is intentionally distinguishable from selected
    scoring evidence. Excluded/removed records are not represented as having
    contributed to the conclusion, and analysis rows are never copied here.
    """
    if stage in {"brief", "scope", "selection"}:
        return _task_input_context(state, root, stage)
    if stage == "acceptance":
        bundle, source = _load_bundle(state, root, 1, _existing_sources(state, stage))
        if bundle is None:
            return {"sets": [], "sources": [], "counts": {},
                    "dependencies": [_dependency("collection_wave1", wave=1, kinds=("comments", "videos"),
                        phases=("raw",), role="acceptance_supporting_raw_inputs")],
                    "availability": "no_verified_original_inputs",
                    "input_scope": "acceptance_supporting_original_comment_pool"}
        comments = [] if bundle is None else copy.deepcopy(bundle.get("comments", []))
        parents = [] if bundle is None else copy.deepcopy(bundle.get("videos", []))
        records = [_attach_parent(row, parents) for row in comments]
        item = _set("comments", "raw", records, parents=parents,
                    label="验收统计对应的第一波社交平台原始评论；仅展示原文")
        item["origin_stage"] = "collection_wave1"
        item["wave"] = 1
        item["data_scope"] = "supporting_raw_inputs"
        return {"sets": [item], "sources": [source] if source else [],
                "counts": {"comments.raw": len(records)},
                "dependencies": [_dependency("collection_wave1", wave=1, kinds=("comments", "videos"),
                    phases=("raw",), role="acceptance_supporting_raw_inputs")],
                "availability": "available" if bundle is not None else "no_verified_original_inputs",
                "input_scope": "acceptance_supporting_original_comment_pool"}
    content = re.fullmatch(r"content_review_w([12])_([a-zA-Z0-9_]+)", str(stage))
    if content:
        wave, platform = int(content[1]), content[2]
        bundle, source = _load_bundle(state, root, wave, _existing_sources(state, stage))
        kind = "products" if platform in {"jd", "taobao", "tmall", "jingdong"} else "videos"
        records = [] if bundle is None else [copy.deepcopy(row) for row in bundle.get(kind, []) if _platform(row) == platform]
        origin = f"collection_wave{wave}" if kind == "products" else f"videos_wave{wave}"
        return {"sets": [_set(kind, "raw", records, label="内容审核对应平台的原始输入")],
                "sources": [source] if source else [], "counts": {f"{kind}.raw": len(records)},
                "dependencies": [_dependency(origin, wave=wave, kinds=(kind,), phases=("raw",), platform=platform)],
                "availability": "available" if bundle is not None else "no_verified_original_inputs",
                "input_scope": "platform_source_pool_not_review_results"}
    if stage in {"product_form_discovery", "taxonomy_wave1"}:
        wave = 1
        kinds = ("products",) if stage == "product_form_discovery" else ("products", "comments", "videos")
        bundle, source = _load_bundle(state, root, wave, _existing_sources(state, stage))
        sets = []
        for kind in kinds:
            records = [] if bundle is None else copy.deepcopy(bundle.get(kind, []))
            if kind == "comments" and bundle is not None:
                records = [_attach_parent(row, bundle.get("videos", [])) for row in records]
            sets.append(_set(kind, "raw", records))
        return {"sets": sets, "sources": [source] if source else [],
                "counts": {f"{item['record_type']}.raw": len(item['records']) for item in sets},
                "dependencies": [_dependency("collection_wave1", wave=wave, kinds=kinds, phases=("raw",))],
                "availability": "available" if bundle is not None else "no_verified_original_inputs",
                "input_scope": "original_source_pool_not_generated_classification"}
    match = re.fullmatch(r"(expectations|evidence|industrial|scoring)_wave([12])", str(stage))
    if stage in {"wave1", "wave2", "planning"}:
        waves = (1, 2) if stage == "planning" else (int(stage[-1]),)
        include_survey = True
    elif match:
        waves = (int(match[2]),)
        include_survey = match[1] in {"industrial", "scoring"}
    else:
        return None
    sets, sources, dependencies, missing = [], [], [], []
    if stage == "planning":
        for input_stage in ("brief", "selection"):
            context = _task_input_context(state, root, input_stage)
            for item in context["sets"]:
                item["origin_stage"] = input_stage
                item["data_scope"] = "operation_input"
            sets.extend(context["sets"])
            sources.extend(context["sources"])
            dependencies.extend(context["dependencies"])
    elif stage == "wave1":
        context = _task_input_context(state, root, "brief")
        for item in context["sets"]:
            item["origin_stage"] = "brief"
        sets.extend(context["sets"])
        sources.extend(context["sources"])
        dependencies.extend(context["dependencies"])
    elif stage == "wave2":
        context = _task_input_context(state, root, "selection")
        for item in context["sets"]:
            item["origin_stage"] = "selection"
        sets.extend(context["sets"])
        sources.extend(context["sources"])
        dependencies.extend(context["dependencies"])
    for wave in waves:
        kinds = ("comments",) if match and match[1] == "expectations" else ("products", "comments")
        for kind in kinds:
            dependency_stage = f"products_cleaning_wave{wave}" if kind == "products" else ("cleaning_wave1" if wave == 1 else "cleaning")
            snapshot, snapshot_source = _registered_input(state, root, dependency_stage)
            dependencies.append(_dependency(dependency_stage, wave=wave, kinds=(kind,), phases=("retained", "removed", "undecided")))
            if snapshot is None:
                missing.append(dependency_stage)
                bundle, bundle_source = _load_bundle(state, root, wave, _existing_sources(state, f"collection_wave{wave}"))
                if bundle is not None:
                    original = copy.deepcopy(bundle.get(kind, []))
                    sets.append(_set(kind, "raw", original, label="原始输入；该阶段清洗结果未登记"))
                    sets[-1]["wave"] = wave
                    sets[-1]["origin_stage"] = f"collection_wave{wave}"
                    sets[-1]["data_scope"] = "supporting_raw_inputs"
                    sources.append(bundle_source)
                continue
            context = load_raw_evidence_context(state, root, dependency_stage, snapshot["payload"], snapshot.get("rows"), verify_existing=True)
            for item in context["sets"]:
                item["origin_stage"] = dependency_stage
                item["wave"] = wave
                item["data_scope"] = "supporting_raw_inputs"
            sets.extend(context["sets"])
            sources.extend([snapshot_source, *context["sources"]])
        # Video/post content is the source context for social comments. Keep
        # the complete original record set separate from screened/AI fields.
        if not (match and match[1] == "expectations"):
            bundle, bundle_source = _load_bundle(state, root, wave, _existing_sources(state, f"collection_wave{wave}"))
            dependencies.append(_dependency(f"videos_wave{wave}", wave=wave, kinds=("videos",), phases=("raw",)))
            if bundle is None:
                missing.append(f"videos_wave{wave}")
            else:
                video_rows = copy.deepcopy(bundle.get("videos", []))
                video_set = _set("videos", "raw", video_rows, label="对应波次发布内容原始资料")
                video_set["wave"] = wave
                video_set["origin_stage"] = f"videos_wave{wave}"
                video_set["data_scope"] = "supporting_raw_inputs"
                sets.append(video_set)
                sources.append(bundle_source)
    if include_survey:
        dependencies.append(_dependency("survey", kinds=("survey",), phases=("raw",)))
        snapshot, snapshot_source = _registered_input(state, root, "survey")
        if snapshot is None:
            missing.append("survey")
        else:
            context = load_raw_evidence_context(state, root, "survey", snapshot["payload"], snapshot.get("rows"), verify_existing=True)
            for item in context["sets"]:
                item["origin_stage"] = "survey"
                item["data_scope"] = "supporting_raw_inputs"
            sets.extend(context["sets"])
            sources.extend([snapshot_source, *context["sources"]])
            if not context["sets"]:
                missing.append("survey_original_workbook")
    counts = {}
    for item in sets:
        key = f"{item['record_type']}.{item['phase']}"
        counts[key] = counts.get(key, 0) + len(item["records"])
    unique_sources = {source["path"]: source for source in sources}
    return {"sets": sets, "sources": list(unique_sources.values()), "counts": counts,
            "dependencies": dependencies, "missing_dependencies": missing,
            "availability": "partial" if missing and sets else "available" if sets else "no_verified_original_inputs",
            "input_scope": "supporting_raw_input_pool_not_exact_scoring_sample"}


def load_raw_evidence_context(state, run_root, stage, payload, rows=None, *, verify_existing=False):
    """Return independent full-record sets and verified source fingerprints.

    No discovery/globbing, database access, source mutation, or redaction occurs.
    Missing legacy fixture bundles return empty sets only when there is no
    binding to an existing source. A known but broken source always fails.
    """
    if not isinstance(state, dict) or not isinstance(payload, dict):
        _fail("任务或报告结构无效")
    root = Path(run_root).resolve()
    if stage != "survey" and stage not in _STAGES:
        result = _extended_context(state, root, stage)
        if result is None:
            return {"sets": [], "sources": [], "counts": {}}
        existing = _existing_sources(state, stage)
        if verify_existing and existing:
            _verify_existing(existing, result["sources"], root)
        return result
    existing = _existing_sources(state, stage)
    if stage == "survey":
        sets, sources = _survey_sets(payload, rows, root)
        wave = None
        kinds = ("survey",)
        input_scope = "complete_original_questionnaire"
    else:
        wave, kind = _STAGES[stage]
        bundle, source = _load_bundle(state, root, wave, existing)
        if bundle is None:
            kinds = ("products", "comments", "videos") if kind == "collection" else ("videos",) if kind == "videos" else (kind,)
            return {"sets": [], "sources": [], "counts": {},
                    "dependencies": [_dependency(stage, wave=wave, kinds=kinds, role="stage_source_records")],
                    "availability": "no_verified_original_inputs", "input_scope": "complete_stage_source_records"}
        sources = [source]
        if kind == "collection":
            products, comments, parents = (bundle.get(key, []) for key in ("products", "comments", "videos"))
            if rows is not None and rows != products:
                _fail("采集报告商品行与完整原始商品不一致")
            for name in ("products", "comments", "videos"):
                count = payload.get(name[:-1] + "_count" if name != "videos" else "video_count")
                if count is not None and (isinstance(count, bool) or count != len(bundle.get(name, []))):
                    _fail("采集报告计数与完整原始输入不一致")
            linked = [_attach_parent(copy.deepcopy(row), parents) for row in comments]
            sets = [_set("products", "raw", products), _set("comments", "raw", linked, parents=parents)]
            archived = bundle.get("archived_ecommerce_comments", [])
            if archived:
                sets.append(_set("comments", "excluded_archive", _records(archived, "停用评论归档"), label="停用电商评价归档，不参与分析"))
            kinds = ("products", "comments", "videos")
            input_scope = "complete_collection_source_records"
        elif kind == "videos":
            videos = bundle.get("videos", [])
            if rows is not None and rows != videos:
                _fail("发布内容报告行与原始发布内容不一致")
            sets = [_set("videos", "raw", videos)]
            kinds = ("videos",)
            input_scope = "complete_original_content_records"
        else:
            sets = _clean_sets(kind, bundle, payload, rows)
            kinds = (kind,)
            input_scope = "complete_original_records_grouped_by_persisted_cleaning_outcome"
    if verify_existing and existing:
        _verify_existing(existing, sources, root)
    counts = {}
    for item in sets:
        key = f"{item['record_type']}.{item['phase']}"
        counts[key] = counts.get(key, 0) + len(item["records"])
    dependencies = [_dependency(stage, wave=wave, kinds=kinds, phases=tuple(dict.fromkeys(item["phase"] for item in sets)),
                                role="stage_source_records")]
    if stage == "survey" and not sets:
        availability = "no_verified_original_inputs"
    else:
        availability = "available"
    return {"sets": sets, "sources": sources, "counts": counts, "dependencies": dependencies,
            "availability": availability, "input_scope": input_scope}
