"""Audited repair of finished or failed analysis using preserved collections.

This never recollects, changes scoring configuration, or invents a user choice.
It preserves the already authorized second-wave test product and archives the
old results and files before reopening only the derived analysis stages.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import uuid

from . import store

KEYS = {"product_form_discovery", "taxonomy_wave1", "products_cleaning_wave1", "products_cleaning_wave2",
        "cleaning_wave1", "cleaning", "expectations_wave1", "expectations_wave2", "evidence_wave1",
        "evidence_wave2", "sampling_wave1", "sampling_wave2", "industrial_wave1", "industrial_wave2", "scoring_wave1", "scoring_wave2",
        "wave1", "wave2", "planning", "acceptance"}


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _guard(state):
    if state.get("status") not in {"completed", "completed_with_gaps", "failed"}:
        raise ValueError("分析修复只接受已完成或派生分析失败的任务，不能与执行中的任务并发")
    if state.get("status") == "failed":
        stages = {s.get("key"): s.get("status") for s in state.get("stages", [])}
        if (any(stages.get(key) != "completed" for key in ("collection_wave1", "collection_wave2"))
                or not any(stages.get(key) == "failed" for key in KEYS - {"acceptance"})):
            raise ValueError("失败任务须已完成两波采集且失败于派生分析，不能用分析修复跳过采集")
    dispatch = state.get("agent_dispatch") or {}
    if dispatch.get("status") in {"queued", "running", "unknown"} or dispatch.get("requires_reconciliation"):
        raise ValueError("内部调度仍在执行或待核对，不能修复分析")
    if ((state.get("execution_owner") or {}).get("state") == "running"
            or any(s.get("status") == "running" for s in state.get("stages", []))):
        raise ValueError("仍有执行器持有任务，不能修复分析")
    if not state.get("selected") or not state.get("selection_decision", state.get("decision")):
        raise ValueError("缺少原选品决定，不能保留单品验证对象")


def _identity(state):
    return {k: copy.deepcopy(state.get(k)) for k in
            ("status", "stages", "artifacts", "results", "selected", "settings", "selection_decision", "decision")}


def prepare_analysis_repair(run_id: str, reason: str) -> dict:
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 1500:
        raise ValueError("分析修复必须有明确的技术原因（5至1500字）")
    state = store.get(run_id)
    _guard(state)
    root = store.run_dir(run_id).resolve()
    bundles = []
    for wave in (1, 2):
        path = root / f"bundle_w{wave}.json"
        if not path.is_file():
            raise ValueError("两波原始采集文件必须完整，分析修复不会补采或伪造数据")
        data = json.loads(path.read_text(encoding="utf-8"))
        if wave == 2 and data.get("selected") != state["selected"]:
            raise ValueError("第二波原始采集与保留的验证对象不匹配")
        bundles.append({"wave": wave, "path": str(path), "sha256": _hash(path)})
    repair_id = uuid.uuid4().hex
    archive = root / "history" / f"analysis_repair_{repair_id}"
    archive.mkdir(parents=True, exist_ok=False)
    copies = []
    for index, item in enumerate(state.get("artifacts", [])):
        if item.get("stage") not in KEYS:
            continue
        source = Path(item["path"]).resolve()
        if not source.is_relative_to(root) or not source.is_file() or _hash(source) != item.get("sha256"):
            raise ValueError("原报告文件完整性校验失败，未更改分析状态")
        target = archive / "artifacts" / f"{index:04d}_{source.name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if _hash(target) != item["sha256"]:
            raise RuntimeError("修复前报告备份校验失败")
        copies.append({"artifact": copy.deepcopy(item), "archived_path": str(target)})
    baseline = archive / "baseline.json"
    store.write_json(baseline, {"run": state, "artifact_archive": copies, "collection_files": bundles})
    request = {"id": repair_id, "reason": reason.strip(), "actor": "system_technical_repair",
               "prepared_at": store.utcnow(), "baseline_path": str(baseline), "baseline_sha256": _hash(baseline),
               "preserved_selected": state["selected"], "collection_files": bundles,
               "selection_policy": "preserve_previous_authorized_test_product; no fabricated human confirmation",
               "policy": "recompute_derived_analysis_only; preserve_raw_collection_and_survey; unchanged_scoring"}
    identity = _identity(state)

    def invalidate(current):
        _guard(current)
        if _identity(current) != identity:
            raise ValueError("任务在备份期间发生变化，请重新准备修复")
        for item in bundles:
            if _hash(item["path"]) != item["sha256"]:
                raise ValueError("原始采集文件在备份期间发生变化，取消修复")
        current.setdefault("analysis_repair_history", []).append(request)
        for key in KEYS:
            current["results"].pop(key, None)
        current["artifacts"] = [a for a in current["artifacts"] if a.get("stage") not in KEYS]
        for stage in current["stages"]:
            if stage["key"] in KEYS:
                stage.update(status="pending", message="技术修复后重算派生分析，原始采集与授权选品保留",
                             started_at=None, finished_at=None)
        for key in ("cleaning_progress", "expectation_progress"):
            current.pop(key, None)
        current["status"] = "interrupted"
        current.pop("error", None)
        current.pop("waiting_reason", None)
        store.event(current, "分析技术修复：" + reason.strip() + "；原始采集、问卷、授权选品和旧结果快照均已保留",
                    actor="system_technical_repair", analysis_repair_id=repair_id)
    return store.mutate(run_id, invalidate)
