"""Project-owned research folders and a complete, version-preserving file index.

Research files stay in their authoritative run folder. The index discovers
existing process/history files too; it is separate from current report artifacts.
"""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from mvp import db

_lock = threading.RLock()
LAYOUT_VERSION = 2
_INDEX_NAMES = {"文件清单.json", "文件目录.html", ".archive.lock"}


def root_dir() -> Path:
    configured = os.environ.get("PROJECT_ARCHIVE_DIR")
    if configured:
        return Path(configured).resolve()
    if os.environ.get("PIPELINE_RUNS_DIR"):
        return (Path(os.environ["PIPELINE_RUNS_DIR"]) / "projects").resolve()
    if os.environ.get("MVP_DATA_DIR"):
        return (Path(os.environ["MVP_DATA_DIR"]) / "projects").resolve()
    return (Path(__file__).resolve().parents[3] / "项目资料").resolve()


def _slug(value: str, limit=50) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(" .")
    value = re.sub(r"\s+", "_", value)[:limit].rstrip(" .")
    return value or "未命名项目"


def _atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.025 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def _json(path: Path, value) -> None:
    _atomic(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def _read(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _safe(root: Path, relative: str) -> Path:
    part = Path(relative)
    if part.is_absolute() or ".." in part.parts:
        raise ValueError("归档路径无效")
    target = root / part
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("归档路径越出所属目录")
    for component in (target, *target.parents):
        if component == root:
            break
        if component.is_symlink() or getattr(component, "is_junction", lambda: False)():
            raise ValueError("归档路径不能指向外部链接")
    return target


def project_dir(project_id: int) -> Path:
    project = db.get_project(project_id)
    if project is None:
        raise ValueError("企划项目不存在")
    base = root_dir()
    base.mkdir(parents=True, exist_ok=True)
    suffix = f"__p{int(project_id)}"
    # A renamed project keeps its existing folder and identity.
    with _lock:
        previous = sorted(path for path in base.glob("*" + suffix)
                          if path.is_dir() and not path.is_symlink()
                          and _read(path / "项目资料.json", {}).get("project_id") == project_id)
        path = _safe(base, previous[0].name if previous else _slug(project.name) + suffix)
        path.mkdir(parents=True, exist_ok=True)
        _json(path / "项目资料.json", {"project_id": project_id, "name": project.name,
                                      "layout_version": LAYOUT_VERSION})
    return path


def storage_for_run(project_id: int, run_id: str, category: str, created_at: str) -> dict:
    uuid.UUID(run_id)
    project = project_dir(project_id)
    stamp = re.sub(r"\D", "", created_at[:19])
    relative = project.relative_to(root_dir()) / "研究" / f"{stamp}_{_slug(category, 35)}__{run_id}"
    return {"storage_layout_version": LAYOUT_VERSION,
            "storage_relative_path": relative.as_posix()}


def resolve_run_path(state: dict, legacy_root: Path | None = None) -> Path:
    if state.get("storage_layout_version") != LAYOUT_VERSION:
        from . import store
        return _safe(legacy_root if legacy_root is not None else store.root_dir(), state["id"])
    relative = state.get("storage_relative_path")
    if not isinstance(relative, str) or not relative:
        raise ValueError("研究资料目录登记无效")
    base = root_dir()
    path = _safe(base, relative)
    if (len(Path(relative).parts) != 3 or path.parent.name != "研究"
            or not path.name.endswith("__" + state["id"])
            or not path.parent.parent.name.endswith(f"__p{state['project_id']}")):
        raise ValueError("研究资料目录身份不匹配")
    # Older workbench processes registered reports under DATA_DIR/projects
    # before startup consistently set PIPELINE_RUNS_DIR. Keep those runs in
    # place, even if a read has already created an empty folder in the new root.
    data_dir = Path(db.DATA_DIR).resolve()
    if not os.environ.get("PROJECT_ARCHIVE_DIR") and base == data_dir / "runs" / "projects":
        previous = _safe(data_dir / "projects", relative)
        registered = [Path(item["path"]) for item in state.get("artifacts", [])
                      if item.get("path") and item.get("snapshot_id")]
        if registered and all(item.is_absolute() and item.resolve().is_relative_to(previous)
                              for item in registered) and previous.is_dir():
            return previous
    return path


@contextmanager
def _index_lock(directory: Path):
    from . import store
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ".archive.lock"
    token = uuid.uuid4().hex
    with _lock:
        deadline = time.monotonic() + 8
        while True:
            try:
                with path.open("x", encoding="utf-8") as stream:
                    json.dump({"token": token, "owner": store._current_execution_owner()}, stream)
                break
            except FileExistsError:
                prior = _read(path, {})
                if prior.get("owner") and store.execution_owner_status(prior["owner"]) == "dead":
                    path.unlink(missing_ok=True)
                    continue
                if time.monotonic() >= deadline:
                    raise ValueError("项目文件目录正在更新，请稍后刷新")
                time.sleep(0.03)
        try:
            yield
        finally:
            if _read(path, {}).get("token") == token:
                path.unlink(missing_ok=True)


def _group(relative: str) -> str:
    first = Path(relative).parts[0]
    return {"questionnaire": "消费者问卷", "inputs": "输入资料", "artifacts": "阶段文档与表格",
            "history": "历史版本", "chat": "聊天产物", "exports": "导出文件"}.get(first, "过程数据")


def _record(run_id: str, root: Path, path: Path, previous=None, **metadata) -> dict:
    relative = path.relative_to(root).as_posix()
    stat = path.stat()
    previous = previous or {}
    same = previous.get("_mtime_ns") == stat.st_mtime_ns and previous.get("size") == stat.st_size
    digest = previous.get("sha256") if same else None
    if not digest:
        checksum = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                checksum.update(chunk)
        digest = checksum.hexdigest()
    identity = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:32]
    result = {**previous, "id": identity, "run_id": run_id, "name": path.name,
              "relative_path": relative, "size": stat.st_size, "sha256": digest,
              "group": previous.get("group") or _group(relative),
              "mime_type": previous.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
              "download_href": f"/api/v1/research/runs/{run_id}/files/{identity}",
              "_mtime_ns": stat.st_mtime_ns}
    result.update({key: value for key, value in metadata.items()
                   if key in {"group", "stage", "mime_type", "source", "version", "current", "created_at"}})
    return result


def _public(record):
    return {key: value for key, value in record.items() if not key.startswith("_")}


def _write_index(root: Path, state: dict, files: list[dict]) -> None:
    from . import store
    value = {"project_id": state["project_id"], "run_id": state["id"], "category": state["category"],
             "updated_at": store.utcnow(), "files": files}
    _json(root / "文件清单.json", value)
    rows = "".join("<tr><td>" + html.escape(item["group"]) + "</td><td><a href=\"" +
                   html.escape(quote(item["relative_path"], safe="/"), quote=True) + "\">" +
                   html.escape(item["relative_path"]) + "</a></td><td>" + str(item["size"]) + "</td></tr>"
                   for item in files)
    page = '<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>本次研究全部文件</title>'
    page += '<style>body{font:15px/1.6 system-ui,"Microsoft YaHei";max-width:1200px;margin:40px auto;padding:20px}td,th{padding:10px;border-bottom:1px solid #ddd;text-align:left}table{width:100%;border-collapse:collapse}a{overflow-wrap:anywhere}</style>'
    page += "<h1>" + html.escape(state["category"]) + " · 本次研究全部文件</h1><p>任务 " + html.escape(state["id"]) + "</p>"
    page += "<table><thead><tr><th>分组</th><th>文件</th><th>字节</th></tr></thead><tbody>" + rows + "</tbody></table></html>"
    _atomic(root / "文件目录.html", page.encode("utf-8"))


def _project_index(project_id: int) -> dict:
    from . import store
    root = project_dir(project_id)
    rows = []
    for summary in store.list_runs(project_id):
        state = store.get(summary["id"])
        directory = resolve_run_path(state)
        rows.append({"run_id": state["id"], "category": state["category"], "status": state["status"],
                     "directory": str(directory), "created_at": state["created_at"]})
    previous = {item["relative_path"]: item for item in _read(root / "项目文件清单.json", {}).get("files", [])}
    files = []
    upload_root = _safe(root, "uploads")
    for directory, dirs, names in os.walk(upload_root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if not (Path(directory) / name).is_symlink()
                         and not getattr(Path(directory) / name, "is_junction", lambda: False)())
        for name in sorted(names):
            if name.endswith((".tmp", ".lock")):
                continue
            try:
                path = _safe(root, (Path(directory) / name).relative_to(root).as_posix())
                if not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                record = _record(str(project_id), root, path, previous.get(relative), group="项目上传资料")
                record.pop("run_id", None)
                record.update(project_id=project_id,
                              download_href=f"/api/v1/research/projects/{project_id}/files/{record['id']}")
                files.append(record)
            except (OSError, ValueError):
                continue
    _json(root / "项目文件清单.json", {"project_id": project_id, "runs": rows, "files": files})
    links = "".join('<li><a href="' + html.escape((Path(item["directory"]) / "文件目录.html").as_uri(), quote=True) + '">' +
                    html.escape(item["category"] + " · " + item["created_at"]) + "</a> · " + html.escape(item["status"]) + "</li>"
                    for item in rows)
    upload_links = "".join('<li><a href="' + html.escape(quote(item["relative_path"], safe="/"), quote=True) + '">' +
                           html.escape(item["relative_path"]) + '</a></li>' for item in files)
    _atomic(root / "项目索引.html", ('<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>项目资料</title><body><h1>项目资料</h1><h2>研究记录</h2><ul>' + links + '</ul><h2>项目上传资料</h2><ul>' + upload_links + '</ul></body></html>').encode("utf-8"))
    return {"project_id": project_id, "directory": str(root), "runs": rows, "files": [_public(item) for item in files]}


def project_files(project_id: int) -> dict:
    """List all registered research folders, including legacy locations."""
    return _project_index(project_id)


def project_file_record(project_id: int, file_id: str) -> dict:
    if not isinstance(file_id, str) or not re.fullmatch(r"[0-9a-f]{32}", file_id):
        raise KeyError("文件不存在")
    record = next((item for item in project_files(project_id)["files"] if item["id"] == file_id), None)
    if record is None:
        raise KeyError("文件不存在")
    path = _safe(project_dir(project_id), record["relative_path"])
    if not path.is_file():
        raise KeyError("文件不存在")
    return {**record, "path": str(path)}


def initialize_run(state: dict) -> Path:
    root = resolve_run_path(state)
    root.mkdir(parents=True, exist_ok=True)
    _json(root / "研究信息.json", {key: state.get(key) for key in
          ("id", "project_id", "category", "mode", "created_at", "storage_layout_version", "storage_relative_path")})
    _project_index(state["project_id"])
    return root


def run_files(run_id: str) -> dict:
    from . import store
    state = store.get(run_id)
    root = store.run_dir(run_id)
    current = {str(Path(item["path"]).resolve()) for item in state.get("artifacts", []) if item.get("path")}
    with _index_lock(root):
        prior = {item["relative_path"]: item for item in _read(root / "文件清单.json", {}).get("files", [])}
        records = []
        for directory, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = sorted(name for name in dirs if not (Path(directory) / name).is_symlink()
                             and not getattr(Path(directory) / name, "is_junction", lambda: False)())
            for name in sorted(names):
                if name in _INDEX_NAMES or name.endswith((".tmp", ".lock")):
                    continue
                path = Path(directory) / name
                try:
                    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                        continue
                    relative = path.relative_to(root).as_posix()
                    metadata = {}
                    if relative.startswith("artifacts/"):
                        metadata["current"] = str(path.resolve()) in current
                        if not metadata["current"]:
                            metadata["group"] = "历史版本"
                    records.append(_record(run_id, root, path, prior.get(relative), **metadata))
                except (OSError, ValueError):
                    # A process may finish/replace a temporary file while indexing.
                    continue
        records.sort(key=lambda item: (item["group"], item["relative_path"]))
        _write_index(root, state, records)
    _project_index(state["project_id"])
    return {"project_id": state["project_id"], "run_id": run_id, "directory": str(root),
            "project_directory": str(project_dir(state["project_id"])), "files": [_public(item) for item in records]}


def register_file(run_id: str, path, **metadata) -> dict:
    from . import store
    state = store.get(run_id)
    root = store.run_dir(run_id)
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        relative = candidate.relative_to(root).as_posix()
    except ValueError:
        raise ValueError("文件不属于本次研究") from None
    candidate = _safe(root, relative)
    if not candidate.is_file():
        raise ValueError("归档文件不存在")
    with _index_lock(root):
        records = _read(root / "文件清单.json", {}).get("files", [])
        prior = next((item for item in records if item.get("relative_path") == relative), None)
        record = _record(run_id, root, candidate, prior, **metadata)
        records = [item for item in records if item.get("relative_path") != relative] + [record]
        _write_index(root, state, records)
    return _public(record)


def file_record(run_id: str, file_id: str) -> dict:
    from . import store
    if not isinstance(file_id, str) or not re.fullmatch(r"[0-9a-f]{32}", file_id):
        raise KeyError("文件不存在")
    root = store.run_dir(run_id)
    values = _read(root / "文件清单.json", {}).get("files", [])
    record = next((item for item in values if item.get("id") == file_id), None)
    if record is None:
        values = run_files(run_id)["files"]
        record = next((item for item in values if item.get("id") == file_id), None)
    if record is None:
        raise KeyError("文件不存在")
    path = _safe(root, record["relative_path"])
    if not path.is_file():
        raise KeyError("文件不存在")
    return {**_public(record), "path": str(path)}


def save_export(run_id: str, filename: str, content, mime_type: str = "application/octet-stream") -> dict:
    from . import store
    store.get(run_id)
    if not isinstance(content, (bytes, str)):
        raise ValueError("导出内容须为文本或文件字节")
    content = content.encode("utf-8") if isinstance(content, str) else content
    if len(content) > 30 * 1024 * 1024:
        raise ValueError("导出文件超过30MB")
    name = _slug(filename, 160)
    path = _safe(store.run_dir(run_id), (Path("exports") / uuid.uuid4().hex / name).as_posix())
    _atomic(path, content)
    return register_file(run_id, path, mime_type=mime_type)


def open_folder(run_id: str) -> dict:
    from . import store
    store.get(run_id)
    path = store.run_dir(run_id)
    if os.name == "nt":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"opened": True, "directory": str(path)}
