"""Run-bound questionnaire files, immutable imports and explicit source tracking."""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import store

MAX_BYTES = 25 * 1024 * 1024
_TTL = 30 * 60
_selections: dict[str, dict] = {}
_guard = threading.RLock()
_run_locks: dict[str, threading.RLock] = {}
_TERMINAL = {"completed", "completed_with_gaps", "cancelled"}
_EXTENSIONS = {".xlsx", ".csv"}


def _lock(run_id):
    with _guard:
        return _run_locks.setdefault(run_id, threading.RLock())


def _validate_wave(wave):
    if type(wave) is not int or wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")


def _field(base, wave):
    _validate_wave(wave)
    return base if wave == 1 else f"{base}_wave2"


def _history_field(wave):
    _validate_wave(wave)
    return "survey_source_history" if wave == 1 else "survey_source_wave2_history"


def _mutable(run_id, wave=1):
    state = store.get(run_id)
    _validate_wave(wave)
    from . import questionnaire
    if not questionnaire.is_enabled(state, wave):
        raise ValueError(f"第{wave}波消费者问卷已关闭，请先开启")
    if wave == 2 and not state.get("selected"):
        raise ValueError("请先确认具体产品，再导入第二波问卷结果")
    dispatch = state.get("agent_dispatch") or {}
    if (state.get("status") == "running" or dispatch.get("status") in {"queued", "running", "unknown"}
            or dispatch.get("requires_reconciliation")):
        raise ValueError("研究运行期间不能替换问卷，请等待研究暂停")
    if state.get("status") in _TERMINAL and not questionnaire.allows_supplement(state, wave):
        raise ValueError("已结束研究保留原问卷，请在新研究版本中导入答卷")
    return state


def _pick_file():
    """Use a separate main-thread helper; the HTTP worker owns no GUI loop."""
    if os.name != "nt":
        raise ValueError("本机选表暂支持 Windows；其他环境请上传问卷结果表")
    helper = Path(__file__).resolve().parents[3] / "scripts" / "select_survey_file.py"
    try:
        result = subprocess.run([sys.executable, str(helper)], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=300, shell=False,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as error:
        raise ValueError("选择文件超时，请重新点击选择问卷结果表") from error
    try:
        value = json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise ValueError("本机文件选择窗口暂不可用，请使用上传入口") from error
    if result.returncode or value.get("error"):
        raise ValueError("本机文件选择窗口暂不可用，请使用上传入口")
    return value.get("path") or None


def _read(path):
    path = Path(path).resolve()
    if path.suffix.lower() not in _EXTENSIONS:
        raise ValueError("请选择 XLSX 或 CSV 问卷结果表；XLS 请先另存为 XLSX")
    try:
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            content = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
    except FileNotFoundError as error:
        raise ValueError("源文件不存在，请重新选择问卷结果表") from error
    except OSError as error:
        raise ValueError("无法读取问卷结果表，请关闭文件占用后重试") from error
    if not content:
        raise ValueError("问卷结果表为空")
    if len(content) > MAX_BYTES:
        raise ValueError("问卷结果表超过25MB，请分批导入")
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("问卷结果表正在修改，请保存后重试")
    return path, content, after


def _csv_text(content):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding), encoding
        except UnicodeDecodeError:
            pass
    raise ValueError("CSV 编码无法识别，请另存为 UTF-8 CSV 后重试")


def _inspect(content, extension, sheet_name=None):
    if extension == ".xlsx":
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter
        try:
            with ZipFile(io.BytesIO(content)) as archive:
                if sum(item.file_size for item in archive.infolist()) > 512 * 1024 * 1024:
                    raise ValueError("问卷表解压后超过512MB，请精简后导入")
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except (BadZipFile, KeyError, OSError) as error:
            raise ValueError("XLSX 文件无法读取，请检查是否为有效的问卷结果表") from error
        try:
            sheets = book.sheetnames
            selected = sheet_name or sheets[0]
            if selected not in sheets:
                raise ValueError("选择的工作表不存在")
            sheet = book[selected]
            if (sheet.max_column or 0) > 2000:
                raise ValueError("问卷表超过2000列，请删除格式空列后导入")
            values = list(sheet.iter_rows(min_row=1, max_row=6, values_only=True))
            header = values[0] if values else []
            columns = [{"key": get_column_letter(index + 1), "label": str(value).strip()}
                       for index, value in enumerate(header) if value is not None and str(value).strip()]
            rows = [{get_column_letter(index + 1): store.json_safe(row[index] if index < len(row) else None)
                     for index in range(len(header))}
                    for row in values[1:] if any(value is not None for value in row)]
            # Restrict preview to columns that actually have a header.
            rows = [{column["key"]: str(row.get(column["key"]) or "")[:2000] for column in columns}
                    for row in rows]
            return {"sheets": sheets, "sheet_name": selected, "columns": columns, "rows": rows}
        finally:
            book.close()
    text, encoding = _csv_text(content)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    names = reader.fieldnames or []
    if len(names) > 2000:
        raise ValueError("问卷表超过2000列")
    if len(set(names)) != len(names):
        raise ValueError("CSV 包含重名列，请先为题目设置不同列名")
    rows = []
    for _, row in zip(range(5), reader):
        rows.append({str(key): str(value or "")[:2000] for key, value in row.items() if key is not None})
    return {"sheets": ["CSV"], "sheet_name": "CSV", "columns": [{"key": str(name), "label": str(name)} for name in names],
            "rows": rows, "encoding": encoding}


def _book(run_id, wave=1):
    from . import questionnaire
    _validate_wave(wave)
    value = questionnaire.codebook(run_id, wave)
    if wave == 2 and not value.get("questions"):
        raise ValueError("第二波单品问卷尚未生成，生成完成后再选择或导入答卷")
    identity = questionnaire.scope_hash(store.get(run_id), wave)
    if value.get("scope_hash") and value["scope_hash"] != identity:
        raise ValueError("研究范围已改变，请先重新生成适用于当前范围的问卷")
    return {**copy.deepcopy(value), "scope_hash": identity}


def _mapping(book, preview):
    if book.get("questions"):
        from .survey import match_columns
        return match_columns({column["key"]: column["label"] for column in preview["columns"]}, book)["columns"]
    columns = preview["columns"]
    proposed = {key: value for key, value in book.get("columns", {}).items()
                if value in {column["key"] for column in columns}}
    return proposed


def _remember(run_id, path, wave=1):
    _validate_wave(wave)
    resolved, content, stat = _read(path)
    from .questionnaire import scope_hash
    book = _book(run_id, wave)
    token = secrets.token_urlsafe(32)
    with _guard:
        cutoff = time.monotonic() - _TTL
        for key, item in list(_selections.items()):
            if item["created"] < cutoff:
                _selections.pop(key, None)
        _selections[token] = {"run_id": run_id, "wave": wave, "path": str(resolved), "created": time.monotonic(),
                              "codebook": book, "scope_hash": scope_hash(store.get(run_id), wave),
                              "content_sha256": hashlib.sha256(content).hexdigest()}
    return token, resolved, content, stat


def _selected(run_id, selection_id, wave=1):
    _validate_wave(wave)
    if not isinstance(selection_id, str) or len(selection_id) > 100:
        raise ValueError("文件选择已失效，请重新选择问卷结果表")
    with _guard:
        selection = _selections.get(selection_id)
        if (not selection or selection["run_id"] != run_id or selection.get("wave", 1) != wave
                or time.monotonic() - selection["created"] > _TTL):
            raise ValueError("文件选择已失效，请重新选择问卷结果表")
        selection = copy.deepcopy(selection)
    from .questionnaire import scope_hash
    current = _book(run_id, wave)
    def identity(book):
        return {key: value for key, value in book.items() if key not in {"columns", "sheet_name", "strict_columns"}}
    if (identity(selection["codebook"]) != identity(current)
            or selection["scope_hash"] != scope_hash(store.get(run_id), wave)):
        raise ValueError("问卷版本或研究范围已改变，请重新选择结果表并核对题目列")
    return selection


def _read_selection(run_id, selection_id, wave=1):
    selection = _selected(run_id, selection_id, wave)
    path, content, stat = _read(selection["path"])
    if hashlib.sha256(content).hexdigest() != selection["content_sha256"]:
        raise ValueError("预览期间结果表已修改，请重新选择结果表并核对内容")
    return selection, path, content, stat


def _preview(run_id, token, path, content, sheet_name=None, wave=1):
    _validate_wave(wave)
    preview = _inspect(content, path.suffix.lower(), sheet_name)
    selection = _selected(run_id, token, wave)
    if hashlib.sha256(content).hexdigest() != selection["content_sha256"]:
        raise ValueError("预览期间结果表已修改，请重新选择结果表并核对内容")
    book = selection["codebook"]
    return {"cancelled": False, "selection_id": token, "filename": path.name, "source_path": str(path),
            **preview, "suggested_mapping": _mapping(book, preview),
            "questions": [{key: question.get(key) for key in ("id", "title", "field", "type")}
                          for question in book.get("questions", [])]}


def choose_file(run_id, wave=1):
    _mutable(run_id, wave)
    _book(run_id, wave)
    path = _pick_file()
    if not path:
        return {"cancelled": True, "source": copy.deepcopy(store.get(run_id).get(_field("survey_source", wave)))}
    token, resolved, content, _ = _remember(run_id, path, wave)
    return _preview(run_id, token, resolved, content, wave=wave)


def preview_selection(run_id, selection_id, sheet_name=None, wave=1):
    _mutable(run_id, wave)
    _, path, content, _ = _read_selection(run_id, selection_id, wave)
    return _preview(run_id, selection_id, path, content, sheet_name, wave)


def _prepare_book(run_id, preview, mapping, codebook=None):
    book = copy.deepcopy(codebook) if codebook is not None else _book(run_id)
    if mapping is not None and not isinstance(mapping, dict):
        raise ValueError("题目列映射须为对象")
    mapping = copy.deepcopy(mapping if mapping is not None else _mapping(book, preview))
    allowed = {question["id"] for question in book.get("questions", [])}
    if allowed:
        allowed.add("id")
    if not allowed:
        allowed = {"age", "occupation", "premium", "id", "category_preferences", "pain_points", "purchase_factors"}
    columns = {column["key"] for column in preview["columns"]}
    chosen_columns = []
    questions = {question["id"]: question for question in book.get("questions", [])}
    for key, value in mapping.items():
        if isinstance(value, dict):
            question = questions.get(key, {})
            if question.get("type") != "matrix" or set(value) - set(question.get("rows", [])):
                raise ValueError("只有矩阵题可绑定多个行项列，且须与本版问卷行项一致")
        elif isinstance(value, list) and questions.get(key, {}).get("type") not in {"multiple", "ranking"}:
            raise ValueError("该题型不支持多列映射")
        values = list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else [value]
        if key not in allowed or not values or any(not isinstance(column, str) or column not in columns for column in values):
            raise ValueError("题目映射中包含未知题目或不存在的列")
        chosen_columns.extend(values)
    if len(set(chosen_columns)) != len(chosen_columns):
        raise ValueError("同一结果列不能同时绑定多道题目")
    if book.get("questions") and not mapping:
        raise ValueError("结果表题目与当前问卷不匹配，请确认工作表并设置题目列映射")
    book["columns"] = mapping if book.get("questions") else {**book.get("columns", {}), **mapping}
    if book.get("questions"):
        book["strict_columns"] = True
    book["sheet_name"] = preview["sheet_name"]
    return book, mapping


def import_selection(run_id, selection_id, sheet_name=None, mapping=None, track_source_changes=True, wave=1):
    if type(track_source_changes) is not bool:
        raise ValueError("源文件追踪设置须为布尔值")
    _validate_wave(wave)
    with _lock(run_id):
        state = _mutable(run_id, wave)
        source_field = _field("survey_source", wave)
        history_field = _history_field(wave)
        kind = "survey" if wave == 1 else "survey_wave2"
        selection, path, content, stat = _read_selection(run_id, selection_id, wave)
        preview = _inspect(content, path.suffix.lower(), sheet_name)
        book, mapping = _prepare_book(run_id, preview, mapping, codebook=selection["codebook"])
        content_hash = hashlib.sha256(content).hexdigest()
        identity = hashlib.sha256(json.dumps({"sha256": content_hash, "book": book},
                                ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        previous = state.get(source_field) or {}
        if previous.get("import_identity") == identity:
            def relink(value):
                _mutable_value(value, wave)
                source = value.get(source_field) or {}
                if source.get("import_identity") != identity:
                    raise ValueError("问卷绑定已更新，请刷新后重新选择")
                if source.get("source_path") != str(path):
                    source.setdefault("path_history", []).append({"path": source.get("source_path"), "at": store.utcnow()})
                source.update(source_path=str(path), original_filename=path.name, source_kind="local_file",
                              source_modified_at=_modified(stat), track_source_changes=track_source_changes,
                              source_status="unchanged", last_checked_at=store.utcnow())
            store.mutate(run_id, relink)
            return {**status(run_id, wave=wave), "reused": True}
        same_source = previous.get("source_path") == str(path)
        source_id = previous.get("source_id") if same_source else uuid.uuid4().hex
        version = int(previous.get("answer_version", 0)) + 1
        directory = store.run_dir(run_id) / "inputs" / kind / source_id
        directory.mkdir(parents=True, exist_ok=True)
        snapshot = directory / f"v{version:03d}_{content_hash[:12]}{path.suffix.lower()}"
        temporary = snapshot.with_name(snapshot.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_bytes(content)
            os.replace(temporary, snapshot)
            from .survey import load_survey
            result = load_survey(snapshot, state.get("selected") if wave == 2 else state["category"],
                                 codebook=book, synthetic=False)
            if result.get("status") != "ready" or not result.get("sample_size"):
                raise ValueError(result.get("message") or "结果表没有可用于当前问卷统计的有效答卷，请核对文件与题目映射")
            source = {"source_id": source_id, "project_id": state["project_id"], "run_id": run_id, "wave": wave,
                      "source_kind": "local_file", "source_path": str(path), "original_filename": path.name,
                      "sheet_name": preview["sheet_name"], "column_mapping": mapping,
                      "column_mapping_version": hashlib.sha256(json.dumps(mapping, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                      "questionnaire_id": book.get("questionnaire_id"),
                      "questionnaire_version": book.get("questionnaire_version"), "scope_hash": book.get("scope_hash"),
                      "file_size": len(content), "source_modified_at": _modified(stat),
                      "source_sha256": content_hash, "snapshot_sha256": content_hash,
                      "snapshot_relative_path": snapshot.relative_to(store.run_dir(run_id)).as_posix(),
                      "snapshot_path": str(snapshot), "imported_at": store.utcnow(), "answer_version": version,
                      "input_row_count": result.get("input_row_count", len(result.get("rows", []))),
                      "valid_row_count": result["sample_size"], "track_source_changes": track_source_changes,
                      "source_status": "unchanged", "last_checked_at": store.utcnow(), "import_identity": identity,
                      "supersedes_source_version": previous.get("answer_version")}
            metadata = snapshot.with_suffix(snapshot.suffix + ".source.json")
            store.write_json(metadata, source)
            item = {"id": uuid.uuid4().hex, "path": str(snapshot), "kind": kind, "platform": "用户问卷",
                    "name": path.name, "created_at": store.utcnow(), "sha256": content_hash,
                    "survey_source": source, _field("survey_codebook", wave): book}
            adopt_answers(run_id, item, wave, result=result)
            return {**status(run_id, wave=wave), "reused": False}
        except Exception:
            snapshot.unlink(missing_ok=True)
            snapshot.with_suffix(snapshot.suffix + ".source.json").unlink(missing_ok=True)
            raise
        finally:
            temporary.unlink(missing_ok=True)


def _modified(stat):
    return datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()


def _mutable_value(value, wave=1):
    _validate_wave(wave)
    from . import questionnaire
    if not questionnaire.is_enabled(value, wave):
        raise ValueError(f"第{wave}波消费者问卷已关闭，请先开启")
    if wave == 2 and not value.get("selected"):
        raise ValueError("请先确认具体产品，再导入第二波问卷结果")
    dispatch = value.get("agent_dispatch") or {}
    if ((value.get("status") in {"running", *_TERMINAL} and not questionnaire.allows_supplement(value, wave))
            or dispatch.get("status") in {"queued", "running", "unknown"}
            or dispatch.get("requires_reconciliation")):
        raise ValueError("当前研究状态不允许修改问卷绑定")


def adopt_answers(run_id, item, wave, result=None):
    """Publish supplementary answers and their statistics together."""
    from . import engine, questionnaire

    with _lock(run_id):
        state = _mutable(run_id, wave)
        if not questionnaire.allows_supplement(state, wave):
            return engine.invalidate_for_input(run_id, item["kind"], input_item=item)

        source = item["survey_source"]
        book = item["survey_codebook_wave2"]
        previous = state.get("survey_source_wave2") or {}
        version = int(previous.get("answer_version", 0)) + 1
        if source["answer_version"] != version:
            raise ValueError("已有新版答卷导入，请重新读取后重试")
        if result is None:
            from .survey import load_survey
            result = load_survey(item["path"], state["selected"], codebook=book, synthetic=False)
        if result.get("status") != "ready" or not result.get("sample_size"):
            raise ValueError(result.get("message") or "结果表没有有效答卷")
        result = {**result, "wave": 2, "selected_product": state["selected"],
                  "answer_version": version, "import_identity": source["import_identity"]}
        title = "单品消费者问卷分析报告"
        report_state = {**state, "survey_source_wave2": source, "survey_path_wave2": item["path"],
                        "inputs": [*state["inputs"], item]}
        artifacts = engine._prepare_report(report_state, "survey_wave2", title, result, rows=result.get("rows", []))

        def commit(current):
            _mutable_value(current, wave)
            if not questionnaire.allows_supplement(current, wave):
                raise ValueError("当前研究状态已改变，请刷新后重试")
            prior = current.get("survey_source_wave2") or {}
            if prior != previous:
                raise ValueError("已有新版答卷导入，请重新读取后重试")
            q = current.get("questionnaire_wave2") or {}
            if (source["run_id"] != run_id or source["project_id"] != current["project_id"]
                    or source["questionnaire_id"] != q.get("id")
                    or source["questionnaire_version"] != q.get("version")
                    or source["scope_hash"] != questionnaire.scope_hash(current, wave)):
                raise ValueError("问卷版本或研究范围已改变，请重新选择结果表")
            if prior:
                current.setdefault("survey_source_wave2_history", []).append(copy.deepcopy(prior))
            current["survey_source_wave2"] = source
            current["survey_path_wave2"] = item["path"]
            current["settings"]["survey_codebook_wave2"] = book
            current["inputs"].append(item)
            current["results"]["survey_wave2"] = result
            current["artifacts"] = [a for a in current["artifacts"] if a.get("stage") != "survey_wave2"] + artifacts
            stage = next((stage for stage in current["stages"] if stage["key"] == "survey_wave2"), None)
            if stage is None:
                stage = {"key": "survey_wave2", "title": "单品消费者问卷"}
                current["stages"].append(stage)
            now = store.utcnow()
            message = f"已导入并分析 {result['sample_size']} 份有效答卷"
            stage.update(status="completed", started_at=now, finished_at=now, message=message)
            store.event(current, message, stage="survey_wave2")
        return store.mutate(run_id, commit)


def _analysis_status(state, wave):
    result = (state.get("results") or {}).get(_field("survey", wave)) or {}
    if result.get("status") != "ready":
        return None
    fields = ("status", "sample_size", "answer_version", "age_distribution", "occupation_distribution",
              "premium_distribution", "purchase_factors", "pain_points", "warnings")
    analysis = {key: result[key] for key in fields if key in result}
    analysis["question_statistics"] = [
        {key: value for key, value in question.items() if key != "responses"}
        for question in result.get("question_statistics", [])
    ]
    stage = _field("survey", wave)
    html = next((item for item in state.get("artifacts", [])
                 if item.get("stage") == stage and item.get("media_type") == "text/html"), None)
    if html:
        analysis["preview_href"] = f"/api/v1/research/runs/{state['id']}/artifacts/{html['id']}/preview"
    return analysis


def status(run_id, check=False, wave=1):
    _validate_wave(wave)
    state = store.get(run_id)
    source_field = _field("survey_source", wave)
    history_field = _history_field(wave)
    source = copy.deepcopy(state.get(source_field))
    if not source:
        return {"source": None, "history_count": len(state.get(history_field, [])), "analysis": None}
    if check and source.get("track_source_changes") and source.get("source_kind") == "local_file":
        observed = "unchanged"
        try:
            _, content, _ = _read(source["source_path"])
            if hashlib.sha256(content).hexdigest() != source.get("source_sha256"):
                observed = "source_changed"
        except ValueError:
            observed = "source_missing" if not Path(source["source_path"]).is_file() else "source_unavailable"
        checked_at = store.utcnow()
        def save(value):
            current = value.get(source_field)
            if current and current.get("import_identity") == source.get("import_identity"):
                current.update(source_status=observed, last_checked_at=checked_at)
        state = store.mutate(run_id, save)
        source = state.get(source_field)
    return {"source": source, "history_count": len(state.get(history_field, [])),
            "analysis": _analysis_status(state, wave)}


def reimport(run_id, wave=1):
    _validate_wave(wave)
    state = _mutable(run_id, wave)
    source_field = _field("survey_source", wave)
    source = state.get(source_field) or {}
    if source.get("source_kind") != "local_file" or not source.get("source_path"):
        raise ValueError("此问卷没有可追踪的本机来源，请重新选择问卷结果表")
    current = state.get(_field("questionnaire", wave)) or {}
    if source.get("questionnaire_id") and (source.get("questionnaire_id"), source.get("questionnaire_version")) != (current.get("id"), current.get("version")):
        raise ValueError("当前问卷版本已改变，请重新选择结果表并核对题目映射")
    token, _, _, _ = _remember(run_id, source["source_path"], wave)
    return import_selection(run_id, token, source.get("sheet_name"), source.get("column_mapping"),
                            source.get("track_source_changes", True), wave)


def set_tracking(run_id, enabled, wave=1):
    if type(enabled) is not bool:
        raise ValueError("源文件追踪设置须为布尔值")
    _validate_wave(wave)
    source_field = _field("survey_source", wave)
    def change(value):
        source = value.get(source_field)
        if not source:
            raise ValueError("请先选择问卷结果表")
        if source.get("source_kind") != "local_file" and enabled:
            raise ValueError("上传文件没有可追踪的源路径，请通过本机选择文件")
        source["track_source_changes"] = enabled
    store.mutate(run_id, change)
    return status(run_id, check=enabled, wave=wave)


def prepare_upload(run_id, path, filename, sheet_name=None, mapping=None, wave=1):
    """Return a validated input item for the existing atomic upload registration.

    Uploaded files expose no verifiable original absolute path. The caller saves
    bytes inside this run first, calls this helper, then invalidate_for_input.
    """
    _validate_wave(wave)
    state = _mutable(run_id, wave)
    path = Path(path).resolve()
    if not path.is_relative_to(store.run_dir(run_id).resolve()):
        raise ValueError("上传问卷副本不属于当前研究")
    _, content, _ = _read(path)
    preview = _inspect(content, path.suffix.lower(), sheet_name)
    book, mapping = _prepare_book(run_id, preview, mapping, codebook=_book(run_id, wave))
    from .survey import load_survey
    result = load_survey(path, state.get("selected") if wave == 2 else state["category"],
                         codebook=book, synthetic=False)
    if result.get("status") != "ready" or not result.get("sample_size"):
        raise ValueError(result.get("message") or "上传文件没有可用于当前问卷统计的有效答卷")
    digest = hashlib.sha256(content).hexdigest()
    identity = hashlib.sha256(json.dumps({"sha256": digest, "book": book}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    source_field = _field("survey_source", wave)
    previous = state.get(source_field) or {}
    source = {"source_id": uuid.uuid4().hex, "project_id": state["project_id"], "run_id": run_id, "wave": wave,
              "source_kind": "upload", "source_path": None, "original_filename": Path(filename).name,
              "sheet_name": preview["sheet_name"], "column_mapping": mapping,
              "column_mapping_version": hashlib.sha256(json.dumps(mapping, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
              "questionnaire_id": book.get("questionnaire_id"), "questionnaire_version": book.get("questionnaire_version"),
              "scope_hash": book.get("scope_hash"), "file_size": len(content), "source_sha256": digest,
              "snapshot_sha256": digest, "snapshot_path": str(path),
              "snapshot_relative_path": path.relative_to(store.run_dir(run_id)).as_posix(),
              "imported_at": store.utcnow(), "answer_version": int(previous.get("answer_version", 0)) + 1,
              "input_row_count": result.get("input_row_count", len(result.get("rows", []))),
              "valid_row_count": result["sample_size"], "track_source_changes": False,
              "source_status": "upload_snapshot", "last_checked_at": None, "import_identity": identity,
              "supersedes_source_version": previous.get("answer_version")}
    return {"id": uuid.uuid4().hex, "path": str(path), "kind": "survey" if wave == 1 else "survey_wave2", "platform": "用户问卷",
            "name": Path(filename).name, "created_at": store.utcnow(), "sha256": digest,
            "survey_source": source, _field("survey_codebook", wave): book}

