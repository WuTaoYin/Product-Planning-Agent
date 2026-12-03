"""经营驾驶舱（产品化升级）。

全部指标来自系统真实数据（数据库 + 已上传数据集文件）确定性计算：
- 已导入数据量 / SKU 数 / 评价数 / 数据时间范围 / 数据质量 / 机会数 / 销售趋势。
- 不生成任何虚假数字；缺少数据时明确标注。

对应前端「经营驾驶舱」首页。
"""

from __future__ import annotations

import json
from typing import Optional

import pandas as pd

from mvp import db
from mvp.services.cleaning import _find_column, load_dataset_frame


def _safe_float(v) -> Optional[float]:
    try:
        f = float(v)
        return f
    except (TypeError, ValueError):
        return None


def _load_sales_summary(dataset_id: Optional[int]) -> dict:
    """确定性销售概览：行数、SKU 数、日期范围、销量/销售额合计。"""
    if not dataset_id:
        return {"available": False, "note": "未上传销售数据"}
    ds = db.get_dataset(dataset_id)
    if ds is None:
        return {"available": False, "note": "销售数据不存在"}
    try:
        df = load_dataset_frame(dataset_id)
    except Exception as e:
        return {"available": False, "note": f"销售数据加载失败: {e}"}
    if df.empty:
        return {"available": False, "note": "销售数据为空"}

    columns = [str(c) for c in df.columns]
    sku_col = _find_column(columns, ["sku", "商品", "product"])
    date_col = _find_column(columns, ["日期", "date", "time"])
    qty_col = _find_column(columns, ["销量", "数量", "qty"])
    amount_col = _find_column(columns, ["销售额", "金额", "amount", "sales_amount"])

    out = {
        "available": True,
        "row_count": int(len(df)),
        "sku_count": int(df[sku_col].nunique()) if sku_col else 0,
        "date_range": None,
        "total_sales_qty": None,
        "total_sales_amount": None,
        "trend": [],
    }

    # 日期范围
    if date_col:
        try:
            dates = pd.to_datetime(df[date_col], errors="coerce")
            dates = dates.dropna()
            if len(dates):
                out["date_range"] = {
                    "min": dates.min().strftime("%Y-%m-%d"),
                    "max": dates.max().strftime("%Y-%m-%d"),
                }
        except Exception:
            pass

    # 合计
    if qty_col:
        s = pd.to_numeric(df[qty_col], errors="coerce")
        if len(s):
            out["total_sales_qty"] = round(float(s.sum()), 2)
    if amount_col:
        s = pd.to_numeric(df[amount_col], errors="coerce")
        if len(s):
            out["total_sales_amount"] = round(float(s.sum()), 2)

    # 按日趋势（真实数据）：日期列 + 销量列
    if date_col and qty_col:
        try:
            tmp = df[[date_col, qty_col]].copy()
            tmp["_d"] = pd.to_datetime(tmp[date_col], errors="coerce")
            tmp["_q"] = pd.to_numeric(tmp[qty_col], errors="coerce")
            tmp = tmp.dropna(subset=["_d", "_q"])
            if len(tmp):
                g = tmp.groupby(tmp["_d"].dt.strftime("%Y-%m-%d"))["_q"].sum().sort_index()
                out["trend"] = [{"date": str(k), "sales_qty": round(float(v), 2)} for k, v in g.items()]
        except Exception:
            pass

    return out


def _load_review_summary(dataset_id: Optional[int]) -> dict:
    if not dataset_id:
        return {"available": False, "note": "未上传消费者评价数据"}
    ds = db.get_dataset(dataset_id)
    if ds is None:
        return {"available": False, "note": "评价数据不存在"}
    return {
        "available": True,
        "row_count": int(ds.record_count or 0),
        "file_name": ds.file_name,
        "collect_time": ds.collect_time,
        "trusted_level": ds.trusted_level,
    }


def _load_quality_summary(datasets=None) -> list:
    """数据质量：每个数据集的清洗评分与可信等级（来自 cleaning_report，真实）。"""
    rows = []
    for ds in (datasets if datasets is not None else db.list_datasets()):
        report = db.get_latest_cleaning_report(ds["id"])
        rows.append({
            "dataset_id": ds["id"],
            "dataset_type": ds["dataset_type"],
            "file_name": ds["file_name"],
            "status": ds["status"],
            "record_count": ds["record_count"],
            "quality_score": round(report.quality_score, 1) if report else None,
            "trusted_level": (report.trusted_level if report else ds["trusted_level"]),
            "issues_count": len(report.issues) if report else None,
        })
    scored = [r["quality_score"] for r in rows if r["quality_score"] is not None]
    avg_score = round(sum(scored) / len(scored), 1) if scored else None
    return {"datasets": rows, "avg_quality_score": avg_score}


def get_dashboard_summary(project_id: Optional[int] = None) -> dict:
    """经营驾驶舱汇总（全部真实数据计算）。只统计当前项目绑定的使用中数据集。"""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    proj = db.get_project(pid) if pid is not None else None
    ds_list = db.list_datasets(project_id=pid, active_only=True) if pid is not None else []
    datasets = {d["dataset_type"]: d for d in ds_list}
    sales_id = datasets.get("sales", {}).get("id")
    reviews_id = datasets.get("reviews", {}).get("id")

    sales = _load_sales_summary(sales_id)
    reviews = _load_review_summary(reviews_id)
    quality = _load_quality_summary(ds_list)
    from mvp.services import opportunity
    # Stored legacy/current records may now be pending or quarantined after a
    # source change. Count only the same safe open projections shown in the pool.
    pool = opportunity.get_opportunity_pool(project_id=pid) if pid is not None else {"opportunities": []}
    opportunities = [o for o in pool["opportunities"] if o.get("status") == "open"
                     and o.get("semantic_review", {}).get("status") == "open"]
    analysis = db.get_latest_consumer_analysis(project_id=pid)
    latest_analysis = None
    analysis_availability = "not_analyzed"
    analysis_error = None
    if analysis is not None:
        from mvp.services.consumer_analysis import reconstruct_saved_analysis
        try:
            latest_analysis = reconstruct_saved_analysis(analysis)
            analysis_availability = "available"
        except Exception as error:
            # A missing/inactive source must not restore raw historical claims
            # merely to keep the rest of the dashboard available.
            analysis_availability = "saved_analysis_source_unavailable"
            analysis_error = str(error)
    profile = db.get_profile(project_id=pid)

    # 数据量：项目内各数据集行数合计
    total_rows = 0
    for d in ds_list:
        total_rows += int(d.get("record_count") or 0)

    return {
        "company_name": (profile.company_name if profile else None),
        "project_id": pid,
        "project_name": (proj.name if proj else None),
        "generated_at": None,  # 由前端填充本地时间
        "metrics": {
            "total_data_rows": total_rows,
            "sales_rows": sales.get("row_count") if sales.get("available") else None,
            "sku_count": sales.get("sku_count") if sales.get("available") else None,
            "review_count": reviews.get("row_count") if reviews.get("available") else None,
            "date_range": sales.get("date_range"),
            "total_sales_qty": sales.get("total_sales_qty"),
            "total_sales_amount": sales.get("total_sales_amount"),
            "opportunity_count": len(opportunities),
            "avg_quality_score": quality["avg_quality_score"],
        },
        "sales": sales,
        "reviews": reviews,
        "quality": quality,
        "datasets": ds_list,
        "opportunity_count_open": len(opportunities),
        "latest_analysis": latest_analysis,
        "latest_analysis_availability": analysis_availability,
        "latest_analysis_error": analysis_error,
    }
