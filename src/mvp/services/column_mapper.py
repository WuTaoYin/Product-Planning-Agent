"""字段智能映射：企业真实业务字段名（中英文）→ 内部标准列名。

设计目标：
- 企业无需为了适配程序修改真实业务数据字段名（如「月份」「商品编号」「净销售额」）；
- 系统在上传、清洗、分析、机会发现各环节统一使用标准列名，保证全链路一致；
- 缺少必填字段时给出明确中文错误（如「缺少 SKU（商品编号）字段」），不出现模糊的 530。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import pandas as pd

# 各数据集类型的标准列（内部统一列名）
STANDARD_COLUMNS: Dict[str, List[str]] = {
    "sales": ["date", "sku", "product_name", "sales_qty", "sales_amount", "unit_price"],
    "cost": ["sku", "product_name", "unit_cost", "package_cost", "logistics_cost"],
    "inventory": ["sku", "product_name", "stock_qty", "safety_stock", "in_transit", "stock_cost"],
    "reviews": ["review_date", "product_name", "rating", "review_text"],
}

# 标准列 → 中英文别名（精确匹配优先，子串匹配兜底）
ALIASES: Dict[str, List[str]] = {
    "date": ["日期", "月份", "时间", "date", "time", "month", "day", "销售日期", "订单日期"],
    "sku": ["商品编号", "SKU", "sku", "货号", "商品代码", "编码", "product_code", "sku编号", "商品编码"],
    "product_name": ["商品名称", "产品名称", "品名", "商品", "产品", "product", "name", "goods", "item_name"],
    "sales_qty": ["销售数量", "销量", "销售量", "销售件数", "数量", "qty", "quantity", "sales_qty", "件数"],
    "sales_amount": ["净销售额", "销售额", "销售金额", "金额", "revenue", "amount", "sales_amount", "net_sales", "成交额"],
    "unit_price": ["平均成交价", "售价", "单价", "价格", "成交价", "price", "unit_price", "avg_price", "平均价格"],
    "unit_cost": ["单位成本", "成本价", "成本", "unit_cost", "cost", "单品成本"],
    "package_cost": ["包装成本", "package_cost", "packaging_cost", "包材成本"],
    "logistics_cost": ["物流成本", "运费", "logistics_cost", "shipping_cost", "快递成本"],
    "stock_qty": ["当前库存", "库存量", "库存数量", "库存", "stock", "stock_qty", "现有库存"],
    "safety_stock": ["安全库存", "safety_stock", "安全存量"],
    "in_transit": ["在途数量", "在途", "in_transit", "在途库存"],
    "stock_cost": ["库存成本", "stock_cost", "库存金额"],
    "review_date": ["评价日期", "日期", "时间", "review_date", "date", "评价时间"],
    "rating": ["评分", "星级", "rating", "score", "stars", "打分"],
    "review_text": ["评价内容", "评价", "评论内容", "评论", "评语", "review", "content", "text", "comment", "评价文本"],
}

# 各类型必填标准列（缺一即报错，避免后续分析因缺列失效）
REQUIRED: Dict[str, List[str]] = {
    "sales": ["sku", "product_name", "sales_qty", "sales_amount"],
    "cost": ["sku", "product_name", "unit_cost"],
    "inventory": ["sku", "product_name", "stock_qty"],
    "reviews": ["review_text"],
}

# 标准列 → 面向用户的中文提示名
LABELS: Dict[str, str] = {
    "date": "日期/月份",
    "sku": "SKU（商品编号）",
    "product_name": "商品名称",
    "sales_qty": "销量（销售数量）",
    "sales_amount": "销售额（净销售额）",
    "unit_price": "售价（平均成交价）",
    "unit_cost": "单位成本",
    "package_cost": "包装成本",
    "logistics_cost": "物流成本",
    "stock_qty": "当前库存",
    "safety_stock": "安全库存",
    "in_transit": "在途数量",
    "stock_cost": "库存成本",
    "review_date": "评价日期",
    "rating": "评分",
    "review_text": "评价内容",
}


_META_INDICATORS = ("编号", "编码", "日期", "时间", "来源", "渠道", "链接", "url", "link", "id", "no", "号")


def _is_meta_column(col: str) -> bool:
    """判断列名是否像元数据/标识列（编号/日期/来源等），这类列不应占用文本内容槽位。"""
    return any(k in col for k in _META_INDICATORS)


def map_column(raw_col: object, dataset_type: str) -> Optional[str]:
    """将单个列名映射为标准列名；无法识别返回 None。

    匹配顺序：精确（忽略大小写/首尾空白）→ 子串包含（双向）。
    子串阶段：取「命中别名中最长」的结果（避免「评价编号」被别名「评价」抢先，
    而真正「评价内容」列反而丢失）；文本内容列 review_text 不接受编号/日期/来源等
    元数据指示列（防止「评价编号」「评价日期」占用正文槽位）。
    """
    r = str(raw_col).strip().lower()
    if not r:
        return None
    # 1) 精确匹配
    for std, aliases in ALIASES.items():
        if r in [a.strip().lower() for a in aliases]:
            return std
    # 2) 子串包含（双向），取最长命中别名
    best_std: Optional[str] = None
    best_len = 0
    for std, aliases in ALIASES.items():
        for a in aliases:
            a_norm = a.strip().lower()
            if len(a_norm) < 2:
                continue
            if a_norm in r or r in a_norm:
                # 文本内容列：排除元数据指示列，避免「评价编号」占用 review_text
                if std == "review_text" and _is_meta_column(r):
                    continue
                if len(a_norm) > best_len:
                    best_std, best_len = std, len(a_norm)
    return best_std


def normalize_columns(df: pd.DataFrame, dataset_type: str) -> Tuple[pd.DataFrame, Dict[str, Optional[str]]]:
    """将 DataFrame 列名标准化。

    返回 (df_new, mapping)：
    - df_new：列名为标准列名（无法识别的列保持原名）；
    - mapping：{原始列名: 标准列名或 None}。
    同一标准列只接受第一个命中的原始列，其余保持原名（避免列名重复）。
    """
    mapping: Dict[str, Optional[str]] = {}
    used: set = set()
    new_cols: List[str] = []
    for col in df.columns:
        std = map_column(col, dataset_type)
        if std and std not in used:
            mapping[str(col)] = std
            new_cols.append(std)
            used.add(std)
        else:
            mapping[str(col)] = None
            new_cols.append(str(col))
    df_new = df.copy()
    df_new.columns = new_cols
    return df_new, mapping


def missing_required(df: pd.DataFrame, dataset_type: str) -> List[str]:
    """返回缺失的必填标准列（中文提示名）。"""
    _, mapping = normalize_columns(df, dataset_type)
    have = {v for v in mapping.values() if v}
    return [LABELS[s] for s in REQUIRED.get(dataset_type, []) if s not in have]


def validation_error(df: pd.DataFrame, dataset_type: str) -> Optional[str]:
    """必填字段校验：缺失时返回明确中文错误信息。"""
    miss = missing_required(df, dataset_type)
    if not miss:
        return None
    return "缺少必填字段：{}。请检查文件列名（系统支持中文字段智能映射，如 月份→日期、商品编号→SKU、销售数量→销量、净销售额→销售额、平均成交价→售价）。".format(
        "、".join(miss)
    )


def mapping_notes(df: pd.DataFrame, dataset_type: str) -> List[str]:
    """生成面向用户的映射说明，如「商品编号 → SKU」。"""
    _, mapping = normalize_columns(df, dataset_type)
    notes = []
    for raw, std in mapping.items():
        if std:
            notes.append(f"{raw} → {LABELS.get(std, std)}")
    return notes
