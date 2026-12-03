"""Run-scoped, atomic chat persistence, separate from ResearchRun payloads."""
from __future__ import annotations

import copy
import gzip
import hashlib
import json
import os
import re
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from mvp.pipeline import store

_lock = threading.RLock()
_SHARING_RETRY_DELAYS = (0.03, 0.06, 0.12, 0.24)
MAX_INLINE_TOOL_AUDIT_BYTES = 16 * 1024
ACTIVE = {"queued", "running", "stopping"}
DEFAULT_PERMISSION_MODE = "research_full"
PERMISSION_MODES = (
    {"value": "read_only", "label": "仅分析", "description": "读取研究、核对证据并生成图表或附件，不修改研究任务。"},
    {"value": "research_full", "label": "研究执行", "description": "按你的要求执行当前研究的补采、重分析与设置调整。"},
)


class ChatError(ValueError):
    def __init__(self, message, status=400, code="CHAT_INVALID_REQUEST"):
        super().__init__(message)
        self.status = status
        self.code = code


def permission_mode(value):
    if not isinstance(value, str) or value not in {item["value"] for item in PERMISSION_MODES}:
        raise ChatError("请选择有效的执行权限", 400, "CHAT_INVALID_PERMISSION_MODE")
    return value


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ChatError("聊天记录不存在", 404, "CHAT_NOT_FOUND")
    return value


def root(run_id):
    store.get(run_id)
    unresolved = store.run_dir(run_id)
    run_root = unresolved.resolve()
    # run_dir validates the persisted project/run layout, including new project
    # folders and legacy roots. Its resolved result remains the chat boundary.
    if unresolved.is_symlink() or run_root != unresolved:
        raise ChatError("研究任务目录无效", 409, "CHAT_STORAGE_INVALID")
    path = run_root / "chat"
    if path.is_symlink() or not path.resolve().is_relative_to(run_root):
        raise ChatError("聊天目录无效", 409, "CHAT_STORAGE_INVALID")
    path.mkdir(exist_ok=True)
    return path


def safe_path(run_id, *parts):
    base = root(run_id)
    path = base.joinpath(*parts)
    if not path.resolve().is_relative_to(base) or any(p.is_symlink() for p in [path, *path.parents] if p != base.parent):
        raise ChatError("聊天附件路径无效", 400, "CHAT_PATH_INVALID")
    return path


def _retryable_sharing_error(error, path):
    code = getattr(error, "winerror", None)
    if code in {32, 33}:  # ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION
        return True
    if code != 5:
        return False
    # Windows also reports ACCESS_DENIED for a reader without delete sharing.
    # A missing, read-only or directory target is not that transient case.
    try:
        target = path.stat()
    except OSError:
        return False
    return stat.S_ISREG(target.st_mode) and bool(target.st_mode & stat.S_IWRITE)


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(store.json_safe(value), stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(len(_SHARING_RETRY_DELAYS) + 1):
            try:
                os.replace(temporary, path)
                break
            except OSError as error:
                if attempt == len(_SHARING_RETRY_DELAYS) or not _retryable_sharing_error(error, path):
                    raise
                # Retry only this already-written file replacement, not the mutation.
                time.sleep(_SHARING_RETRY_DELAYS[attempt])
    finally:
        temporary.unlink(missing_ok=True)


def _tool_audit_archive(run_id, cid, tid, index, data):
    encoded = json.dumps(store.json_safe(data), ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    safe_tid = tid if isinstance(tid, str) and re.fullmatch(r"[0-9a-f]{32}", tid) else hashlib.sha256(str(tid).encode()).hexdigest()[:32]
    relative = Path("audit") / cid / safe_tid / f"{index:04d}-{digest}.json.gz"
    target = safe_path(run_id, *relative.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as raw_stream:
                with gzip.GzipFile(fileobj=raw_stream, mode="wb", mtime=0) as compressed:
                    compressed.write(encoded)
                raw_stream.flush()
                os.fsync(raw_stream.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return {"path": relative.as_posix(), "sha256": digest, "bytes": len(encoded),
            "compressed_bytes": target.stat().st_size, "encoding": "gzip-json"}


def _compact_tool_audit_data(run_id, cid, tid, index, name, data):
    safe = store.json_safe(data)
    if not isinstance(safe, (dict, list)):
        return safe
    if isinstance(safe, dict) and "_audit_archive" in safe:
        return safe
    encoded = json.dumps(safe, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) <= MAX_INLINE_TOOL_AUDIT_BYTES:
        return safe
    archive = _tool_audit_archive(run_id, cid, tid, index, safe)
    summary = {"type": type(safe).__name__, "bytes": len(encoded)}
    if isinstance(safe, dict):
        summary["keys"] = list(safe)[:60]
    else:
        summary["items"] = len(safe)
    compact = {"_audit_archive": archive, "_audit_summary": summary}
    if name == "research_action" and isinstance(safe, dict):
        for key in ("action", "run_id", "parent_run_id", "forked", "ui_href", "note"):
            value = safe.get(key)
            if isinstance(value, str):
                compact[key] = value[:500]
            elif isinstance(value, (bool, int)) or value is None:
                compact[key] = value
        result = safe.get("result") if isinstance(safe.get("result"), dict) else {}
        run = result.get("run") if isinstance(result.get("run"), dict) else {}
        dispatch = result.get("dispatch") if isinstance(result.get("dispatch"), dict) else {}
        compact["result"] = {"run": {"status": run.get("status")},
                              "dispatch": {"status": dispatch.get("status")}}
    return compact


def _compact_legacy_tool_audits(value, run_id, cid):
    for tid, turn in value.get("turns", {}).items():
        if not isinstance(turn, dict) or not isinstance(turn.get("tool_audit"), list):
            continue
        for index, entry in enumerate(turn["tool_audit"]):
            if not isinstance(entry, dict) or entry.get("phase") != "result" or not isinstance(entry.get("data"), (dict, list)):
                continue
            entry["data"] = _compact_tool_audit_data(run_id, cid, tid, index, entry.get("name"), entry["data"])


@contextmanager
def disk_lock(path):
    """Serialize workers and local instances; only reclaim confirmed dead owners."""
    with _lock:
        deadline = time.monotonic() + 4
        token = uuid.uuid4().hex
        while True:
            try:
                with path.open("x", encoding="utf-8") as stream:
                    json.dump({"token": token, "owner": store._current_execution_owner()}, stream)
                break
            except FileExistsError:
                try:
                    lock = json.loads(path.read_text("utf-8"))
                    if store.execution_owner_status(lock.get("owner")) == "dead":
                        path.unlink(missing_ok=True)
                        continue
                except (ValueError, OSError):
                    pass
                if time.monotonic() >= deadline:
                    raise ChatError("聊天记录正在写入，请稍后重试", 409, "CHAT_STORAGE_BUSY")
                time.sleep(0.025)
        try:
            yield
        finally:
            try:
                if json.loads(path.read_text("utf-8")).get("token") == token:
                    path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass


def conversation_path(run_id, cid):
    return safe_path(run_id, "conversations", identifier(cid) + ".json")


def read(run_id, cid):
    path = conversation_path(run_id, cid)
    for attempt in range(len(_SHARING_RETRY_DELAYS) + 1):
        try:
            with _lock:
                contents = path.read_text("utf-8")
            break
        except FileNotFoundError:
            raise ChatError("会话不存在", 404, "CHAT_CONVERSATION_NOT_FOUND") from None
        except UnicodeError:
            raise ChatError("会话记录无法读取", 409, "CHAT_STORAGE_INVALID") from None
        except OSError as error:
            # On Windows, Python's file open may map sharing violations to
            # PermissionError without preserving the underlying Win32 code.
            sharing = _retryable_sharing_error(error, path) or (os.name == "nt" and isinstance(error, PermissionError))
            if not sharing or attempt == len(_SHARING_RETRY_DELAYS):
                raise ChatError("会话记录无法读取", 409, "CHAT_STORAGE_INVALID") from None
            time.sleep(_SHARING_RETRY_DELAYS[attempt])
    try:
        value = json.loads(contents)
    except ValueError:
        raise ChatError("会话记录无法读取", 409, "CHAT_STORAGE_INVALID") from None
    if not isinstance(value, dict) or value.get("run_id") != run_id or value.get("id") != cid:
        raise ChatError("会话身份不匹配", 409, "CHAT_STORAGE_INVALID")
    return value


def mutate(run_id, cid, change):
    path = conversation_path(run_id, cid)
    path.parent.mkdir(exist_ok=True)
    with disk_lock(path.with_suffix(".lock")):
        value = read(run_id, cid)
        _compact_legacy_tool_audits(value, run_id, cid)
        change(value)
        value["updated_at"] = store.utcnow()
        atomic_json(path, value)
        return copy.deepcopy(value)


def append_event(value, turn_id, kind, data):
    turn = value["turns"][turn_id]
    event = {"sequence": len(turn["events"]) + 1, "type": kind, "turn_id": turn_id,
             "data": store.json_safe(data), "created_at": store.utcnow()}
    turn["events"].append(event)
    return event


def public_conversation(value):
    result = {key: copy.deepcopy(value.get(key)) for key in
              ("id", "run_id", "title", "created_at", "updated_at", "active_turn_id", "session_id", "requires_reconciliation")}
    result["permission_mode"] = permission_mode(value.get("permission_mode", DEFAULT_PERMISSION_MODE))
    return result


def recover(run_id, cid):
    value = read(run_id, cid)
    tid = value.get("active_turn_id")
    turn = value.get("turns", {}).get(tid)
    if not turn or turn.get("status") not in ACTIVE:
        return value
    if store.execution_owner_status(turn.get("owner")) != "dead":
        return value

    def interrupted(current):
        candidate = current["turns"].get(tid)
        if not candidate or candidate["status"] not in ACTIVE or store.execution_owner_status(candidate.get("owner")) != "dead":
            return
        candidate.update(status="interrupted", finished_at=store.utcnow(), error_code="CHAT_EXECUTION_INTERRUPTED")
        for message in current["messages"]:
            if message["id"] == candidate["assistant_message_id"]:
                message["status"] = "interrupted"
        append_event(current, tid, "error", {"code": "CHAT_EXECUTION_INTERRUPTED",
                     "message": "上次聊天进程已结束，已保留内容；不会自动重试业务操作。"})
        append_event(current, tid, "done", {"status": "interrupted", "message_id": candidate["assistant_message_id"]})
        current["active_turn_id"] = None
    return mutate(run_id, cid, interrupted)


def find_turn(run_id, tid):
    identifier(tid)
    directory = safe_path(run_id, "conversations")
    if directory.is_dir():
        for path in directory.glob("*.json"):
            if not re.fullmatch(r"[0-9a-f]{32}", path.stem):
                continue
            value = recover(run_id, path.stem)
            if tid in value.get("turns", {}):
                return value, value["turns"][tid]
    raise ChatError("聊天轮次不存在", 404, "CHAT_TURN_NOT_FOUND")
