"""N4 数据清洗与验证（确定性代码，不调用 LLM）。

功能：
- 缺失值检查：逐列统计缺失数量与比例
- 重复数据检查：完全重复与按关键列重复
- 异常值检查：数值列 IQR 规则识别异常
- 记录数据来源、采集时间与可信等级（企业数据默认 A 级=高可信）
- 输出清洗报告（JSON）与数据质量评分
"""

from __future__ import annotations

import io
import json
import os
import re
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from mvp import db
from mvp.services import column_mapper

# 各数据集类型的预期关键列（用于重复检测与异常检测）
EXPECTED_COLUMNS: dict[str, list[str]] = {
    "sales": ["sku", "商品", "日期", "销量", "销售额", "单价", "成本"],
    "cost": ["sku", "商品", "成本价", "变动成本", "固定成本"],
    "inventory": ["sku", "商品", "库存量", "安全库存", "周转"],
    "reviews": ["sku", "商品", "评价内容", "评分", "日期"],
}

NUMERIC_HINTS = {
    "销量": ["销量", "数量", "qty", "sales_qty", "sales_quantity"],
    "销售额": ["销售额", "sales", "amount", "gmv"],
    "单价": ["单价", "价格", "price", "unit_price"],
    "成本": ["成本", "成本价", "cost", "unit_cost"],
    "库存": ["库存量", "库存", "stock", "inventory", "qty_on_hand"],
    "评分": ["评分", "rating", "score", "星级"],
    "评价内容": ["评价内容", "评价", "评论", "content", "review", "comment", "text"],
}


def _find_column(columns, hints) -> Optional[str]:
    for col in columns:
        col_lower = str(col).strip().lower()
        for hint in hints:
            if hint.lower() in col_lower or col_lower in hint.lower():
                return col
    return None


def _resolve_file(dataset_id: int):
    ds = db.get_dataset(dataset_id)
    if ds is None:
        raise ValueError(f"数据集不存在: id={dataset_id}")
    if not ds.file_path or not os.path.exists(ds.file_path):
        raise ValueError(f"数据集文件不存在: {ds.file_path or '未保存文件'}")
    return ds


def load_dataset_frame(dataset_id: int, normalize: bool = False) -> pd.DataFrame:
    """加载数据集为 DataFrame（依据扩展名解析 CSV/Excel）。

    normalize=True 时对列名做智能标准化（中英文业务字段 → 内部标准列名），
    使清洗、分析、机会发现全链路统一识别（如 月份→date、商品编号→sku、
    销售数量→sales_qty、净销售额→sales_amount、平均成交价→unit_price）。
    """
    ds = _resolve_file(dataset_id)
    path = ds.file_path
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".csv", ".txt"):
            for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
                try:
                    df = pd.read_csv(path, encoding=enc)
                    if normalize:
                        df, _ = column_mapper.normalize_columns(df, ds.dataset_type)
                    return df
                except UnicodeDecodeError:
                    continue
            raise ValueError("无法识别文件编码（尝试 utf-8/gbk）")
        if ext in (".xlsx", ".xls"):
            df = pd.read_excel(path)
            if normalize:
                df, _ = column_mapper.normalize_columns(df, ds.dataset_type)
            return df
        if ext in (".json",):
            df = pd.read_json(path)
            if normalize:
                df, _ = column_mapper.normalize_columns(df, ds.dataset_type)
            return df
        raise ValueError(f"不支持的文件类型: {ext}")
    except Exception as e:
        if isinstance(e, ValueError) and str(e).startswith("无法识别"):
            raise
        raise ValueError(f"文件解析失败: {e}")


def _to_float_series(series: pd.Series) -> pd.Series:
    """尽力将列转为数值；无法转换的置 NaN，并在报告中标明。"""
    return pd.to_numeric(series, errors="coerce")


def clean_and_validate(dataset_id: int, force: bool = False) -> dict:
    """执行清洗与验证，返回并持久化清洗报告。

    force=True 时允许对已清洗数据集重新清洗；否则已 cleaned 状态返回提示。
    """
    from mvp.services import project as project_svc
    project_svc.resolve_dataset(dataset_id)  # 校验属于当前项目且为使用中
    ds0 = db.get_dataset(dataset_id)
    if ds0 is not None and ds0.status == "cleaned" and not force:
        report = db.get_latest_cleaning_report(dataset_id)
        return {
            "already_cleaned": True,
            "message": (
                f"数据集「{ds0.file_name}」已完成清洗"
                + (f"（质量评分 {round(report.quality_score, 1)}，可信等级 {report.trusted_level}）" if report else "")
                + "。如需重新清洗，请点击“重新清洗”。"
            ),
            "dataset_id": dataset_id,
            "file_name": ds0.file_name,
            "record_count": ds0.record_count,
            "report": report.to_dict() if report else None,
        }
    ds = _resolve_file(dataset_id)
    df = load_dataset_frame(dataset_id, normalize=True)

    original_count = int(len(df))
    columns = [str(c) for c in df.columns]
    missing_summary: dict = {"total_cells": int(df.size), "missing_cells": int(df.isna().sum().sum()), "by_column": {}}
    for col in df.columns:
        cnt = int(df[col].isna().sum())
        ratio = round(cnt / len(df), 4) if len(df) else 0.0
        missing_summary["by_column"][str(col)] = {"missing": cnt, "ratio": ratio}

    # 完全重复行
    full_dups = int(df.duplicated().sum())
    # 关键列重复（如 sku/商品 + 日期）
    key_dup_count = 0
    key_col = _find_column(columns, ["sku", "商品", "product"])
    date_col = _find_column(columns, ["日期", "date", "time"])
    if key_col:
        subset = [key_col]
        if date_col and date_col != key_col:
            subset.append(date_col)
        key_dup_count = int(df.duplicated(subset=subset).sum())

    # 异常值：数值列 IQR
    anomaly_summary: dict = {"by_column": {}, "total_anomalies": 0}
    issues: list = []
    numeric_cols = []
    for col in df.columns:
        s = _to_float_series(df[col])
        if s.notna().sum() >= 4 and s.nunique() > 1:
            numeric_cols.append(str(col))
            q1, q3 = s.quantile([0.25, 0.75])
            iqr = q3 - q1
            if iqr == 0 or pd.isna(iqr):
                continue
            low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            mask = s.notna() & ((s < low) | (s > high))
            cnt = int(mask.sum())
            if cnt > 0:
                anomaly_summary["by_column"][str(col)] = {
                    "count": cnt,
                    "low": round(float(low), 4),
                    "high": round(float(high), 4),
                    "example_values": [float(v) for v in s[mask].head(5).tolist()],
                }
                anomaly_summary["total_anomalies"] += cnt
                issues.append(f"列「{col}」检测到 {cnt} 个超出 IQR 范围的异常值")

    if full_dups > 0:
        issues.append(f"检测到 {full_dups} 行完全重复数据")
    if key_dup_count > 0:
        issues.append(f"按关键列（{key_col}）检测到 {key_dup_count} 行重复数据")

    # 缺失率阈值问题
    high_missing = [
        str(c) for c, v in missing_summary["by_column"].items() if v["ratio"] >= 0.5 and v["missing"] > 0
    ]
    for col in high_missing:
        issues.append(f"列「{col}」缺失率超过 50%，数据完整性不足")

    # 数据质量评分（0-100，扣分制）
    score = 100.0
    if original_count == 0:
        score = 0.0
    else:
        score -= min(30.0, missing_summary["missing_cells"] / max(original_count * max(len(columns), 1), 1) * 100)
        score -= min(20.0, (full_dups + key_dup_count) / original_count * 100)
        score -= min(20.0, anomaly_summary["total_anomalies"] / original_count * 100)
    score = round(max(0.0, min(100.0, score)), 1)

    # 可信等级：企业上传数据默认 A；存在高缺失/大量异常则降级
    trusted_level = "A"
    if score < 60 or len(high_missing) > 0:
        trusted_level = "B"
    if score < 30:
        trusted_level = "C"

    report = {
        "dataset_id": dataset_id,
        "missing_summary": json.dumps(missing_summary, ensure_ascii=False),
        "duplicate_count": full_dups + key_dup_count,
        "anomaly_summary": json.dumps(anomaly_summary, ensure_ascii=False),
        "quality_score": score,
        "trusted_level": trusted_level,
        "issues": json.dumps(issues, ensure_ascii=False),
    }
    db.add_cleaning_report(**report)

    # 更新数据集状态与可信等级
    cleaned_path = os.path.join(os.path.dirname(ds.file_path), f"{os.path.splitext(os.path.basename(ds.file_path))[0]}_cleaned.parquet")
    try:
        df.to_parquet(cleaned_path, index=False)
        cleaned_saved = True
    except Exception:
        cleaned_saved = False

    summary = {
        "original_count": original_count,
        "duplicate_count": full_dups + key_dup_count,
        "anomaly_count": anomaly_summary["total_anomalies"],
        "missing_count": missing_summary["missing_cells"],
        "quality_score": score,
        "trusted_level": trusted_level,
        "cleaned_saved": cleaned_saved,
        "issues": issues,
        "fields_mapping": column_mapper.mapping_notes(df, ds.dataset_type),
    }
    db.update_dataset(
        dataset_id,
        status="cleaned",
        trusted_level=trusted_level,
        cleaning_summary=json.dumps(summary, ensure_ascii=False),
        record_count=original_count,
    )

    db.add_execution_log(
        "N4", "数据可信度验证与清洗", "success",
        f"清洗完成：{original_count} 行 → 质量评分 {score}，可信等级 {trusted_level}",
        json.dumps(summary, ensure_ascii=False),
    )
    return summary


def get_report(dataset_id: int) -> dict:
    report = db.get_latest_cleaning_report(dataset_id)
    if report is None:
        return {"dataset_id": dataset_id, "report": None}
    return {"dataset_id": dataset_id, "report": report.to_dict()}
