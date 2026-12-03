"""市场数据模块 V1：第三方/模拟市场商品数据 上传→识别→映射→校验→质量→标准化导入→市场分析。

设计原则：
- 所有市场数据 data_scope=external、is_estimated=True，第三方平台销量/销售额视为“市场估算数据”，
  不得标记为企业真实经营数据；
- 原始上传文件保留，标准化数据另存（market_product / market_daily_trend），不覆盖原始数据；
- 缺失部分字段不导致整个文件导入失败，允许部分字段缺失并给出质量提示；
- 市场分析=代码计算 + LLM 语义分析：代码负责所有统计数字，LLM 只负责解释现象/归纳趋势/形成假设；
- market_facts 的 statement 必须基于真实计算结果，禁止 LLM 凭空生成市场数字；
- 只读当前项目（project_id）下 status in (ready/warning) 的数据，禁止跨项目读取。
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Optional
from pathlib import Path

import pandas as pd

from mvp import db
from mvp.services.upload import _create_project_upload, _discard_upload, _write_upload_source

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
UPLOAD_ROOT = os.path.join(
    os.environ.get("MVP_DATA_DIR", os.path.join(_PROJECT_ROOT, "data")), "uploads", "market"
)

# ───────────────────────── 常量与元数据 ─────────────────────────

MARKET_DATA_SOURCES = [
    "蝉妈妈",
    "飞瓜",
    "抖音电商",
    "淘宝/天猫",
    "京东",
    "小红书",
    "行业报告",
    "手工整理",
    "模拟测试数据",
    "其他",
]

MARKET_GRANULARITIES = {
    "product": "商品市场数据",
    "daily_trend": "日销售趋势数据",
    "category": "类目市场数据",
    "competitor": "竞品数据",
}

# 标准字段 → 面向用户的中文标签
MARKET_STANDARD_LABELS = {
    "sku": "SKU",
    "product_id": "商品ID",
    "product_name": "商品名称",
    "category": "分类",
    "sub_category": "子分类",
    "brand": "品牌",
    "shop_name": "店铺",
    "price": "售价",
    "sales_volume": "销量",
    "sales_30d": "近30天销量",
    "gmv": "销售额(GMV)",
    "gmv_30d": "近30天销售额",
    "views": "浏览量",
    "views_30d": "近30天浏览量",
    "conversion_rate": "转化率",
    "conversion_rate_30d": "30天转化率",
    "live_sales": "直播销量",
    "video_sales": "视频销量",
    "product_card_sales": "商品卡销量",
    "creator_count": "达人数",
    "video_count": "带货视频数",
    "live_count": "带货直播数",
    "commission_rate": "佣金比例",
    "positive_review_rate": "好评率",
    "listing_date": "上架时间",
    "trend_30d": "30天趋势",
    # 文创/服饰扩展字段（可选）
    "culture_theme": "文化主题",
    "style": "风格",
    "fit": "版型",
    "material": "面料",
    "color": "颜色",
    "design_element": "设计元素",
    "target_audience": "目标人群",
    "usage_scenario": "使用场景",
}

# 标准字段 → 中英文别名（自动字段映射；精确匹配优先，子串匹配兜底）
MARKET_ALIASES = {
    "sku": ["SKU", "sku", "商品编号", "货号", "商品代码", "编码", "商品编码", "product_code"],
    "product_id": ["商品ID", "商品id", "product_id", "商品Id", "商品ID号", "item_id"],
    "product_name": ["商品名称", "商品标题", "产品名称", "品名", "商品", "产品", "title", "product_name", "goods_name", "item_name"],
    "category": ["分类", "商品分类", "类目", "category", "商品类目", "产品类别", "类别"],
    "sub_category": ["子分类", "二级分类", "sub_category", "子类目", "二级类目"],
    "data_source": ["数据来源", "来源", "平台", "销售平台", "所属平台", "data_source", "platform", "店铺平台"],
    "brand": ["品牌", "brand", "品牌名"],
    "shop_name": ["店铺", "店铺名称", "shop_name", "商家", "商家名称", "店铺名"],
    "price": ["售价", "商品价格", "价格", "单价", "price", "商品售价", "现价", "价格(元)", "价格（元）"],
    "sales_volume": ["销量", "销售量", "销售数量", "销量(件)", "sales_volume", "sales", "总销量", "成交件数", "销量/付款人数", "付款人数"],
    "sales_30d": ["近30天销量", "30天销量", "近30日销量", "月销量", "30日销量", "sales_30d", "30天销售量"],
    "gmv": ["销售额", "GMV", "gmv", "总销售额", "成交额", "商品交易总额", "销售金额"],
    "gmv_30d": ["近30天销售额", "30天销售额", "近30日销售额", "月销售额", "30日销售额", "gmv_30d", "30天GMV"],
    "views": ["浏览量", "观看量", "曝光", "views", "商品浏览量", "点击量"],
    "views_30d": ["近30天浏览量", "30天浏览量", "近30日浏览量", "views_30d", "30天曝光"],
    "conversion_rate": ["转化率", "支付转化率", "conversion_rate", "转化", "成交转化率"],
    "conversion_rate_30d": ["30天转化率", "近30天转化率", "conversion_rate_30d", "30日转化率"],
    "live_sales": ["直播销量", "直播成交", "live_sales", "直播间销量"],
    "video_sales": ["视频销量", "视频成交", "video_sales", "短视频销量"],
    "product_card_sales": ["商品卡销量", "商品卡成交", "product_card_sales", "商品卡"],
    "creator_count": ["关联达人", "带货达人", "达人数", "达人数量", "creator_count", "关联达人数量", "达人"],
    "video_count": ["带货视频", "关联视频", "视频数", "视频数量", "video_count", "带货视频数"],
    "live_count": ["带货直播", "直播数", "直播场次", "live_count", "带货直播数"],
    "commission_rate": ["佣金比例", "佣金率", "佣金", "commission_rate", "佣金比例(%)"],
    "positive_review_rate": ["好评率", "positive_review_rate", "商品好评率"],
    "listing_date": ["上架时间", "上架日期", "listing_date", "发布时间", "创建时间"],
    "trend_30d": ["30天趋势", "趋势", "trend_30d", "30天走势", "销量趋势"],
    "culture_theme": ["文化主题", "主题", "culture_theme", "文化元素", "文创主题"],
    "style": ["风格", "style", "款式风格"],
    "fit": ["版型", "fit", "版型类型", "版型风格"],
    "material": ["面料", "材质", "material", "面料材质", "成分"],
    "color": ["颜色", "color", "颜色分类"],
    "design_element": ["设计元素", "design_element", "元素", "图案"],
    "target_audience": ["目标人群", "人群", "target_audience", "适用人群", "目标受众"],
    "usage_scenario": ["使用场景", "场景", "usage_scenario", "适用场景"],
}

# 日趋势 sheet 标准字段（MarketDailyTrend）
TREND_ALIASES = {
    "sku": ["SKU", "sku", "商品编号", "货号", "商品编码"],
    "product_id": ["商品ID", "商品id", "product_id"],
    "date": ["日期", "时间", "date", "day", "销售日期", "日期(天)"],
    "sales_volume": ["销量", "销售量", "日销量", "sales_volume", "成交件数"],
    "gmv": ["销售额", "GMV", "gmv", "成交额", "日销售额"],
    "views": ["浏览量", "观看量", "views", "曝光"],
    "conversion_rate": ["转化率", "conversion_rate", "成交转化率"],
    "video_sales": ["视频销量", "video_sales"],
    "live_sales": ["直播销量", "live_sales"],
    "product_card_sales": ["商品卡销量", "product_card_sales"],
    "creator_count": ["达人数", "达人数量", "creator_count"],
}

# V1 市场分析核心字段：只有 商品名称+价格+销量 也应允许基础市场分析
CORE_FIELDS = ["product_name", "price", "sales_volume", "sales_30d", "gmv", "gmv_30d"]
AUX_FIELDS = ["views", "conversion_rate", "video_sales", "live_sales", "product_card_sales", "creator_count"]

QUALITY_CHECK_KEYS = [
    "product_name_missing_rate",
    "sku_missing_rate",
    "price_missing_rate",
    "sales_missing_rate",
    "gmv_missing_rate",
    "views_missing_rate",
    "conversion_rate_missing_rate",
    "duplicate_product_rate",
    "date_valid_rate",
    "numeric_anomaly_rate",
    "field_recognition_rate",
    "record_count",
]


class MarketUploadError(ValueError):
    pass


# ───────────────────────── 工具 ─────────────────────────

def _ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def _safe_name(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "._-").strip() or "file"


def _to_float(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _parse_num_text(v) -> Optional[float]:
    """解析数值或文本数字（针对固定模板：销量/付款人数 列形如 '5万+人付款'）。

    支持：纯数字、'5万+人付款'→50000、'800+人付款'→800、'1000+'→1000、
    '1.2万+'→12000、'5千+人付款'→5000、'约2万'→20000。无法识别返回 None。
    """
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if not (isinstance(v, float) and pd.isna(v)) else None
    s = str(v).strip()
    if not s or s.lower() in ("nan", "none", "null", "-"):
        return None
    s = s.replace("，", ",").replace(",", "").replace("约", "").replace("左右", "")
    mul = 1.0
    for unit, m in (("亿", 1e8), ("万", 1e4), ("千", 1e3)):
        if unit in s:
            mul = m
            s = s.replace(unit, "")
            break
    # 删除常见后缀/前缀噪声：+、人付款、件、以上 等
    s = re.sub(r"[+＋人付款件已售以上]", "", s)
    s = s.strip()
    if not s:
        return None
    try:
        return round(float(s) * mul, 4)
    except (TypeError, ValueError):
        return None


def _norm(col: object) -> str:
    return str(col).strip().lower()


def map_column(raw_col: object, aliases: dict) -> Optional[str]:
    """将单个列名映射为标准字段名；无法识别返回 None。精确匹配优先，子串匹配兜底取最长。"""
    r = _norm(raw_col)
    if not r:
        return None
    for std, al in aliases.items():
        if r in [a.strip().lower() for a in al]:
            return std
    best_std: Optional[str] = None
    best_len = 0
    for std, al in aliases.items():
        for a in al:
            a_norm = a.strip().lower()
            if len(a_norm) < 2:
                continue
            if a_norm in r or r in a_norm:
                if len(a_norm) > best_len:
                    best_std, best_len = std, len(a_norm)
    return best_std


def auto_map_columns(df: pd.DataFrame, aliases: dict) -> dict:
    """自动字段映射：{原始列名: 标准字段名或 None}。同一标准字段只接受第一个命中列。"""
    mapping: dict = {}
    used: set = set()
    for col in df.columns:
        std = map_column(col, aliases)
        if std and std not in used:
            mapping[str(col)] = std
            used.add(std)
        else:
            mapping[str(col)] = None
    return mapping


def apply_mapping(df: pd.DataFrame, mapping: dict) -> pd.DataFrame:
    """应用映射：标准化列名；未识别列保留原名。"""
    new_cols = []
    for col in df.columns:
        std = mapping.get(str(col))
        new_cols.append(std if std else str(col))
    out = df.copy()
    out.columns = new_cols
    return out


def _parse_excel_sheets(path: str) -> dict:
    """解析 Excel 全部工作表：{sheet_name: DataFrame}。"""
    try:
        sheets = {}
        with pd.ExcelFile(path) as xls:
            for name in xls.sheet_names:
                df = xls.parse(name)
                sheets[name] = df
        return sheets
    except Exception as e:
        raise MarketUploadError(f"Excel 解析失败: {e}")


def _parse_csv(path: str) -> pd.DataFrame:
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return pd.read_csv(path, encoding=enc)
        except UnicodeDecodeError:
            continue
    raise MarketUploadError("无法识别文件编码（尝试 utf-8/gbk）")


def classify_sheet(sheet_name: str, df: pd.DataFrame) -> str:
    """判断工作表类型：main=商品市场数据 / trend=日销售趋势 / reviews=消费者评价 / empty=空。"""
    if df is None or len(df.columns) == 0:
        return "empty"
    low = _norm(sheet_name)
    if any(k in low for k in ("评价", "评论", "review")):
        return "reviews"
    if any(k in low for k in ("趋势", "trend", "日销", "daily")):
        return "trend"
    # 主数据：存在商品名称/SKU 字段（允许有表头但无数据行，供用户补充）
    mapping = auto_map_columns(df, MARKET_ALIASES)
    stds = set(v for v in mapping.values() if v)
    if "product_name" in stds or "sku" in stds or "product_id" in stds:
        return "main"
    return "unknown"


def detect_review_sheets(sheets: dict) -> list:
    """返回疑似消费者评价的工作表名（提示不导入 MarketProduct，默认不自动导入）。"""
    out = []
    for name, df in sheets.items():
        if classify_sheet(name, df) == "reviews":
            out.append(name)
    return out


# ───────────────────────── STEP 1-4: 上传 / 解析 / 识别 / 自动映射 ─────────────────────────

def parse_market_file(file_name: str, file_bytes: bytes, data_source: str = "", data_granularity: str = "",
                      project_id: Optional[int] = None) -> dict:
    """上传市场数据文件：保存原始文件，解析全部工作表，识别主数据/趋势/评价表，自动映射。

    返回：
    {
      "dataset_name", "file_name", "source_file", "data_source", "data_granularity",
      "main_sheet": 主数据工作表名, "main_df": 主数据 DataFrame(原始列),
      "mapping": 自动字段映射, "preview": 主数据前 5 行,
      "sheets": {"main": str, "trend": str, "reviews": [..], "unknown": [..]},
      "review_sheets_detected": bool, "total_rows": 主数据行数,
      "recognized_fields": n, "unrecognized_fields": [..]
    }
    """
    if not file_name:
        raise MarketUploadError("缺少文件名")
    ext = os.path.splitext(file_name)[1].lower()
    if ext not in (".xlsx", ".xls", ".csv"):
        raise MarketUploadError(f"不支持的文件类型: {ext}（支持 .xlsx / .xls / .csv）")
    if not file_bytes or len(file_bytes) == 0:
        raise MarketUploadError("文件内容为空")
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if pid is None:
        raise MarketUploadError("尚未创建或选择企划项目，请先新建/切换项目")
    if db.get_project(pid) is None:
        raise MarketUploadError("企划项目不存在，请重新选择项目")
    try:
        directory, raw_path, metadata = _create_project_upload(pid, "market", file_name, file_bytes)
    except ValueError as exc:
        raise MarketUploadError(str(exc)) from exc
    try:
        parsed = _parse_saved_market_file(file_name, str(raw_path), data_source, data_granularity)
        main_df = parsed.pop("_main_df")
        metadata.update(source=data_source or "其他", data_granularity=parsed["data_granularity"],
                        status="awaiting_mapping", sheets=parsed["sheets"],
                        record_count=parsed["total_rows"], automatic_mapping=parsed["mapping"])
        if any(parsed["mapping"].values()):
            preview_path = directory / "automatic_mapping_preview.csv"
            apply_mapping(main_df, parsed["mapping"]).to_csv(preview_path, index=False, encoding="utf-8-sig")
            metadata.update(standard_preview_path=str(preview_path),
                            standard_preview_sha256=hashlib.sha256(preview_path.read_bytes()).hexdigest(),
                            standardization="automatic_mapping_preview")
        source_path = _write_upload_source(directory, metadata)
        parsed.update(project_id=pid, upload_id=metadata["upload_id"], source_metadata_path=str(source_path))
        return parsed
    except Exception:
        _discard_upload(directory)
        raise


def _parse_saved_market_file(file_name: str, path: str, data_source: str, data_granularity: str) -> dict:
    ext = os.path.splitext(file_name)[1].lower()

    if ext in (".csv",):
        main_df = _parse_csv(path)
        sheets = {"主数据": main_df}
    else:
        try:
            sheets = _parse_excel_sheets(path)
        except Exception as e:
            raise MarketUploadError(str(e))
        if not sheets:
            raise MarketUploadError("文件为空或无法解析出工作表")

    # 识别主数据 sheet（优先含商品字段的工作表；否则取第一个非空非评价工作表）
    main_sheet = None
    main_df = None
    review_sheets = []
    trend_sheet = None
    unknown_sheets = []
    for name, df in sheets.items():
        kind = classify_sheet(name, df)
        if kind == "main" and main_sheet is None:
            main_sheet, main_df = name, df
        elif kind == "trend" and trend_sheet is None:
            trend_sheet = name
        elif kind == "reviews":
            review_sheets.append(name)
        elif kind == "unknown":
            unknown_sheets.append(name)
    if main_sheet is None:
        for name, df in sheets.items():
            if classify_sheet(name, df) != "empty":
                main_sheet, main_df = name, df
                break
    if main_sheet is None or main_df is None or main_df.empty:
        raise MarketUploadError("文件已读取，但没有可识别的商品数据工作表/数据行")

    mapping = auto_map_columns(main_df, MARKET_ALIASES)
    recognized = [v for v in mapping.values() if v]
    unrecognized = [k for k, v in mapping.items() if not v]
    has_product_field = any(s in recognized for s in ("product_name", "sku", "product_id"))
    # 未自动识别商品字段时不抛错：进入字段映射页由用户手动指定（TEST 5 手动映射场景）
    preview = json.loads(main_df.head(5).to_json(orient="records", force_ascii=False))
    return {
        "dataset_name": os.path.splitext(file_name)[0][:120],
        "file_name": file_name,
        "source_file": path,
        "_main_df": main_df,
        "data_source": data_source or "其他",
        "data_granularity": data_granularity or "商品市场数据",
        "main_sheet": main_sheet,
        "mapping": mapping,
        "preview": preview,
        "sheets": {
            "main": main_sheet,
            "trend": trend_sheet,
            "reviews": review_sheets,
            "unknown": unknown_sheets,
        },
        "review_sheets_detected": bool(review_sheets),
        "total_rows": int(len(main_df)),
        "recognized_fields": len(recognized),
        "unrecognized_fields": unrecognized,
        "has_product_field": has_product_field,
        "mapping_warning": None if has_product_field else "未自动识别到商品名称/SKU 字段，请在映射页手动指定商品字段后导入。",
    }


# ───────────────────────── STEP 6: 数据校验 ─────────────────────────

def validate_market_rows(df_std: pd.DataFrame) -> list:
    """数据校验：返回问题清单（不阻塞导入）。检查重复 SKU、数值异常等。"""
    issues = []
    sku_col = "sku" if "sku" in df_std.columns else None
    pid_col = "product_id" if "product_id" in df_std.columns else None
    if sku_col:
        s = df_std[sku_col].astype(str).str.strip()
        dup = s[s != ""].duplicated()
        n = int(dup.sum())
        if n > 0:
            issues.append(f"检测到 {n} 行重复 SKU（仅提示，不阻塞导入）")
    elif pid_col:
        s = df_std[pid_col].astype(str).str.strip()
        dup = s[s != ""].duplicated()
        n = int(dup.sum())
        if n > 0:
            issues.append(f"检测到 {n} 行重复商品ID（仅提示，不阻塞导入）")
    for col in ("price", "sales_volume", "gmv", "views", "conversion_rate"):
        if col in df_std.columns:
            s = _to_float(df_std[col])
            if s.notna().sum() >= 4:
                s_pos = s[s > 0]
                if s_pos.notna().sum() >= 4:
                    q1, q3 = s_pos.quantile([0.25, 0.75])
                    iqr = q3 - q1
                    if iqr and iqr > 0 and not pd.isna(iqr):
                        low, high = q1 - 3 * iqr, q3 + 3 * iqr
                        cnt = int(((s_pos < low) | (s_pos > high)).sum())
                        if cnt > 0:
                            issues.append(f"列「{col}」检测到 {cnt} 个明显异常值")
    if "conversion_rate" in df_std.columns:
        s = _to_float(df_std["conversion_rate"]).dropna()
        if len(s) and float(s.max()) > 1:
            issues.append("转化率存在大于 100% 的数值，请确认是否按百分数录入（仅提示）")
    return issues


# ───────────────────────── STEP 7: 数据质量评分 ─────────────────────────

def _non_null_rate(df: pd.DataFrame, col: str) -> Optional[float]:
    if col not in df.columns:
        return None
    if len(df) == 0:
        return 0.0
    return round(1.0 - float(df[col].isna().sum()) / len(df), 4)


def quality_report(df_std: pd.DataFrame, mapping: dict, total_raw_columns: int = 0) -> dict:
    """数据质量报告（12 项检查 + A/B/C/D 等级）。

    质量等级只代表“数据可分析程度”，不代表第三方数据真实性。
    """
    n = int(len(df_std))
    cols = [str(c) for c in df_std.columns]

    def rate(field: str) -> float:
        if field in df_std.columns:
            return round(1.0 - float(df_std[field].isna().sum()) / max(n, 1), 4)
        return 0.0

    checks = {
        "product_name_missing_rate": round(1.0 - rate("product_name"), 4),
        "sku_missing_rate": round(1.0 - max(rate("sku"), rate("product_id")), 4),
        "price_missing_rate": round(1.0 - rate("price"), 4),
        "sales_missing_rate": round(1.0 - max(rate("sales_volume"), rate("sales_30d")), 4),
        "gmv_missing_rate": round(1.0 - max(rate("gmv"), rate("gmv_30d")), 4),
        "views_missing_rate": round(1.0 - max(rate("views"), rate("views_30d")), 4),
        "conversion_rate_missing_rate": round(1.0 - max(rate("conversion_rate"), rate("conversion_rate_30d")), 4),
        "duplicate_product_rate": 0.0,
        "date_valid_rate": 1.0,
        "numeric_anomaly_rate": 0.0,
        "field_recognition_rate": 0.0,
        "record_count": n,
    }

    # 重复商品率（优先 SKU/商品ID；缺失时回退商品名称判重）
    key_cols = [c for c in ("sku", "product_id") if c in df_std.columns]
    if not key_cols and "product_name" in df_std.columns:
        key_cols = ["product_name"]
    if key_cols:
        sub = df_std[key_cols].astype(str).fillna("")
        sub = sub[sub.astype(str).ne("").any(axis=1)]
        if len(sub):
            checks["duplicate_product_rate"] = round(float(sub.duplicated().sum()) / len(sub), 4)

    # 日期有效率
    date_cols = [c for c in ("listing_date",) if c in df_std.columns]
    if date_cols:
        s = df_std[date_cols[0]].astype(str).str.strip()
        s = s[s != ""]
        valid = 0
        for v in s.head(500):
            if re.match(r"^\d{4}[-/年.]\d{1,2}([-/月.]\d{1,2})?", str(v)):
                valid += 1
        checks["date_valid_rate"] = round(valid / max(len(s), 1), 4)

    # 数值异常率（粗略：核心数值列超出 IQR*5 视为异常）
    anomalies = 0
    checked_cells = 0
    for col in ("price", "sales_volume", "sales_30d", "gmv", "gmv_30d", "views"):
        if col in df_std.columns:
            s = _to_float(df_std[col])
            s = s[s > 0]
            if len(s) >= 4:
                q1, q3 = s.quantile([0.25, 0.75])
                iqr = q3 - q1
                if iqr and iqr > 0 and not pd.isna(iqr):
                    low, high = q1 - 5 * iqr, q3 + 5 * iqr
                    anomalies += int(((s < low) | (s > high)).sum())
                    checked_cells += int(len(s))
    if checked_cells:
        checks["numeric_anomaly_rate"] = round(anomalies / checked_cells, 4)

    # 字段识别率
    total_cols = max(total_raw_columns or len(mapping), 1)
    recognized = sum(1 for v in mapping.values() if v)
    checks["field_recognition_rate"] = round(recognized / total_cols, 4)

    # 核心字段完整度（同一维度多字段取最大非空率：如 sales_volume 与 sales_30d 任一存在即视为销量维度完整）
    core_groups = [
        ("product_name",),
        ("price",),
        ("sales_volume", "sales_30d"),
        ("gmv", "gmv_30d"),
        ("views", "views_30d"),
        ("conversion_rate", "conversion_rate_30d"),
    ]
    core_ratios = []
    for group in core_groups:
        ratios = []
        for f in group:
            ratios.append(rate(f) if f in df_std.columns else 0.0)
        core_ratios.append(max(ratios))
    core_completeness = round(sum(core_ratios) / len(core_ratios), 4)

    if core_completeness >= 0.90:
        grade = "A"
    elif core_completeness >= 0.75:
        grade = "B"
    elif core_completeness >= 0.50:
        grade = "C"
    else:
        grade = "D"

    issues = []
    if n == 0:
        issues.append("数据记录数量为 0")
    for label, key in [
        ("商品名称", "product_name_missing_rate"),
        ("SKU/商品ID", "sku_missing_rate"),
        ("售价", "price_missing_rate"),
        ("销量", "sales_missing_rate"),
        ("销售额(GMV)", "gmv_missing_rate"),
        ("浏览量", "views_missing_rate"),
        ("转化率", "conversion_rate_missing_rate"),
    ]:
        if checks[key] > 0.5:
            issues.append(f"字段「{label}」缺失率超过 50%（缺失率 {round(checks[key]*100)}%）")
    if checks["duplicate_product_rate"] > 0.05:
        issues.append(f"重复商品率 {round(checks['duplicate_product_rate']*100)}%")

    quality_score = round(core_completeness * 100, 1)
    check_items = [
        {"key": "product_name_missing_rate", "label": "商品名称缺失率", "value": f"{round(checks['product_name_missing_rate']*100)}%",
         "status": "pass" if checks["product_name_missing_rate"] <= 0.1 else ("warn" if checks["product_name_missing_rate"] <= 0.5 else "fail")},
        {"key": "sku_missing_rate", "label": "SKU/商品ID缺失率", "value": f"{round(checks['sku_missing_rate']*100)}%",
         "status": "pass" if checks["sku_missing_rate"] <= 0.1 else ("warn" if checks["sku_missing_rate"] <= 0.5 else "fail")},
        {"key": "price_missing_rate", "label": "价格缺失率", "value": f"{round(checks['price_missing_rate']*100)}%",
         "status": "pass" if checks["price_missing_rate"] <= 0.1 else ("warn" if checks["price_missing_rate"] <= 0.5 else "fail")},
        {"key": "sales_missing_rate", "label": "销量缺失率", "value": f"{round(checks['sales_missing_rate']*100)}%",
         "status": "pass" if checks["sales_missing_rate"] <= 0.1 else ("warn" if checks["sales_missing_rate"] <= 0.5 else "fail")},
        {"key": "gmv_missing_rate", "label": "GMV缺失率", "value": f"{round(checks['gmv_missing_rate']*100)}%",
         "status": "pass" if checks["gmv_missing_rate"] <= 0.1 else ("warn" if checks["gmv_missing_rate"] <= 0.5 else "fail")},
        {"key": "views_missing_rate", "label": "浏览量缺失率", "value": f"{round(checks['views_missing_rate']*100)}%",
         "status": "pass" if checks["views_missing_rate"] <= 0.1 else ("warn" if checks["views_missing_rate"] <= 0.5 else "fail")},
        {"key": "conversion_rate_missing_rate", "label": "转化率缺失率", "value": f"{round(checks['conversion_rate_missing_rate']*100)}%",
         "status": "pass" if checks["conversion_rate_missing_rate"] <= 0.1 else ("warn" if checks["conversion_rate_missing_rate"] <= 0.5 else "fail")},
        {"key": "duplicate_product_rate", "label": "重复商品率", "value": f"{round(checks['duplicate_product_rate']*100)}%",
         "status": "pass" if checks["duplicate_product_rate"] <= 0.05 else "warn"},
        {"key": "date_valid_rate", "label": "日期有效率", "value": f"{round(checks['date_valid_rate']*100)}%",
         "status": "pass" if checks["date_valid_rate"] >= 0.9 else ("warn" if checks["date_valid_rate"] >= 0.5 else "fail")},
        {"key": "numeric_anomaly_rate", "label": "数值异常率", "value": f"{round(checks['numeric_anomaly_rate']*100)}%",
         "status": "pass" if checks["numeric_anomaly_rate"] <= 0.05 else "warn"},
        {"key": "field_recognition_rate", "label": "字段识别率", "value": f"{round(checks['field_recognition_rate']*100)}%",
         "status": "pass" if checks["field_recognition_rate"] >= 0.8 else ("warn" if checks["field_recognition_rate"] >= 0.5 else "fail")},
        {"key": "record_count", "label": "数据记录数量", "value": str(checks["record_count"]),
         "status": "pass" if checks["record_count"] > 0 else "fail"},
    ]
    return {
        "quality_score": quality_score,
        "quality_grade": grade,
        "core_completeness": core_completeness,
        "checks": checks,
        "check_items": check_items,
        "issues": issues,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "note": "质量等级只代表数据可分析程度，不代表第三方数据真实性。",
    }


# ───────────────────────── STEP 8-9: 标准化写入 + 数据集记录 ─────────────────────────

def _row_to_product(row: pd.Series, source_file: str, source_sheet: str, source_row: int,
                    data_source: str, data_granularity: str, project_id: int, dataset_id: int) -> dict:
    """将一行标准化主数据转为 MarketProduct 字典。"""
    def g(field: str):
        if field in row.index:
            v = row[field]
            if pd.isna(v):
                return None
            return v
        return None

    num_fields = [
        "price", "sales_volume", "sales_30d", "gmv", "gmv_30d", "views", "views_30d",
        "conversion_rate", "conversion_rate_30d", "live_sales", "video_sales",
        "product_card_sales", "creator_count", "video_count", "live_count",
        "commission_rate", "positive_review_rate", "trend_30d",
    ]
    nums = {}
    for f in num_fields:
        v = g(f)
        nums[f] = _parse_num_text(v)

    str_fields = [
        "sku", "product_id", "product_name", "category", "sub_category", "brand", "shop_name",
        "listing_date", "culture_theme", "style", "fit", "material", "color",
        "design_element", "target_audience", "usage_scenario",
    ]
    strs = {}
    for f in str_fields:
        v = g(f)
        strs[f] = str(v).strip() if v is not None and str(v).strip().lower() not in ("nan", "none", "null") else ""

    raw = {}
    for idx in row.index:
        v = row[idx]
        raw[str(idx)] = None if pd.isna(v) else v

    return {
        "dataset_id": dataset_id,
        "project_id": project_id,
        "data_scope": "external",
        "data_source": data_source,
        "data_granularity": data_granularity,
        "sku": strs["sku"],
        "product_id": strs["product_id"],
        "product_name": strs["product_name"],
        "category": strs["category"],
        "sub_category": strs["sub_category"],
        "brand": strs["brand"],
        "shop_name": strs["shop_name"],
        "price": nums["price"],
        "sales_volume": nums["sales_volume"],
        "sales_30d": nums["sales_30d"],
        "gmv": nums["gmv"],
        "gmv_30d": nums["gmv_30d"],
        "views": nums["views"],
        "views_30d": nums["views_30d"],
        "conversion_rate": nums["conversion_rate"],
        "conversion_rate_30d": nums["conversion_rate_30d"],
        "live_sales": nums["live_sales"],
        "video_sales": nums["video_sales"],
        "product_card_sales": nums["product_card_sales"],
        "creator_count": nums["creator_count"],
        "video_count": nums["video_count"],
        "live_count": nums["live_count"],
        "commission_rate": nums["commission_rate"],
        "positive_review_rate": nums["positive_review_rate"],
        "listing_date": strs["listing_date"],
        "trend_30d": nums["trend_30d"],
        "culture_theme": strs["culture_theme"],
        "style": strs["style"],
        "fit": strs["fit"],
        "material": strs["material"],
        "color": strs["color"],
        "design_element": strs["design_element"],
        "target_audience": strs["target_audience"],
        "usage_scenario": strs["usage_scenario"],
        "source_file": source_file,
        "source_sheet": source_sheet,
        "source_row": source_row,
        "raw_data": json.dumps({k: (None if pd.isna(v) else str(v)) for k, v in raw.items()}, ensure_ascii=False),
        "is_estimated": True,
    }


def _row_to_trend(row: pd.Series, source_file: str, source_sheet: str, source_row: int,
                  data_source: str, project_id: int, dataset_id: int) -> dict:
    def g(field: str):
        if field in row.index:
            v = row[field]
            return None if pd.isna(v) else v
        return None

    out = {
        "dataset_id": dataset_id,
        "project_id": project_id,
        "sku": str(g("sku") or "").strip() if g("sku") is not None else "",
        "product_id": str(g("product_id") or "").strip() if g("product_id") is not None else "",
        "date": str(g("date") or "").strip() if g("date") is not None else "",
        "data_source": data_source,
        "data_scope": "external",
        "is_estimated": True,
        "source_file": source_file,
        "source_sheet": source_sheet,
        "source_row": source_row,
    }
    for f in ("sales_volume", "gmv", "views", "conversion_rate", "video_sales", "live_sales",
              "product_card_sales", "creator_count"):
        v = g(f)
        try:
            out[f] = round(float(v), 4) if v is not None and str(v).strip() != "" else None
        except (TypeError, ValueError):
            out[f] = None
    return out


def import_market_dataset(
    market_dataset_id: int,
    mapping: dict,
    project_id: Optional[int] = None,
) -> dict:
    """STEP 5-10：应用（确认后的）字段映射 → 校验 → 质量报告 → 写入标准化库 → 更新数据集记录。

    支持手动映射：mapping 为用户确认后的 {原始列: 标准列或 None}。
    """
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if pid is None:
        raise MarketUploadError("尚未创建或选择企划项目，请先新建/切换项目")
    ds = db.get_market_dataset(market_dataset_id)
    if ds is None:
        raise MarketUploadError(f"市场数据集不存在: id={market_dataset_id}")
    if ds.project_id != pid:
        raise MarketUploadError("市场数据集不属于当前项目，禁止跨项目导入")
    if not ds.source_file or not os.path.exists(ds.source_file):
        raise MarketUploadError("原始文件不存在，请重新上传")

    # 重新解析主数据 sheet
    ext = os.path.splitext(ds.source_file)[1].lower()
    sheets = None
    if ext in (".csv",):
        main_df = _parse_csv(ds.source_file)
        main_sheet = "主数据"
        trend_sheet = None
    else:
        sheets = _parse_excel_sheets(ds.source_file)
        main_sheet = None
        trend_sheet = None
        for name, df in sheets.items():
            kind = classify_sheet(name, df)
            if kind == "main" and main_sheet is None:
                main_sheet = name
            elif kind == "trend" and trend_sheet is None:
                trend_sheet = name
        if main_sheet is None:
            # 与上传解析一致：无明确主数据 sheet 时取首个非空 sheet 作为主数据
            for name, df in sheets.items():
                if classify_sheet(name, df) != "empty":
                    main_sheet = name
                    break
        if main_sheet is None:
            raise MarketUploadError("无法定位商品数据工作表")

    main_raw = sheets[main_sheet] if sheets is not None else main_df
    # 应用用户确认的映射
    df_std = apply_mapping(main_raw, mapping)
    if df_std.empty:
        raise MarketUploadError("映射后数据行为空")

    # 固定模板值清洗：销量/付款人数 等文本（'5万+人付款'）转为数值，供校验/质量/入库使用
    _NUM_STD_COLS = [
        "price", "sales_volume", "sales_30d", "gmv", "gmv_30d", "views", "views_30d",
        "conversion_rate", "conversion_rate_30d", "live_sales", "video_sales",
        "product_card_sales", "creator_count", "video_count", "live_count",
        "commission_rate", "positive_review_rate", "trend_30d",
    ]
    for col in _NUM_STD_COLS:
        if col in df_std.columns:
            df_std[col] = df_std[col].map(_parse_num_text)

    # 固定模板类别拆分：'产品类别' 形如 '文具-书签' → category=文具 / sub_category=书签
    if "category" in df_std.columns:
        orig = df_std["category"].map(
            lambda v: str(v).strip() if v is not None and not pd.isna(v) else ""
        )

        def _parts(t: str):
            if "-" in t:
                parts = t.split("-", 1)
                if parts[0].strip() and parts[1].strip():
                    return parts[0].strip(), parts[1].strip()
            return t, ""

        cats, subs = [], []
        for t in orig:
            c, s = _parts(t)
            cats.append(c)
            subs.append(s)
        df_std["category"] = cats
        if "sub_category" not in df_std.columns or df_std["sub_category"].isna().all():
            df_std["sub_category"] = subs
        else:
            df_std["sub_category"] = [
                subs[i] if (s is None or str(s).strip() == "") else s
                for i, s in enumerate(df_std["sub_category"])
            ]

    # 强制要求商品字段：至少 product_name / sku / product_id 之一
    std_cols = [str(c) for c in df_std.columns]
    if not any(c in std_cols for c in ("product_name", "sku", "product_id")):
        raise MarketUploadError("请至少将一个字段映射为「商品名称」「SKU」或「商品ID」，否则无法建立市场商品数据")

    # 校验（不阻塞）
    issues = validate_market_rows(df_std)

    # 质量报告
    qr = quality_report(df_std, mapping, total_raw_columns=len(main_raw.columns))

    # 重建明细（先清旧明细，再写入，保证重复导入不叠加）
    _purge_market_details(ds.id)

    product_rows = []
    for i, (_, row) in enumerate(main_raw.iterrows()):
        prod = _row_to_product(
            row, os.path.basename(ds.source_file), main_sheet, int(i) + 2,
            ds.data_source or "其他", ds.data_granularity or "商品市场数据", pid, ds.id,
        )
        # 标准化列在 row 上：df_std 与 main_raw 行序一致；把标准列值覆盖进 prod
        for std_col in df_std.columns:
            if std_col in prod and std_col in df_std.columns:
                v = df_std.iloc[i][std_col]
                if pd.notna(v):
                    if std_col in ("price", "sales_volume", "sales_30d", "gmv", "gmv_30d", "views",
                                   "views_30d", "conversion_rate", "conversion_rate_30d", "live_sales",
                                   "video_sales", "product_card_sales", "creator_count", "video_count",
                                   "live_count", "commission_rate", "positive_review_rate", "trend_30d"):
                        try:
                            prod[std_col] = round(float(v), 4)
                        except (TypeError, ValueError):
                            pass
                    else:
                        prod[std_col] = str(v).strip()
        product_rows.append(prod)

    trend_rows = []
    if trend_sheet is not None and sheets is not None and trend_sheet in sheets:
        tdf = sheets[trend_sheet]
        tmap = auto_map_columns(tdf, TREND_ALIASES)
        tstd = apply_mapping(tdf, tmap)
        for i, (_, row) in enumerate(tstd.iterrows()):
            tr = _row_to_trend(
                row, os.path.basename(ds.source_file), trend_sheet, int(i) + 2,
                ds.data_source or "其他", pid, ds.id,
            )
            trend_rows.append(tr)

    valid_products = [p for p in product_rows if p["product_name"] or p["sku"] or p["product_id"]]
    db.add_market_products(valid_products)
    if trend_rows:
        db.add_market_trends(trend_rows)

    product_count = len({(p["sku"] or p["product_id"]) for p in valid_products if (p["sku"] or p["product_id"])}) or len(valid_products)
    date_start, date_end = _date_range_of(valid_products)
    grade = qr["quality_grade"]
    status = "ready" if grade in ("A", "B") else ("warning" if grade in ("C",) else "warning")
    # D 级也允许导入但标 warning；失败仅在写入异常时

    db.update_market_dataset(
        ds.id,
        dataset_name=ds.dataset_name,
        record_count=len(valid_products),
        product_count=product_count,
        date_start=date_start,
        date_end=date_end,
        quality_score=qr["quality_score"],
        quality_grade=grade,
        quality_report=json.dumps(qr, ensure_ascii=False),
        mapping_config=json.dumps(mapping, ensure_ascii=False),
        unrecognized_columns=json.dumps([k for k, v in mapping.items() if not v], ensure_ascii=False),
        is_estimated=True,
        import_status="ready",
        status=status,
        sheet_summary=json.dumps({
            "main_sheet": main_sheet,
            "trend_sheet": trend_sheet,
            "review_sheets": detect_review_sheets(sheets) if sheets else [],
            "review_sheets_detected": bool(detect_review_sheets(sheets) if sheets else []),
        }, ensure_ascii=False),
        updated_at=datetime.now(timezone.utc),
    )

    _archive_market_import(ds, df_std, trend_rows, mapping, qr)

    db.add_execution_log(
        "市场数据", "市场数据导入", "success",
        f"市场数据导入成功：{ds.dataset_name}（来源={ds.data_source}，{len(valid_products)} 条，质量等级 {grade}）",
        json.dumps({
            "market_dataset_id": ds.id,
            "record_count": len(valid_products),
            "product_count": product_count,
            "trend_count": len(trend_rows),
            "quality_grade": grade,
            "quality_score": qr["quality_score"],
            "data_scope": "external",
            "is_estimated": True,
            "mapping": mapping,
            "issues": issues,
        }, ensure_ascii=False)[:2000],
    )

    fresh = db.get_market_dataset(ds.id)
    return {
        "dataset": fresh.to_dict(),
        "quality": qr,
        "issues": issues,
        "product_count": product_count,
        "trend_count": len(trend_rows),
        "review_sheets_detected": bool(detect_review_sheets(sheets) if sheets else []),
    }


def _archive_market_import(dataset, products: pd.DataFrame, trends: list, mapping: dict, quality: dict) -> None:
    """Keep each confirmed mapping export beside new uploads; leave legacy paths untouched."""
    raw_path = Path(dataset.source_file).resolve()
    directory = raw_path.parent
    source_path = directory / "source.json"
    if not source_path.is_file():
        return
    try:
        metadata = json.loads(source_path.read_text("utf-8"))
    except (OSError, ValueError):
        return
    if (metadata.get("project_id") != dataset.project_id or metadata.get("dataset_type") != "market"
            or metadata.get("raw_path") != str(raw_path) or not metadata.get("upload_id")):
        return
    version_id = uuid.uuid4().hex
    version_dir = directory / "imports" / version_id
    version_dir.mkdir(parents=True)
    files = []
    try:
        product_path = version_dir / "standard_products.csv"
        products.to_csv(product_path, index=False, encoding="utf-8-sig")
        files.append(product_path)
        if trends:
            trend_path = version_dir / "standard_trends.csv"
            pd.DataFrame(trends).to_csv(trend_path, index=False, encoding="utf-8-sig")
            files.append(trend_path)
        details_path = version_dir / "mapping_and_quality.json"
        details_path.write_text(json.dumps({"mapping": mapping, "quality": quality}, ensure_ascii=False, indent=2), encoding="utf-8")
        files.append(details_path)
        version = {"id": version_id, "dataset_id": dataset.id, "created_at": datetime.now(timezone.utc).isoformat(),
                   "files": [{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                             for path in files]}
        metadata.setdefault("import_versions", []).append(version)
        metadata.update(status="imported", dataset_id=dataset.id, standard_path=str(product_path),
                        standard_sha256=hashlib.sha256(product_path.read_bytes()).hexdigest(),
                        standardization="confirmed_mapping")
        _write_upload_source(directory, metadata)
    except Exception:
        _discard_upload(version_dir)
        raise


def _purge_market_details(dataset_id: int) -> None:
    session = db.get_session()
    try:
        session.query(db.MarketProduct).filter(db.MarketProduct.dataset_id == dataset_id).delete()
        session.query(db.MarketDailyTrend).filter(db.MarketDailyTrend.dataset_id == dataset_id).delete()
        session.commit()
    finally:
        session.close()


def _date_range_of(products: list) -> tuple:
    dates = []
    for p in products:
        v = str(p.get("listing_date") or "").strip()
        if v:
            m = re.search(r"(\d{4})[-/年.](\d{1,2})(?:[-/月.](\d{1,2}))?", v)
            if m:
                dates.append(f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3) or 1):02d}")
    if not dates:
        return "", ""
    dates.sort()
    return dates[0], dates[-1]


# ───────────────────────── 市场分析服务（代码计算） ─────────────────────────

def _series_of(products: list, field: str) -> list:
    """提取商品列表某数值字段的非空值列表。"""
    out = []
    for p in products:
        v = p.get(field)
        if v is not None:
            try:
                out.append(float(v))
            except (TypeError, ValueError):
                pass
    return out


def _sales_field(p: dict) -> str:
    """取销量的首选字段：sales_30d 优先（近30天更可比），否则 sales_volume。"""
    return "sales_30d" if p.get("sales_30d") is not None else "sales_volume"


def _gmv_field(p: dict) -> str:
    return "gmv_30d" if p.get("gmv_30d") is not None else "gmv"


def _insufficient() -> dict:
    return {"available": False, "status": "insufficient_data", "message": "字段不存在，无法计算该指标"}


def analyze_market(dataset_id: Optional[int] = None, project_id: Optional[int] = None) -> dict:
    """MarketAnalysisService：代码确定性计算 16 项市场指标 + market_facts。

    - 缺字段返回 insufficient_data 而不是报错；
    - 所有 statement 基于真实计算结果；
    - 输出 FACT 层证据（dataset_id/source_file/source_rows/metric/calculation_method/sample_size/time_range）。
    """
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if pid is None:
        raise MarketUploadError("尚未选择企划项目")
    ds = db.latest_active_market_dataset(pid) if dataset_id is None else db.get_market_dataset(dataset_id)
    if ds is None:
        return {
            "available": False,
            "status": "no_market_data",
            "message": "当前项目下没有市场数据（ready/warning）。请先上传并导入市场数据。",
        }
    products = db.list_market_products(dataset_id=ds.id, project_id=pid)
    if not products:
        return {
            "available": False,
            "status": "no_market_data",
            "message": f"数据集「{ds.dataset_name}」没有可用的标准化商品记录",
        }
    trends = db.list_market_trends(dataset_id=ds.id, project_id=pid)

    n = len(products)
    metrics = {}
    facts = []

    def need(*fields) -> bool:
        """全部字段都不存在时视为不足。"""
        for f in fields:
            if any(p.get(f) is not None for p in products):
                return True
        return False

    # 1) 商品销量排行 / 2) 销售额排行
    if need("sales_volume", "sales_30d"):
        sf = "sales_30d" if any(p.get("sales_30d") is not None for p in products) else "sales_volume"
        ranked = sorted(products, key=lambda p: p.get(sf) or 0, reverse=True)[:10]
        metrics["sales_ranking"] = [
            {"rank": i + 1, "product_name": p.get("product_name") or p.get("sku") or p.get("product_id") or "",
             "sku": p.get("sku"), "sales": p.get(sf), "price": p.get("price")}
            for i, p in enumerate(ranked)
        ]
        if ranked and ranked[0].get(sf) is not None:
            facts.append(_fact(
                ds, "sales_ranking", f"销量排行第一的商品「{ranked[0].get('product_name') or ranked[0].get('sku')}」"
                                     f"近30天销量约 {_fmt(ranked[0].get(sf))}",
                metric="sales_volume", sample_size=n,
                rows=[p.get("source_row") for p in ranked[:3] if p.get("source_row")],
                method="按销量降序排序 top10",
            ))
    else:
        metrics["sales_ranking"] = _insufficient()

    if need("gmv", "gmv_30d"):
        gf = "gmv_30d" if any(p.get("gmv_30d") is not None for p in products) else "gmv"
        ranked = sorted(products, key=lambda p: p.get(gf) or 0, reverse=True)[:10]
        metrics["gmv_ranking"] = [
            {"rank": i + 1, "product_name": p.get("product_name") or p.get("sku") or "", "gmv": p.get(gf)}
            for i, p in enumerate(ranked)
        ]
        if ranked and ranked[0].get(gf) is not None:
            facts.append(_fact(
                ds, "gmv_ranking", f"销售额排行第一的商品「{ranked[0].get('product_name') or ranked[0].get('sku')}」"
                                   f"销售额约 {_fmt(ranked[0].get(gf))}",
                metric="gmv", sample_size=n,
                rows=[p.get("source_row") for p in ranked[:3] if p.get("source_row")],
                method="按销售额降序排序 top10",
            ))
    else:
        metrics["gmv_ranking"] = _insufficient()

    # 3/4/5) 价格带分布/价格带销量/价格带销售额
    price_series = _series_of(products, "price")
    if len(price_series) >= 3:
        import numpy as np
        arr = np.array(price_series)
        q = np.percentile(arr, [0, 25, 50, 75, 100])
        metrics["price_band"] = {
            "min": round(float(q[0]), 2), "q25": round(float(q[1]), 2),
            "median": round(float(q[2]), 2), "q75": round(float(q[3]), 2), "max": round(float(q[4]), 2),
        }
        # 价格带销量/销售额：按中位数为界分低/高价格带
        bands = {"低价格带": [], "高价格带": []}
        for p in products:
            pr = p.get("price")
            if pr is None:
                continue
            key = "低价格带" if pr <= q[2] else "高价格带"
            bands[key].append(p)
        sf = "sales_30d" if any(p.get("sales_30d") is not None for p in products) else "sales_volume"
        gf = "gmv_30d" if any(p.get("gmv_30d") is not None for p in products) else "gmv"
        band_stats = {}
        for name, items in bands.items():
            sales = sum(p.get(sf) or 0 for p in items if p.get(sf) is not None)
            gmv = sum(p.get(gf) or 0 for p in items if p.get(gf) is not None)
            band_stats[name] = {"product_count": len(items), "sales": round(sales, 2), "gmv": round(gmv, 2)}
        metrics["price_band_stats"] = band_stats
        total_sales = sum(v["sales"] for v in band_stats.values())
        if total_sales > 0:
            top_band = max(band_stats.items(), key=lambda kv: kv[1]["sales"])
            facts.append(_fact(
                ds, "price_band",
                f"{top_band[0]}（≤¥{q[2]:.0f} / >¥{q[2]:.0f}）销量表现较高，"
                f"占样本销量 {round(top_band[1]['sales'] / total_sales * 100, 1)}%",
                metric="sales_volume", sample_size=n,
                rows=[p.get("source_row") for p in bands[top_band[0]][:5] if p.get("source_row")],
                method="按价格中位数分带后汇总销量占比",
            ))
    else:
        metrics["price_band"] = _insufficient()
        metrics["price_band_stats"] = _insufficient()

    # 6) 价格 × 销量关系（相关系数/平均销量）
    paired = []
    for p in products:
        if p.get("price") is not None and (p.get("sales_30d") is not None or p.get("sales_volume") is not None):
            paired.append((float(p["price"]), float(p.get("sales_30d") if p.get("sales_30d") is not None else p["sales_volume"])))
    if len(paired) >= 3:
        import numpy as np
        a = np.array([x[0] for x in paired]); b = np.array([x[1] for x in paired])
        corr = float(np.corrcoef(a, b)[0, 1]) if np.std(a) > 0 and np.std(b) > 0 else 0.0
        metrics["price_sales_relation"] = {
            "sample_size": len(paired), "correlation": round(corr, 3),
            "avg_sales_by_price_band": _avg_sales_by_band(paired),
        }
    else:
        metrics["price_sales_relation"] = _insufficient()

    # 7) 浏览量 × 转化率关系（支持 views/views_30d、conversion_rate/conversion_rate_30d 回退）
    if need("views", "views_30d") and need("conversion_rate", "conversion_rate_30d"):
        pairs = []
        for p in products:
            v = p.get("views") if p.get("views") is not None else p.get("views_30d")
            c = p.get("conversion_rate") if p.get("conversion_rate") is not None else p.get("conversion_rate_30d")
            if v is not None and c is not None:
                pairs.append((float(v), float(c)))
        if len(pairs) >= 3:
            import numpy as np
            a = np.array([x[0] for x in pairs]); b = np.array([x[1] for x in pairs])
            corr = float(np.corrcoef(a, b)[0, 1]) if np.std(a) > 0 and np.std(b) > 0 else 0.0
            metrics["views_conversion_relation"] = {"sample_size": len(pairs), "correlation": round(corr, 3)}
        else:
            metrics["views_conversion_relation"] = _insufficient()
    else:
        metrics["views_conversion_relation"] = _insufficient()

    # 8/9/10) 视频/直播/商品卡销量占比
    channel_cols = [("video_sales", "视频销量占比"), ("live_sales", "直播销量占比"), ("product_card_sales", "商品卡销量占比")]
    total_sales_all = sum(p.get("sales_30d") or p.get("sales_volume") or 0 for p in products)
    for col, label in channel_cols:
        vals = [p.get(col) for p in products if p.get(col) is not None]
        if vals and total_sales_all > 0:
            ratio = round(sum(vals) / total_sales_all, 4)
            metrics[label] = {"total": round(sum(vals), 2), "ratio": ratio}
            if ratio >= 0.1:
                facts.append(_fact(
                    ds, "channel_mix", f"{label}约 {round(ratio*100,1)}%（基于真实渠道字段合计）",
                    metric=col, sample_size=n,
                    rows=[p.get("source_row") for p in products if p.get(col) is not None][:5],
                    method="渠道字段合计 / 总销量",
                ))
        else:
            metrics[label] = _insufficient()

    # 11) 达人数量
    creator_vals = _series_of(products, "creator_count")
    if creator_vals:
        metrics["creator_count"] = {
            "total": round(sum(creator_vals), 2),
            "max_product": max(products, key=lambda p: p.get("creator_count") or 0).get("product_name"),
        }
    else:
        metrics["creator_count"] = _insufficient()

    # 12) 30天趋势 / 13) 增长商品 / 14) 衰退商品 / 15) 高销量低转化 / 16) 高浏览低转化
    if trends:
        import numpy as np
        dates = sorted({t["date"] for t in trends if t.get("date")})
        # 按 SKU 聚合首/末值
        by_sku = {}
        for t in trends:
            key = t.get("sku") or t.get("product_id") or "?"
            if key == "?":
                continue
            by_sku.setdefault(key, []).append(t)
        growth = []
        for key, items in by_sku.items():
            items_sorted = sorted(items, key=lambda x: x.get("date") or "")
            if len(items_sorted) >= 2:
                first = items_sorted[0].get("sales_volume")
                last = items_sorted[-1].get("sales_volume")
                if first is not None and last is not None and first > 0:
                    rate = (last - first) / first
                    growth.append({"sku": key, "growth_rate": round(rate, 4),
                                   "first": first, "last": last,
                                   "date_start": items_sorted[0].get("date"),
                                   "date_end": items_sorted[-1].get("date")})
        metrics["trend_summary"] = {
            "date_start": min(dates) if dates else None, "date_end": max(dates) if dates else None,
            "trend_records": len(trends), "sku_count": len(by_sku),
        }
        growth_sorted = sorted(growth, key=lambda x: x["growth_rate"], reverse=True)
        metrics["growth_products"] = growth_sorted[:5] or _insufficient()
        metrics["decline_products"] = [g for g in reversed(growth_sorted) if g["growth_rate"] < 0][:5] or _insufficient()
        for g in growth_sorted[:2]:
            if g["growth_rate"] >= 0.3:
                facts.append(_fact(
                    ds, "growth", f"商品「{g['sku']}」日销量从 {_fmt(g['first'])} 增至 {_fmt(g['last'])}"
                                  f"（{g['date_start']}→{g['date_end']}，增幅 {round(g['growth_rate']*100,1)}%）",
                    metric="sales_volume", sample_size=len(growth),
                    rows=[], method="趋势表按SKU聚合首末销量计算增长率",
                ))
    else:
        metrics["trend_summary"] = _insufficient()
        metrics["growth_products"] = _insufficient()
        metrics["decline_products"] = _insufficient()

    # 高销量低转化 / 高浏览低转化
    if need("conversion_rate", "conversion_rate_30d") and (need("sales_volume", "sales_30d") or need("views", "views_30d")):
        conv_candidates = [p for p in products if p.get("conversion_rate") is not None or p.get("conversion_rate_30d") is not None]
        if conv_candidates:
            import numpy as np
            conv_vals = np.array([p["conversion_rate"] if p.get("conversion_rate") is not None else p["conversion_rate_30d"] for p in conv_candidates])
            median_conv = float(np.median(conv_vals))
            high_sales = [p for p in conv_candidates
                          if (p.get("sales_30d") is not None or p.get("sales_volume") is not None)]
            if high_sales:
                import numpy as np2
                sales_vals = np2.array([p.get("sales_30d") or p.get("sales_volume") for p in high_sales])
                median_sales = float(np2.median(sales_vals))
                hl = [p for p in high_sales
                      if (p.get("sales_30d") or p.get("sales_volume")) > median_sales
                      and (p["conversion_rate"] if p.get("conversion_rate") is not None else p["conversion_rate_30d"]) < median_conv]
                metrics["high_sales_low_conversion"] = [
                    {"product_name": p.get("product_name") or p.get("sku"), "sales": p.get("sales_30d") or p.get("sales_volume"),
                     "conversion_rate": p.get("conversion_rate") or p.get("conversion_rate_30d")} for p in sorted(hl, key=lambda x: x["conversion_rate"] or x["conversion_rate_30d"])[:5]
                ]
                if not metrics["high_sales_low_conversion"]:
                    metrics["high_sales_low_conversion"] = {"available": True, "items": [], "note": "无同时满足高销量且低转化的商品"}
            if need("views", "views_30d"):
                view_products = [p for p in products if p.get("views") is not None or p.get("views_30d") is not None]
                if view_products:
                    view_vals = np.array([p["views"] if p.get("views") is not None else p["views_30d"] for p in view_products])
                    median_view = float(np.median(view_vals))
                    hl2 = [p for p in view_products
                           if (p["views"] if p.get("views") is not None else p["views_30d"]) > median_view
                           and (p["conversion_rate"] if p.get("conversion_rate") is not None else p["conversion_rate_30d"]) < median_conv]
                    metrics["high_views_low_conversion"] = [
                        {"product_name": p.get("product_name") or p.get("sku"), "views": p.get("views") or p.get("views_30d"),
                         "conversion_rate": p.get("conversion_rate") or p.get("conversion_rate_30d")} for p in sorted(hl2, key=lambda x: x["conversion_rate"] or x["conversion_rate_30d"])[:5]
                    ]
                    if not metrics["high_views_low_conversion"]:
                        metrics["high_views_low_conversion"] = {"available": True, "items": [], "note": "无同时满足高浏览量且低转化的商品"}
                else:
                    metrics["high_views_low_conversion"] = _insufficient()
            else:
                metrics["high_views_low_conversion"] = _insufficient()
        else:
            metrics["high_sales_low_conversion"] = _insufficient()
            metrics["high_views_low_conversion"] = _insufficient()
    else:
        metrics["high_sales_low_conversion"] = _insufficient()
        metrics["high_views_low_conversion"] = _insufficient()

    # 指标别名：与前端 metricCards key 对齐
    aliases = {
        "price_band_sales": "price_band_stats",
        "price_band_gmv": "price_band_stats",
        "video_sales_ratio": "视频销量占比",
        "live_sales_ratio": "直播销量占比",
        "product_card_sales_ratio": "商品卡销量占比",
        "trend_30d": "trend_summary",
        "growing_products": "growth_products",
        "declining_products": "decline_products",
    }
    for alias, src in aliases.items():
        metrics[alias] = metrics.get(src, _insufficient())

    return {
        "available": True,
        "status": "ok",
        "dataset": ds.to_dict(),
        "product_count": n,
        "trend_count": len(trends),
        "metrics": metrics,
        "market_facts": facts,
        "data_scope": "external",
        "is_estimated": True,
    }


def _avg_sales_by_band(paired: list) -> dict:
    import numpy as np
    a = np.array([x[0] for x in paired]); b = np.array([x[1] for x in paired])
    median = float(np.median(a))
    low = b[a <= median]; high = b[a > median]
    return {
        "low_price_band_avg_sales": round(float(low.mean()), 2) if len(low) else None,
        "high_price_band_avg_sales": round(float(high.mean()), 2) if len(high) else None,
    }


def _fmt(v) -> str:
    try:
        f = float(v)
        if f >= 10000:
            return f"{f/10000:.2f}万"
        if f == int(f):
            return str(int(f))
        return f"{f:.2f}"
    except (TypeError, ValueError):
        return str(v)


def _fact(ds, fact_type: str, statement: str, metric: str, sample_size: int, rows: list, method: str) -> dict:
    """构造市场 FACT 证据（evidence_id 可追溯）。"""
    return {
        "type": fact_type,
        "statement": statement,
        "metric": metric,
        "sample_size": sample_size,
        "confidence": round(min(0.95, 0.6 + 0.05 * sample_size), 2) if sample_size else 0.5,
        "evidence_id": f"MK-{ds.id}-{fact_type}-{abs(hash(statement)) % 10000}",
        "dataset_id": ds.id,
        "dataset_name": ds.dataset_name,
        "source_type": "market",
        "source_file": ds.file_name,
        "source_rows": [int(r) for r in rows if r is not None][:10],
        "calculation_method": method,
        "time_range": {"start": ds.date_start, "end": ds.date_end},
        "layer": "FACT",
    }


def market_source_summary(project_id: Optional[int] = None) -> dict:
    """当前项目市场数据摘要（用于分析页「本次分析数据来源」）。"""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    items = db.list_market_datasets(project_id=pid)
    active = [d for d in items if d["status"] in ("ready", "warning")]
    return {
        "label": "市场数据",
        "count": len(active),
        "rows": sum(int(d["record_count"]) for d in active),
        "is_estimated": True,
        "items": [
            {
                "id": d["id"],
                "dataset_name": d["dataset_name"],
                "data_source": d["data_source"],
                "data_granularity": d["data_granularity"],
                "record_count": d["record_count"],
                "quality_grade": d["quality_grade"],
                "status": d["status"],
                "created_at": d["created_at"],
            }
            for d in active
        ],
    }
