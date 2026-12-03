"""N1 企业需求采集：结构化输入表单 → 企业需求档案。

字段：企业基本信息、现有产品、目标市场、目标消费者、开发预算、供应链条件、渠道、约束。
自动检测信息缺口（缺填的推荐字段），写入 info_gaps。
"""

from __future__ import annotations

import json
from typing import Optional

from mvp import db

# 推荐采集字段（信息缺口检测用）
RECOMMENDED_FIELDS = [
    ("company_name", "企业名称"),
    ("industry", "所属行业"),
    ("main_products", "现有产品"),
    ("target_market", "目标市场"),
    ("target_consumers", "目标消费者"),
    ("budget", "开发预算"),
    ("supply_chain", "供应链条件"),
    ("channels", "销售渠道"),
]


def save_company_profile(data: dict, project_id: Optional[int] = None) -> dict:
    """保存企业需求档案（当前企划项目），并自动生成信息缺口清单。"""
    from mvp.services import project as project_svc
    if project_id is None:
        project_id = project_svc.get_active_project_id()
    gaps = []
    for field, label in RECOMMENDED_FIELDS:
        if not str(data.get(field, "") or "").strip():
            gaps.append(f"未填写：{label}")
    if not gaps:
        gaps.append("暂无（信息完整）")

    data["info_gaps"] = gaps
    profile = db.save_profile(data, project_id=project_id)

    db.add_execution_log(
        "N1", "企业需求采集", "success",
        f"企业需求档案已保存（项目 {project_id}）：{profile.company_name or '未命名企业'}",
        json.dumps({"info_gaps": gaps, "project_id": project_id}, ensure_ascii=False),
    )
    return profile.to_dict()


def get_company_profile(project_id: Optional[int] = None) -> dict:
    from mvp.services import project as project_svc
    if project_id is None:
        project_id = project_svc.get_active_project_id()
    profile = db.get_profile(project_id=project_id)
    if profile is None:
        return {"profile": None}
    return {"profile": profile.to_dict()}
