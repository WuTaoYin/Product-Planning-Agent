"""N2 企业数据管理：上传真实商品销售/成本/库存/消费者评价数据并持久化。

- 新文件保存到所属项目的 uploads/类型/唯一上传目录；历史文件路径继续可读
- 元数据写入数据库（来源、采集时间、可信等级、行数、列名）
- 支持 CSV / Excel / JSON
"""

from __future__ import annotations

import json
import hashlib
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from mvp import db
from mvp.services import column_mapper

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
UPLOAD_ROOT = os.path.join(
    os.environ.get("MVP_DATA_DIR", os.path.join(_PROJECT_ROOT, "data")), "uploads"
)

VALID_TYPES = {
    "sales": "销售数据",
    "cost": "成本数据",
    "inventory": "库存数据",
    "reviews": "消费者评价数据",
}

# 各类型推荐的必填/关键列（用于上传时提示，不强制全部）
KEY_COLUMNS = {
    "sales": ["商品", "销量", "销售额", "日期"],
    "cost": ["商品", "成本", "成本价"],
    "inventory": ["商品", "库存", "库存量"],
    "reviews": ["评价", "评价内容", "评论"],
}


class UploadError(ValueError):
    pass


def _ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def _safe_name(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "._-").strip() or "file"


def _create_project_upload(project_id: int, dataset_type: str, file_name: str, file_bytes: bytes):
    """Allocate one project-owned directory per upload, independent of its name/time."""
    from mvp.pipeline import archive
    root = archive.project_dir(project_id)
    parent = root / "uploads" / dataset_type
    parent.mkdir(parents=True, exist_ok=True)
    if not parent.resolve().is_relative_to(root.resolve()):
        raise ValueError("上传目录越出所属项目")
    upload_id = uuid.uuid4().hex
    directory = parent / upload_id
    directory.mkdir()
    raw_path = directory / ("original_" + _safe_name(file_name))
    try:
        raw_path.write_bytes(file_bytes)
    except Exception:
        raw_path.unlink(missing_ok=True)
        directory.rmdir()
        raise
    metadata = {
        "schema_version": 1, "upload_id": upload_id, "project_id": project_id,
        "dataset_type": dataset_type, "source_kind": "browser_upload",
        "original_filename": file_name, "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "raw_path": str(raw_path), "raw_sha256": hashlib.sha256(file_bytes).hexdigest(),
        "raw_size_bytes": len(file_bytes),
    }
    return directory, raw_path, metadata


def _write_upload_source(directory: Path, metadata: dict) -> Path:
    path = directory / "source.json"
    temporary = directory / ("source." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _discard_upload(directory: Path) -> None:
    """Only remove files in a newly allocated, unregistered upload directory."""
    for path in directory.iterdir():
        if path.is_file() or path.is_symlink():
            path.unlink(missing_ok=True)
    directory.rmdir()


def _infer_type_from_name(file_name: str) -> Optional[str]:
    lower = file_name.lower()
    for t in VALID_TYPES:
        if t in lower:
            return t
    # 中文/别名匹配
    alias = {
        "sales": ["销售", "销量"],
        "cost": ["成本"],
        "inventory": ["库存"],
        "reviews": ["评价", "评论", "review"],
    }
    for t, keys in alias.items():
        if any(k in lower for k in keys):
            return t
    return None


def _parse_file(path: str) -> pd.DataFrame:
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".csv", ".txt"):
            for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
                try:
                    return pd.read_csv(path, encoding=enc)
                except UnicodeDecodeError:
                    continue
            raise UploadError("无法识别文件编码（尝试 utf-8/gbk）")
        if ext in (".xlsx", ".xls"):
            return pd.read_excel(path)
        if ext in (".json",):
            return pd.read_json(path)
        raise UploadError(f"不支持的文件类型: {ext}（支持 CSV/Excel/JSON）")
    except UploadError:
        raise
    except Exception as e:
        raise UploadError(f"文件解析失败: {e}")


def upload_dataset(
    file_name: str,
    file_bytes: bytes,
    dataset_type: Optional[str] = None,
    source: str = "",
    collect_time: str = "",
    project_id: Optional[int] = None,
) -> dict:
    """上传数据集。dataset_type 缺省时按文件名推断；project_id 缺省绑定当前项目。"""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if pid is None:
        raise UploadError("尚未创建或选择企划项目，请先新建/切换项目后再上传数据")
    if db.get_project(pid) is None:
        raise UploadError("企划项目不存在，请重新选择项目")
    if not file_name:
        raise UploadError("缺少文件名")
    if dataset_type and dataset_type not in VALID_TYPES:
        raise UploadError(f"未知数据集类型: {dataset_type}，可选: {list(VALID_TYPES)}")
    if dataset_type is None:
        dataset_type = _infer_type_from_name(file_name)
    if dataset_type is None:
        raise UploadError("无法推断数据集类型，请显式指定（sales/cost/inventory/reviews）")

    if not source:
        source = f"企业上传（{VALID_TYPES.get(dataset_type, dataset_type)}）"
    if not collect_time:
        collect_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    try:
        directory, raw_path, metadata = _create_project_upload(pid, dataset_type, file_name, file_bytes)
    except ValueError as exc:
        raise UploadError(str(exc)) from exc
    try:
        df = _parse_file(str(raw_path))
        if df.empty:
            raise UploadError("文件内容为空或无法解析出数据行")
        verr = column_mapper.validation_error(df, dataset_type)
        if verr:
            raise UploadError(verr)
        df_std, mapping = column_mapper.normalize_columns(df, dataset_type)
        notes = column_mapper.mapping_notes(df, dataset_type)
        std_path = directory / "standard.csv"
        df_std.to_csv(std_path, index=False, encoding="utf-8-sig")
        metadata.update(source=source, collect_time=collect_time, status="uploaded",
                        standard_path=str(std_path), standard_sha256=hashlib.sha256(std_path.read_bytes()).hexdigest(),
                        record_count=int(len(df_std)), column_mapping=mapping)
        source_path = _write_upload_source(directory, metadata)
        ds = db.add_dataset(
            dataset_type=dataset_type, file_name=file_name, source=source, collect_time=collect_time,
            trusted_level="A", status="uploaded", record_count=int(len(df_std)),
            columns=json.dumps([str(c) for c in df_std.columns], ensure_ascii=False),
            file_path=str(std_path), project_id=pid,
        )
    except Exception:
        _discard_upload(directory)
        raise

    record_count = int(len(df_std))
    columns = [str(c) for c in df_std.columns]
    # 关键列提示（基于标准化列名）
    key_hits = [c for c in KEY_COLUMNS.get(dataset_type, []) if any(c in col for col in columns)]

    db.add_execution_log(
        "N2", "企业内部数据读取", "success",
        f"上传成功：{file_name}（{VALID_TYPES.get(dataset_type, dataset_type)}，{record_count} 行）"
        + (f"，字段智能映射：{', '.join(notes[:8])}" if notes else ""),
        json.dumps({
            "dataset_type": dataset_type,
            "record_count": record_count,
            "key_columns_hit": key_hits,
            "column_mapping": mapping,
            "mapping_notes": notes,
        }, ensure_ascii=False),
    )
    return dict(ds.to_dict(), column_mapping=mapping, mapping_notes=notes,
                raw_path=str(raw_path), source_metadata_path=str(source_path))
