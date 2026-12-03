"""Isolated, durable Douyin comment import and visible-page collection jobs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import uuid
from mvp.pipeline.platform_lock import DOUYIN_LOCK_PATH, PlatformBusy, claim_douyin, release_douyin
from mvp.paths import resource_root

ROOT = resource_root()
PLATFORM_LOCK_PATH = DOUYIN_LOCK_PATH
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024
MAX_FILES = 10
ACTIVE = {"queued", "running"}
LABELS = {"queued": "等待执行", "running": "正在执行", "succeeded": "已完成，待审核",
          "partial": "部分完成，待审核", "needs_human": "需要人工处理登录或验证",
          "blocked": "平台访问受限", "unknown": "执行结果未知，请核查", "failed": "执行失败"}


def utcnow():
    return datetime.now(timezone.utc).isoformat()


class JobError(Exception):
    def __init__(self, code, message, status=400, details=None):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


@lru_cache(maxsize=3)
def script(name):
    path = ROOT / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location("mvp_douyin_jobs_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _process_info(pid):
    from mvp.pipeline.store import _process_info as check
    return check(pid)


def _owner():
    return {"pid": os.getpid(), "process_start_token": _process_info(os.getpid()).get("start_token")}


def _alive(owner):
    if not isinstance(owner, dict) or not owner.get("pid"):
        return False
    info = _process_info(owner["pid"])
    if info.get("alive") is False:
        return False
    before, after = owner.get("process_start_token"), info.get("start_token")
    if before and after and before != after:
        return False
    return info.get("alive")


def canonical_video_url(url):
    try:
        canonical, video_id = script("import_douyin_comments").official_parent_url(url)
        if "/video/" not in canonical or not re.fullmatch(r"[0-9]{10,24}", video_id):
            raise ValueError("only video URLs supported by the live reader")
        return canonical, video_id
    except (ValueError, TypeError):
        raise JobError("INVALID_DOUYIN_URL", "请输入抖音作品永久链接 https://www.douyin.com/video/数字ID；当前可见采集不支持短链或图文链接。")


def scope_hash(scope):
    if not isinstance(scope, dict):
        return None
    from mvp.pipeline.scope import confirmed
    try:
        normalized = confirmed(scope["category"], scope["description"], scope["geography"], scope["exclusions"])
    except (KeyError, TypeError, AttributeError, ValueError):
        return None
    if scope.get("status") != "confirmed" or scope.get("profile") != normalized["profile"]:
        return None
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def capabilities():
    return {"available": True, "software_integrated": True,
        "live_collection": {"mode": "existing_official_visible_page_worker", "reviewed_parent_required": True,
            "automatic_parent_preparation": True, "platform_collection_serialized": True,
            "limit_min": 1, "limit_max": 100, "default_limit": 5, "reply_pagination": False,
            "login_or_verification": "human_required_when_requested"},
        "json_import": {"supported": True, "primary_and_nested_replies": True, "max_files": MAX_FILES,
            "max_file_bytes": MAX_FILE_BYTES, "max_total_bytes": MAX_TOTAL_BYTES},
        "formal_sample_auto_update": False, "comment_review_required": True,
        "collection_completeness": "bounded_sample_unknown", "status_labels": LABELS}


def prepare_parent(url, scope, timeout_seconds, audit_path=None):
    try:
        process = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/prepare_douyin_parent.py"), "--worker"],
            input=json.dumps({"url": url, "scope": scope, "timeout_seconds": timeout_seconds, "audit_path": str(audit_path) if audit_path else None}, ensure_ascii=False),
            capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
        data = json.loads(process.stdout) if not process.returncode else None
        if not isinstance(data, dict):
            raise ValueError("invalid_parent_worker_response")
        return data
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "reason": "parent_prepare_timeout", "parent": None}
    except (OSError, ValueError):
        return {"status": "failed", "reason": "parent_prepare_worker_failed", "parent": None}


def formal_collection_busy():
    path = Path(os.environ.get("MVP_DATA_DIR", ROOT / "mvp_data")) / "douyin_collection.lock"
    if not path.exists():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("host") != socket.gethostname():
            return True
        if isinstance(value.get("pid"), bool) or not isinstance(value.get("pid"), int) or value["pid"] <= 0:
            return True
        return _alive(value) is not False
    except (OSError, ValueError):
        return True


class JobManager:
    def __init__(self, root=None, executor=None, importer=None, collector=None, parent_preparer=None, collection_executor=None, platform_lock_path=None):
        self.root = Path(root or (Path(os.environ.get("MVP_DATA_DIR", ROOT / "data")) / "douyin_comments_jobs")).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "locks").mkdir(exist_ok=True)
        self.platform_lock_path = Path(platform_lock_path or PLATFORM_LOCK_PATH).resolve()
        self.lock = threading.RLock()
        self.executor = executor or ThreadPoolExecutor(max_workers=2, thread_name_prefix="douyin-comments")
        self.collection_executor = collection_executor or executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="douyin-visible")
        self.importer = importer or script("import_douyin_comments").import_files
        self.collector = collector or script("collect_douyin_parent_comments").collect
        self.parent_preparer = parent_preparer or prepare_parent
        self.futures = {}
        self._recover()

    def _directory(self, job_id):
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise JobError("JOB_NOT_FOUND", "任务不存在。", 404)
        path = self.root / job_id
        if path.is_symlink() or path.resolve().parent != self.root:
            raise JobError("JOB_NOT_FOUND", "任务不存在。", 404)
        return path

    def _read(self, job_id):
        try:
            return json.loads((self._directory(job_id) / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise JobError("JOB_NOT_FOUND", "任务不存在或记录损坏。", 404)

    def _save(self, job):
        job["updated_at"] = utcnow()
        atomic_json(self._directory(job["id"]) / "job.json", job)

    def _recover(self):
        with self.lock:
            for directory in self.root.iterdir():
                if not directory.is_dir() or not re.fullmatch(r"[0-9a-f]{32}", directory.name):
                    continue
                try:
                    job = self._read(directory.name)
                except JobError:
                    continue
                if job.get("status") in ACTIVE and _alive(job.get("owner")) is False:
                    job.update(status="unknown", stop_reason="interrupted_or_process_restarted",
                               error_code="EXECUTION_INTERRUPTED", message="执行进程已结束，结果尚未核实；不会自动重试。")
                    self._save(job)

    def _view(self, job):
        result = {key: value for key, value in job.items() if key not in {"owner", "parent", "artifact_paths"}}
        result["status_label"] = LABELS.get(job.get("status"), "状态未知")
        result["artifacts"] = [{"id": key, "name": value["name"],
            "download_url": f"/api/v1/douyin-comments/jobs/{job['id']}/artifacts/{key}"}
            for key, value in job.get("artifact_paths", {}).items()]
        result["formal_sample_updated"] = False
        result["usable_as_research_finding"] = False
        result["review_required"] = True
        result["collection_complete"] = False
        result["collection_completeness"] = "unknown"
        if job.get("kind") == "collect":
            result["sample_scope"] = "bounded_visible_ui_convenience_sample"
            result["reply_pagination_supported"] = False
        else:
            result["fresh_live_records_added"] = 0
        return result

    def get(self, job_id):
        with self.lock:
            return self._view(self._read(job_id))

    def list(self, limit=100):
        rows = []
        with self.lock:
            for directory in self.root.iterdir():
                if not directory.is_dir() or not re.fullmatch(r"[0-9a-f]{32}", directory.name):
                    continue
                try:
                    rows.append(self._view(self._read(directory.name)))
                except JobError:
                    continue
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)[:limit]

    def _create(self, kind, **extra):
        job_id = uuid.uuid4().hex
        directory = self._directory(job_id)
        directory.mkdir(exist_ok=False)
        job = {"id": job_id, "kind": kind, "status": "queued", "created_at": utcnow(),
               "updated_at": utcnow(), "owner": _owner(), "record_count": 0, "artifact_paths": {},
               "message": "任务已排队。", **extra}
        self._save(job)
        return job

    def _schedule(self, job_id):
        try:
            executor = self.collection_executor if self._read(job_id)["kind"] == "collect" else self.executor
            self.futures[job_id] = executor.submit(self._run, job_id)
        except Exception:
            job = self._read(job_id)
            job.update(status="failed", error_code="JOB_SCHEDULING_FAILED", message="无法启动后台任务。")
            self._save(job)
            self._release_parent(job)
        return self.get(job_id)

    def create_import(self, files):
        if not 1 <= len(files) <= MAX_FILES:
            raise JobError("UPLOAD_COUNT_EXCEEDED", f"每次可上传 1–{MAX_FILES} 个 JSON 文件。")
        if any(not content or len(content) > MAX_FILE_BYTES for content in files) or sum(map(len, files)) > MAX_TOTAL_BYTES:
            raise JobError("UPLOAD_TOO_LARGE", "文件为空或超过限制：单文件 10 MiB，总计 40 MiB。", 413)
        validator = script("import_douyin_comments")._strict_json
        try:
            for content in files:
                validator(content)
        except (ValueError, UnicodeError):
            raise JobError("INVALID_UPSTREAM_JSON", "上传内容必须是包含 comments 数组的有效 douyin-comments JSON。")
        with self.lock:
            job = self._create("import", input_file_count=len(files))
            inputs = self._directory(job["id"]) / "inputs"
            try:
                inputs.mkdir()
                for index, content in enumerate(files):
                    with (inputs / f"{index:03d}.json").open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
            except OSError:
                job.update(status="failed", error_code="UPLOAD_STORAGE_FAILED", message="上传文件无法完整保存，任务未启动。")
                self._save(job)
                raise JobError("UPLOAD_STORAGE_FAILED", "上传文件无法完整保存，任务未启动。", 500)
            return self._schedule(job["id"])

    def _parent_lock(self, parent_id):
        return self.root / "locks" / (hashlib.sha256(parent_id.encode()).hexdigest() + ".json")

    def _claim_parent(self, parent_id, job_id):
        if formal_collection_busy():
            raise JobError("PLATFORM_BUSY", "原样本评论采集仍在使用平台浏览器，请等待该采集结束后再启动单作品任务。", 409)
        try:
            claim_douyin(job_id, self.root, path=self.platform_lock_path, owner=_owner())
        except PlatformBusy:
            raise JobError("PLATFORM_BUSY", "抖音浏览器已有采集任务执行或结果待核实，请等待原任务结束。", 409) from None
        try:
            self._claim_parent_only(parent_id, job_id)
        except BaseException:
            self._release_platform(job_id)
            raise

    def _claim_parent_only(self, parent_id, job_id):
        path = self._parent_lock(parent_id)
        if path.exists():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise JobError("PARENT_BUSY", "该作品已有未核实的采集占用，请先检查原任务。", 409)
            if _alive(old.get("owner")) is False:
                raise JobError("PARENT_PREVIOUS_EXECUTION_UNKNOWN", "该作品上次执行进程已结束，但结果尚未核实；请先检查原任务，不能自动重采。", 409, {"job_id": old.get("job_id")})
            else:
                raise JobError("PARENT_BUSY", "该作品正在采集或执行归属未核实，请等待原任务结束。", 409, {"job_id": old.get("job_id")})
        try:
            with path.open("x", encoding="utf-8") as stream:
                json.dump({"job_id": job_id, "owner": _owner()}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            raise JobError("PARENT_BUSY", "该作品已被其他采集任务占用。", 409)

    def _release_parent(self, job):
        if job.get("kind") != "collect":
            return
        path = self._parent_lock(job["parent_id"])
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("job_id") == job["id"]:
                path.unlink()
        except (OSError, ValueError):
            pass
        self._release_platform(job["id"])

    def _release_platform(self, job_id):
        release_douyin(job_id, self.root, path=self.platform_lock_path)

    def create_collect(self, url=None, parent=None, run_id=None, limit=5, timeout_seconds=30):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise JobError("INVALID_LIMIT", "单次评论数必须为 1–100。")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 90:
            raise JobError("INVALID_TIMEOUT", "超时须为 1–90 秒。")
        try:
            current_scope = self._review_scope(run_id)
        except (ValueError, OSError):
            raise JobError("CONFIRMED_SCOPE_REQUIRED", "未找到该研究任务有效的已确认范围，请先在软件确认研究范围。", 409)
        requires_preparation = False
        if parent is None:
            resolved = self.resolve_parent(url, run_id)
            parent = resolved.get("parent")
            if parent is None:
                requires_preparation = True
        if parent is not None:
            try:
                parent = script("collect_douyin_parent_comments").validate_parent(parent)
            except (ValueError, TypeError):
                raise JobError("PARENT_REVIEW_REQUIRED", "上传父内容尚未通过相关性审核，或来源链接与作品 ID 不一致。可仅输入作品链接，由软件读取和审核内容。", 409)
            if url:
                _, video_id = canonical_video_url(url)
                if video_id != parent["id"]:
                    raise JobError("PARENT_URL_MISMATCH", "输入链接与已审核父内容不一致。")
            canonical, parent_id = parent["source_url"], parent["id"]
        else:
            canonical, parent_id = canonical_video_url(url)
        with self.lock:
            job_id = uuid.uuid4().hex
            self._claim_parent(parent_id, job_id)
            try:
                directory = self._directory(job_id)
                directory.mkdir(exist_ok=False)
                job = {"id": job_id, "kind": "collect", "status": "queued", "created_at": utcnow(),
                    "updated_at": utcnow(), "owner": _owner(), "record_count": 0, "artifact_paths": {},
                    "parent_id": parent_id, "source_url": canonical, "parent": parent,
                    "requires_parent_preparation": requires_preparation, "run_id": run_id,
                    "research_scope": current_scope, "review_scope_hash": scope_hash(current_scope) if not requires_preparation else None,
                    "limit": limit, "timeout_seconds": timeout_seconds,
                    "stage": "prepare_parent" if requires_preparation else "collect_comments",
                    "message": "等待读取并审核父内容，再采评论。" if requires_preparation else "已审核父内容，等待采集。"}
                if parent is not None:
                    atomic_json(directory / "parent.json", parent)
                self._save(job)
                return self._schedule(job_id)
            except BaseException:
                self._release_parent({"kind": "collect", "parent_id": parent_id, "id": job_id})
                raise

    def _run(self, job_id):
        job = None
        try:
            with self.lock:
                job = self._read(job_id)
                job.update(status="running", started_at=utcnow(), message="后台任务正在执行。")
                self._save(job)
            directory = self._directory(job_id)
            if job["kind"] == "import":
                result = self.importer(sorted((directory / "inputs").glob("*.json")), directory / "output")
                result_dir = Path(result["output_dir"]).resolve()
                counts = result.get("counts", {})
                issues = sum(counts.get(key, 0) for key in ("rejected_sources", "rejected_comment_records", "conflicting_records"))
                job.update(status="partial" if issues else "succeeded", counts=counts,
                    record_count=counts.get("review_records", 0), message="JSON 导入完成；数据进入待审核区，未计入正式样本。")
                if not job["record_count"]:
                    job.update(status="failed", error_code="NO_ACCEPTED_RECORDS",
                        message="导入未得到可保留的评论记录，请检查来源身份、原生评论编号和拒绝记录。")
            else:
                if formal_collection_busy():
                    job.update(status="blocked", error_code="PLATFORM_BUSY", stop_reason="formal_collection_lock_active",
                        message="原样本评论采集正在使用平台浏览器，本单作品任务已停止，未操作浏览器。")
                    return
                if job.get("requires_parent_preparation"):
                    with self.lock:
                        job.update(stage="prepare_parent", message="正在读取作品可见内容并审核相关性。")
                        self._save(job)
                    prepare_dir = directory / "output" / "parent_preparation"
                    prepare_dir.mkdir(parents=True, exist_ok=True)
                    audit_path = prepare_dir / "parent_preparation.json"
                    prepared = self.parent_preparer(job["source_url"], job["research_scope"], job["timeout_seconds"], audit_path)
                    if not isinstance(prepared, dict):
                        raise ValueError("invalid_parent_preparation_result")
                    if audit_path.is_file() and not prepared.get("evidence"):
                        try:
                            prior = json.loads(audit_path.read_text(encoding="utf-8"))
                            if isinstance(prior, dict) and prior.get("evidence"):
                                prepared["evidence"] = prior["evidence"]
                                prepared["preparation_interrupted"] = True
                        except (OSError, ValueError):
                            pass
                    safe_prepared = script("collect_douyin_parent_comments").public_data(prepared)
                    atomic_json(prepare_dir / "parent_preparation.json", safe_prepared)
                    job["artifact_paths"].update(self._artifacts(directory, prepare_dir))
                    if prepared.get("status") != "ready":
                        prep_status = prepared.get("status")
                        job.update(status="needs_human" if prep_status == "action_required" else "blocked" if prep_status == "irrelevant" else "failed",
                            parent_preparation_status=prep_status, error_code="PARENT_PREPARATION_STOPPED",
                            stop_reason=prepared.get("reason"),
                            message={"action_required": "平台要求人工登录或验证；未采集评论，已保存父内容读取状态。",
                                "irrelevant": "作品内容与研究范围不符，未采集评论。",
                                "review_failed": "父内容审核未通过或模型不可用，未采集评论。",
                                "missing_content": "未读取到作品发布标题或可见发布文案，未采集评论。"}.get(prep_status, "父内容读取或审核未完成，未采集评论；请查看依据附件。"))
                        return
                    checked = script("collect_douyin_parent_comments").validate_parent(prepared.get("parent"))
                    if checked["id"] != job["parent_id"]:
                        raise ValueError("prepared_parent_identity_mismatch")
                    atomic_json(directory / "parent.json", checked)
                    job.update(parent=checked, parent_preparation_status="ready", stage="collect_comments", review_scope_hash=scope_hash(job["research_scope"]),
                        message="父内容已通过审核，正在读取可见评论。")
                    with self.lock:
                        self._save(job)
                if formal_collection_busy():
                    job.update(status="blocked", error_code="PLATFORM_BUSY", stop_reason="formal_collection_lock_active",
                        message="原样本采集占用了平台浏览器，当前任务在评论读取前停止。")
                    return
                result, exit_code = self.collector(directory / "parent.json", directory / "output",
                    job["limit"], job["timeout_seconds"])
                result_dir = Path(result["output_dir"]).resolve()
                status = {"collected": "succeeded", "partial": "partial", "action_required": "needs_human",
                          "blocked": "blocked", "unknown": "unknown"}.get(result.get("status"), "failed")
                if status == "succeeded" and exit_code != 0:
                    status = "partial" if result.get("unique_review_records", 0) else "unknown"
                job.update(status=status, reader_status=result.get("reader_status"),
                    stop_reason=result.get("stop_reason"), record_count=result.get("unique_review_records", 0),
                    message={"succeeded": "已采集可见评论便利样本，待逐条审核。",
                        "needs_human": "平台要求人工完成登录或验证；已保存可用局部结果，本任务不会自动重试。",
                        "partial": "仅取得部分评论，已保存局部结果供审核。"}.get(status, "采集未确认完成，请查看状态与已保存证据。"))
            if not result_dir.is_relative_to((directory / "output").resolve()) or not result_dir.is_dir():
                raise ValueError("invalid_result_directory")
            existing = job.get("artifact_paths", {})
            for item in self._artifacts(directory, result_dir).values():
                existing[f"artifact_{len(existing)+1:03d}"] = item
            job["artifact_paths"] = existing
        except Exception as error:
            if job is None:
                return
            job.update(status="failed", error_code="JOB_EXECUTION_FAILED", error_type=type(error).__name__,
                       message="任务执行失败，已保留上传内容和任务记录；未自动重试。")
        finally:
            if job:
                with self.lock:
                    job["finished_at"] = utcnow()
                    self._save(job)
                    self._release_parent(job)

    def _artifacts(self, directory, result_dir):
        files = {}
        allowed = {"manifest.json", "review_records.jsonl", "duplicates.jsonl", "rejected.jsonl",
                   "raw_response.json", "parent.reviewed.json", "parent_preparation.json"}
        paths = [path for path in result_dir.iterdir() if path.name in allowed]
        raw = result_dir / "raw"
        if raw.is_dir():
            paths.extend(path for path in raw.iterdir() if re.fullmatch(r"source_[0-9]{3}\.json", path.name))
        for index, path in enumerate(sorted(paths), 1):
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(directory.resolve()):
                files[f"artifact_{index:03d}"] = {"relative": str(path.relative_to(directory)), "name": path.name}
        return files

    def artifact(self, job_id, artifact_id):
        job = self._read(job_id)
        item = job.get("artifact_paths", {}).get(artifact_id)
        if not item:
            raise JobError("ARTIFACT_NOT_FOUND", "附件不存在。", 404)
        directory = self._directory(job_id)
        path = (directory / item["relative"]).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise JobError("ARTIFACT_NOT_FOUND", "附件不存在。", 404)
        return path, item["name"]

    def records(self, job_id, limit=100):
        job = self._read(job_id)
        entry = next((key for key, item in job.get("artifact_paths", {}).items()
                      if item["name"] == "review_records.jsonl"), None)
        rows = []
        if entry:
            path, _ = self.artifact(job_id, entry)
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if line.strip():
                        row = json.loads(line)
                        # API previews expose normalized public records, not arbitrary source file paths.
                        row.pop("source_file", None)
                        rows.append(row)
                    if len(rows) >= limit:
                        break
        return {"records": rows, "record_count": job.get("record_count", 0),
                "returned": len(rows), "pending_review": True, "formal_sample_updated": False}

    def _review_scope(self, run_id):
        if run_id:
            if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{32,36}", run_id):
                raise ValueError("invalid_run_id")
            from mvp.pipeline import store as research_store
            from mvp.pipeline.archive import resolve_run_path
            try:
                run_root = resolve_run_path(research_store.get(run_id)).resolve()
            except KeyError:
                run_root = (research_store.root_dir() / run_id).resolve()
            path = (run_root / "confirmed_scope.json").resolve()
            if not path.is_relative_to(run_root) or not path.is_file() or path.stat().st_size > 128*1024:
                raise ValueError("confirmed_run_scope_required")
            scope = json.loads(path.read_text(encoding="utf-8"))
            if scope_hash(scope) is None:
                raise ValueError("confirmed_run_scope_required")
            return scope
        return script("prepare_douyin_parent").default_scope()

    def resolve_parent(self, url, run_id=None):
        canonical, video_id = canonical_video_url(url)
        try:
            current_scope = self._review_scope(run_id)
        except (OSError, ValueError):
            raise JobError("CONFIRMED_SCOPE_REQUIRED", "未找到该研究任务有效的已确认范围，请先确认研究范围。", 409)
        expected_scope_hash = scope_hash(current_scope)
        candidates = []
        if run_id:
            if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{32,36}", run_id):
                raise JobError("INVALID_RUN_ID", "研究任务编号格式无效。")
            from mvp.pipeline import store as research_store
            from mvp.pipeline.archive import resolve_run_path
            try:
                run_dir = resolve_run_path(research_store.get(run_id)).resolve()
            except KeyError:
                run_dir = (research_store.root_dir() / run_id).resolve()
            for name in ("bundle_w1.json", "bundle_w2.json"):
                path = run_dir / name
                if not path.is_file() or path.stat().st_size > 30 * 1024 * 1024:
                    continue
                try:
                    bundle = json.loads(path.read_text(encoding="utf-8"))
                    bundle_scope = (bundle.get("research_scope") or bundle.get("scope") or bundle.get("category_scope")) if isinstance(bundle, dict) else None
                    if scope_hash(bundle_scope) != expected_scope_hash:
                        continue
                    videos = bundle.get("videos", []) if isinstance(bundle, dict) else []
                    for row in videos if isinstance(videos, list) else []:
                        if isinstance(row, dict) and str(row.get("id")) == video_id and row.get("platform") == "douyin":
                            candidates.append((row, "research_bundle"))
                except (OSError, ValueError):
                    continue
        for job in self.list(100):
            if (job.get("parent_id") == video_id and job.get("kind") == "collect"
                    and job.get("run_id") == run_id and job.get("review_scope_hash") == expected_scope_hash):
                try:
                    candidates.append((self._read(job["id"])["parent"], "previous_collection_parent"))
                except (JobError, KeyError):
                    pass
        for parent, source in reversed(candidates):
            try:
                checked = script("collect_douyin_parent_comments").validate_parent(parent)
                if checked["id"] != video_id:
                    continue
                return {"status": "ready", "url": canonical, "parent_id": video_id, "parent": checked,
                    "review_source": source, "message": "找到已有审核父内容，可启动单作品可见评论采集。"}
            except (ValueError, TypeError):
                continue
        return {"status": "parent_review_required", "url": canonical, "parent_id": video_id, "parent": None,
            "automatic_preparation_available": True,
            "message": "未找到现成审核记录。启动采集后，软件会先读取作品可见内容并审核，通过后再采评论。"}

    def status(self):
        jobs = self.list(1000)
        return {"available": True, "job_count": len(jobs),
                "status_counts": {status: sum(row["status"] == status for row in jobs) for status in LABELS},
                "formal_sample_updated": False, "capabilities": capabilities()}


_managers = {}
_manager_lock = threading.Lock()


def get_manager():
    root = (Path(os.environ.get("MVP_DATA_DIR", ROOT / "data")) / "douyin_comments_jobs").resolve()
    with _manager_lock:
        if str(root) not in _managers:
            _managers[str(root)] = JobManager(root)
        return _managers[str(root)]

