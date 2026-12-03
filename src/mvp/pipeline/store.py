"""Persistent research runs, separate from legacy data; explicit project/run context."""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import math
import os
import re
import socket
import threading
import uuid
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import Column, Integer, String, Text, select, update

from mvp import db


class ResearchRun(db.Base):
    __tablename__ = "research_run"
    id = Column(String(36), primary_key=True)
    project_id = Column(Integer, nullable=False, index=True)
    status = Column(String(64), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)
    payload = Column(Text, nullable=False)


_lock = threading.RLock()
_initialize_lock = threading.RLock()
_initialized_engine_ref = None
_INSTANCE_ID = uuid.uuid4().hex


def _host_name() -> str:
    return socket.gethostname().casefold()


def _process_info(pid: int) -> dict:
    """Return confirmed local liveness and a PID-reuse-resistant start token.

    Unknown/access-denied is deliberately not treated as dead. In particular,
    os.kill(pid, 0) must not be used on Windows, where kill has different rules.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return {"alive": None, "start_token": None}
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME))
        kernel.GetProcessTimes.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)  # query limited + synchronize
        if not handle:
            return {"alive": False if ctypes.get_last_error() in (87, 1168) else None, "start_token": None}
        try:
            wait = kernel.WaitForSingleObject(handle, 0)
            if wait == 0:  # The process handle is signaled after process exit.
                return {"alive": False, "start_token": None}
            if wait != 258:  # WAIT_TIMEOUT means the process is still running.
                return {"alive": None, "start_token": None}
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            token = None
            if kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                    ctypes.byref(kernel_time), ctypes.byref(user_time)):
                token = str((created.dwHighDateTime << 32) | created.dwLowDateTime)
            return {"alive": True, "start_token": token}
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # POSIX liveness probe only; never sends a signal.
    except OSError as exc:
        return {"alive": False if exc.errno == errno.ESRCH else None, "start_token": None}
    token = None
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        token = boot + ":" + stat[19]
    except (OSError, IndexError):
        pass
    return {"alive": True, "start_token": token}


def _current_execution_owner() -> dict:
    pid = os.getpid()
    return {"schema_version": 1, "host": _host_name(), "pid": pid,
            "process_start_token": _process_info(pid).get("start_token"), "instance_id": _INSTANCE_ID}


def _same_owner(owner: dict) -> bool:
    return (owner.get("host") == _host_name() and owner.get("pid") == os.getpid()
            and owner.get("instance_id") == _INSTANCE_ID)


def execution_owner_status(owner) -> str:
    """alive/dead/remote/unknown; only confirmed dead is automatically recovered."""
    if not isinstance(owner, dict) or not owner:
        return "unknown"
    if owner.get("host") != _host_name():
        return "remote"
    info = _process_info(owner.get("pid"))
    if info.get("alive") is False:
        return "dead"
    if info.get("alive") is not True:
        return "unknown"
    before, now = owner.get("process_start_token"), info.get("start_token")
    if before and now and before != now:
        return "dead"  # Same PID now belongs to a different process.
    return "alive"


def claim_execution(state: dict) -> None:
    """Call inside the atomic engine.start mutation, before marking running."""
    previous = state.get("execution_owner")
    if state.get("status") == "running":
        if not previous or (not _same_owner(previous) and execution_owner_status(previous) != "dead"):
            raise ValueError("任务仍由其他执行器持有或归属尚未核实，不能重复启动")
    now = utcnow()
    state["execution_owner"] = {**_current_execution_owner(), "state": "running", "claimed_at": now, "heartbeat_at": now}


def _refresh_owner(state: dict) -> None:
    owner = state.get("execution_owner")
    if not isinstance(owner, dict):
        return
    if state.get("status") == "running" and _same_owner(owner):
        owner["heartbeat_at"] = utcnow()
    elif state.get("status") != "running" and owner.get("state") == "running":
        owner.update(state="released", released_at=utcnow())


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(value: str) -> str:
    return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[REDACTED]", str(value))


def json_safe(obj):
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, Path):
        return str(obj)
    if hasattr(obj, "item"):
        return json_safe(obj.item())
    return obj


def initialize() -> None:
    """Run the shared database schema bootstrap for explicit callers."""
    global _initialized_engine_ref
    with _initialize_lock:
        engine = db.get_engine()
        if _initialized_engine_ref is not None and _initialized_engine_ref() is engine:
            return
        db.init_db()
        _initialized_engine_ref = weakref.ref(db.get_engine())


def root_dir() -> Path:
    return Path(os.environ.get("PIPELINE_RUNS_DIR", str(Path(db.DATA_DIR) / "runs"))).resolve()


def run_dir(run_id: str) -> Path:
    # Only IDs generated by this service may become directory components.
    uuid.UUID(run_id)
    from . import archive
    try:
        state = get(run_id)
    except KeyError:
        # Unregistered legacy/offline utilities retain their original layout.
        state = {"id": run_id}
    path = archive.resolve_run_path(state)
    path.mkdir(parents=True, exist_ok=True)
    return path


STAGES = [
    ("brief", "研究任务书与品类拆解"),
    ("collection_wave1", "第一波：电商/社交并行取证"),
    ("survey", "问卷适配与固定口径统计"),
    ("cleaning_wave1", "第一波：商品与评论AI清洗"),
    ("wave1", "第一波：完整排名与两张摘要云图"),
    ("selection", "人工确认具体选品"),
    ("collection_wave2", "第二波：单品竞品/视频/评论深挖"),
    ("survey_wave2", "第二波：已选单品消费者问卷"),
    ("cleaning", "商品与评论AI清洗及证据留存"),
    ("wave2", "第二波：痛点、人群、价格与机会"),
    ("planning", "产品定义与完整企划书"),
]


COLLECTION_CHANNEL_PLATFORMS = {
    "social": frozenset({"douyin", "xiaohongshu", "bilibili", "weibo"}),
    "commerce": frozenset({"taobao", "tmall", "jd"}),
}


def collection_channel(state: dict) -> str | None:
    """Expose persisted channel ownership, with conservative legacy inference."""
    settings = state.get("settings") or {}
    platforms = settings.get("platforms") or []
    if not isinstance(platforms, list) or not platforms or any(not isinstance(p, str) for p in platforms):
        return None
    declared = settings.get("collection_channel")
    if declared is not None:
        allowed = COLLECTION_CHANNEL_PLATFORMS.get(declared) if isinstance(declared, str) else None
        return declared if allowed and set(platforms) <= allowed else None
    return next((channel for channel, allowed in COLLECTION_CHANNEL_PLATFORMS.items()
                 if set(platforms) <= allowed), None)


def create(project_id: int, category: str, mode: str, settings: dict, survey_path: str | None,
           *, require_category_confirmation: bool = False) -> dict:
    if not db.get_project(project_id):
        raise ValueError("企划项目不存在，请先选择项目")
    initialize()
    rid = str(uuid.uuid4())
    track = settings.get("research_track")
    stage_definitions = STAGES
    if track == "category" or (settings.get("collection_channel") and track != "product"):
        stage_definitions = STAGES[:5]
    elif track == "product":
        stage_definitions = [STAGES[0], *STAGES[6:]]
    state = {
        "id": rid, "project_id": project_id, "category": category,
        "mode": mode, "synthetic": mode == "backtest", "status": "created",
        "selected": None, "settings": settings, "survey_path": survey_path,
        "created_at": utcnow(), "updated_at": utcnow(), "stages": [
            {"key": key, "title": title, "status": "pending", "message": "",
             "started_at": None, "finished_at": None} for key, title in stage_definitions
        ], "artifacts": [], "results": {}, "events": [], "inputs": [],
    }
    from . import archive
    state.update(archive.storage_for_run(project_id, rid, category, state["created_at"]))
    if survey_path and settings.get("survey_enabled", True) and Path(survey_path).is_file():
        source_path = Path(survey_path).resolve()
        with source_path.open("rb") as stream:
            content = stream.read(25 * 1024 * 1024 + 1)
        if not content or len(content) > 25 * 1024 * 1024:
            raise ValueError("问卷文件为空或超过25MB")
        digest = hashlib.sha256(content).hexdigest()
        snapshot = archive.resolve_run_path(state) / "inputs" / "initial_survey" / (digest + source_path.suffix.lower())
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(content)
        state["survey_path"] = str(snapshot)
        state["survey_path_origin"] = {"source_path": str(source_path), "source_sha256": digest,
                                       "snapshot_path": str(snapshot), "imported_at": utcnow(),
                                       "validation_status": "pending_analysis"}
        state["inputs"].append({"id": uuid.uuid4().hex, "kind": "survey", "name": source_path.name,
                                "path": str(snapshot), "sha256": digest, "platform": "用户问卷",
                                "created_at": utcnow()})
        write_json(snapshot.with_name("来源.json"), state["survey_path_origin"])
    elif settings.get("survey_enabled") is False:
        state["survey_path"] = None
    if settings.get("analysis_provider") == "evidence_v2":
        for stage in state["stages"]:
            if stage["key"] == "wave1":
                stage["title"] = "第一波：三源证据与研究候选"
            elif stage["key"] == "wave2":
                stage["title"] = "第二波：痛点、人群与价格验证假设"
    if track:
        prefix = "大类研究" if track == "category" else "单品研究"
        for stage in state["stages"]:
            if stage["title"].startswith(("第一波", "第二波")):
                stage["title"] = prefix + stage["title"][3:]
    if require_category_confirmation or track:
        from .scope import draft
        state["category_scope"] = draft(category)
        if track:
            state["category_scope"]["selection_note"] = (
                "确认具体商品和采集边界后，进入独立单品研究。" if track == "product"
                else "确认品类范围和采集边界后，进入跨品类比较。"
            )
        if track == "product":
            state["category_scope"]["questions"][0]["question"] = "要研究哪一个具体商品？可选建议，也可自行填写。"
        state["status"] = "waiting_category_confirmation"
        state["waiting_reason"] = "请先回答品类与范围问题并确认，软件才会开始采集和分析。"
        state["stages"].insert(0, {"key": "scope", "title": "确认研究品类与范围", "status": "waiting",
                                  "message": state["waiting_reason"], "started_at": None, "finished_at": None})
    event(state, "任务已建立；模拟回测数据不参与真实任务" if state["synthetic"] else "真实调研任务已建立")
    with db.get_session() as session:
        session.add(ResearchRun(id=rid, project_id=project_id, status=state["status"], version=1,
                                payload=json.dumps(state, ensure_ascii=False)))
        session.commit()
    archive.initialize_run(state)
    return state


def get(run_id: str) -> dict:
    initialize()
    with db.get_session() as session:
        record = session.get(ResearchRun, run_id)
        if not record:
            raise KeyError("调研任务不存在")
        return json.loads(record.payload)


def list_runs(project_id: int | None = None) -> list[dict]:
    initialize()
    with db.get_session() as session:
        query = select(ResearchRun)
        if project_id is not None:
            query = query.where(ResearchRun.project_id == project_id)
        records = session.execute(query).scalars().all()
        rows = []
        for record in records:
            state = json.loads(record.payload)
            row = {key: state[key] for key in ("id", "project_id", "category", "mode", "synthetic", "status",
                                               "selected", "created_at", "updated_at")}
            if track := state.get("settings", {}).get("research_track"):
                row["research_track"] = track
            if channel := collection_channel(state):
                row["collection_channel"] = channel
                row["collection_platforms"] = state["settings"]["platforms"]
            rows.append(row)
        return sorted(rows, key=lambda x: x["created_at"], reverse=True)


def mutate(run_id: str, fn: Callable[[dict], None]) -> dict:
    with _lock:
        for attempt in range(3):
            with db.get_session() as session:
                record = session.get(ResearchRun, run_id)
                if not record:
                    raise KeyError("调研任务不存在")
                state = json.loads(record.payload)
                fn(state)
                _refresh_owner(state)
                state["updated_at"] = utcnow()
                state = json_safe(state)
                result = session.execute(update(ResearchRun).where(
                    ResearchRun.id == run_id, ResearchRun.version == record.version
                ).values(status=state["status"], version=record.version + 1,
                         payload=json.dumps(state, ensure_ascii=False, allow_nan=False)))
                if result.rowcount:
                    session.commit()
                    return copy.deepcopy(state)
                session.rollback()
        raise RuntimeError("任务同时被更新，请刷新后重试")


def event(state: dict, message: str, level: str = "info", **context) -> None:
    state["events"].append({"time": utcnow(), "level": level,
                            "message": redact(message)[:1200], **json_safe(context)})
    state["events"] = state["events"][-250:]


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(json_safe(data), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def recover_interrupted(*, run_id: str | None = None, recover_legacy: bool = False,
                        recovery_reason: str | None = None) -> int:
    """Recover confirmed dead local owners without interrupting another service.

    Old ownerless runs are ambiguous and are skipped at startup. An operator may
    recover one named legacy run after checking that no active worker owns it;
    that explicit authorization and reason are written to the event trail.
    """
    if run_id is not None:
        uuid.UUID(run_id)
    if recover_legacy and (not run_id or not isinstance(recovery_reason, str) or not recovery_reason.strip()):
        raise ValueError("恢复旧无owner任务须指定run_id并记录确认无活动执行器的原因")
    initialize()
    count = 0
    for item in list_runs():
        if item["status"] == "running" and (run_id is None or item["id"] == run_id):
            def recover(state):
                if state.get("status") != "running":
                    raise _RecoverySkipped()
                owner = state.get("execution_owner")
                legacy = not owner
                if legacy and not recover_legacy:
                    raise _RecoverySkipped()
                if not legacy and execution_owner_status(owner) != "dead":
                    raise _RecoverySkipped()
                state["status"] = "interrupted"
                if owner:
                    owner.update(state="dead_recovered", recovered_at=utcnow())
                elif legacy:
                    state["legacy_recovery"] = {"actor": "operator", "reason": recovery_reason.strip(), "time": utcnow()}
                for stage in state["stages"]:
                    if stage["status"] == "running":
                        stage["status"] = "pending"
                        stage["message"] = "服务重启，等待恢复；已完成结果已保存"
                event(state, "已确认执行进程结束，可从最后未完成节点恢复" if owner else
                      "操作者确认无活动执行器后恢复旧无owner任务：" + recovery_reason.strip(), "warning")
            try:
                mutate(item["id"], recover)
                count += 1
            except _RecoverySkipped:
                pass
    return count


class _RecoverySkipped(Exception):
    pass
