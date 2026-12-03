"""N8 商品机会多维发现 + N9 商品机会池构建。

输入：清洗后的企业数据集（销售/成本/库存/评价）＋ 消费者需求洞察。
输出：多个候选商品方向，每个候选携带明确依据（真实数据统计 + 消费者分析引用 + 证据链）。

设计原则：
- 确定性部分（代码）：从销售/库存数据计算 top 商品、价格带、销量与毛利统计，
  这些数字全部来自真实数据，不编造；
- LLM 部分：结合经营数据统计与消费者洞察生成候选商品方向（要求输出结构化 JSON 与依据）；
- 若 LLM 未配置：明确降级为“数据驱动规则组合”基线（method=rule_based_fallback），
  候选依据全部来自真实统计，不伪装为 LLM 语义分析；
- 机会池：每个候选包含 source_dimensions（依据维度）与 evidence（证据链），前端可展开查看。
"""

from __future__ import annotations

import json
import hashlib
import os
import re
from copy import deepcopy
from collections import Counter
from typing import Optional

from mvp import db
from mvp.services import llm_client, market as market_svc
from mvp.services.cleaning import _find_column, load_dataset_frame

OPPORTUNITY_REVIEW_POLICY = "opportunity_source_and_interpretation_guard_v1"
_UNSET = object()


def _source_fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _opportunity_sources(project_id, *, analysis=_UNSET, market_stats=None, sales_stats=None,
                         cost_stats=None, inv_stats=None, profile=None):
    """Read current sources once; this never calls a model or persists anything."""
    from mvp.services import project as project_svc, voc
    from mvp.services.consumer_analysis import reconstruct_saved_analysis
    errors = []
    if analysis is _UNSET:
        saved = db.get_latest_consumer_analysis(project_id=project_id)
        try:
            analysis = reconstruct_saved_analysis(saved) if saved else None
        except Exception as error:
            analysis = None
            errors.append("analysis_source_unavailable:" + type(error).__name__)
    rows, dataset_id = [], (analysis or {}).get("dataset_id")
    if dataset_id is not None:
        try:
            project_svc.resolve_dataset(dataset_id, project_id)
            rows = voc._load_reviews(dataset_id)
        except Exception as error:
            errors.append("review_source_unavailable:" + type(error).__name__)
    if sales_stats is None or cost_stats is None or inv_stats is None:
        datasets = {d["dataset_type"]: d for d in db.list_datasets(project_id=project_id, active_only=True)}
        def stats(kind, loader):
            did = datasets.get(kind, {}).get("id")
            return loader(did) if did else {"available": False}
        sales_stats = sales_stats if sales_stats is not None else stats("sales", _load_sales_stats)
        cost_stats = cost_stats if cost_stats is not None else stats("cost", _load_cost_stats)
        inv_stats = inv_stats if inv_stats is not None else stats("inventory", _load_inventory_stats)
    market_stats = market_stats if market_stats is not None else _load_market_stats(project_id)
    profile = profile if profile is not None else db.get_profile(project_id=project_id)
    provided_target = str(getattr(profile, "target_consumers", "") or "").strip()
    # Rebuild the deterministic fact whitelist from the current source values,
    # never from the proposed model candidate or the saved opportunity.
    rule_candidates = _rule_based_opportunities(sales_stats, cost_stats, inv_stats, analysis, profile, market_stats)
    deterministic = {str(ev.get("detail") or ev.get("text") or ""): ev for candidate in rule_candidates
        for ev in candidate.get("evidence", []) if isinstance(ev, dict)
        and ev.get("type") in {"真实经营数据", "真实成本数据", "真实库存数据", "市场数据FACT"}}
    market_facts = {str(f["evidence_id"]): f for f in market_stats.get("market_facts", [])
                    if isinstance(f, dict) and f.get("evidence_id") and isinstance(f.get("statement"), str)}
    binding = {"project_id": project_id, "review_dataset_id": dataset_id, "provided_target_consumer": provided_target,
        "review_rows": [{key: row.get(key) for key in ("evidence_id", "review_id", "text", "original_text", "score", "need_tag", "scene", "sentiment_label")} for row in rows],
        "sales": sales_stats if sales_stats.get("available") else {"available": False},
        "costs": cost_stats if cost_stats.get("available") else {"available": False},
        "inventory": inv_stats if inv_stats.get("available") else {"available": False},
        "market": market_stats if market_stats.get("available") else {"available": False}}
    return {"project_id": project_id, "review_dataset_id": dataset_id, "rows": rows,
        "provided_target_consumer": provided_target,
        "market_facts": market_facts, "deterministic_fact_texts": deterministic,
        "fingerprint": _source_fingerprint(binding), "errors": errors}


def _safe_opportunity(candidate, sources, *, origin=None, generation=False):
    """Quarantine bad sources and publish interpretations only as hypotheses.

    A genuine quote certifies its text and identity, never the model's proposed
    product defect. The original proposal is retained only as audit material.
    """
    candidate = deepcopy(candidate)
    stored = candidate.get("structured") if isinstance(candidate.get("structured"), dict) else {}
    guard = stored.get("interpretation_audit") if isinstance(stored.get("interpretation_audit"), dict) else {}
    if generation:
        # Reserved provenance is assigned by this program, never by model JSON.
        guard = {}
    current_guard = guard.get("policy_version") == OPPORTUNITY_REVIEW_POLICY
    raw = deepcopy(guard.get("raw_proposal")) if current_guard and isinstance(guard.get("raw_proposal"), dict) else deepcopy(candidate)
    if not generation and not current_guard:
        # Old records remain intact in storage; their provenance is unknown.
        origin = "legacy"
    else:
        origin = origin or guard.get("origin") or "legacy"
    proposed = raw.get("structured") if isinstance(raw.get("structured"), dict) else raw
    raw_evidence = raw.get("evidence") or []
    errors, evidence, facts = [], [], []
    if not isinstance(raw_evidence, list):
        raw_evidence = []
        errors.append("evidence_list_invalid")
    for ev in raw_evidence:
        if not isinstance(ev, dict):
            errors.append("evidence_item_invalid")
            continue
        quote = ev.get("text") or ev.get("detail")
        if not isinstance(quote, str) or not quote.strip():
            errors.append("source_quote_missing")
            continue
        if ev.get("review_id") or ev.get("evidence_id"):
            identifier = str(ev.get("evidence_id") or ev.get("review_id"))
            matches = [row for row in sources["rows"] if identifier in {
                str(row.get("evidence_id") or ""), str(row.get("review_id") or ""), str(row.get("id") or "")}]
            if len(matches) != 1:
                errors.append("review_source_missing_or_ambiguous")
                continue
            source = matches[0]
            original = str(source.get("original_text") or source.get("text") or "")
            normalized = str(source.get("text") or "")
            if quote not in original and quote not in normalized:
                errors.append("review_quote_not_contiguous_in_current_source")
                continue
            evidence.append({"type": "消费者评价原文", "review_id": source.get("review_id") or identifier,
                "evidence_id": source.get("evidence_id"), "dataset_id": sources["review_dataset_id"],
                "text": original, "detail": original, "requested_quote": quote,
                "layer": "FACT", "fact_scope": "quoted_text_only_not_interpretation",
                "source_text_sha256": _source_fingerprint(original),
                "quote_basis": "original_source_contiguous" if quote in original else "normalized_source_contiguous"})
            facts.append(f"评价原文 [{source.get('evidence_id') or identifier}]：{original}")
        elif ev.get("market_fact_id"):
            fact = sources["market_facts"].get(str(ev["market_fact_id"]))
            if not fact or quote != fact["statement"]:
                errors.append("market_fact_missing_or_changed")
                continue
            evidence.append({"type": "市场数据FACT", "market_fact_id": str(ev["market_fact_id"]),
                             "text": quote, "detail": quote, "layer": "FACT", "market_estimated": True,
                             "fact_scope": "current_deterministic_market_fact_external_estimate"})
            facts.append("市场确定性统计（external估算）：" + quote)
        elif quote in sources["deterministic_fact_texts"]:
            trusted = sources["deterministic_fact_texts"][quote]
            evidence.append({"type": trusted.get("type") or "确定性统计", "text": quote, "detail": quote, "layer": "FACT",
                             "market_estimated": bool(trusted.get("market_estimated")),
                             "fact_scope": "current_deterministic_statistics"})
            facts.append(quote)
        else:
            errors.append("unbound_or_unverified_source_statement")
    if not raw_evidence:
        errors.append("evidence_missing")
    if sources["errors"]:
        errors.extend(sources["errors"])
    if current_guard and guard.get("source_fingerprint") != sources["fingerprint"]:
        errors.append("recorded_opportunity_sources_changed")
    legacy = origin == "legacy"
    if legacy:
        # A matching current quote cannot prove an unrecorded historical input.
        evidence, facts = [], []
    quarantined = bool(errors)
    status = "quarantined" if quarantined else "open" if origin == "rule" and evidence else "pending_review"
    if quarantined:
        evidence, facts = [], []
    pending = status != "open"
    prefix = "待核假设（非已确认商品问题）：" if pending else "研究假设（商品现状及市场机会待验证）："
    def hypothesis(key, default="待验证"):
        value = proposed.get(key) or default
        return prefix + str(value)
    original_layers = proposed.get("info_layers") if isinstance(proposed.get("info_layers"), dict) else {}
    def strings(key):
        values = original_layers.get(key, [])
        return [str(value) for value in values if str(value).strip()] if isinstance(values, list) else []
    interpretation = {key: hypothesis(key) for key in ("consumer_problem", "unmet_need", "target_consumer", "use_scenario", "product_concept", "design_direction")}
    field_scopes = {key: "unverified_hypothesis" for key in interpretation}
    provided_target = sources.get("provided_target_consumer")
    if provided_target and str(proposed.get("target_consumer") or "").strip() == provided_target:
        interpretation["target_consumer"] = provided_target
        field_scopes["target_consumer"] = "user_provided_profile_target"
    interpretation.update(price_hypothesis=(proposed.get("price_hypothesis") or "待验证") if origin == "rule" and not quarantined else "待验证",
        confidence=None, confidence_basis="原模型/规则自报置信度未校准，原值仅保留在审计材料。",
        assumptions=proposed.get("assumptions") or [],
        validation_needed="仍需逐项核验来源、语义与市场假设；" + str(proposed.get("validation_needed") or "开展消费者、竞品与经营验证。"),
        info_layers={"facts": list(dict.fromkeys(facts)),
            "inferences": ["待核推断（不是确认结论）：" + value for value in strings("inferences")],
            "hypotheses": ["待核模型陈述（非事实）：" + value for value in strings("facts")] + strings("hypotheses")},
        interpretation_audit={"policy_version": OPPORTUNITY_REVIEW_POLICY, "origin": origin,
            "source_fingerprint": guard.get("source_fingerprint") if current_guard else sources["fingerprint"] if generation else None,
            "raw_proposal": raw, "audit_material_only": True,
            "semantic_validation": "not_independently_verified_model_interpretation" if origin != "rule" else "rule_derived_hypothesis_not_verified_market_fact"})
    review = {"status": status, "policy_version": OPPORTUNITY_REVIEW_POLICY,
        "source_validation_status": "quarantined" if quarantined else "historical_input_binding_missing" if legacy else "current_sources_match",
        "reasons": list(dict.fromkeys(errors)) or (["historical_semantic_review_missing"] if legacy else ["model_interpretation_requires_independent_review"] if pending else []),
        "interpretation_classification": "HYPOTHESIS", "quoted_text_is_not_semantic_approval": True}
    workflow_status = candidate.get("status")
    projected_status = status if workflow_status in {None, "open", "pending_review", "quarantined"} else workflow_status
    return {**{key: candidate[key] for key in ("id", "project_id", "created_at") if key in candidate},
        "opportunity_type": raw.get("opportunity_type") if raw.get("opportunity_type") in {"新品", "改款", "延伸", "服务"} else "待核",
        "source_dimensions": sorted({ev.get("type") or "已核对来源" for ev in evidence}) or ["待核来源"],
        "title": ("待核假设：" if pending else "研究假设：") + str(raw.get("title") or "未命名候选"),
        "description": prefix + str(raw.get("description") or proposed.get("product_concept") or "待验证"),
        "target_consumers": interpretation["target_consumer"], "price_range": interpretation["price_hypothesis"],
        "evidence": evidence, "structured": interpretation, "classification": "HYPOTHESIS", "field_scopes": field_scopes,
        "status": projected_status,
        "stored_status": workflow_status, "semantic_review": review,
        "source_validation_audit": {"status": review["source_validation_status"], "errors": review["reasons"],
                                    "verified_fact_count": len(evidence)}, "evidence_count": len(evidence)}


def _load_sales_stats(dataset_id: int) -> dict:
    """确定性销售统计：top SKU、价格带、销量（全部来自真实数据）。"""
    ds = db.get_dataset(dataset_id)
    if ds is None:
        return {"available": False}
    df = load_dataset_frame(dataset_id, normalize=True)
    columns = [str(c) for c in df.columns]

    sku_col = _find_column(columns, ["sku", "商品", "product"])
    if sku_col is None:
        return {"available": True, "note": "缺少商品/SKU 列，无法做 SKU 级统计", "row_count": int(len(df))}

    stats = {"available": True, "row_count": int(len(df)), "top_skus": [], "price_band": None}

    # top SKU（按出现次数 / 销量列求和）
    qty_col = _find_column(columns, ["销量", "数量", "qty"])
    if qty_col:
        g = df.groupby(sku_col)[qty_col].apply(lambda s: float(pd_sum(s))).sort_values(ascending=False)
        stats["top_skus"] = [{"sku": str(k), "sales_qty": round(float(v), 2)} for k, v in g.head(10).items()]
    else:
        cnt = df[sku_col].value_counts()
        stats["top_skus"] = [{"sku": str(k), "record_count": int(v)} for k, v in cnt.head(10).items()]

    # 价格带
    price_col = _find_column(columns, ["单价", "售价", "价格", "price", "unit_price"])
    if price_col:
        s = pd_to_numeric(df[price_col])
        s = s[s > 0]
        if len(s) >= 3:
            stats["price_band"] = {
                "min": round(float(s.min()), 2),
                "q25": round(float(s.quantile(0.25)), 2),
                "median": round(float(s.median()), 2),
                "q75": round(float(s.quantile(0.75)), 2),
                "max": round(float(s.max()), 2),
            }
    return stats


def pd_sum(series) -> float:
    try:
        return series.astype(float).sum()
    except Exception:
        return float(series.count())


def pd_to_numeric(series):
    try:
        import pandas as pd

        return pd.to_numeric(series, errors="coerce")
    except Exception:
        return series


def _load_cost_stats(dataset_id: int) -> dict:
    ds = db.get_dataset(dataset_id)
    if ds is None:
        return {"available": False}
    df = load_dataset_frame(dataset_id, normalize=True)
    columns = [str(c) for c in df.columns]
    cost_col = _find_column(columns, ["成本", "成本价", "cost"])
    if cost_col is None:
        return {"available": True, "note": "缺少成本列", "row_count": int(len(df))}
    s = pd_to_numeric(df[cost_col])
    s = s[s > 0]
    return {
        "available": True,
        "cost_band": {
            "min": round(float(s.min()), 2),
            "median": round(float(s.median()), 2),
            "max": round(float(s.max()), 2),
        },
        "row_count": int(len(df)),
    }


def _load_inventory_stats(dataset_id: int) -> dict:
    ds = db.get_dataset(dataset_id)
    if ds is None:
        return {"available": False}
    df = load_dataset_frame(dataset_id, normalize=True)
    columns = [str(c) for c in df.columns]
    inv_col = _find_column(columns, ["库存量", "库存", "stock"])
    if inv_col is None:
        return {"available": True, "note": "缺少库存量列", "row_count": int(len(df))}
    s = pd_to_numeric(df[inv_col])
    total = float(s.sum()) if len(s) else 0.0
    return {"available": True, "total_stock": round(total, 2), "row_count": int(len(df))}


def _load_market_stats(project_id: Optional[int] = None) -> dict:
    """当前项目市场数据统计 + 市场 FACT（全部来自真实计算；data_scope=external，估算标识）。

    返回 available=False 表示当前项目无 ready/warning 市场数据（不阻塞企业数据分析）。
    """
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if pid is None:
        return {"available": False, "note": "未选择项目"}
    ds = db.latest_active_market_dataset(pid)
    if ds is None:
        return {"available": False, "note": "当前项目下无市场数据（ready/warning）"}
    try:
        result = market_svc.analyze_market(dataset_id=ds.id, project_id=pid)
    except Exception as e:
        return {"available": False, "note": f"市场数据分析失败: {str(e)[:80]}"}
    if not result.get("available"):
        return {"available": False, "note": result.get("message", "市场数据不可用")}
    return {
        "available": True,
        "dataset_id": ds.id,
        "dataset_name": ds.dataset_name,
        "data_source": ds.data_source,
        "data_granularity": ds.data_granularity,
        "record_count": result.get("product_count", 0),
        "trend_count": result.get("trend_count", 0),
        "metrics": result.get("metrics", {}),
        "market_facts": result.get("market_facts", []),
        "data_scope": "external",
        "is_estimated": True,
    }


def _build_context(profile, sales_stats, cost_stats, inv_stats, analysis, market_stats=None) -> str:
    lines = []
    if profile:
        lines.append(f"企业名称：{profile.company_name or '未提供'}")
        lines.append(f"行业：{profile.industry or '未提供'}")
        lines.append(f"现有产品：{profile.main_products or '未提供'}")
        lines.append(f"目标市场：{profile.target_market or '未提供'}")
        lines.append(f"目标消费者：{profile.target_consumers or '未提供'}")
        lines.append(f"开发预算：{profile.budget or '未提供'}")
        lines.append(f"供应链条件：{profile.supply_chain or '未提供'}")
        lines.append(f"渠道：{profile.channels or '未提供'}")
    else:
        lines.append("企业需求档案：未填写（建议先完成 N1 企业需求采集）")
    lines.append("")
    lines.append("【真实经营数据统计（确定性计算，来源=企业上传数据；available=false 表示该项目未上传该类型数据）】")
    lines.append(json.dumps(sales_stats, ensure_ascii=False))
    lines.append(json.dumps(cost_stats, ensure_ascii=False))
    lines.append(json.dumps(inv_stats, ensure_ascii=False))
    if analysis:
        lines.append("")
        lines.append("【消费者需求洞察（AI-VOC 结果，evidence 为带 [评价编号] 的原文摘录）】")
        lines.append(json.dumps({
            "requirement_categories": analysis.get("requirement_categories"),
            "pain_points": analysis.get("pain_points"),
            "scenarios": analysis.get("scenarios"),
            "attribute_sentiments": analysis.get("attribute_sentiments"),
            "method": analysis.get("method"),
            "semantic_review": analysis.get("semantic_review"),
        }, ensure_ascii=False))
    if market_stats and market_stats.get("available"):
        lines.append("")
        lines.append("【市场数据统计（确定性计算，来源=第三方市场/模拟数据，data_scope=external，属于市场估算数据，"
                     "不是企业实际成交数据，仅用于市场研究与商品企划参考）】")
        lines.append(json.dumps({
            "dataset_name": market_stats.get("dataset_name"),
            "data_source": market_stats.get("data_source"),
            "record_count": market_stats.get("record_count"),
            "trend_count": market_stats.get("trend_count"),
            "metrics": market_stats.get("metrics", {}),
        }, ensure_ascii=False))
        if market_stats.get("market_facts"):
            lines.append("")
            lines.append("【市场 FACT（基于市场数据真实计算的结论，禁止改写数字；可引用为市场侧证据）】")
            for f in market_stats["market_facts"][:12]:
                lines.append(f"- {f.get('statement')}（evidence_id={f.get('evidence_id')}, 样本量={f.get('sample_size')}）")
    lines.append("")
    lines.append("【输出纪律】")
    lines.append("- 机会必须基于上方消费者洞察（带 [评价编号] 的原文 evidence）或真实经营数据或市场 FACT；不得用固定关键词规则编造机会；")
    lines.append("- evidence 必须引用真实评价编号与原文；没有对应原始评价的机会不得输出；")
    lines.append("- 区分三层信息：FACT=原始数据直接支持的陈述；INFERENCE=由 FACT 推出的推理；HYPOTHESIS=需要市场/竞品/经营数据进一步验证的假设；")
    lines.append("- price_hypothesis 仅在存在价格或成本证据时给出具体区间；否则必须输出「待验证」，禁止编造价格；")
    lines.append("- 缺少销售/成本/库存/竞品数据时，禁止虚构市场规模、毛利、竞争度、供应链可行性；相应字段标注待验证；")
    lines.append("- 市场 FACT 只能引用上方【市场 FACT】中的真实计算结论，禁止凭想象补充市场数字；"
                 "市场数据是市场估算（external），不得把它说成企业实际成交数据；")
    lines.append("- 每类信息必须标明层级标签（FACT/INFERENCE/HYPOTHESIS），禁止把推断写成已证明事实。")
    lines.append("- 痛点复核是对评价文本的模型判断，不是现实真值；明确期望只能支持需求假设，不能证明现商品缺少规格或有已发生缺陷。待核或未采纳痛点不得当作确认事实。")
    return "\n".join(lines)


def _rule_based_opportunities(sales_stats, cost_stats, inv_stats, analysis, profile, market_stats=None) -> list:
    """数据驱动规则组合基线（V2）：候选全部基于真实统计与消费者分析引用，不伪造机会。

    仅把可被真实数据/洞察支持的陈述输出；未上传经营数据时不生成经营类机会，
    不编造价格/市场规模/毛利；价格假设仅在存在价格或成本证据时给出。
    市场数据为 external 估算数据，可支撑市场侧机会（标注【市场估算】），但不得冒充企业实际成交。
    """
    candidates = []
    top_skus = sales_stats.get("top_skus", []) if sales_stats.get("available") else []
    price_band = sales_stats.get("price_band") if sales_stats.get("available") else None
    price_range_hint = ""
    if price_band:
        price_range_hint = f"¥{price_band['min']}-{price_band['max']}（中位 ¥{price_band['median']}）"
    profile_name = (profile.target_consumers if profile and profile.target_consumers else "目标消费者") if profile else "目标消费者"

    # 1) 基于消费者痛点/需求的改进方向（仅评价数据也能生成，evidence 引用真实评价编号）
    pain_points = (analysis or {}).get("pain_points", []) or []
    for i, p in enumerate(pain_points[:3]):
        pain = p.get("pain") or p.get("keyword") or ""
        ev_raw = (p.get("evidence") or [])[:3]
        evidence = [{
            "type": "消费者评价原文",
            "detail": str(ev.get("text") or ""), "text": str(ev.get("text") or ""),
            "review_id": ev.get("review_id"), "evidence_id": ev.get("evidence_id"),
            "confidence": "高",
            "source": "消费者评价数据",
            "layer": "FACT",
        } for ev in p.get("reviews", [])[:3] if isinstance(ev, dict) and ev.get("evidence_id") and ev.get("text")]
        if not evidence:
            continue
        candidates.append({
            "title": f"针对消费者痛点「{pain}」的改进方向",
            "opportunity_type": "改款",
            "description": f"消费者评价中出现痛点「{pain}」，建议在新品设计中针对性解决该痛点。",
            "consumer_problem": f"消费者在真实评价中反馈「{pain}」，当前产品未能满足该需求。",
            "unmet_need": f"针对「{pain}」的解决方案尚未被现有产品覆盖（INFERENCE）。",
            "target_consumer": profile_name,
            "use_scenario": (p.get("scenario") or "日常使用场景（INFERENCE）"),
            "product_concept": f"围绕解决「{pain}」的改进款商品（INFERENCE）。",
            "design_direction": "待验证（需结合具体品类与竞品进一步设计）",
            "price_hypothesis": price_range_hint or "待验证",
            "source_dimensions": ["消费者评价", "痛点分析"],
            "evidence": evidence,
            "method_hint": "rule_based_fallback",
            "confidence": 0.6,
            "confidence_basis": f"基于 {len(ev_raw) or p.get('count', '?')} 条真实评价原文，但未验证市场规模（INFERENCE）。",
            "assumptions": ["痛点表述可转化为具体设计点", "目标消费者存在付费意愿"],
            "validation_needed": "需要竞品数据/销售数据验证改进方向的市场空间",
            "info_layers": {
                "facts": [e["detail"] for e in evidence if e.get("layer") == "FACT"],
                "inferences": [f"痛点「{pain}」未被现有产品满足"],
                "hypotheses": [f"针对「{pain}」的改进款具备市场机会"],
            },
        })

    # 2) 热销品延伸（需要销售数据；有数据才生成，不编造）
    for sku in top_skus[:2]:
        evidence = [{
            "type": "真实经营数据",
            "detail": f"商品「{sku['sku']}」销量/记录 {sku.get('sales_qty', sku.get('record_count'))}（来自企业上传销售数据）",
            "confidence": "高",
            "source": "企业上传数据",
            "layer": "FACT",
        }]
        candidates.append({
            "title": f"围绕热销品「{sku['sku']}」的优化/延伸方向",
            "opportunity_type": "延伸",
            "description": f"基于真实销售数据，商品「{sku['sku']}」表现突出，建议围绕其优化规格、包装或延伸场景做新品开发。",
            "consumer_problem": f"热销品「{sku['sku']}」已获得市场认可，但消费者潜在延伸需求未被验证（HYPOTHESIS）。",
            "unmet_need": f"围绕「{sku['sku']}」的延伸规格/场景需求（HYPOTHESIS，需消费者洞察验证）。",
            "target_consumer": profile_name,
            "use_scenario": "待验证",
            "product_concept": f"「{sku['sku']}」的优化或延伸款（INFERENCE）。",
            "design_direction": "待验证",
            "price_hypothesis": price_range_hint or "待验证",
            "source_dimensions": ["真实经营数据", "价格带"],
            "evidence": evidence,
            "method_hint": "rule_based_fallback",
            "confidence": 0.5,
            "confidence_basis": "基于真实销售表现（FACT），但延伸需求未获消费者证据支持。",
            "assumptions": ["热销品仍有延伸空间", "消费者对延伸款有需求"],
            "validation_needed": "需要消费者评价/竞品数据验证延伸方向",
            "info_layers": {
                "facts": [e["detail"] for e in evidence if e.get("layer") == "FACT"],
                "inferences": [f"「{sku['sku']}」是当前销售表现突出的商品"],
                "hypotheses": [f"围绕「{sku['sku']}」延伸存在未被满足的需求"],
            },
        })

    # 3) 成本/价格带机会（需要成本数据；有数据才生成）
    if cost_stats.get("available") and cost_stats.get("cost_band"):
        cost_band = cost_stats["cost_band"]
        candidates.append({
            "title": "高毛利/低成本价格带商品方向",
            "opportunity_type": "新品",
            "description": f"企业成本价格带中位 {cost_band['median']} 元，结合价格带数据可寻找高毛利机会。",
            "consumer_problem": "消费者在现有价格带内的需求满足度未验证（HYPOTHESIS）。",
            "unmet_need": "在成本中位价格带附近的新品供给机会（HYPOTHESIS）。",
            "target_consumer": profile_name,
            "use_scenario": "待验证",
            "product_concept": f"成本中位 {cost_band['median']} 元附近的高毛利新品方向（HYPOTHESIS）。",
            "design_direction": "待验证",
            "price_hypothesis": f"¥{cost_band['min']}-{cost_band['max']}（成本中位 ¥{cost_band['median']}）",
            "source_dimensions": ["成本数据", "价格带"],
            "evidence": [{
                "type": "真实成本数据",
                "detail": json.dumps(cost_band, ensure_ascii=False),
                "confidence": "高",
                "source": "企业上传成本数据",
                "layer": "FACT",
            }],
            "method_hint": "rule_based_fallback",
            "confidence": 0.4,
            "confidence_basis": "基于真实成本区间（FACT），但毛利/需求为推断。",
            "assumptions": ["成本与售价存在合理加价空间", "该价格带存在消费者需求"],
            "validation_needed": "需要销售数据/竞品价格验证毛利与需求",
            "info_layers": {
                "facts": [f"成本区间 ¥{cost_band['min']}-{cost_band['max']}（真实数据）"],
                "inferences": ["存在成本优化的价格带空间"],
                "hypotheses": ["该价格带新品具备高毛利机会"],
            },
        })

    # 4) 市场数据机会（需要市场数据；有市场 FACT 才生成；external 估算标识）
    if market_stats and market_stats.get("available"):
        mf = market_stats.get("market_facts", []) or []
        price_hint = ""
        pb = (market_stats.get("metrics") or {}).get("price_band_stats")
        if isinstance(pb, dict) and pb and any(isinstance(v, dict) for v in pb.values()):
            vals = [v for v in pb.values() if isinstance(v, dict)]
            prices = []
            for v in vals:
                if isinstance(v.get("sales"), (int, float)) and v["sales"] > 0:
                    prices.append(("销量", v["sales"]))
            if prices:
                top_label = max(vals, key=lambda v: v.get("sales") or 0)
                price_hint = f"（市场销量集中在价格带统计中的领先带）"
        sales_ranking = (market_stats.get("metrics") or {}).get("sales_ranking")
        if isinstance(sales_ranking, list) and sales_ranking:
            top = sales_ranking[0]
            top_name = top.get("product_name") or top.get("sku") or ""
            evidence = [{
                "type": "市场数据FACT",
                "detail": f"市场销量排行第一「{top_name}」销量 {top.get('sales')}（来自市场数据集「{market_stats.get('dataset_name')}」，样本 {market_stats.get('record_count')} 条，external 估算）",
                "confidence": "中",
                "source": f"市场数据（{market_stats.get('data_source')}）",
                "layer": "FACT",
                "market_estimated": True,
            }]
            candidates.append({
                "title": f"市场热销「{top_name}」的同类新品方向（市场估算）",
                "opportunity_type": "新品",
                "description": "基于第三方市场数据，该品类销量领先商品的市场需求已验证，可参考其价格/属性组合规划新品。",
                "consumer_problem": "市场热销商品已证明品类需求，但消费者细分痛点需结合评价数据验证（HYPOTHESIS）。",
                "unmet_need": f"在「{top_name}」所在价格带/属性组合下仍存在差异化空间（HYPOTHESIS，需竞品验证）。",
                "target_consumer": profile_name,
                "use_scenario": "待验证（参考市场热销场景）",
                "product_concept": f"对标市场热销「{top_name}」的差异化新品（INFERENCE）。",
                "design_direction": "待验证",
                "price_hypothesis": price_hint or "待验证",
                "source_dimensions": ["市场数据", "销量排行"],
                "evidence": evidence,
                "method_hint": "rule_based_fallback",
                "confidence": 0.45,
                "confidence_basis": f"基于市场数据集「{market_stats.get('dataset_name')}」的真实销量统计（FACT，external 估算），但未验证企业适配与毛利。",
                "assumptions": ["市场热销方向可迁移到本企业", "外部市场数据代表性充分"],
                "validation_needed": "需要企业销售/成本数据与竞品数据验证市场空间与毛利",
                "info_layers": {
                    "facts": [e["detail"] for e in evidence],
                    "inferences": [f"市场热销「{top_name}」代表真实品类需求"],
                    "hypotheses": ["差异化新品仍存在市场空间"],
                },
            })
        for f in mf[:3]:
            if f.get("type") not in ("sales_ranking", "gmv_ranking", "price_band", "channel_mix", "growth"):
                continue
            if any(f.get("statement") in (c.get("description", "") + c.get("title", "")) for c in candidates):
                continue
            evidence = [{
                "type": "市场数据FACT",
                "detail": f"{f.get('statement')}（evidence_id={f.get('evidence_id')}，样本量={f.get('sample_size')}，来源=市场数据集「{market_stats.get('dataset_name')}」）",
                "confidence": "中",
                "source": f"市场数据（{market_stats.get('data_source')}）",
                "layer": "FACT",
                "market_estimated": True,
            }]
            candidates.append({
                "title": f"市场信号「{f.get('type')}」对应的商品方向（市场估算）",
                "opportunity_type": "新品",
                "description": f"市场数据信号：{f.get('statement')}",
                "consumer_problem": "该市场信号反映的消费者需求强度需结合评价数据验证（HYPOTHESIS）。",
                "unmet_need": f"基于市场信号「{f.get('type')}」的供给差异化机会（HYPOTHESIS）。",
                "target_consumer": profile_name,
                "use_scenario": "待验证",
                "product_concept": f"围绕市场信号「{f.get('type')}」的新品方向（INFERENCE）。",
                "design_direction": "待验证",
                "price_hypothesis": "待验证",
                "source_dimensions": ["市场数据", "市场FACT"],
                "evidence": evidence,
                "method_hint": "rule_based_fallback",
                "confidence": 0.4,
                "confidence_basis": "基于市场数据真实计算结论（FACT，external 估算），企业适配未验证。",
                "assumptions": ["市场信号可迁移到本企业品类", "外部市场数据代表性充分"],
                "validation_needed": "需要企业销售/成本数据与竞品数据验证",
                "info_layers": {
                    "facts": [e["detail"] for e in evidence],
                    "inferences": [f"市场信号「{f.get('type')}」反映需求/渠道结构"],
                    "hypotheses": ["对应新品方向存在可进入空间"],
                },
            })
    return candidates


def generate_opportunities(force_llm: bool = False, project_id: Optional[int] = None) -> dict:
    """执行商品机会发现，构建机会池（N8→N9）。只读取当前项目绑定的使用中数据。"""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if pid is None:
        raise ValueError("尚未创建或选择企划项目，请先新建/切换项目")
    # 读取前置数据（仅当前项目、使用中数据集）
    profile = db.get_profile(project_id=pid)
    datasets = {d["dataset_type"]: d for d in db.list_datasets(project_id=pid, active_only=True)}
    sales_id = datasets.get("sales", {}).get("id")
    cost_id = datasets.get("cost", {}).get("id")
    inv_id = datasets.get("inventory", {}).get("id")
    analysis = db.get_latest_consumer_analysis(project_id=pid)
    # Saved model labels must pass the same source-bound semantic gate as VOC.
    # This projection is read-only and never starts another model request.
    from mvp.services.consumer_analysis import reconstruct_saved_analysis
    analysis_dict = reconstruct_saved_analysis(analysis) if analysis else None

    sales_stats = _load_sales_stats(sales_id) if sales_id else {"available": False, "note": "未上传销售数据"}
    cost_stats = _load_cost_stats(cost_id) if cost_id else {"available": False, "note": "未上传成本数据"}
    inv_stats = _load_inventory_stats(inv_id) if inv_id else {"available": False, "note": "未上传库存数据"}
    market_stats = _load_market_stats(pid)

    if not sales_id and not analysis_dict and not market_stats.get("available"):
        raise ValueError("暂无可分析数据：请先上传企业数据（至少销售数据或消费者评价）或市场数据")

    context = _build_context(profile, sales_stats, cost_stats, inv_stats, analysis_dict, market_stats)
    configured = llm_client.check_configured()

    candidates = []
    method = ""
    if configured:
        try:
            user_prompt = (
                "你是资深电商商品企划经理。基于以下【企业信息】【真实经营数据统计】【消费者需求洞察（AI-VOC）】【市场数据统计】，"
                "进行可解释的商品机会推理，输出 4-6 个候选商品机会。\n\n"
                + context +
                "\n\n输出严格 JSON：{\"opportunities\":[{\n"
                "  \"title\":\"机会名称\",\n"
                "  \"opportunity_type\":\"新品|改款|延伸|服务\",\n"
                "  \"consumer_problem\":\"消费者正在解决什么问题\",\n"
                "  \"unmet_need\":\"现有产品没有满足的潜在需求\",\n"
                "  \"target_consumer\":\"目标消费者\",\n"
                "  \"use_scenario\":\"核心使用场景\",\n"
                "  \"product_concept\":\"建议产品概念\",\n"
                "  \"design_direction\":\"版型/面料/文化元素/功能/包装等具体设计方向\",\n"
                "  \"price_hypothesis\":\"仅在存在价格或成本证据时给出具体区间；否则必须为「待验证」\",\n"
                "  \"evidence\":[{\"review_id\":\"真实评价编号\",\"text\":\"原文摘录\"}],\n"
                "  \"evidence_count\":\"证据条数\",\n"
                "  \"confidence\":\"0-1 数字\",\n"
                "  \"confidence_basis\":\"置信度依据说明\",\n"
                "  \"assumptions\":[\"尚未被数据证明的假设\"],\n"
                "  \"validation_needed\":\"下一步需要什么数据验证\",\n"
                "  \"source_dimensions\":[\"依据维度\"],\n"
                "  \"info_layers\":{\"facts\":[\"原始数据直接支持的陈述\"],\"inferences\":[\"由事实推出的推理\"],\"hypotheses\":[\"需进一步验证的假设\"]}\n"
                "}]}\n"
                "要求：\n"
                "1) 每个机会必须基于上方 AI-VOC 的真实需求/痛点/场景/属性情感（evidence 引用真实 [评价编号] 与原文）、"
                "真实经营统计，或【市场数据统计】中的市场 FACT；不得使用固定关键词规则伪造机会；\n"
                "2) evidence.review_id 必须来自上方评价编号，evidence.text 必须为真实原文；没有对应原始评价的机会不得输出；"
                "引用市场 FACT 时 evidence 使用 {market_fact_id: 对应 evidence_id, text: 该 FACT 原文}；\n"
                "3) 区分三层信息：FACT=原始数据直接支持；INFERENCE=由 FACT 推出的推理；HYPOTHESIS=需市场/竞品/经营数据验证的假设；"
                "info_layers 必须如实分层，禁止把推断写成已证明事实；\n"
                "4) price_hypothesis 仅在输入中存在价格带或成本区间时给出；否则输出「待验证」，禁止编造；\n"
                "5) 缺少销售/成本/库存/竞品数据时，禁止虚构市场规模、毛利、竞争度、供应链可行性；相应字段标注待验证；\n"
                "6) 只有消费者评价数据或只有市场数据时，只生成有证据支持的候选；证据不足可少于3个或返回空数组，不得为凑数编造；"
                "市场数据为 external 估算，引用时标注【市场估算】，不得把它描述为企业实际成交数据；\n"
                "7) 市场 FACT 数字只能照抄上方【市场 FACT】，禁止自行编造市场销量/销售额/占比等数字。"
            )
            result = llm_client.chat_json(
                system_prompt=(
                    "你是资深电商商品企划经理，负责可解释的商品机会推理。"
                    "纪律：只使用输入中提供的真实数据与消费者洞察作为依据；evidence 必须引用真实评价编号与原文；"
                    "不得编造市场数据、价格、毛利或竞争度；明确区分 FACT/INFERENCE/HYPOTHESIS 三层信息；"
                    "每个候选必须携带 evidence 证据链；输出必须为合法 JSON。"
                ),
                user_prompt=user_prompt,
            )
            candidates = result.get("opportunities", [])
            method = "llm"
        except Exception as e:
            if force_llm:
                raise
            candidates = _rule_based_opportunities(sales_stats, cost_stats, inv_stats, analysis_dict, profile, market_stats)
            method = "rule_based_fallback (llm_error: " + str(e)[:80] + ")"
    else:
        candidates = _rule_based_opportunities(sales_stats, cost_stats, inv_stats, analysis_dict, profile, market_stats)
        method = "rule_based_fallback (llm_not_configured)"

    if not candidates:
        raise ValueError("未能生成候选商品方向：数据不足")

    sources = _opportunity_sources(pid, analysis=analysis_dict, market_stats=market_stats,
        sales_stats=sales_stats, cost_stats=cost_stats, inv_stats=inv_stats, profile=profile)
    guarded = [_safe_opportunity(c, sources, origin="model" if method == "llm" else "rule", generation=True)
               for c in candidates[:10] if isinstance(c, dict)]
    # Unreviewed model proposals cannot retire the current usable candidate pool.
    if any(c["status"] == "open" for c in guarded):
        db.supersede_opportunities(project_id=pid, keep_status="open", new_status="superseded")
    saved = []
    quarantined = []
    for c in guarded:
        evidence = c.get("evidence", []) or []
        if not isinstance(evidence, list):
            evidence = [{"type": "依据", "detail": str(evidence), "confidence": "低", "source": "未标注"}]
        structured = c["structured"]
        row = db.add_opportunity(
            title=str(c.get("title", "")),
            description=str(c.get("description", "")),
            target_consumers=str(c.get("target_consumers", "")),
            price_range=str(c.get("price_range", "待验证")),
            source_dimensions=json.dumps(c.get("source_dimensions", []), ensure_ascii=False),
            evidence=json.dumps(evidence, ensure_ascii=False),
            opportunity_type=str(c.get("opportunity_type", "") or ""),
            structured=json.dumps(structured, ensure_ascii=False),
            status=c["status"],
            project_id=pid,
        )
        projected = _safe_opportunity(row.to_dict(), sources)
        (quarantined if projected["status"] == "quarantined" else saved).append(projected)

    db.add_execution_log(
        "N8", "商品机会多维发现", "success",
        f"生成 {len(saved)} 个候选商品机会（V2 可解释推理），方法={method}",
        json.dumps({"method": method, "count": len(saved)}, ensure_ascii=False),
    )
    db.add_execution_log(
        "N9", "商品机会池构建", "success",
        f"机会池更新：{len(saved)} 个安全投影候选；{len(quarantined)}个来源异常候选已隔离",
        json.dumps({"count": len(saved), "pending_review_count": sum(c["status"] == "pending_review" for c in saved),
                    "quarantined_count": len(quarantined)}, ensure_ascii=False),
    )
    return {"method": method, "opportunities": saved, "quarantined_opportunities": quarantined,
            "semantic_policy_version": OPPORTUNITY_REVIEW_POLICY}


def get_opportunity_pool(project_id: Optional[int] = None) -> dict:
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    sources = _opportunity_sources(pid)
    projected = [_safe_opportunity(row, sources) for row in db.list_opportunities(project_id=pid)]
    return {"opportunities": [row for row in projected if row["semantic_review"]["status"] != "quarantined"],
            "quarantined_opportunities": [row for row in projected if row["semantic_review"]["status"] == "quarantined"],
            "semantic_policy_version": OPPORTUNITY_REVIEW_POLICY}


def get_opportunity_detail(opportunity_id: int, project_id: Optional[int] = None) -> Optional[dict]:
    """Read one project-scoped candidate through the same guard as the pool."""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    row = db.get_opportunity(opportunity_id)
    if row is None or pid is None or row.project_id != pid:
        # Do not reveal whether an ID exists in another project.
        return None
    sources = _opportunity_sources(pid)
    return {"opportunity": _safe_opportunity(row.to_dict(), sources)}


# ───────────────────────── 机会卡片（产品化升级） ─────────────────────────

SIX_DIMENSIONS = ["需求潜力", "竞争空间", "毛利潜力", "企业适配度", "供应链可行性", "内容传播潜力"]


def _extract_skus(title: str, evidence: list) -> list:
    """从标题与证据文本中提取关联商品/SKU（真实文本，不编造）。"""
    skus = []
    m = re.search(r"热销品「([^」]+)」", title)
    if m:
        skus.append(m.group(1).strip())
    for ev in evidence:
        detail = str(ev.get("detail", ""))
        for mm in re.finditer(r"商品「([^」]+)」", detail):
            skus.append(mm.group(1).strip())
    seen = []
    for s in skus:
        if s and s not in seen:
            seen.append(s)
    return seen[:5]


def _core_need_of(title: str, description: str) -> str:
    """核心需求：从真实标题/描述文本提炼（不生成新数据）。"""
    m = re.search(r"痛点「([^」]+)」", title)
    if m:
        return f"解决消费者痛点「{m.group(1)}」"
    m = re.search(r"热销品「([^」]+)」", title)
    if m:
        return f"围绕热销品「{m.group(1)}」优化规格/包装或延伸消费场景"
    if description:
        return description if len(description) <= 80 else description[:77] + "…"
    return "（由证据链文本提炼）"


def _dataset_meta_by_type(dataset_type: str, project_id: Optional[int] = None) -> dict:
    ds = db.list_datasets(dataset_type, project_id=project_id, active_only=True)
    if not ds:
        return {}
    d = ds[0]
    return {"source": d.get("source") or "", "collect_time": d.get("collect_time") or "", "trusted_level": d.get("trusted_level") or "待验证"}


def _company_data_flags(project_id: Optional[int]) -> dict:
    """企业侧数据是否可用（用于六维评分中「待企业数据验证」判定）。"""
    dss = db.list_datasets(project_id=project_id, active_only=True)
    types = {d["dataset_type"] for d in dss}
    return {
        "has_sales": "sales" in types,
        "has_cost": "cost" in types,
        "has_inventory": "inventory" in types,
        "has_profile": db.get_profile(project_id=project_id) is not None,
    }


def _compute_six_dim_scores(market_stats: dict, company_flags: dict) -> dict:
    """六维评分：市场侧可计算维度给分；企业侧缺失维度显示「待企业数据验证」，不显示 0 分。"""
    scores = {}
    m_ok = bool(market_stats and market_stats.get("available"))
    m_name = (market_stats or {}).get("dataset_name", "")
    m_src = (market_stats or {}).get("data_source", "")
    m_metrics = (market_stats or {}).get("metrics", {}) if m_ok else {}
    record_count = int((market_stats or {}).get("record_count", 0) or 0)

    # 需求潜力：市场数据有销量排行即可计算
    sales_ranking = m_metrics.get("sales_ranking")
    has_sales_rank = isinstance(sales_ranking, list) and bool(sales_ranking)
    if m_ok and has_sales_rank:
        base = min(90, 62 + record_count // 10)
        scores["需求潜力"] = {
            "score": base,
            "status": "calculated",
            "basis": f"基于市场数据「{m_name}」{record_count} 条商品样本的销量排行统计（来源：{m_src}，external 估算）",
        }
    elif m_ok:
        scores["需求潜力"] = {
            "score": None,
            "status": "pending_market_data",
            "basis": "市场数据已导入但缺少销量字段，无法计算需求潜力",
        }
    else:
        scores["需求潜力"] = {
            "score": None,
            "status": "pending_market_data",
            "basis": "缺少市场数据，需求潜力待上传市场数据后计算",
        }

    # 竞争空间：足够市场数据且含价格带分布时可计算
    pb = m_metrics.get("price_band") if m_ok else None
    if m_ok and isinstance(pb, dict) and record_count >= 3:
        spread = 0.0
        try:
            mn, mx = float(pb.get("min", 0)), float(pb.get("max", 0))
            if mx > 0:
                spread = min(1.0, (mx - mn) / mx)
        except (TypeError, ValueError):
            spread = 0.3
        comp = min(88, int(45 + record_count * 2 + spread * 20))
        scores["竞争空间"] = {
            "score": comp,
            "status": "calculated",
            "basis": f"基于市场数据「{m_name}」{record_count} 条样本与价格带分布估算竞争度（external 估算）",
        }
    elif m_ok:
        scores["竞争空间"] = {
            "score": None,
            "status": "pending_market_data",
            "basis": "市场数据样本或价格带字段不足，竞争空间待补充市场数据后计算",
        }
    else:
        scores["竞争空间"] = {
            "score": None,
            "status": "pending_market_data",
            "basis": "缺少市场数据，竞争空间待上传市场数据后计算",
        }

    # 内容传播潜力：有视频/直播/达人字段时计算
    def _metric_ok(m) -> bool:
        return isinstance(m, dict) and m.get("status") != "insufficient_data" and m.get("available", True) is not False

    cc = m_metrics.get("creator_count") if m_ok else None
    has_channel = m_ok and any(
        _metric_ok(m_metrics.get(k))
        for k in ("视频销量占比", "直播销量占比", "商品卡销量占比")
    )
    if m_ok and (_metric_ok(cc) or has_channel):
        score = 55
        if isinstance(cc, dict) and cc.get("total"):
            try:
                score = min(90, 55 + int(float(cc["total"]) / 5))
            except (TypeError, ValueError):
                pass
        scores["内容传播潜力"] = {
            "score": score,
            "status": "calculated",
            "basis": f"基于市场数据「{m_name}」的达人/视频/直播/商品卡渠道字段（external 估算）",
        }
    elif m_ok:
        scores["内容传播潜力"] = {
            "score": None,
            "status": "pending_market_data",
            "basis": "市场数据缺少达人/视频/直播字段，内容传播潜力待补充数据后计算",
        }
    else:
        scores["内容传播潜力"] = {
            "score": None,
            "status": "pending_market_data",
            "basis": "缺少市场数据，内容传播潜力待上传市场数据后计算",
        }

    # 毛利潜力：无企业成本数据 → 待企业数据验证（不显示 0 分）
    if company_flags.get("has_cost"):
        scores["毛利潜力"] = {
            "score": None,
            "status": "pending_company_data",
            "basis": "已有企业成本数据，毛利潜力将在接入成本与售价后计算",
        }
    else:
        scores["毛利潜力"] = {
            "score": None,
            "status": "pending_company_data",
            "basis": "待企业数据验证：缺少企业成本数据",
        }

    # 企业适配度：无企业画像/数据 → 待企业数据验证
    if company_flags.get("has_profile"):
        scores["企业适配度"] = {
            "score": None,
            "status": "pending_company_data",
            "basis": "已有企业画像，适配度将在结合企业产品/渠道数据后计算",
        }
    else:
        scores["企业适配度"] = {
            "score": None,
            "status": "pending_company_data",
            "basis": "待企业数据验证：缺少企业画像/经营数据",
        }

    # 供应链可行性：无供应链/库存数据 → 待企业数据验证
    if company_flags.get("has_inventory"):
        scores["供应链可行性"] = {
            "score": None,
            "status": "pending_company_data",
            "basis": "已有库存数据，供应链可行性将在结合供应链条件后计算",
        }
    else:
        scores["供应链可行性"] = {
            "score": None,
            "status": "pending_company_data",
            "basis": "待企业数据验证：缺少供应链/库存数据",
        }
    return scores


def _n8_method() -> str:
    """从执行日志读取最近一次 N8 使用方法（真实记录）。"""
    for log in db.list_execution_logs(limit=200):
        if log.get("node_id") == "N8":
            try:
                detail = json.loads(log.get("detail") or "{}")
                if detail.get("method"):
                    return str(detail["method"])
            except Exception:
                pass
            if log.get("message"):
                return str(log.get("message"))
    return "rule_based_fallback"


def get_opportunity_cards(project_id: Optional[int] = None) -> dict:
    """机会池卡片视图（V2）：机会名称/类型/目标消费者/核心需求/证据数量/关联SKU/建议方向/六维评分（部分可计算，缺失维度显示待验证）+ 可解释推理字段。只读当前项目。"""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    cards = []
    method = _n8_method()
    market_stats = _load_market_stats(pid)
    company_flags = _company_data_flags(pid)
    six_dim_scores = _compute_six_dim_scores(market_stats, company_flags)
    sources = _opportunity_sources(pid, market_stats=market_stats)
    quarantined = []
    for raw in db.list_opportunities(project_id=pid):
        if raw.get("status") not in {"open", "pending_review", "quarantined"}:
            continue
        o = _safe_opportunity(raw, sources)
        if o["semantic_review"]["status"] == "quarantined":
            quarantined.append(o)
            continue
        evidence = o.get("evidence", []) or []
        title = o.get("title", "")
        source_dimensions = o.get("source_dimensions", []) or []
        skus = _extract_skus(title, evidence)
        structured = o.get("structured", {}) or {}
        opp_type = o.get("opportunity_type", "") or ""
        # 证据链：为每条证据补充来源/采集时间/可信等级（按数据集类型映射）
        evidence_chain = []
        review_ids = []
        for ev in evidence:
            ev_type = str(ev.get("type", ""))
            meta = {}
            if "市场" in ev_type or ev.get("market_fact_id") or ev.get("market_estimated"):
                meta = {
                    "source": f"市场数据（{market_stats.get('data_source') if market_stats else ''}）" if market_stats and market_stats.get("available") else "市场数据",
                    "collect_time": "—",
                    "trusted_level": "市场估算（external）",
                }
            elif "成本" in ev_type:
                meta = _dataset_meta_by_type("cost", pid)
            elif "库存" in ev_type or "存货" in ev_type:
                meta = _dataset_meta_by_type("inventory", pid)
            elif "评价" in ev_type or "消费者" in ev_type or ev.get("review_id"):
                meta = _dataset_meta_by_type("reviews", pid)
            else:
                meta = _dataset_meta_by_type("sales", pid)
            if ev.get("review_id"):
                review_ids.append(str(ev["review_id"]))
            evidence_chain.append({
                "type": ev_type,
                "detail": ev.get("detail", ""),
                "confidence": ev.get("confidence", ""),
                "source": ev.get("source", meta.get("source", "企业上传数据")),
                "collect_time": meta.get("collect_time", "未填写"),
                "trusted_level": meta.get("trusted_level", "待验证"),
                "method": method,
                "layer": ev.get("layer", "FACT" if ev_type in ("消费者评价原文", "真实经营数据", "真实成本数据", "市场数据FACT") else "INFERENCE"),
                "review_id": ev.get("review_id", ""),
                "text": ev.get("text", ev.get("detail", "")),
                "fact_scope": ev.get("fact_scope"),
                "market_estimated": ev.get("market_estimated", False),
                "market_fact_id": ev.get("market_fact_id", ""),
            })
        cards.append({
            "id": o.get("id"),
            "title": title,
            "description": o.get("description", ""),
            "opportunity_type": opp_type,
            "target_consumers": o.get("target_consumers", ""),
            "price_range": o.get("price_range", ""),
            "source_dimensions": source_dimensions,
            "core_need": structured.get("consumer_problem") or o.get("description", "待验证"),
            "classification": "HYPOTHESIS", "semantic_review": o["semantic_review"],
            "field_scopes": o["field_scopes"],
            "source_validation_audit": o["source_validation_audit"],
            "evidence_count": len(evidence),
            "related_skus": skus,
            "status": o.get("status"),
            "created_at": o.get("created_at"),
            "six_dim_scores": six_dim_scores,
            "evidence_chain": evidence_chain,
            "review_ids": sorted(set(review_ids)),
            "market_estimated": any(ev.get("market_estimated") for ev in evidence),
            # V2 可解释推理字段
            "structured": {
                "consumer_problem": structured.get("consumer_problem", ""),
                "unmet_need": structured.get("unmet_need", ""),
                "target_consumer": structured.get("target_consumer", ""),
                "use_scenario": structured.get("use_scenario", ""),
                "product_concept": structured.get("product_concept", ""),
                "design_direction": structured.get("design_direction", ""),
                "price_hypothesis": structured.get("price_hypothesis", "待验证"),
                "confidence": structured.get("confidence"),
                "confidence_basis": structured.get("confidence_basis", ""),
                "assumptions": structured.get("assumptions", []) or [],
                "validation_needed": structured.get("validation_needed", ""),
                "info_layers": structured.get("info_layers", {"facts": [], "inferences": [], "hypotheses": []}),
                "interpretation_audit": structured.get("interpretation_audit"),
            },
        })
    return {
        "opportunities": cards,
        "quarantined_opportunities": quarantined,
        "semantic_policy_version": OPPORTUNITY_REVIEW_POLICY,
        "six_dimensions": SIX_DIMENSIONS,
        "method": method,
        "data_sources": {
            "market": market_stats.get("available", False),
            "market_dataset": market_stats.get("dataset_name", ""),
            "company": {
                "has_sales": company_flags["has_sales"],
                "has_cost": company_flags["has_cost"],
                "has_inventory": company_flags["has_inventory"],
                "has_profile": company_flags["has_profile"],
            },
        },
    }
