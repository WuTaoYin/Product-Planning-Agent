"""Offline, audited repair of idle derived first-wave results.

This maintenance function has no HTTP entry point and starts no workers. It
keeps the collection, questionnaire, cleaning and descriptive evidence intact;
the normal DSH resume path is responsible for executing reopened stages later.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import uuid

from . import store


REOPENED_STAGES = frozenset({"industrial_wave1", "scoring_wave1", "wave1"})
REQUIRED_COMPLETED = frozenset({"collection_wave1", "survey", "products_cleaning_wave1",
                                "cleaning_wave1", "evidence_wave1", "wave1"})
PRESERVED_NAMES = {"bundle_w1.json": "collection", "cleaning_w1.json": "comment_cleaning",
                   "products_cleaning_w1.json": "product_cleaning"}
CURRENT_NAMES = ("industrial_w1.json", "analysis_input_w1.json", "external_result_w1.json")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _guard(state: dict) -> None:
    failed = state.get("status") == "failed"
    if state.get("status") not in {"waiting_product_confirmation", "failed"}:
        raise ValueError("第一波修复仅接受等待人工选品或明确的派生分析失败任务")
    if (state.get("settings") or {}).get("selection_mode") != "manual":
        raise ValueError("第一波修复要求明确的 manual 人工选品模式")
    if any(state.get(key) is not None for key in ("selected", "selection_decision", "decision")):
        raise ValueError("已经存在选品或选品决定，不能重开第一波分析")
    if (state.get("category_scope") or {}).get("status") != "confirmed":
        raise ValueError("研究范围须已确认，第一波修复不能代为确认")
    dispatch = state.get("agent_dispatch") or {}
    if (dispatch.get("status") in {"pending", "queued", "running", "unknown"}
            or dispatch.get("requires_reconciliation")
            or (dispatch.get("effect") or {}).get("phase") in {"applying", "unknown"}):
        raise ValueError("内部调度仍在执行或结果待核对，不能修复第一波")
    owner = state.get("execution_owner") or {}
    if owner.get("state") != "released" or store.execution_owner_status(owner) != "dead":
        raise ValueError("原执行器须已释放且进程已确认退出，不能并发修复第一波")
    stages = state.get("stages", [])
    if any(stage.get("status") == "running" and not (failed and stage.get("key") == "wave1")
           for stage in stages):
        raise ValueError("仍有节点在执行，不能修复第一波")
    by_key = {}
    required_nodes = REQUIRED_COMPLETED - {"products_cleaning_wave1"}
    for key in required_nodes | REOPENED_STAGES:
        matches = [stage for stage in stages if stage.get("key") == key]
        if len(matches) != 1:
            raise ValueError(f"第一波节点 {key} 缺失或不唯一")
        by_key[key] = matches[0]
        if key in required_nodes - ({"wave1"} if failed else set()) and matches[0].get("status") != "completed":
            raise ValueError(f"第一波支持节点 {key} 尚未完成，不能跳过原流程")
    if failed and not (by_key["industrial_wave1"].get("status") == "completed"
                       and by_key["scoring_wave1"].get("status") == "failed"
                       and by_key["wave1"].get("status") in {"running", "failed"}):
        raise ValueError("失败任务仅允许工业对照已完成、分析接入失败且 wave1 为死亡执行器悬挂父节点的情形")
    product_nodes = [stage for stage in stages if stage.get("key") == "products_cleaning_wave1"]
    if len(product_nodes) > 1 or any(stage.get("status") != "completed" for stage in product_nodes):
        raise ValueError("辅助产品清洗节点如存在，必须唯一且已完成")
    product_result = state.get("results", {}).get("products_cleaning_wave1")
    if not isinstance(product_result, dict) or product_result.get("semantic_status") != "completed":
        raise ValueError("辅助产品清洗语义分析必须已完整完成")
    selections = [stage for stage in stages if stage.get("key") == "selection"]
    if len(selections) > 1 or any(stage.get("status") not in {"pending", "waiting"} for stage in selections):
        raise ValueError("人工选品关卡已变化，不能修复第一波")


def _inside(root: Path, value: str | Path) -> Path:
    path = Path(value).resolve()
    if not path.is_relative_to(root):
        raise ValueError("第一波报告路径超出当前任务目录，取消修复")
    return path


def _read(path: Path) -> tuple[bytes, dict]:
    if not path.is_file():
        raise ValueError(f"第一波原文件缺失：{path.name}")
    data = path.read_bytes()
    return data, {"path": str(path), "sha256": _digest(data), "bytes": len(data)}


def _write_exclusive(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
    if _digest(path.read_bytes()) != _digest(data):
        raise RuntimeError("第一波修复归档副本 SHA256 校验失败")


def _check_entry(item: dict) -> None:
    entries = item.get("declared_paths", [item.get("declared_path", item["path"])])
    if any(Path(entry).resolve() != Path(item["path"]) for entry in entries):
        raise ValueError("原文件入口路径在归档期间发生变化，取消第一波修复")


def _product_cleaning_basis(state: dict, root: Path) -> list[dict]:
    """Product cleaning is a registered auxiliary report on production runs."""
    key = "products_cleaning_wave1"
    result = state["results"][key]
    cleaning = json.loads((root / "products_cleaning_w1.json").read_bytes())
    if not isinstance(cleaning, dict) or cleaning.get("summary") != result:
        raise ValueError("产品清洗原文件与已完成结果不一致，不能复用辅助阶段")
    artifacts = [item for item in state.get("artifacts", []) if item.get("stage") == key]
    if not artifacts:
        raise ValueError("辅助产品清洗缺少已登记报告与原始快照")
    snapshot_ids = {item.get("snapshot_id") for item in artifacts}
    if (len(snapshot_ids) != 1 or not isinstance(next(iter(snapshot_ids)), str)
            or not re.fullmatch(r"[a-fA-F0-9]{32}", next(iter(snapshot_ids)))):
        raise ValueError("辅助产品清洗已登记原始快照不唯一或无效")
    preserved = []
    for artifact in artifacts:
        declared = Path(artifact["path"]).absolute()
        _, item = _read(_inside(root, declared))
        if item["sha256"] != artifact.get("sha256"):
            raise ValueError("辅助产品清洗已登记报告完整性校验失败")
        preserved.append({**item, "declared_path": str(declared), "kind": "product_cleaning_report"})
    snapshot_id = next(iter(snapshot_ids))
    declared = root / "history" / f"{key}_{snapshot_id}.json"
    data, item = _read(_inside(root, declared))
    snapshot = json.loads(data)
    payload = snapshot.get("payload") if isinstance(snapshot, dict) else None
    if (not isinstance(snapshot, dict) or snapshot.get("stage") != key or snapshot.get("snapshot_id") != snapshot_id
            or not isinstance(payload, dict) or payload.get("summary") != result):
        raise ValueError("辅助产品清洗原始快照与已登记完成结果不一致")
    preserved.append({**item, "declared_path": str(declared), "kind": "product_cleaning_report_snapshot"})
    return preserved


def prepare_first_wave_repair(run_id: str, reason: str) -> dict:
    """Archive then reopen only industrial/scoring/overall first-wave analysis.

    Publication is guarded again inside the atomic registry mutation. A failed
    integrity or race check leaves the original run unchanged; an unpublished,
    uniquely named archive may remain as evidence of the attempted repair.
    """
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 1500:
        raise ValueError("第一波修复必须有明确的技术原因（5至1500字）")
    state = store.get(run_id)
    _guard(state)
    identity = copy.deepcopy(state)
    declared_root = store.run_dir(run_id).absolute()
    root = declared_root.resolve()
    preserved = []
    for name, kind in PRESERVED_NAMES.items():
        declared = root / name
        _, item = _read(_inside(root, declared))
        preserved.append({**item, "declared_path": str(declared), "kind": kind, "wave": 1})
    if state.get("survey_path"):
        declared = Path(state["survey_path"]).absolute()
        _, item = _read(declared.resolve())
        preserved.append({**item, "declared_path": str(declared), "kind": "questionnaire"})
    preserved.extend(_product_cleaning_basis(state, root))

    # A path is copied once even if several artifact records point to it.
    files: dict[str, dict] = {}

    def register(path: Path, role: str, expected_sha256: str | None = None) -> None:
        declared = str(path.absolute())
        path = _inside(root, path)
        _, item = _read(path)
        if expected_sha256 is not None and item["sha256"] != expected_sha256:
            raise ValueError("第一波已登记报告文件完整性校验失败，未更改任务")
        key = str(path)
        if key in files:
            if files[key]["sha256"] != item["sha256"]:
                raise ValueError("原文件在归档准备期间发生变化，取消修复")
            files[key]["roles"].append(role)
            if declared not in files[key]["declared_paths"]:
                files[key]["declared_paths"].append(declared)
        else:
            files[key] = {**item, "roles": [role], "declared_paths": [declared]}

    optional_presence = {name: (root / name).exists() for name in CURRENT_NAMES}
    for name, exists in optional_presence.items():
        if exists:
            register(root / name, "current_derived_file")
    for index, artifact in enumerate(state.get("artifacts", [])):
        key = artifact.get("stage")
        if key not in REOPENED_STAGES:
            continue
        if not isinstance(artifact.get("sha256"), str) or not re.fullmatch(r"[a-fA-F0-9]{64}", artifact["sha256"]):
            raise ValueError("第一波已登记报告缺少有效 SHA256，取消修复")
        register(Path(artifact["path"]), f"artifact:{index}:{key}", artifact["sha256"])
        snapshot_id = artifact.get("snapshot_id")
        if snapshot_id is not None:
            if not isinstance(snapshot_id, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", snapshot_id):
                raise ValueError("第一波报告历史快照编号无效，取消修复")
            register(root / "history" / f"{key}_{snapshot_id}.json", f"report_snapshot:{key}")

    repair_id = uuid.uuid4().hex
    archive_entry = root / "history" / f"first_wave_repair_{repair_id}"
    archive = _inside(root, archive_entry)
    archive.mkdir(parents=True, exist_ok=False)
    copies = []
    for item in files.values():
        source = Path(item["path"])
        data, actual = _read(source)
        if actual["sha256"] != item["sha256"]:
            raise ValueError("原文件在归档准备期间发生变化，取消修复")
        target = _inside(root, archive / "files" / source.relative_to(root))
        _write_exclusive(target, data)
        copies.append(copy.deepcopy(item) | {"archived_path": str(target)})
    baseline = _inside(root, archive / "baseline.json")
    baseline_bytes = json.dumps({"run": state, "preserved_files": preserved, "file_archive": copies},
                                ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    _write_exclusive(baseline, baseline_bytes)
    request = {"id": repair_id, "reason": reason.strip(), "actor": "system_technical_repair",
        "prepared_at": store.utcnow(), "previous_status": state["status"],
        "baseline_path": str(baseline), "baseline_sha256": _digest(baseline_bytes),
        "preserved_files": preserved, "affected_files": copies,
        "collection_files": [item for item in preserved if item["kind"] == "collection"],
        "cleaning_files": [item for item in preserved if item["kind"] in {"comment_cleaning", "product_cleaning"}],
        "reopened_stages": sorted(REOPENED_STAGES),
        "policy": "derived_first_wave_only; preserve_collection_survey_cleaning_evidence_and_settings",
        "selection_policy": "manual_selection_remains_unconfirmed; no_automatic_second_wave"}

    def publish(current):
        _guard(current)  # Recheck worker death and every authorization at commit.
        if current != identity:
            raise ValueError("任务在归档期间发生变化，取消第一波修复")
        if declared_root.resolve() != root or archive_entry.resolve() != archive:
            raise ValueError("任务或归档目录入口在归档期间发生变化，取消第一波修复")
        for name, existed in optional_presence.items():
            if (root / name).exists() != existed:
                raise ValueError("当前派生文件清单在归档期间发生变化，取消修复")
        for item in [*preserved, *copies]:
            _check_entry(item)
            _, actual = _read(Path(item["path"]))
            if actual["sha256"] != item["sha256"] or actual["bytes"] != item["bytes"]:
                raise ValueError("原文件在归档期间发生变化，取消第一波修复")
        for item in copies:
            _, actual = _read(_inside(root, item["archived_path"]))
            if actual["sha256"] != item["sha256"]:
                raise ValueError("归档副本完整性校验失败，取消第一波修复")
        if _digest(baseline.read_bytes()) != request["baseline_sha256"]:
            raise ValueError("原任务快照完整性校验失败，取消第一波修复")
        current.setdefault("first_wave_repair_history", []).append(copy.deepcopy(request))
        for key in REOPENED_STAGES:
            current["results"].pop(key, None)
        current["artifacts"] = [item for item in current["artifacts"] if item.get("stage") not in REOPENED_STAGES]
        for stage in current["stages"]:
            if stage["key"] in REOPENED_STAGES:
                stage.update(status="pending", message="技术修复后仅重算第一波工业对照与融合分析；仍须人工选品",
                             started_at=None, finished_at=None)
        current["status"] = "interrupted"
        store.event(current, "第一波技术修复：" + reason.strip() + "；原采集、问卷、清洗、描述证据及人工选品关卡保留",
                    actor="system_technical_repair", first_wave_repair_id=repair_id)

    return store.mutate(run_id, publish)
