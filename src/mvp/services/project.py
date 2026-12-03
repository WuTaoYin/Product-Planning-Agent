"""企划项目 / 数据空间：项目创建、切换、数据绑定与数据来源汇总。

规则：
- 每次商品企划任务使用独立项目；
- 销售/成本/库存/评价数据集必须绑定到具体项目（project_id）；
- 分析类模块只读取当前项目下 is_active=True 的数据，禁止跨项目/样例混用；
- 样例数据统一绑定「系统演示项目」，与正式项目完全隔离。
"""

from __future__ import annotations

import json
from typing import Optional

from mvp import db

DATASET_TYPE_LABELS = {
    "sales": "销售数据",
    "cost": "成本数据",
    "inventory": "库存数据",
    "reviews": "消费者评价数据",
    "market": "市场数据",
}


class ProjectError(ValueError):
    pass


def create_project(name: str, description: str = "") -> dict:
    name = (name or "").strip()
    if not name:
        raise ProjectError("项目名称不能为空")
    p = db.add_project(name=name, description=description, is_demo=False)
    from mvp.pipeline import archive
    archive.project_files(p.id)
    return p.to_dict()


def list_projects() -> list:
    return db.list_projects()


def get_active_project_info() -> dict:
    p = db.get_active_project()
    if p is None:
        raise ProjectError("尚未选择企划项目")
    return p.to_dict()


def get_active_project_id() -> Optional[int]:
    """当前激活项目 ID（无则 None）。"""
    try:
        info = get_active_project_info()
    except ProjectError:
        return None
    return info.get("id") if info else None


def set_active_project(project_id: int) -> dict:
    p = db.get_project(project_id)
    if p is None:
        raise ProjectError(f"项目不存在: id={project_id}")
    db.set_active_project_id(project_id)
    return p.to_dict()


def data_source_summary(project_id: Optional[int] = None) -> dict:
    """当前项目各类型可用（is_active）数据集的统计与文件明细，用于分析页「本次分析数据来源」。"""
    pid = project_id if project_id is not None else db.get_active_project_id()
    if pid is None:
        raise ProjectError("尚未选择企划项目")
    p = db.get_project(pid)
    if p is None:
        raise ProjectError(f"项目不存在: id={pid}")
    dss = db.list_datasets(project_id=pid, active_only=True)
    by_type: dict = {t: [] for t in ("sales", "cost", "inventory", "reviews")}
    for d in dss:
        by_type.setdefault(d["dataset_type"], []).append(d)
    datasets = {}
    for t, label in DATASET_TYPE_LABELS.items():
        items = by_type.get(t, [])
        datasets[t] = {
            "label": label,
            "count": len(items),
            "rows": sum(int(x["record_count"]) for x in items),
            "items": [
                {
                    "id": x["id"],
                    "file_name": x["file_name"],
                    "record_count": x["record_count"],
                    "status": x["status"],
                    "collect_time": x["collect_time"],
                    "trusted_level": x["trusted_level"],
                }
                for x in items
            ],
        }
    # 市场数据使用独立 MarketDataset 表
    datasets["market"] = {
        "label": DATASET_TYPE_LABELS["market"],
        "count": db.market_dataset_count(pid),
        "rows": db.market_product_count(pid),
        "items": [
            {
                "id": x["id"],
                "file_name": x["file_name"],
                "record_count": x["record_count"],
                "status": x["status"],
                "collect_time": x["created_at"],
                "trusted_level": "external_estimated",
            }
            for x in db.list_market_datasets(project_id=pid, status=None)
        ],
    }
    return {
        "project": p.to_dict(),
        "datasets": datasets,
        "total_rows": sum(datasets[t]["rows"] for t in datasets),
    }


def resolve_dataset(dataset_id: int, project_id: Optional[int] = None) -> dict:
    """校验数据集存在、属于当前项目且处于使用中；返回 dataset dict。"""
    pid = project_id if project_id is not None else db.get_active_project_id()
    ds = db.get_dataset(dataset_id)
    if ds is None:
        raise ProjectError(f"数据集不存在: id={dataset_id}")
    if pid is None:
        raise ProjectError("尚未选择企划项目，无法确定数据空间")
    if ds.project_id != pid:
        p = db.get_project(ds.project_id)
        cur = db.get_project(pid)
        raise ProjectError(
            f"数据集不属于当前项目：当前项目「{cur.name if cur else pid}」，"
            f"该数据集属于「{p.name if p else ds.project_id}」。请切换到所属项目或移动数据集。"
        )
    if not ds.is_active:
        raise ProjectError(f"数据集「{ds.file_name}」已停用，请先启用后再分析")
    return ds.to_dict()


def latest_dataset_of_type(dataset_type: str, project_id: Optional[int] = None) -> dict:
    """当前项目下指定类型最新的一条使用中数据集。"""
    pid = project_id if project_id is not None else db.get_active_project_id()
    if pid is None:
        raise ProjectError("尚未选择企划项目，无法确定数据空间")
    dss = db.list_datasets(dataset_type=dataset_type, project_id=pid, active_only=True)
    if not dss:
        p = db.get_project(pid)
        raise ProjectError(
            f"当前项目「{p.name if p else pid}」下没有可用的{DATASET_TYPE_LABELS.get(dataset_type, dataset_type)}。"
            f"请先上传并启用该类型数据。"
        )
    return dss[0]
