"""市场洞察 Agent V1：市场大盘分析 + 单品类分析。

本阶段只做「市场数据 → 市场洞察」两个分析入口：
- 入口A 市场大盘分析：分析整个市场商品结构（大类分布/细分类别/数量占比/平台差异/AI总结）
- 入口B 单品类分析：分析某一具体品类（价格带分布/销量/销售额/TOP商品/AI结论）

设计原则（与市场模块 V1 一致）：
- 所有统计数字由确定性代码计算，LLM 只负责解释数据、总结规律、生成自然语言报告；
- LLM 未配置时使用 rule_based_fallback（基于真实统计结果的确定性模板），明确标注
  method，不冒充 AI 分析，也不编造任何数字；
- 只读当前项目（project_id）下 status in (ready/warning) 的市场商品数据；
- 数据来源全部为第三方市场估算数据（is_estimated=true），页面须展示【市场估算数据】提示。
"""

from __future__ import annotations

import json
from typing import Optional

from mvp import db

# 默认价格带（元），与需求六一致
DEFAULT_PRICE_BANDS = [
    {"band": "0-5元", "min": 0.0, "max": 5.0},
    {"band": "5-10元", "min": 5.0, "max": 10.0},
    {"band": "10-20元", "min": 10.0, "max": 20.0},
    {"band": "20-30元", "min": 20.0, "max": 30.0},
    {"band": "30-50元", "min": 30.0, "max": 50.0},
    {"band": "50-100元", "min": 50.0, "max": 100.0},
    {"band": "100元以上", "min": 100.0, "max": float("inf")},
]

# LLM 系统提示：只允许解释/归纳，禁止生成任何数字
_LLM_SYSTEM = (
    "你是市场数据分析助手。用户会提供一组由程序确定性计算得出的市场统计结果（JSON）。"
    "你的任务：仅基于这些统计结果解释数据、总结市场规律、生成自然语言市场报告。\n"
    "硬性规则：\n"
    "1. 所有数字（商品数量、占比、价格、销量、销售额、排名）必须直接引用输入统计，禁止自行生成、"
    "估算或推导任何数字，禁止出现输入中不存在的数值；\n"
    "2. 不添加输入中不存在的品类、区间或结论；\n"
    "3. 输出必须是合法 JSON，不要使用 markdown 代码块。"
)


class MarketInsightError(ValueError):
    pass


# ───────────────────────── 工具 ─────────────────────────

def _to_float(v) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _sales_value(p: dict) -> Optional[float]:
    """销量字段：sales_volume 优先，缺失时回退 sales_30d（与市场模块一致）。"""
    v = _to_float(p.get("sales_volume"))
    if v is None:
        v = _to_float(p.get("sales_30d"))
    return v


def _gmv_value(p: dict) -> Optional[float]:
    v = _to_float(p.get("gmv"))
    if v is None:
        v = _to_float(p.get("gmv_30d"))
    return v


def _price_value(p: dict) -> Optional[float]:
    return _to_float(p.get("price"))


def _fmt(v: Optional[float], nd: int = 2) -> str:
    if v is None:
        return "—"
    if abs(v) >= 10000:
        return f"{v/10000:.2f}万"
    if v == int(v):
        return str(int(v))
    return f"{v:.{nd}f}"


def _load_datasets(project_id: int) -> list:
    """当前项目 ready/warning 的市场数据集。"""
    items = db.list_market_datasets(project_id=project_id)
    return [d for d in items if d.get("status") in ("ready", "warning")]


def _load_products(project_id: int, dataset_ids: Optional[list] = None) -> list:
    """加载指定数据集（默认全部 ready/warning）的商品记录；按数据集过滤且校验归属。"""
    if dataset_ids:
        ids = [int(x) for x in dataset_ids]
        out = []
        for ds_id in ids:
            ds = db.get_market_dataset(ds_id)
            if ds is None:
                raise MarketInsightError(f"市场数据集不存在: id={ds_id}")
            if ds.project_id != project_id:
                raise MarketInsightError(f"市场数据集不属于当前项目: id={ds_id}")
            if ds.status not in ("ready", "warning"):
                continue
            out.extend(db.list_market_products(dataset_id=ds_id, project_id=project_id, limit=100000))
        return out
    datasets = _load_datasets(project_id)
    out = []
    for d in datasets:
        out.extend(db.list_market_products(dataset_id=d["id"], project_id=project_id, limit=100000))
    return out


def _ratio(cnt: int, total: int) -> float:
    return round(cnt / total, 4) if total else 0.0


# ───────────────────────── 入口A：市场大盘分析 ─────────────────────────

def analyze_overview(project_id: int, dataset_ids: Optional[list] = None) -> dict:
    """市场大盘分析：商品结构（大类/细分类/平台差异）+ 市场总结。

    输入：多个品类商品数据（可选择数据集，默认全部 ready/warning）。
    输出：样本商品数量、大类分布（数量+占比）、细分类别分布、平台差异、AI市场总结。
    """
    products = _load_products(project_id, dataset_ids)
    if not products:
        return {
            "available": False,
            "status": "no_market_data",
            "message": "当前项目下没有可用的市场商品数据（ready/warning）。请先上传并导入市场数据。",
        }

    # 参与分析的数据集元信息（顶部展示：数据集名称/来源/数量/质量）
    if dataset_ids:
        datasets_meta = []
        for ds_id in [int(x) for x in dataset_ids]:
            ds = db.get_market_dataset(ds_id)
            if ds and ds.project_id == project_id and ds.status in ("ready", "warning"):
                datasets_meta.append({
                    "id": ds.id, "dataset_name": ds.dataset_name, "data_source": ds.data_source,
                    "record_count": ds.record_count or 0, "product_count": ds.product_count or 0,
                    "quality_grade": ds.quality_grade, "quality_score": ds.quality_score,
                })
    else:
        datasets_meta = [
            {"id": d["id"], "dataset_name": d.get("dataset_name"), "data_source": d.get("data_source"),
             "record_count": d.get("record_count") or 0, "product_count": d.get("product_count") or 0,
             "quality_grade": d.get("quality_grade"), "quality_score": d.get("quality_score")}
            for d in _load_datasets(project_id)
        ]

    n = len(products)
    # 1) 大类数量统计（category）
    cat_counter: dict = {}
    for p in products:
        c = str(p.get("category") or "").strip() or "未分类"
        cat_counter[c] = cat_counter.get(c, 0) + 1
    category_dist = [
        {"category": k, "count": v, "ratio": _ratio(v, n)}
        for k, v in sorted(cat_counter.items(), key=lambda x: -x[1])
    ]

    # 2) 细分类别统计（sub_category）
    sub_counter: dict = {}
    for p in products:
        c = str(p.get("sub_category") or "").strip() or "未分类"
        sub_counter[c] = sub_counter.get(c, 0) + 1
    sub_category_dist = [
        {"sub_category": k, "count": v, "ratio": _ratio(v, n)}
        for k, v in sorted(sub_counter.items(), key=lambda x: -x[1])
    ]

    # 3) 平台差异分析（data_source = 平台/来源）
    platform_map: dict = {}
    for p in products:
        plat = str(p.get("data_source") or "").strip() or "未知来源"
        platform_map.setdefault(plat, {"total": 0, "categories": {}})
        platform_map[plat]["total"] += 1
        c = str(p.get("category") or "").strip() or "未分类"
        platform_map[plat]["categories"][c] = platform_map[plat]["categories"].get(c, 0) + 1
    platform_diff = []
    for plat, info in sorted(platform_map.items(), key=lambda x: -x[1]["total"]):
        pt = info["total"]
        platform_diff.append({
            "platform": plat,
            "product_count": pt,
            "product_ratio": _ratio(pt, n),
            "category_dist": [
                {"category": k, "count": v, "ratio": _ratio(v, pt)}
                for k, v in sorted(info["categories"].items(), key=lambda x: -x[1])
            ],
        })

    # 4) 市场总结（FACT 由代码生成；AI 总结由 LLM 解释/归纳，未配置时规则模板）
    top_cat = category_dist[0]["category"] if category_dist else "—"
    top_sub = sub_category_dist[0]["sub_category"] if sub_category_dist else "—"
    facts = [
        f"FACT：当前市场共分析 {n} 个商品。其中：{top_cat} 类别占比最高，"
        f"共 {category_dist[0]['count']} 个，占全部样本 {category_dist[0]['ratio']*100:.1f}%。",
        f"FACT：细分类别中「{top_sub}」数量最多，共 {sub_category_dist[0]['count']} 个，"
        f"占全部样本 {sub_category_dist[0]['ratio']*100:.1f}%。",
    ]
    if platform_diff and len(platform_diff) > 1:
        top_plat = platform_diff[0]
        facts.append(
            f"FACT：平台差异明显，{top_plat['platform']} 样本最多（{top_plat['product_count']} 个，"
            f"占 {top_plat['product_ratio']*100:.1f}%）。"
        )

    summary_payload = {
        "product_count": n,
        "category_count": len(category_dist),
        "category_dist": category_dist,
        "sub_category_dist": sub_category_dist[:15],
        "platform_diff": platform_diff,
    }
    ai = _ai_market_summary(summary_payload)

    return {
        "available": True,
        "status": "ok",
        "method": ai["method"],
        "llm_configured": ai["llm_configured"],
        "datasets_meta": datasets_meta,
        "product_count": n,
        "category_count": len(category_dist),
        "sub_category_count": len(sub_category_dist),
        "platform_count": len(platform_diff),
        "category_dist": category_dist,
        "sub_category_dist": sub_category_dist,
        "platform_diff": platform_diff,
        "market_facts": facts,
        "ai_summary": ai["ai_summary"],
        "is_estimated": True,
    }


def _ai_market_summary(payload: dict) -> dict:
    """调用 LLM 生成自然语言市场总结；未配置时使用规则模板（数字来自真实统计）。"""
    from mvp.services import llm_client

    user = (
        "以下是由程序确定性计算的市场统计结果，请基于这些数据生成市场总结：\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        "请输出 JSON，格式：{\"ai_summary\": \"2-3句话的自然语言市场总结，"
        "描述当前市场主要集中的商品类型及结构特征。数字只能引用上面数据。\"}"
    )
    try:
        cfg = llm_client.get_llm_config()
        obj = llm_client.chat_json(_LLM_SYSTEM, user, max_tokens=800)
        summary = (obj or {}).get("ai_summary") or ""
        if not summary:
            raise ValueError("LLM 返回空总结")
        return {"method": "llm", "llm_configured": True, "ai_summary": summary.strip()}
    except Exception:
        # 规则回退：确定性模板 + 真实统计数字
        cats = [c["category"] for c in payload["category_dist"][:3]]
        cat_txt = "、".join(cats) if cats else "未知"
        top = payload["category_dist"][0] if payload["category_dist"] else None
        s = f"当前市场共分析 {payload['product_count']} 个商品，商品类型主要集中于{cat_txt}等品类。"
        if top:
            s += f"其中「{top['category']}」数量最多，占全部样本 {top['ratio']*100:.1f}%。"
        return {"method": "rule_based_fallback", "llm_configured": False, "ai_summary": s}


# ───────────────────────── 入口B：单品类分析 ─────────────────────────

def analyze_category(project_id: int, dataset_id: int, category: Optional[str] = None) -> dict:
    """单品类分析：价格带分布 + 销量/销售额贡献 + TOP商品 + AI结论。

    输入：单一品类商品数据集；可选 category 指定分析某一具体品类（不传则分析整个数据集）。
    输出：商品数量、平均价格、价格带表格（数量/占比/销量/销量占比/销售额/销售额占比）、
    销量TOP10、销售额TOP10、AI分析结论（FACT/观察/结论），以及数据集中可选的品类列表。
    """
    ds = db.get_market_dataset(dataset_id)
    if ds is None:
        raise MarketInsightError(f"市场数据集不存在: id={dataset_id}")
    if ds.project_id != project_id:
        raise MarketInsightError("市场数据集不属于当前项目")
    if ds.status not in ("ready", "warning"):
        raise MarketInsightError("该数据集未就绪（status=%s），无法参与分析" % ds.status)
    products = db.list_market_products(dataset_id=dataset_id, project_id=project_id, limit=100000)
    if not products:
        return {
            "available": False,
            "status": "no_market_data",
            "message": f"数据集「{ds.dataset_name}」没有可用的标准化商品记录",
        }

    # 数据集内品类列表（供前端选择具体品类）
    cat_counter_all: dict = {}
    for p in products:
        c = str(p.get("category") or "").strip() or "未分类"
        cat_counter_all[c] = cat_counter_all.get(c, 0) + 1
    categories = [
        {"category": k, "count": v}
        for k, v in sorted(cat_counter_all.items(), key=lambda x: -x[1])
    ]

    # 按品类过滤（可选）：只统计该 category 的商品
    if category is not None and str(category).strip():
        cat = str(category).strip()
        products = [p for p in products if (str(p.get("category") or "").strip() or "未分类") == cat]
        if not products:
            raise MarketInsightError(f"数据集「{ds.dataset_name}」中没有品类「{cat}」的商品数据")

    n = len(products)

    # 1) 品类概览
    prices = [v for v in (_price_value(p) for p in products) if v is not None]
    avg_price = round(sum(prices) / len(prices), 2) if prices else None
    sales_total = sum(v for v in (_sales_value(p) for p in products) if v is not None)
    gmv_total = sum(v for v in (_gmv_value(p) for p in products) if v is not None)
    sales_cover = any(_sales_value(p) is not None for p in products)
    gmv_cover = any(_gmv_value(p) is not None for p in products)

    # 2) 价格带分析
    band_stats = []
    for band in DEFAULT_PRICE_BANDS:
        bmin, bmax = band["min"], band["max"]
        items = []
        for p in products:
            pr = _price_value(p)
            if pr is None:
                continue
            if bmax == float("inf"):
                if pr >= bmin:
                    items.append(p)
            elif bmin <= pr < bmax:
                items.append(p)
        cnt = len(items)
        b_sales = sum(v for v in (_sales_value(p) for p in items) if v is not None)
        b_gmv = sum(v for v in (_gmv_value(p) for p in items) if v is not None)
        band_stats.append({
            "band": band["band"],
            "min": bmin,
            "max": bmax if bmax != float("inf") else None,
            "product_count": cnt,
            "product_ratio": _ratio(cnt, n),
            "sales": b_sales if sales_cover else None,
            "sales_ratio": _ratio(b_sales, sales_total) if sales_total else 0.0,
            "gmv": b_gmv if gmv_cover else None,
            "gmv_ratio": _ratio(b_gmv, gmv_total) if gmv_total else 0.0,
        })

    # 3) TOP 商品（销量 / 销售额）
    def _top(products: list, value_fn, label: str, rank: int) -> list:
        scored = []
        for p in products:
            v = value_fn(p)
            if v is None or v <= 0:
                continue
            scored.append({
                "product_name": p.get("product_name") or p.get("sku") or p.get("product_id") or "",
                "sku": p.get("sku"),
                "price": p.get("price"),
                "value": round(v, 2),
            })
        scored.sort(key=lambda x: -x["value"])
        return [
            {"rank": i + 1, "product_name": s["product_name"], "sku": s["sku"],
             "price": s["price"], label: s["value"]}
            for i, s in enumerate(scored[:rank])
        ]

    top_sales = _top(products, _sales_value, "sales", 10) if sales_cover else []
    top_gmv = _top(products, _gmv_value, "gmv", 10) if gmv_cover else []

    # 4) AI 分析结论（FACT 由代码生成；观察/结论由 LLM 解释，未配置时规则模板）
    priced_n = sum(b["product_count"] for b in band_stats)
    top_band = max(band_stats, key=lambda b: b["product_count"]) if band_stats else None
    facts = [
        f"FACT：当前品类共分析 {n} 个商品。"
        + (f"平均价格约 {_fmt(avg_price)} 元。" if avg_price is not None else "价格字段缺失。"),
    ]
    if top_band and priced_n:
        facts.append(
            f"FACT：{top_band['band']} 价格区间商品数量最多，共 {top_band['product_count']} 个，"
            f"占全部样本 {top_band['product_ratio']*100:.1f}%。来源：当前上传数据集。"
        )
    if sales_cover and top_band and top_band["sales"]:
        facts.append(
            f"FACT：{top_band['band']} 价格区间销量贡献 {_fmt(top_band['sales'])}，"
            f"占全部销量 {top_band['sales_ratio']*100:.1f}%。"
        )
    if gmv_cover and top_band and top_band["gmv"]:
        facts.append(
            f"FACT：{top_band['band']} 价格区间销售额贡献 {_fmt(top_band['gmv'])}，"
            f"占全部销售额 {top_band['gmv_ratio']*100:.1f}%。"
        )

    payload = {
        "product_count": n,
        "avg_price": avg_price,
        "sales_total": sales_total if sales_cover else None,
        "gmv_total": gmv_total if gmv_cover else None,
        "band_stats": band_stats,
        "top_sales": top_sales[:5],
        "top_gmv": top_gmv[:5],
    }
    ai = _ai_category_analysis(payload, facts)

    return {
        "available": True,
        "status": "ok",
        "method": ai["method"],
        "llm_configured": ai["llm_configured"],
        "dataset_id": ds.id,
        "dataset_name": ds.dataset_name,
        "data_source": ds.data_source,
        "record_count": ds.record_count or 0,
        "quality_grade": ds.quality_grade,
        "quality_score": ds.quality_score,
        "category": str(category).strip() if category is not None and str(category).strip() else None,
        "categories": categories,
        "product_count": n,
        "avg_price": avg_price,
        "sales_total": sales_total if sales_cover else None,
        "gmv_total": gmv_total if gmv_cover else None,
        "band_stats": band_stats,
        "top_sales": top_sales,
        "top_gmv": top_gmv,
        "market_facts": facts,
        "ai_observations": ai["observations"],
        "ai_conclusions": ai["conclusions"],
        "is_estimated": True,
    }


def _ai_category_analysis(payload: dict, facts: list) -> dict:
    """调用 LLM 生成市场观察/分析结论；未配置时使用规则模板（数字来自真实统计）。"""
    from mvp.services import llm_client

    user = (
        "以下是由程序确定性计算得到的单品类市场统计结果（JSON）：\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        "请基于这些数据输出市场分析，JSON 格式：\n"
        "{\"observations\": [\"1-2条市场观察，解释竞争集中于哪个价格区间等规律\"], "
        "\"conclusions\": [\"1-2条分析结论，推断消费者偏好特征\"]]}\n"
        "规则：只解释、归纳、推断，禁止出现输入中不存在的数字。"
    )
    try:
        cfg = llm_client.get_llm_config()
        obj = llm_client.chat_json(_LLM_SYSTEM, user, max_tokens=900)
        observations = obj.get("observations") if isinstance(obj, dict) else None
        conclusions = obj.get("conclusions") if isinstance(obj, dict) else None
        if not observations or not conclusions:
            raise ValueError("LLM 返回结构不完整")
        return {
            "method": "llm",
            "llm_configured": True,
            "observations": [str(x) for x in observations][:3],
            "conclusions": [str(x) for x in conclusions][:3],
        }
    except Exception:
        # 规则回退：基于真实 band_stats 的确定性模板
        band_stats = payload.get("band_stats") or []
        priced = [b for b in band_stats if b["product_count"] > 0]
        obs = []
        if priced:
            max_cnt = max(b["product_count"] for b in priced)
            low = [b for b in priced if b["max"] is not None and b["max"] <= 30]
            if low and max(low, key=lambda b: b["product_count"])["product_count"] == max_cnt:
                obs.append("该品类商品数量主要集中于中低价格区间（30元以下），市场竞争较为激烈。")
            elif priced[0]["max"] is None or priced[0]["min"] >= 50:
                obs.append("该品类商品主要分布在较高价格区间（50元以上），偏品质/差异化定位。")
            else:
                obs.append(f"该品类商品数量最集中的价格区间为「{priced[0]['band']}」。")
        else:
            obs.append("当前数据集缺少价格字段，无法进行价格带规律分析。")
        cons = ["建议结合各价格带的销量与销售额贡献，评估主流成交价位与溢价空间。"]
        return {"method": "rule_based_fallback", "llm_configured": False, "observations": obs, "conclusions": cons}
