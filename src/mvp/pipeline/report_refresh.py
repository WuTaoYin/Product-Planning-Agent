"""Refresh presentation files from registered immutable report snapshots only.

No collectors, analysis functions, application startup, or workflow transitions
are invoked here. New files are published only after every requested report has
been generated and the registry has been rechecked inside store.mutate.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from pathlib import Path

from . import store
from .reports import RAW_WORD_CACHE_VERSION, REPORT_FORMAT_VERSION, generate_report


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_idle_completed(state: dict, *, allow_paused: bool = False, stages=None) -> None:
    paused = allow_paused and state.get("status") == "waiting_product_confirmation"
    if not paused and state.get("status") not in {"completed", "completed_with_gaps"}:
        raise ValueError("仅已完成的调研任务可刷新报告；执行中或等待中的任务不可刷新")
    if paused:
        if not isinstance(stages, list) or not stages:
            raise ValueError("等待选品任务必须明确指定非空的已完成报告节点列表")
        owner = state.get("execution_owner") or {}
        if owner.get("state") != "released" or store.execution_owner_status(owner) != "dead":
            raise ValueError("原执行器须已释放，且其进程已确认退出，才能刷新等待选品报告")
        dispatch = state.get("agent_dispatch") or {}
        if dispatch.get("status") in {"pending", "queued", "running", "unknown"} or dispatch.get("requires_reconciliation"):
            raise ValueError("内部调度尚未结束或需要核对，不能刷新等待选品报告")
    if (state.get("execution_owner") or {}).get("state") == "running":
        raise ValueError("任务仍有执行器持有，不能刷新报告")
    if any(stage.get("status") == "running" for stage in state.get("stages", [])):
        raise ValueError("仍有节点在执行，不能刷新报告")


def _registered(state: dict, key: str) -> list[dict]:
    return [item for item in state.get("artifacts", []) if item.get("stage") == key]


def _stage_basis(state: dict, key: str, *, allow_paused: bool = False) -> str:
    paused = allow_paused and state.get("status") == "waiting_product_confirmation"
    if paused and key == "selection":
        raise ValueError("选品确认仍待用户决定，不能刷新选品节点")
    matches = [item for item in state.get("stages", []) if item.get("key") == key]
    if matches and (len(matches) != 1 or matches[0].get("status") != "completed"):
        raise ValueError(f"节点 {key} 尚未完成，不能刷新其报告")
    if paused and not matches:
        parent = {"videos_wave1": "collection_wave1",
                  "product_form_discovery": "collection_wave1",
                  "taxonomy_wave1": "collection_wave1",
                  "products_cleaning_wave1": "cleaning_wave1",
                  "expectations_wave1": "cleaning_wave1"}.get(key)
        parents = [item for item in state.get("stages", []) if item.get("key") == parent] if parent else []
        if len(parents) != 1 or parents[0].get("status") != "completed":
            raise ValueError(f"辅助节点 {key} 没有明确且已完成的支持节点，不能刷新")
        return f"completed_parent_stage:{parent}"
    # Some published auxiliary reports have no separate workflow node. Their
    # completion follows the completed run and its registered immutable snapshot.
    return "completed_stage" if matches else "completed_run_registered_auxiliary_snapshot"


def _execution_context(state: dict) -> dict:
    settings = state.get("settings") or {}
    decision = state.get("selection_decision") or state.get("decision") or {}
    return {"selection_mode": settings.get("selection_mode", "manual"),
            "selection_authorization": settings.get("selection_authorization"),
            "selected": state.get("selected"), "selection_decision": copy.deepcopy(decision),
            "note": "分析提供方默认确认建议不改变本次执行关卡；实际执行以本任务授权与选品记录为准。"}


def _title(state: dict, key: str) -> str:
    titles = {"brief": "研究任务书", "scope": "品类与范围确认记录", "acceptance": "平台采集数量与验收数据",
              "survey": "问卷质量与消费者统计报告",
              "cleaning_wave1": "第1波评论清洗报告", "cleaning": "第2波评论清洗报告",
              "wave1": "第一波完整品类评估报告", "wave2": "第二波单品深度分析报告",
              "planning": "新品商品企划书", "selection": "选品决定与授权记录"}
    return titles.get(key) or next((item["title"] for item in state.get("stages", [])
                                   if item.get("key") == key), key.replace("_", " ") + " 阶段报告")


def _paused_refresh_state(state: dict) -> dict:
    """Protect the paused workflow and original inputs throughout rendering."""
    return {key: copy.deepcopy(state.get(key)) for key in (
        "status", "selected", "decision", "selection_decision", "settings", "inputs",
        "survey_path", "category", "project_id", "category_scope", "stages", "results",
        "execution_owner", "agent_dispatch")}


def refresh_reports(run_id: str, stages: list[str] | None = None, *, allow_paused: bool = False) -> dict:
    """Regenerate registered reports without recalculating or changing inputs.

    Returns the updated run plus the refresh audit. On any generation,
    integrity, or concurrency error the previous artifact registry is unchanged;
    unpublished files may remain solely in the unique refresh directory.
    """
    if type(allow_paused) is not bool:
        raise ValueError("allow_paused 必须是布尔值")
    state = store.get(run_id)
    _assert_idle_completed(state, allow_paused=allow_paused, stages=stages)
    paused_state = _paused_refresh_state(state) if state.get("status") == "waiting_product_confirmation" else None
    if stages is not None and (not isinstance(stages, list) or not stages):
        raise ValueError("stages 必须是非空节点列表，或省略以刷新全部已登记报告")
    if stages is not None and any(not isinstance(key, str) for key in stages):
        raise ValueError("stages 中的节点名称必须是字符串")
    registered_keys = [a.get("stage") for a in state.get("artifacts", [])]
    materializable = {"scope", "scoring_wave1", "scoring_wave2", "acceptance"}
    missing_completed = [node.get("key") for node in state.get("stages", [])
                         if node.get("key") in materializable and node.get("status") == "completed"
                         and node.get("key") not in registered_keys]
    if "acceptance" not in registered_keys and isinstance(state.get("results", {}).get("acceptance"), dict):
        missing_completed.append("acceptance")
    keys = list(dict.fromkeys(stages if stages is not None else [*registered_keys, *missing_completed]))
    excluded_derived = []
    if stages is None:
        for key in list(keys):
            # Acceptance files are derived platform exports, not stage reports.
            # Unknown/ordinary stages without snapshots still fail closed below.
            if (key == 'acceptance' and all(not a.get('snapshot_id') for a in _registered(state, key))
                    and not isinstance(state.get("results", {}).get("acceptance"), dict)):
                keys.remove(key)
                excluded_derived.append({'stage': key, 'reason': 'derived_export_without_report_snapshot'})
    if not keys:
        raise ValueError("任务没有可刷新的已登记报告")
    run_root = store.run_dir(run_id).resolve()
    history_root = (run_root / "history").resolve()
    sources = []
    for key in keys:
        if not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,70}", key):
            raise ValueError("报告节点名称无效")
        basis = _stage_basis(state, key, allow_paused=allow_paused)
        previous = _registered(state, key)
        old_artifacts = copy.deepcopy(previous)
        if (key == "acceptance" and previous and all(not item.get("snapshot_id") for item in previous)
                and isinstance(state.get("results", {}).get("acceptance"), dict)):
            previous = []
        generated_snapshot = False
        if not previous:
            node = next((item for item in state.get("stages", []) if item.get("key") == key), None)
            stage_completed = bool(node and node.get("status") == "completed")
            acceptance_completed = key == "acceptance" and isinstance(state.get("results", {}).get("acceptance"), dict)
            if key not in materializable or not (stage_completed or acceptance_completed):
                raise ValueError(f"节点 {key} 没有已登记报告")
            if key == "scope":
                scope = state.get("category_scope")
                if not isinstance(scope, dict) or scope.get("status") != "confirmed":
                    raise ValueError("范围确认原始记录尚未完成")
                payload = {"confirmed_scope": copy.deepcopy(scope)}
            else:
                payload = state.get("results", {}).get(key)
                if not isinstance(payload, dict):
                    raise ValueError(f"节点 {key} 没有已保存的接入结果")
            snapshot_id = uuid.uuid4().hex
            snapshot_path = (history_root / f"{key}_{snapshot_id}.json").resolve()
            snapshot_path.write_text(json.dumps({"snapshot_id": snapshot_id, "stage": key,
                "payload": payload, "rows": None}, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            previous = []
            generated_snapshot = True
            snapshot_source = {"stage": key, "snapshot_id": snapshot_id, "snapshot_path": str(snapshot_path),
                "snapshot_sha256": _digest(snapshot_path),
                "analysis_payload_sha256": hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest(),
                "completion_basis": basis, "old_artifacts": old_artifacts, "payload": payload,
                "rows": None, "presentation_snapshot_generated": True}
            sources.append(snapshot_source)
            continue
        snapshot_ids = {item.get("snapshot_id") for item in previous}
        if len(snapshot_ids) != 1:
            raise ValueError(f"节点 {key} 的登记快照不唯一")
        snapshot_id = next(iter(snapshot_ids))
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", snapshot_id):
            raise ValueError(f"节点 {key} 缺少有效的已登记快照编号")
        for item in previous:
            path = Path(item["path"]).resolve()
            if not path.is_relative_to(run_root) or not path.is_file() or _digest(path) != item.get("sha256"):
                raise ValueError(f"节点 {key} 的已登记文件完整性检查失败")
        path = (history_root / f"{key}_{snapshot_id}.json").resolve()
        if not path.is_relative_to(history_root) or not path.is_file():
            raise ValueError(f"节点 {key} 的已登记历史快照不存在")
        snapshot_bytes = path.read_bytes()
        snapshot = json.loads(snapshot_bytes)
        if (snapshot.get("snapshot_id") != snapshot_id or snapshot.get("stage") != key
                or not isinstance(snapshot.get("payload"), dict)
                or snapshot.get("rows") is not None and not isinstance(snapshot["rows"], list)):
            raise ValueError(f"节点 {key} 的历史快照结构不匹配")
        if generated_snapshot:
            continue
        sources.append({"stage": key, "snapshot_id": snapshot_id, "snapshot_path": str(path),
                        "snapshot_sha256": hashlib.sha256(snapshot_bytes).hexdigest(),
                        "analysis_payload_sha256": hashlib.sha256(json.dumps(snapshot['payload'], ensure_ascii=False,
                            sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest(),
                        "completion_basis": basis, "old_artifacts": copy.deepcopy(previous),
                        "payload": snapshot["payload"], "rows": snapshot.get("rows")})
    refresh_id = uuid.uuid4().hex
    output = run_root / "artifacts" / f"report_refresh_{refresh_id}"
    if not output.resolve().is_relative_to(run_root):
        raise ValueError("报告输出目录必须位于当前任务目录内")
    output.mkdir(parents=True, exist_ok=False)
    created_at = store.utcnow()
    context = _execution_context(state)
    published = []
    raw_word_cache = {}
    seen_cache_paths = set()
    from .raw_evidence_word import FORMAT_VERSION as raw_word_format_version
    for item in state.get("artifacts", []):
        if (item.get("raw_evidence") is not True or item.get("word_content") != "raw_source_only"
                or item.get("media_type") != "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                or not isinstance(item.get("raw_set_fingerprint"), str)
                or item.get("raw_word_cache_version") != RAW_WORD_CACHE_VERSION
                or item.get("format_version") != raw_word_format_version):
            continue
        path = Path(item.get("path", "")).resolve()
        if (path.is_relative_to(run_root) and path.is_file() and _digest(path) == item.get("sha256")
                and str(path) not in seen_cache_paths):
            raw_word_cache.setdefault(item["raw_set_fingerprint"], []).append(copy.deepcopy(item))
            seen_cache_paths.add(str(path))
    for source in sources:
        from .raw_evidence_context import load_raw_evidence_context
        raw_context = load_raw_evidence_context(state, run_root, source["stage"], source["payload"],
                                                source["rows"], verify_existing=True)
        source["raw_evidence_sources"] = raw_context.get("sources", [])
        source["raw_evidence_counts"] = raw_context.get("counts", {})
        generated = generate_report(output, source["stage"], _title(state, source["stage"]),
                                    copy.deepcopy(source["payload"]), rows=copy.deepcopy(source["rows"]),
                                    execution_context=copy.deepcopy(context), raw_evidence_context=raw_context,
                                    raw_word_cache=raw_word_cache)
        if not generated:
            raise RuntimeError("报告刷新没有生成文件")
        for item in generated:
            path = Path(item["path"]).resolve()
            if (not path.is_relative_to(run_root) or not path.is_file() or _digest(path) != item.get("sha256")
                    or not path.is_relative_to(output.resolve()) and item.get("raw_evidence") is not True):
                raise RuntimeError("刷新报告文件完整性检查失败")
            item.update(stage=source["stage"], snapshot_id=source["snapshot_id"], created_at=created_at,
                        report_refresh_id=refresh_id, report_format_version=REPORT_FORMAT_VERSION)
        source["new_artifacts"] = generated
        published.extend(generated)
    inactive_nonraw_words = [copy.deepcopy(item) for item in state.get("artifacts", [])
        if item.get("media_type") == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        and item.get("raw_evidence") is not True and (paused_state is None or item.get("stage") in keys)]
    audit = {"id": refresh_id, "created_at": created_at, "report_format_version": REPORT_FORMAT_VERSION,
             "stages": keys, "execution_context": context, "excluded_derived_stages": excluded_derived,
             "deactivated_nonraw_word_artifacts": inactive_nonraw_words,
             "reports": [{k: copy.deepcopy(v) for k, v in source.items() if k not in {"payload", "rows"}}
                         for source in sources]}

    def publish(current):
        _assert_idle_completed(current, allow_paused=allow_paused, stages=stages)
        if paused_state is not None and _paused_refresh_state(current) != paused_state:
            raise ValueError("等待选品任务状态、执行归属或原始输入在刷新期间变化，取消发布")
        if _execution_context(current) != context:
            raise ValueError("任务选品或授权信息已变化，请重新刷新报告")
        current_inactive = [item for item in current.get("artifacts", [])
            if item.get("media_type") == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            and item.get("raw_evidence") is not True and (paused_state is None or item.get("stage") in keys)]
        if current_inactive != inactive_nonraw_words:
            raise ValueError("旧Word登记在刷新期间发生变化，取消发布")
        for source in sources:
            key = source["stage"]
            _stage_basis(current, key, allow_paused=allow_paused)
            if _registered(current, key) != source["old_artifacts"]:
                raise ValueError("已登记报告已被其他操作更新，请重新刷新")
            if _digest(Path(source["snapshot_path"])) != source["snapshot_sha256"]:
                raise ValueError("历史输入快照已变化，取消报告刷新")
            for raw_source in source.get("raw_evidence_sources", []):
                if _digest(Path(raw_source["path"])) != raw_source["sha256"]:
                    raise ValueError("原始数据在Word导出期间发生变化，取消登记")
            for item in source['old_artifacts'] + source['new_artifacts']:
                if _digest(Path(item['path'])) != item['sha256']:
                    raise ValueError("报告文件在刷新期间发生变化，取消登记")
        current["artifacts"] = [a for a in current.get("artifacts", [])
                                 if a.get("stage") not in keys and a not in inactive_nonraw_words] + published
        current.setdefault("report_refresh_history", []).append(copy.deepcopy(audit))
        # Original reports and their full registry entries remain recoverable.
        current.setdefault("report_history", []).extend(copy.deepcopy(audit["reports"]))
        if inactive_nonraw_words:
            current.setdefault("report_history", []).append({"stage": "legacy_nonraw_word_artifacts",
                "reason": "仅原始数据Word口径；旧文件保留于原路径但从当前阶段交付入口停用",
                "artifacts": copy.deepcopy(inactive_nonraw_words), "report_refresh_id": refresh_id})
        store.event(current, "已从登记历史快照刷新报告格式；未重算分析或更改流程状态",
                    report_refresh_id=refresh_id, report_format_version=REPORT_FORMAT_VERSION, stages=keys)

    updated = store.mutate(run_id, publish)
    return {"run": updated, "refresh": audit}
