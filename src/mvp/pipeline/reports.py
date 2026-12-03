"""Stage deliverables from the same immutable data used by analysis.

python-docx and openpyxl supply the file formats; native SVG supplies portable,
offline summary charts. Raw records remain in JSON/CSV/XLSX, never in a chart only.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import html
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any


REPORT_FORMAT_VERSION = "2026-11-18.1"
RAW_WORD_CACHE_VERSION = "single_verified_source_set_v1"


LABELS = {
    "logic_version": "分析逻辑版本", "analysis_provider": "分析方法身份",
    "selection_policy": "研究候选确认规则", "signal_validation": "三源关系验证状态",
    "empirical_weights": "已校准预测权重", "predictive_backtest_completed": "项目三源预测回测已完成",
    "source_status": "来源证据状态", "gates": "业务门槛状态", "sales_strata": "销量分层与可比口径",
    "price_strata": "观察价格分层", "observation_date": "价格观察日期",
    "observed_at_start": "当日最早采集时间", "observed_at_end": "当日最晚采集时间",
    "native_product_ids": "商品原生编号", "product_references": "商品及证据引用",
    "social_evidence": "社媒观察证据", "survey_evidence": "问卷适用证据",
    "comment_coverage_by_platform": "各平台评论采样覆盖",
    "reviewed_parent_content_count": "审核通过父内容数", "parents_with_comments_count": "实际有评论父内容数",
    "comments_per_parent_median": "每父内容评论数中位数", "unbound_comment_count": "无法关联父内容的评论数",
    "source_statuses": "相关来源状态摘要",
    "unbinned_price_observations": "未进入人民币价格箱的原观察",
    "price_distribution_scope": "人民币价格分布纳入范围", "sales_observations": "销量原始观察 不作跨记录比较",
    "sales_comparison_status": "销量比较状态", "product_evidence_audit": "商品去重及冲突审计",
    "pain_method_version": "痛点统计方法", "price_scoring_status": "价格评分状态",
    "content_count": "含该痛点的不同父内容数", "content_denominator": "合格父内容分母",
    "comment_denominator": "合格评论分母", "frequency_by_content_percent": "观察内容提及比例 %",
    "severity_median_interval": "严重度上下中位等级", "source_replication": "来源复现状态",
    "comment_scope_audit": "评论范围纳入审计", "eligible_evidence_ids": "纳入统计的评论证据编号",
    "industrial_wave1": "第一波工业流程对照", "industrial_wave2": "第二波工业流程对照",
    "requirement_matrix": "需求设计与验证矩阵", "source_register": "方法与标准来源台账", "risk_register": "风险与验证登记",
    "requirement_id": "需求编号", "proposed_technical_requirement": "拟定可测要求", "process_options": "候选工艺方案",
    "need": "用户需求", "demand_kind": "需求依据性质", "input_basis": "输入依据", "technical_requirement": "拟定技术要求",
    "measurable_characteristic": "可测量特性", "target_value": "目标值待验证", "engineering_status": "工程建议状态",
    "evidence_quotes": "原文证据摘录", "product_categories": "关联产品形态", "method_version": "方法版本", "rejected_inputs": "未纳入输入及原因",
    "verification_status": "验证状态", "validation_method": "验证方法", "source_ids": "方法来源编号", "risks": "待验证风险",
    "selection_decision": "选品决策记录", "actor": "决策执行者", "authorization": "用户授权依据", "time": "决策时间",
    "selection_mode": "选品方式", "selection_authorization": "本次代理选品授权", "execution_context": "本次执行授权与衔接说明", "input_snapshot_id": "输入快照编号", "provider_not_connected": "评分模块尚未接入",
    "premium_semantics": "溢价意愿口径", "age_mapping_basis": "年龄编码依据",
    "pain_points": "问卷反馈问题", "purchase_factors": "购买决策因素", "warnings": "数据解释提示",
    "path": "原始文件路径", "sha256": "原始文件校验值",
    "feedback_policy": "反馈分析口径", "collect_ecommerce_reviews": "采集并分析电商评价", "retain_product_prices": "保留商品价格", "analyze_expectations": "分析社交消费者期望",
    "consumer_expectations": "消费者期望", "dimension": "期望维度", "desired_outcome": "希望产品做到什么", "kind": "证据性质", "evidence_quote": "对应评论原文摘录",
    "audit_summary": "期望语义复核汇总", "audit_rows": "提取候选复核明细", "audit_decision": "复核决定", "audit_reason": "复核依据", "accepted_count": "复核确认条目数", "excluded_count": "未确认为期望条目数", "policy": "复核规则版本",
    "consumer_expectation_candidates": "初始提取的期望候选", "consumer_expectation_audit": "消费者期望复核记录", "consumer_expectation_audit_status": "消费者期望复核状态", "confirmed_consumer_expectation_count": "复核确认期望条目数", "rank": "潜力名次",
    "input_count": "输入记录数", "retained_count": "保留记录数", "removed_count": "排除记录数", "unresolved_count": "未完成待判数", "duplicate_count": "重复记录数", "semantic_completed_count": "AI已完成记录数", "semantic_pending_count": "AI待处理记录数", "truncated_input_count": "输入截断记录数", "semantic_status": "AI语义处理状态", "llm_configured": "模型已配置", "keep": "是否保留", "errors": "未解决错误", "ranking": "维度排名", "scoring_version": "评分规则版本", "score_status": "评分规则性质", "minimum_coverage": "最低指标覆盖率", "schema_version": "数据格式版本", "originals_preserved": "原文已保留",
    "requested_comment_target": "本平台评论目标数", "actual_comment_count": "实际纳入评论数", "target_shortfall_count": "评论目标缺口数", "eligible_parent_count": "审核通过父内容数", "attempted_parent_count": "已采父内容数", "parents_with_comments_count": "实际有评论父内容数", "oversampled_comments_discarded": "超额返回后丢弃数", "target_enforced": "是否执行平台评论上限",
    "explicit_comment_count": "直接表达的反馈数", "inferred_comment_count": "由痛点推断的反馈数", "retained_social_comment_count": "保留的社交反馈数", "comments_with_expectations": "含期望的反馈数", "expectation_count": "期望条目数", "share_of_retained_social_comments": "占保留社交反馈比例", "feasibility_status": "实现可行性状态", "product_category": "关联产品形态",
    "scope": "已确认的研究范围", "review_boundary": "内容纳入与排除规则", "description": "纳入范围说明",
    "geography": "覆盖地域", "exclusions": "排除项", "profile": "范围规则类型",
    "original_request": "最初输入", "confirmed_by": "确认人", "confirmed_at": "确认时间",
    "requires_heritage_evidence": "必须具有文物或博物馆关联证据", "evidence_rule": "原文证据要求",
    "research_questions": "研究问题", "excluded_claims": "本次不能得出的结论", "llm_status": "AI处理状态",
    "selection_requires_confirmation": "第一波后必须人工选品", "version": "规则版本",
    "candidate_labels_original": "AI原始候选描述", "taxonomy_version": "产品形态分类版本",
    "product_form_discovery": "采集样本的产品形态发现", "observed_categories": "原文可观察产品形态", "suggested_categories": "新增待验证产品形态",
    "records": "形态发现代表记录", "unique_count": "可归入单一形态记录数", "ambiguous_count": "存在多个形态记录数", "unclassified_count": "尚不能分类记录数",
    "form_record_counts": "各形态命中记录数", "unique_form_record_counts": "各形态单一匹配记录数",
    "assignments": "分类与原始标签对照", "unclassified_objects": "尚不能归入单一品类的对象数",
    "source_category": "来源原始分类", "analysis_category": "用于分析的产品形态",
    "matched_forms": "原文命中的产品形态", "scope_evidence": "范围关联原文", "scope_evidence_valid": "关联原文校验通过",
    "semantic_candidate_count": "需要AI清洗的评论数", "cache_reused_count": "复用已完成清洗的评论数",
    "scope_applicability": "问卷与当前细分范围的适用关系",
    "category": "品类", "hot_score": "热度分", "potential_score": "潜力分",
    "evidence_ids": "证据编号", "raw_metrics": "原始指标", "contributions": "权重贡献",
    "text": "评论原文", "cleaned_text": "清洗文本", "platform": "平台", "source_url": "来源链接",
    "collected_at": "采集时间", "synthetic": "模拟数据", "price": "商品价格 见币种",
    "sales": "销量原字段", "name": "名称", "reason": "原因", "status": "状态",
    "count": "数量", "share": "占比", "pain": "痛点", "keyword": "关键词",
    "score": "得分", "band": "价格区间", "label": "区间", "summary": "汇总",
    "evidence_id": "证据编号", "content_basis": "内容理解依据", "summary_origin": "视频总结来源",
    "video_caption_source_field": "发布文案原字段", "video_caption_source_url": "发布文案来源",
    "video_caption_scope": "发布文案覆盖范围",
    "video_content_disclaimer": "内容理解边界",
    "relevance_basis": "相关性审核实际依据", "relevance_reason_basis_conflict": "模型理由与实际依据称谓待复核",
    "source": "来源", "sample_size": "样本量", "age_distribution": "年龄分布",
    "occupation_distribution": "职业分布", "premium_distribution": "溢价意愿分布",
    "category_preferences": "品类偏好", "product_count": "商品数", "comment_count": "评论数",
    "video_count": "视频数", "kept": "保留数", "removed": "剔除数", "method": "方法",
    "low": "区间下限 元", "high": "区间上限 元", "value_proposition": "价值主张",
    "features": "待验证功能", "validation_plan": "验证计划", "requirements": "产品需求",
    "problem_statements": "用户问题", "proposed_requirement": "建议需求", "validation": "验证办法",
    "evidence_ids": "证据编号", "classification": "结论性质", "rationale": "推断依据",
    "next_gates": "后续验证关卡", "profitability": "盈利能力 待成本验证", "roi": "投资回报 待成本验证",
    "primary_observed_age": "问卷最集中年龄", "market_target_status": "目标人群适用边界",
    "linkage": "人群与售价的关系", "coverage": "证据覆盖率", "metrics": "指标明细",
    "frequency": "出现频率", "severity": "严重度", "cross_platform": "跨平台覆盖",
    "sales_signal": "销量信号", "sample_supply_gap": "样本供给空间", "social_signal": "社交热度信号",
    "survey_preference": "问卷偏好", "pain_opportunity": "痛点改进空间", "hot": "热度权重",
    "potential": "潜力权重", "social_attention": "社交关注度", "survey_interest": "问卷兴趣",
    "unmet_need": "未满足需求",
    "field": "字段", "value": "数值或说明", "code": "问卷代码", "denominator": "统计分母",
    "mapped": "已映射标签", "selected_product": "选定产品", "price_band_id": "价格区间编号",
    "currency": "币种", "type": "来源类型", "generator": "合成数据生成器",
    "llm_status": "模型调用状态", "selected": "选定产品", "semantic_comment_count": "纳入语义分析的评论数",
    "mixed_synthetic_inputs": "含真实与模拟混合输入", "result_scope": "结果适用范围",
    "usable_as_real_finding": "可作为真实研究发现", "price_statistics": "样本售价统计",
    "n": "样本数", "min": "最小值", "q25": "下四分位数", "median": "中位数",
    "q75": "上四分位数", "max": "最大值",
    "first_wave": "第一波选品", "second_wave": "第二波单品研究", "research_brief": "研究边界",
    "survey_context": "问卷来源与品类偏好", "validation": "后续验证事项", "prototype": "打样接口",
    "launch": "上市接口", "cost_and_roi": "成本与回报验证", "source_coverage": "采集覆盖与来源",
    "run_context": "研究任务信息", "run_id": "任务编号", "project_id": "项目编号",
    "generated_at": "生成时间", "mode": "数据模式", "existing": "历史真实资料", "backtest": "模拟回测",
    "normalization": "指标标准化方法", "sample_size": "问卷样本量",
    "hot_coverage": "热度证据覆盖率", "potential_coverage": "潜力证据覆盖率",
    "rank_ranges": "排名变化区间", "best": "最好名次", "worst": "最差名次",
    "appearances": "情景次数", "scenarios": "敏感性情景", "metric": "指标",
    "factor": "权重变化系数", "top_category": "第一名", "relative_change": "权重相对变化",
    "categories": "候选具体品", "keywords": "检索词", "required_channels": "调研渠道",
    "sources": "数据来源", "limitations": "数据限制", "sampling_limitations": "问卷抽样限制",
    "candidate_status": "候选品适用范围", "requires_confirmation": "分析提供方默认确认建议（实际执行以授权记录为准）", "note": "说明",
    "eligible_for_selection": "可作为第二波研究对象（不等于商业潜力通过）",
    "selection_limitation": "进入第二波研究对象的限制", "score_scope": "评分适用范围", "ranking_status": "排序性质",
    "price_binning": "价格带划分方法", "width": "价格带宽度 元", "sample_density_per_yuan": "采集样本密度 条/元",
    "sales_record_coverage": "销量记录覆盖率", "platform_count": "覆盖平台数", "eligible_for_recommendation": "可参与推荐",
}

DISPLAY_VALUES = {
    'disabled':'本次未启用', 'user_disabled':'用户未启用消费者问卷',
    'not_collected_by_choice':'本次选择不收集问卷', 'awaiting_responses':'等待回收真实答卷',
    'awaiting_scope':'等待确认研究范围', 'pending_matching_questionnaire':'等待匹配当前研究的问卷',
    'evidence_v2':'证据筛选新逻辑', 'evidence_v2.0':'证据筛选 v2.0',
    'evidence_candidate_review':'确认研究候选 未认定商业潜力',
    'descriptive_evidence_no_composite':'描述性证据 无商业综合排名',
    'unscored_research_candidate':'未评分的研究候选',
    'brief_order_not_commercial_rank':'按研究任务书排列 非商业排名',
    'not_scored_unvalidated_weights':'权重待验证 不计算综合分',
    'pending_linked_forward_outcomes':'缺少配对的后续结果 待验证',
    'observed_parent_content_ordinal_v2':'按不同父内容统计 采用序数严重度',
    'single_source_observation':'单平台观察 非跨平台验证',
    'multi_platform_observation_independence_unverified':'多平台观察 来源独立性未验证',
    'not_required':'本阶段无需模型选品',
    'source_order_not_sales_rank':'按来源列示 不按不可比销量排名',
    'llm_with_deterministic_dedup':'确定性去重与AI语义清洗', 'unique':'单一形态匹配', 'unclassified':'尚不能分类',
    'product_form_evidence_v1':'按原文记录产品形态证据',
    'fixed_script_v1':'固定脚本统计', 'user_questionnaire':'用户提供问卷',
    'delegated_agent':'用户授权代理选品', 'delegated':'本次授权代理选择', 'manual':'用户手动选择',
    'provider_not_connected':'评分模块尚未接入', 'not_verified':'尚未验证',
    'not_tested':'尚未进行实物试验', 'hypothesis_requires_validation':'工程方案假设 尚需验证',
    'confirmed_expectation':'确认有依据的期望', 'preference_only':'单纯偏好 不计为改进诉求',
    'insufficient_evidence':'原文证据不足', 'out_of_scope':'超出研究范围',
    'deepseek_extraction_exact_quotes_then_semantic_audit_and_script_aggregation':'DeepSeek逐条提取 原文核验 语义复核后按固定口径汇总',
    'exploratory_research_heuristic':'探索性研究规则 权重尚需结果校准',
    'explicit':'评论直接表达', 'inferred_from_pain':'由痛点推断 待验证', 'not_evaluated':'尚未验证制造与成本可行性',
    'deepseek_extraction_with_exact_source_quotes_then_script_aggregation':'DeepSeek逐条提取并核验原文 脚本按固定口径汇总',
    'confirmed':'已由用户确认', 'pending':'待处理', 'user':'用户', 'museum_heritage':'博物馆与文物衍生品',
    'custom':'用户自定研究范围', 'product_form_v1':'按产品形态归类，文化属性另行保留',
    'assigned':'已匹配', 'ambiguous_or_unclassified':'存在多个形态或证据不足，暂不分类',
    'broader_category_context_only':'仅作上位品类背景，不代表本细分领域总体',
    'video_caption':'视频发布文案', 'video_caption_text_only':'仅依据发布文案 未理解画面或语音',
    'title_only':'仅标题 弱相关性初筛', 'published_caption':'发布文案正文',
    'FACT_SAMPLE':'样本内观察事实','HYPOTHESIS':'待验证假设','INFERENCE':'基于证据的推断',
    'fixed_questionnaire_statistics':'问卷固定脚本统计','synthetic_backtest':'模拟回测',
    'evidence_to_requirements_baseline':'依据证据生成初步产品需求',
    'deterministic_metrics_plus_constrained_inference':'脚本计算指标与有证据约束的推断',
    'llm_constrained_product_definition':'模型在已有证据范围内生成产品定义',
    'llm_constrained_interpretation':'模型在已有区间和证据范围内解读',
    'not_requested':'本次未调用模型','CNY':'人民币',
    'completed':'已完成','ready':'可用','backtest':'模拟回测','existing':'历史真实资料','live':'在线采集',
    'one_weight_at_a_time':'逐项调整单个权重','llm_search_hypotheses':'模型生成待验证检索假设',
    'ecommerce':'电商平台','social_video':'社交视频平台','questionnaire':'消费者问卷',
    'Observed SKU density is a sampling proxy; a small sample cannot establish low market competition.':'样本商品密度只是抽样代理指标，小样本不能证实市场竞争少。',
    'Sales without a common reporting window cannot establish growth or comparable market share.':'销量统计周期未统一时，不能推断增长或可比的市场份额。',
    'Without costs and verified conversion, potential is screening priority, not profit or ROI.':'缺少成本和真实转化验证时，潜力仅用于筛选优先级，不能解释为利润或投资回报。',
    'Convenience questionnaire results are sample preferences, not population estimates.':'便利抽样问卷只能说明样本偏好，不能作为总体估计。',
    'Scores with different metric/platform coverage have limited comparability.':'指标或平台覆盖不同的评分，其可比性有限。',
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str, allow_nan=False)


def _text(value: Any, limit: int = 0) -> str:
    if value is None:
        text = "缺失"
    elif isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    elif isinstance(value, bool):
        text = "是" if value else "否"
    else:
        text = DISPLAY_VALUES.get(str(value),str(value))
    # XML 1.0 disallows these control characters.
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text[:limit] + ("…" if limit and len(text) > limit else "") if limit else text


def _atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _synthetic(value: Any) -> bool:
    if isinstance(value, dict):
        return value.get("synthetic") is True or value.get("mode") == "backtest" or any(_synthetic(v) for v in value.values())
    if isinstance(value, (tuple, list)):
        return any(_synthetic(v) for v in value)
    return False


def _records(rows: Any, payload: dict) -> list[dict]:
    if rows is not None:
        return [r if isinstance(r, dict) else {"value": r} for r in rows]
    for key in ("rows", "requirement_matrix", "requirements", "ranking", "pain_ranking", "products", "comments", "videos", "price_bands", "source_register", "sources"):
        if isinstance(payload.get(key), list) and payload[key]:
            return [r if isinstance(r, dict) else {"value": r} for r in payload[key]]
    return []


def _human_audit_view(view):
    audit_keys = {'numeric_claims', 'numeric_validation', 'numeric_reference', 'llm_validation_audit', 'prose_assertions_checked'}
    statuses, present = [], []
    def walk(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if key in audit_keys:
                    present.append(key)
                    if key == 'numeric_validation' and isinstance(item, dict):
                        statuses.append(item.get('status'))
                else:
                    result[key] = walk(item)
            return result
        return [walk(item) for item in value] if isinstance(value, list) else value
    result = walk(view)
    if present:
        state = '已通过' if statuses and all(s == 'passed' for s in statuses) else '请复核'
        result['numeric_validation_summary'] = state + '；完整审计见 JSON 附件。'
    return result


def _report_view(payload: dict) -> dict:
    """Flatten the planning envelope for readers without changing its snapshot.

    Engine planning embeds both waves; directly traversing that envelope repeats
    all evidence and hides the executive summary and all charts several levels
    down. The human view combines the already calculated results explicitly.
    """
    if not isinstance(payload.get('wave2'),dict):
        return _human_audit_view(payload)
    wave1 = payload.get('wave1') or {}
    wave2 = payload['wave2']
    survey = payload.get('survey') or {}
    concept = dict(payload.get('concept') or wave2.get('concept') or {})
    concept.pop('evidence_ids',None)
    if concept.get('rationale') == (wave2.get('recommended_band') or {}).get('rationale'):
        concept.pop('rationale',None)
    source_coverage = {}
    for key in ('sources_wave1','sources_wave2'):
        source = payload.get(key) or {}
        source_coverage['first_wave' if key.endswith('1') else 'second_wave'] = {
            **{k:v for k,v in source.items() if k in ('product_count','comment_count','video_count','limitations')},
            'sources':[{k:v for k,v in row.items() if k in ('platform','status','source_url','synthetic')} for row in source.get('sources',[])],
        }
    view = {**wave2, 'selected':payload.get('selected',wave2.get('selected')),
            'ranking':wave1.get('ranking',[]),
            'selection_policy':wave1.get('selection_policy'),
            'ranking_status':wave1.get('ranking_status'),
            'score_status':wave1.get('score_status'),
            'wave_method_versions':{'first_wave':wave1.get('logic_version'), 'second_wave':wave2.get('logic_version')},
            'weights':{'first_wave':wave1.get('weights',{}),'second_wave':wave2.get('weights',{})},
            'sensitivity':wave1.get('sensitivity'),
            'recommendation':wave1.get('recommendation'),
            'concept':concept,
            'source_coverage':source_coverage,
            'research_brief':{k:v for k,v in (payload.get('brief') or {}).items() if k in ('category','categories','required_channels','candidate_status','method')},
            'survey_context':{k:v for k,v in survey.items() if k in ('source','category','status','sample_size','synthetic','category_preferences','sampling_limitations')},
            'validation':payload.get('validation',{}),
            'run_context':{k:payload[k] for k in ('run_id','project_id','category','mode','generated_at') if k in payload}}
    for key in ('selection_decision', 'industrial_wave1', 'industrial_wave2', 'sampling_wave1', 'sampling_wave2', 'design_brief'):
        if isinstance(payload.get(key), dict):
            view[key] = payload[key]
    view['caveats'] = list(dict.fromkeys([str(v) for v in [*wave1.get('caveats',[]),*wave2.get('caveats',[])]]))
    # Validation schemas are useful for machine audit, but repeat several pages
    # of internal fields in the planning document. Keep them in the untouched
    # JSON snapshot and give readers one accurate status instead.
    audit_keys = {'numeric_claims','numeric_validation','numeric_reference',
                  'llm_validation_audit','prose_assertions_checked'}
    validation_statuses = []
    audit_present = False

    def human_value(value):
        nonlocal audit_present
        if isinstance(value,dict):
            result = {}
            for key,item in value.items():
                if key in audit_keys:
                    audit_present = True
                    if key == 'numeric_validation' and isinstance(item,dict):
                        validation_statuses.append(item.get('status'))
                    continue
                result[key] = human_value(item)
            return result
        if isinstance(value,list):
            return [human_value(item) for item in value]
        return value

    view = human_value(view)
    if audit_present:
        status = '已通过' if validation_statuses and all(value == 'passed' for value in validation_statuses) else '请复核'
        view['numeric_validation_summary'] = status + '；完整审计见 JSON 附件。'
    return view


def _design_handoff_html(brief: dict) -> str:
    """Render design inputs separately from observed results and real actions."""
    if not isinstance(brief, dict) or not brief:
        return ''
    esc = lambda value: html.escape(_text(value))
    direction = brief.get('direction') or {}
    output = '<section><h2>调研材料与美工流程衔接</h2>'
    output += '<p>先确定设计方向，再用调研证据核对、修订。预设方向不代表调研已证明最优；评审、厂家反馈和生产记录以实际执行为准。</p>'
    output += '<div class="scroll"><table><tr><th>文化 IP</th><th>商品形态</th><th>设计风格</th><th>方向来源</th></tr><tr>'
    for value in (direction.get('culture_ip'), direction.get('product'), direction.get('style'),
                  '用户预设设计方向' if direction.get('origin') == 'user_proposed' else direction.get('origin', '待确认')):
        output += '<td>' + esc(value) + '</td>'
    output += '</tr></table></div>'
    for title, key in (('调研输入材料', 'research_inputs'), ('设计决策与来源对照', 'evidence_mapping')):
        output += '<h3>' + title + '</h3>'
        rows = brief.get(key) or []
        output += _table_html(rows) if rows else '<p>尚无可用材料；不补写支持性结论。</p>'
    if brief.get('conflicts'):
        output += '<h3>需校准的差异与证据缺口</h3><pre>' + esc(_json(brief['conflicts'])) + '</pre>'
    for phase in brief.get('workflow', []):
        output += '<h3>' + esc(phase.get('title')) + '</h3><div class="scroll"><table><tr><th>节点</th><th>任务</th><th>当前状态</th><th>输入</th><th>应产出</th><th>下一步</th></tr>'
        for step in phase.get('steps', []):
            status = {'pending': '待执行', 'ready': '材料可用', 'awaiting_review': '待真实评审',
                      'awaiting_input': '待补充', 'completed': '已完成'}.get(step.get('status'), step.get('status'))
            output += '<tr>' + ''.join('<td>' + esc(value) + '</td>' for value in (
                step.get('id'), step.get('title'), status, step.get('input'), step.get('output'), step.get('action'))) + '</tr>'
        output += '</table></div>'
    output += '<h3>视觉方案生成要求</h3><pre>' + esc(brief.get('image_prompt')) + '</pre></section>'
    return output


def _csv_cell(value: Any) -> str:
    text = _text(value)
    # CSV/XLSX are read by humans. Do not execute an untrusted review as a formula.
    if text.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _columns(rows: list[dict]) -> list[str]:
    columns = []
    for row in rows:
        for key in row:
            if str(key) not in columns:
                columns.append(str(key))
    return columns


def _xlsx_cell(value: Any):
    if isinstance(value,(int,float,bool)) and (not isinstance(value,float) or math.isfinite(value)):
        return value
    return _csv_cell(value)[:32760]


def _number(row: dict, keys: tuple[str, ...], default: float = 0) -> float:
    for key in keys:
        try:
            value = float(row.get(key))
            if math.isfinite(value):
                return max(0, value)
        except (ValueError, TypeError):
            pass
    return default


def _known_metric(row: dict, key: str) -> bool:
    try:
        value = float(row[key])
        return (row.get(key) is not None and not isinstance(row[key], bool)
                and math.isfinite(value) and value >= 0 and ('score' not in key or value <= 100))
    except (ValueError, TypeError, KeyError):
        return False


def cloud_specs(payload: dict) -> list[dict]:
    """Public chart specification, consumed identically by PNG, HTML and Word."""
    specs = []
    if isinstance(payload.get("ranking"), list) and payload["ranking"]:
        if payload.get("selection_policy") == "evidence_candidate_review":
            counts = [{"category": row.get("category"), "product_count": (row.get("raw_metrics") or {}).get("product_count"),
                       "eligible_for_selection": row.get("eligible_for_selection")} for row in payload["ranking"]]
            specs.append({"title": "已采商品证据分布", "metric": "product_count", "rows": counts,
                          "ineligible_label": "缺少可研究商品证据",
                          "note": "商品数仅描述当前样本，不能证明销量高或竞争小；候选顺序与图形大小均不是潜力排名。"})
        else:
            for field, title in (("hot_score", "品类火爆程度"), ("potential_score", "品类潜力程度")):
                if any(field in row for row in payload["ranking"]):
                    specs.append({"title": title, "metric": field, "rows": payload["ranking"]})
        if all('dimension' in row and 'comment_count' in row for row in payload['ranking']):
            specs.append({"title": "消费者期望分布", "metric": "comment_count", "rows": payload['ranking'],
                          "note": "节点数值是含该类期望的反馈条数，维度可重叠，不代表消费者总体或独立用户人数。"})
    if isinstance(payload.get("pain_ranking"), list) and payload["pain_ranking"]:
        descriptive_pains = payload.get("pain_scoring_status") == "not_scored_unvalidated_weights" or all(
            row.get("ranking_status") == "descriptive_only_unvalidated_weights"
            for row in payload["pain_ranking"])
        if descriptive_pains:
            specs.append({"title": "用户痛点观察分布", "metric": "content_count", "rows": payload["pain_ranking"],
                          "note": "节点数值为观察到该痛点的合格父内容数（个）；同一父内容内的评论不重复计数，痛点可重叠。仅描述已纳入样本，不代表总体发生率、市场占比或独立用户人数；未计算综合分和潜力排名。"})
        else:
            specs.append({"title": "用户痛点分布", "metric": "score", "rows": payload["pain_ranking"]})
    bands = payload.get("price_bands")
    if isinstance(bands, list) and bands:
        count_metric = 'product_count' if any('product_count' in row for row in bands) else 'count'
        opportunity_metric = 'score' if any('score' in row for row in bands) else 'opportunity_score'
        specs.append({"title": "采集样本数最多价格带", "metric": count_metric, "rows": bands,
                      "note": "节点数值为采集商品记录数（条），不是市场商品总量或单位价格密度。"})
        recommended = payload.get('recommended_band') or {}
        if payload.get("price_scoring_status") != "not_scored_unvalidated_weights":
            specs.append({"title": "各价格区间机会评分", "metric": opportunity_metric, "rows": bands,
                          "note": "价格带评分反映采集样本的销量信号，不代表低竞争、市场规模或收益。",
                          "recommended_id": recommended.get('id'),
                          "recommended_bounds": (recommended.get('low'),recommended.get('high')),
                          "recommendation_label": 'AI优先验证' if str(recommended.get('method','')).startswith('llm') else '优先验证'})
    return specs


def _cloud_points(spec: dict) -> list[dict]:
    metric = spec["metric"]
    # Missing values stay in the source table; they are never rendered as zero.
    rows = sorted((r for r in spec['rows'] if _known_metric(r, metric)),
                  key=lambda r: float(r[metric]), reverse=True)[:16]
    values = [_number(r, (metric,)) for r in rows]
    maximum = max(values, default=1) or 1
    points = []
    for i, (row, value) in enumerate(zip(rows, values)):
        col, line = i % 4, i // 4
        radius = 14 + 24 * math.sqrt(value / maximum)
        label = next((_text(row[k]) for k in ("category", "dimension", "pain", "keyword", "label", "band", "name", "topic") if row.get(k)), f'{row["low"]} 至 {row["high"]} 元' if row.get('low') is not None and row.get('high') is not None else f"项目 {i+1}")
        recommended = bool(spec.get('recommended_id') and row.get('id') == spec['recommended_id']) or (spec.get('recommended_bounds') != (None,None) and spec.get('recommended_bounds') == (row.get('low'),row.get('high')))
        samples = row.get('raw_metrics') or {}
        sample_text = '；'.join(f'{title} n={float(samples[key]):g}' for key, title in
                               [('product_count', '商品'), ('comment_count', '评论')]
                               if _known_metric(samples, key))
        points.append({"x": 104 + col * 182, "y": 128 + line * 170, "radius": radius, "label": label, "value": value, "known": True,
                       "row": row, "recommended":recommended, 'eligible':row.get('eligible_for_selection') is not False,
                       'sample_text':sample_text})
    return points


def _cloud_notes(spec: dict) -> list[str]:
    metric = spec['metric']
    guide = ('圆大小=旧逻辑摘要分；非市场份额、成功概率或盈利。' if 'score' in metric
             else '圆大小=反馈条数；维度可重叠，非独立人数。' if metric == 'comment_count'
             else '圆大小=观察到该痛点的合格父内容数；非商品数或独立人数。' if metric == 'content_count'
             else '圆大小=采集商品记录数；非市场总量。')
    notes = [guide + '颜色仅区分节点；空心虚线=' + spec.get('ineligible_label', '未达推荐门槛') + '。']
    missing = [row for row in spec['rows'] if not _known_metric(row, metric)]
    if missing:
        names = [next((_text(row[k]) for k in ('category','dimension','pain','keyword','label','band','name','topic') if row.get(k)),
                      f'{row["low"]}至{row["high"]}元' if row.get('low') is not None and row.get('high') is not None else '未命名候选') for row in missing]
        notes.append(f'未绘制无有效数值的 {len(missing)} 个候选：' + '、'.join(names) + '。完整底表保留。')
    valid_count = len(spec['rows']) - len(missing)
    if valid_count > 16:
        table_description = '完整统计' if metric == 'content_count' else '完整排名'
        notes.append(f'图中展示数值最高的16个节点，共{valid_count}个有效节点；{table_description}见底表。')
    if spec.get('note'):
        notes.append(spec['note'])
    return notes


def _cloud_layout(spec: dict, points: list[dict]) -> tuple[int, int, list[str]]:
    note_y = 128 + max(0, math.ceil(len(points) / 4) - 1) * 170 + 120
    lines = [line for note in _cloud_notes(spec) for line in textwrap.wrap(note, width=64)]
    return max(290, note_y + 26 + len(lines) * 18), note_y, lines


def _cloud_svg(spec: dict) -> str:
    points = _cloud_points(spec)
    height, note_y, notes = _cloud_layout(spec, points)
    colors = ["#176b73", "#3165a2", "#705a9a", "#936325"]
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 760 {height}" role="img" aria-label="{html.escape(spec["title"], quote=True)}">', '<rect width="100%" height="100%" fill="#f5f8fb"/>']
    svg.append(f'<text x="24" y="30" font-family="Microsoft YaHei,Arial" font-size="19" fill="#14262f">{html.escape(spec["title"])}</text>')
    if spec.get('synthetic') is True:
        svg.append('<text x="736" y="30" text-anchor="end" font-family="Microsoft YaHei,Arial" font-size="11" fill="#935208">模拟回测 含合成样本</text>')
    svg.append('<text x="24" y="55" font-family="Microsoft YaHei,Arial" font-size="11" fill="#52636c">仅绘制有效数值；完整候选、数据来源和计算依据保留在底表。</text>')
    if not points:
        svg.append('<text x="380" y="130" text-anchor="middle" font-size="17" fill="#52636c">暂无合法数值指标，请查看完整底表与数据缺口。</text>')
    for i, p in enumerate(points):
        title = html.escape(_text(p["row"]), quote=True)
        color = colors[i % len(colors)]
        dash = '' if p['eligible'] else ' stroke-dasharray="5 4"'
        svg.append(f'<g><title>{title}</title><circle cx="{p["x"]}" cy="{p["y"]}" r="{p["radius"]:.2f}" fill="{color}" fill-opacity="{0.85 if p["eligible"] else 0}" stroke="{color}"{dash}/>')
        if p['recommended'] and p['eligible']:
            svg.append(f'<circle cx="{p["x"]}" cy="{p["y"]}" r="{p["radius"]+5:.2f}" fill="none" stroke="#A35C08" stroke-width="3"/>')
        visible = (f'{p["value"]:.0f}' if spec['metric'] in ('comment_count', 'content_count', 'product_count', 'count') else f'{p["value"]:.2f}') if p['known'] else '无有效分数'
        svg.append(f'<text x="{p["x"]}" y="{p["y"]+4}" text-anchor="middle" fill="{"#fff" if p["eligible"] else color}" font-size="13" font-family="Microsoft YaHei,Arial">{visible}</text>')
        svg.append(f'<text x="{p["x"]}" y="{p["y"]+p["radius"]+21:.2f}" text-anchor="middle" fill="#14262f" font-size="13" font-family="Microsoft YaHei,Arial">{html.escape(p["label"][:18])}</text>')
        if p['sample_text']:
            svg.append(f'<text x="{p["x"]}" y="{p["y"]+p["radius"]+39:.2f}" text-anchor="middle" fill="#52636c" font-size="11">{html.escape(p["sample_text"])}</text>')
        status = spec.get('ineligible_label', '未达推荐门槛') if not p['eligible'] else spec.get('recommendation_label','优先验证') if p['recommended'] else ''
        if status:
            svg.append(f'<text x="{p["x"]}" y="{p["y"]+p["radius"]+57:.2f}" text-anchor="middle" fill="#935208" font-size="11">{html.escape(status)}</text>')
        svg.append('</g>')
    for i, line in enumerate(notes):
        svg.append(f'<text x="24" y="{note_y+i*18}" font-size="11" font-family="Microsoft YaHei,Arial" fill="#52636c">{html.escape(line)}</text>')
    svg.append('</svg>')
    return "".join(svg)


def _cloud_png(spec: dict, path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont
    points = _cloud_points(spec)
    height, note_y, notes = _cloud_layout(spec, points)
    image = Image.new("RGB", (1520, height * 2), "#f5f8fb")
    draw = ImageDraw.Draw(image)
    font_path = next((str(p) for p in (Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/simhei.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")) if p.exists()), None)
    font = ImageFont.truetype(font_path, 26) if font_path else ImageFont.load_default()
    heading = ImageFont.truetype(font_path, 36) if font_path else font
    small = ImageFont.truetype(font_path, 22) if font_path else font
    draw.text((48, 26), spec["title"], fill="#14262f", font=heading)
    if spec.get('synthetic') is True:
        draw.text((1472, 40), '模拟回测 含合成样本', fill='#935208', font=small, anchor='rt')
    draw.text((48,90),'仅绘制有效数值；完整候选、数据来源和计算依据保留在底表。',fill='#52636c',font=small)
    if not points:
        draw.text((760,260),'暂无合法数值指标，请查看完整底表与数据缺口。',fill='#52636c',font=font,anchor='mm')
    colors = ["#176b73", "#3165a2", "#705a9a", "#936325"]
    for i, p in enumerate(points):
        x, y, r = p["x"]*2, p["y"]*2, p["radius"]*2
        if p['eligible']:
            draw.ellipse((x-r, y-r, x+r, y+r), fill=colors[i%4], outline=colors[i%4], width=2)
        else:
            for angle in range(0,360,20):
                draw.arc((x-r,y-r,x+r,y+r),angle,angle+12,fill=colors[i%4],width=3)
        if p['recommended'] and p['eligible']:
            draw.ellipse((x-r-10,y-r-10,x+r+10,y+r+10),outline='#A35C08',width=5)
        visible = (f'{p["value"]:.0f}' if spec['metric'] in ('comment_count', 'content_count', 'product_count', 'count') else f'{p["value"]:.2f}') if p['known'] else '无有效分数'
        draw.text((x, y), visible, font=font, fill="white" if p['eligible'] else colors[i%4], anchor="mm")
        draw.text((x, y+r+25), p["label"][:15], font=font, fill="#14262f", anchor="mt")
        if p['sample_text']:
            draw.text((x,y+r+62),p['sample_text'],font=small,fill='#52636c',anchor='mt')
        status = spec.get('ineligible_label', '未达推荐门槛') if not p['eligible'] else spec.get('recommendation_label','优先验证') if p['recommended'] else ''
        if status:
            draw.text((x,y+r+98),status,font=small,fill='#935208',anchor='mt')
    for i,line in enumerate(notes):
        draw.text((48,(note_y+i*18-11)*2),line,fill='#52636c',font=small)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    _atomic(path, stream.getvalue())


def _table_html(rows: list[dict], limit: int = 0) -> str:
    if not rows:
        return '<p>本阶段没有明细记录。</p>'
    columns = _columns(rows)
    h = '<div class="scroll"><table><thead><tr>' + ''.join(f'<th>{html.escape(LABELS.get(k,k))}</th>' for k in columns) + '</tr></thead><tbody>'
    for row in rows[:limit] if limit else rows:
        h += '<tr>' + ''.join(f'<td>{html.escape(_text(row.get(k)))}</td>' for k in columns) + '</tr>'
    return h + '</tbody></table></div>'


def _doc_table(document, rows: list[dict], keys: list[str], limit: int = 20) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor
    if not rows or not keys:
        return
    table = document.add_table(rows=1, cols=len(keys))
    table.autofit = False
    for i, key in enumerate(keys):
        table.rows[0].cells[i].text = LABELS.get(key, key)
    for row in rows[:limit]:
        cells = table.add_row().cells
        for i, key in enumerate(keys):
            cell_value = row.get(key)
            if key in ('share', 'coverage', 'hot_coverage', 'potential_coverage', 'share_of_retained_social_comments') and isinstance(cell_value, (int, float)):
                cell_value = f'{cell_value:.1%}'
            if key == 'evidence_ids' and isinstance(cell_value,list):
                cell_value = f'共 {len(cell_value)} 条 详见附件证据关系'
            cells[i].text = _text(cell_value, 1600 if key=='value' else 250)
    for ri, row in enumerate(table.rows):
        for cell in row.cells:
            props = cell._tc.get_or_add_tcPr()
            shade = OxmlElement('w:shd')
            shade.set(qn('w:fill'), '173C4B' if ri == 0 else ('F0F5F7' if ri % 2 == 0 else 'FFFFFF'))
            props.append(shade)
            borders = OxmlElement('w:tcBorders')
            for edge in ('top', 'left', 'bottom', 'right'):
                border = OxmlElement('w:'+edge)
                for k,v in (('val','single'),('sz','4'),('color','D9D9D9')):
                    border.set(qn('w:'+k),v)
                borders.append(border)
            props.append(borders)
            margin = OxmlElement('w:tcMar')
            for edge in ('top','left','bottom','right'):
                m = OxmlElement('w:'+edge); m.set(qn('w:w'),'90'); m.set(qn('w:type'),'dxa'); margin.append(m)
            props.append(margin)
            for p in cell.paragraphs:
                p.paragraph_format.space_after = Pt(3)
                if ri == 0:
                    p.paragraph_format.keep_with_next = True
                for run in p.runs:
                    run.font.size = Pt(9)
                    run.font.color.rgb = RGBColor.from_string('FFFFFF' if ri == 0 else '14262F')
        if ri == 0:
            repeat = OxmlElement('w:tblHeader'); row._tr.get_or_add_trPr().append(repeat)
        prevent = OxmlElement('w:cantSplit'); row._tr.get_or_add_trPr().append(prevent)
    document.add_paragraph()


def _narrative(document, title: str, value: Any, depth: int = 1) -> None:
    if isinstance(value, (dict, list)) and not value:
        return
    document.add_heading(title, level=min(3,depth))
    if isinstance(value, dict):
        if title == '排名变化区间':
            _doc_table(document,[{'category':k,**v} for k,v in value.items() if isinstance(v,dict)],['category','best','worst','appearances'],limit=12)
            return
        scalar = [{'field':LABELS.get(k,k),'value':v} for k,v in value.items() if not isinstance(v,(dict,list))]
        prose = [item for item in scalar if isinstance(item['value'], str) and len(item['value']) > 180]
        scalar = [item for item in scalar if item not in prose]
        if len(scalar) >= 4:
            _doc_table(document,scalar,['field','value'],limit=20)
        else:
            for item in scalar:
                document.add_paragraph(f'{item["field"]}  {_text(item["value"])}')
        for item in prose:
            document.add_paragraph(item['field'] + '：' + _text(item['value']))
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                _narrative(document,LABELS.get(key,key),item,depth+1)
    elif isinstance(value, list):
        if title in ('证据编号','证据与逻辑'):
            document.add_paragraph(f'共 {len(value)} 条证据；代表编号：' + '；'.join(_text(v) for v in value[:8]) + ('。完整证据关系见 JSON 附件。' if len(value)>8 else '。'))
            return
        if title in ('候选具体品','检索词','调研渠道','用户问题') and all(not isinstance(item,(dict,list)) for item in value):
            document.add_paragraph('；'.join(_text(item) for item in value))
            return
        if value and all(isinstance(item,dict) for item in value):
            keys = _columns(value)
            priority = ['category','pain','name','low','high','price','product_count','count','score','hot_score','potential_score']
            if title == '需求设计与验证矩阵':
                priority = ['requirement_id', 'need', 'technical_requirement', 'validation_method', 'verification_status']
            if title == '提取候选复核明细':
                priority = ['audit_decision', 'audit_reason', 'evidence_quote', 'desired_outcome']
            short_keys = [k for k in priority if k in keys] + [k for k in keys if k not in priority and not any(isinstance(item.get(k),(dict,list)) for item in value)]
            _doc_table(document,value,short_keys[:5] or keys[:4],limit=12)
        else:
            for item in value[:20]:
                document.add_paragraph(_text(item, 1800))
        shown = 12 if value and all(isinstance(item, dict) for item in value) else 20
        if len(value) > shown:
            document.add_paragraph(f'此处列出前 {shown} 条，共 {len(value)} 条。完整内容见本阶段 JSON 附件。')
    else:
        document.add_paragraph(_text(value))


def seed_registered_raw_word_cache(artifacts, run_root):
    """Load verified registered volumes as candidates, never as approved sets.

    A fresh worker may reuse source-only Word files from an earlier process.
    The exact target set and complete volume plan are still checked by
    ``_raw_word_cache_valid`` immediately before any candidate is reused.
    """
    from .raw_evidence_word import DOCX_MEDIA_TYPE, FORMAT_VERSION

    root = Path(run_root).resolve()
    candidates, seen_paths = {}, set()
    for item in artifacts if isinstance(artifacts, list) else []:
        if (not isinstance(item, dict) or item.get("raw_evidence") is not True
                or item.get("word_content") != "raw_source_only"
                or item.get("media_type") != DOCX_MEDIA_TYPE
                or item.get("format_version") != FORMAT_VERSION
                or item.get("raw_word_cache_version") != RAW_WORD_CACHE_VERSION
                or not isinstance(item.get("raw_set_fingerprint"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", item["raw_set_fingerprint"])
                or not isinstance(item.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                or not isinstance(item.get("path"), str) or not item["path"]):
            continue
        try:
            path = Path(item["path"]).resolve()
            if (not path.is_relative_to(root) or path in seen_paths or not path.is_file()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]):
                continue
        except (OSError, ValueError):
            continue
        candidates.setdefault(item["raw_set_fingerprint"], []).append(copy.deepcopy(item))
        seen_paths.add(path)
    return candidates


def _raw_word_cache_valid(artifacts, plans, fingerprint):
    """Reject obsolete, mixed-set, partial, duplicated or changed cached volumes."""
    from .raw_evidence_word import DOCX_MEDIA_TYPE, FORMAT_VERSION

    if not isinstance(artifacts, list) or len(artifacts) != len(plans):
        return False
    if any(not isinstance(a, dict) for a in artifacts):
        return False
    try:
        ordered = sorted(artifacts, key=lambda a: a.get("volume", 0))
        paths = set()
        for artifact, plan in zip(ordered, plans):
            expected = {"phase": plan["phase"], "record_type": plan["record_type"],
                        "record_count": len(plan["records"]),
                        "record_range": [plan["start_record"], plan["end_record"]],
                        "volume": plan["volume"], "volume_count": plan["volume_count"],
                        "raw_set_total_records": plan["total_records"],
                        "raw_set_fingerprint": fingerprint, "format_version": FORMAT_VERSION,
                        "raw_word_cache_version": RAW_WORD_CACHE_VERSION,
                        "word_content": "raw_source_only", "raw_evidence": True,
                        "media_type": DOCX_MEDIA_TYPE}
            if any(artifact.get(key) != value for key, value in expected.items()):
                return False
            path = Path(artifact["path"]).resolve()
            if (path in paths or not path.is_file()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != artifact.get("sha256")):
                return False
            paths.add(path)
    except (OSError, KeyError, TypeError, ValueError):
        return False
    return True


def _raw_word_exports(output, stage, title, payload, rows, context, cache=None):
    """Author complete data Word files without changing the analysis snapshot."""
    from .raw_evidence_word import FORMAT_VERSION, make_raw_evidence_documents, plan_raw_evidence_documents

    view = dict(payload)
    if context and context.get("sets"):
        view["_raw_evidence_sets"] = context["sets"]
    else:
        # Never promote analysis rows or aggregates to source material. A
        # stage without verified original inputs has no Word download.
        return []
    plans = plan_raw_evidence_documents(stage, view, rows)
    if not plans:
        return []
    # Cache by exact source set, never by score, stage title, or approximate
    # identity. Multiple stage buttons may download the same verified source
    # volume without manufacturing thousands of duplicate pages.
    sets = view.get("_raw_evidence_sets")
    if cache is not None and sets is not None:
        documents = []
        for index, item in enumerate(sets):
            source_identity = {key: value for key, value in item.items()
                               if key not in {"origin_stage", "wave", "data_scope"}}
            identity = {"cache_version": RAW_WORD_CACHE_VERSION, "word_format_version": FORMAT_VERSION,
                        "source_set": source_identity,
                        "synthetic": _synthetic(view) or _synthetic(item.get("records", [])),
                        "operation_input": item.get("data_scope") == "operation_input"}
            fingerprint = hashlib.sha256(_json(identity).encode("utf-8")).hexdigest()
            single = dict(view, _raw_evidence_sets=[item])
            plans = plan_raw_evidence_documents(stage, single)
            reused = cache.get(fingerprint)
            if reused and _raw_word_cache_valid(reused, plans, fingerprint):
                volumes = [dict(a, id=f"{stage}-raw-{index+1}-{j+1}", stage=str(stage),
                                reused_raw_word=True, raw_origin_stage=item.get("origin_stage", stage),
                                raw_wave=item.get("wave"), raw_data_scope=item.get("data_scope", "market_source"),
                                raw_evidence_sources=(context or {}).get("sources", []),
                                raw_dependencies=(context or {}).get("dependencies", []))
                           for j, a in enumerate(sorted(reused, key=lambda a: a["volume"]))]
            else:
                # Include set index to prevent same-stage subsets overwriting
                # one another while retaining the public stage metadata.
                origin_title = item.get("origin_stage", stage)
                volumes = _raw_word_exports(output, f"{stage}_source{index+1}", f"{title} 来源 {origin_title}",
                                            single, None, {**context, "sets": [item]})
                volumes = [dict(a, stage=str(stage), raw_set_fingerprint=fingerprint,
                                raw_word_cache_version=RAW_WORD_CACHE_VERSION,
                                raw_set_total_records=len(item["records"]),
                                raw_origin_stage=item.get("origin_stage", stage), raw_wave=item.get("wave"),
                                raw_data_scope=item.get("data_scope", "market_source"),
                                raw_dependencies=(context or {}).get("dependencies", [])) for a in volumes
                           if a.get("media_type", "").endswith("document")]
                if not _raw_word_cache_valid(volumes, plans, fingerprint):
                    raise RuntimeError("原始数据Word分卷与单一来源集合不一致，拒绝登记或复用")
                cache[fingerprint] = [dict(a) for a in volumes]
            documents.extend(volumes)
        return documents
    # Direct report callers can reuse an output directory. Never re-author a
    # source volume over a file that a previous stage may still reference.
    # Normal engine reports already have a unique snapshot directory; this
    # fallback retains filenames and metadata for legacy/direct callers.
    slug = re.sub(r'[^\w\-]+', '_', str(stage), flags=re.UNICODE).strip('._')[:70] or 'stage'
    names = [f"{slug}_原始明细_{p['phase']}_{p['record_type']}_组{p['set_index']:02d}_卷{p['volume']:03d}.docx"
             for p in plans]
    names.append(f"{slug}_原始明细索引.md")
    if any((output / name).exists() for name in names):
        output = Path(tempfile.mkdtemp(prefix=f"{slug}_raw_", dir=output))
    author_python = os.environ.get("MVP_DOCUMENT_PYTHON")
    if not author_python:
        generated = make_raw_evidence_documents(output, stage, title, view, rows)
    else:
        # The task authoring runtime can be independent of the application
        # runtime. Only this pure renderer runs there; it never opens a DB.
        request = {"output_dir": str(output), "stage": stage, "title": title, "payload": view, "rows": rows}
        fd, request_path = tempfile.mkstemp(prefix="raw-word-", suffix=".json", dir=output)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(request, stream, ensure_ascii=False, allow_nan=False)
            code = ("import json,sys; from pathlib import Path; "
                    "sys.path.insert(0,sys.argv[2]); "
                    "from mvp.pipeline.raw_evidence_word import make_raw_evidence_documents; "
                    "r=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')); "
                    "print(json.dumps(make_raw_evidence_documents(**r),ensure_ascii=False))")
            result = subprocess.run([author_python, "-X", "utf8", "-c", code, request_path,
                                     str(Path(__file__).resolve().parents[2])],
                                    capture_output=True, text=True, encoding="utf-8", timeout=600)
            if result.returncode:
                raise RuntimeError("完整原始数据Word生成失败；原登记产物保持不变")
            generated = json.loads(result.stdout)
        finally:
            if os.path.exists(request_path):
                os.unlink(request_path)
    for item in generated:
        item["raw_evidence_sources"] = (context or {}).get("sources", [])
    return generated


def generate_report(output_dir, stage, title, payload, rows=None, *, execution_context=None,
                    raw_evidence_context=None, raw_word_cache=None) -> list[dict]:
    """Produce HTML results and source-only Word evidence.

    Files have stable names within a caller-owned output directory. Pipeline
    callers allocate immutable snapshot directories; raw Word regeneration
    preserves existing source volumes. The manifest records content hashes.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r'[^\w\-]+', '_', str(stage), flags=re.UNICODE).strip('._')[:70] or 'stage'
    payload = payload if isinstance(payload, dict) else {'value': payload}
    original_payload = payload
    payload = _report_view(payload)
    if execution_context:
        payload = {**payload, 'execution_context': execution_context}
    records = _records(rows, payload)
    synthetic = _synthetic(original_payload) or _synthetic(payload) or _synthetic(records)
    metadata = {'stage': str(stage), 'title': str(title), 'synthetic': synthetic, 'schema_version': '1.0', 'payload': original_payload, 'rows': records}
    if execution_context:
        metadata['execution_context'] = execution_context
    metadata['report_format_version'] = REPORT_FORMAT_VERSION
    metadata['presentation_contract'] = {'results': 'html', 'word': 'raw_source_only'}
    if raw_evidence_context is not None:
        metadata['raw_evidence_context'] = {key: raw_evidence_context.get(key) for key in
            ('availability', 'input_scope', 'dependencies', 'missing_dependencies', 'counts', 'sources')}
    artifacts = []

    def artifact(path: Path, media_type: str) -> None:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        artifacts.append({'id': f'{slug}-{path.suffix[1:]}-{len(artifacts)}', 'name': path.name, 'path': str(path), 'media_type': media_type, 'sha256': digest, 'stage': str(stage), 'title': str(title), 'synthetic': synthetic})

    path = output / f'{slug}_完整数据.json'
    _atomic(path, _json(metadata).encode('utf-8'))
    artifact(path,'application/json')
    columns = _columns(records)
    if records:
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows([_csv_cell(row.get(k)) for k in columns] for row in records)
        path = output / f'{slug}_全部明细.csv'
        _atomic(path, stream.getvalue().encode('utf-8-sig'))
        artifact(path,'text/csv')
        workbook = Workbook()
        human_comment_export = (stage in {'cleaning_wave1', 'cleaning'}
                                and any(row.get('platform') and ('original_text' in row or 'text' in row)
                                        for row in records))
        if human_comment_export:
            xlsx_columns = ['平台', '视频/帖子', '来源链接', '评论时间', '评论原文', '评论层级', '回复对象编号',
                            '评论编号', '父内容编号', '采集时间', '清洗状态', '处理理由', '主题', '痛点',
                            '消费者期望', '情绪', '证据编号']
            worksheet = workbook.active; worksheet.title = '评论明细'
            worksheet.append(xlsx_columns)
            for row in records:
                worksheet.append([_xlsx_cell(value) for value in (
                    row.get('platform'), row.get('parent_title'), row.get('source_url'), row.get('published_at'),
                    row.get('original_text_raw') or row.get('original_text') or row.get('text'),
                    row.get('comment_level', 1), row.get('parent_comment_id'),
                    row.get('native_comment_id') or row.get('original_id') or row.get('id'),
                    row.get('product_id'), row.get('collected_at'),
                    '待清洗' if row.get('analysis_method') == 'pending' else '保留' if row.get('keep') else '排除',
                    row.get('reason'), row.get('themes', []), row.get('pain_points', []),
                    row.get('consumer_expectations', []), row.get('sentiment'), row.get('evidence_id'))])
        else:
            worksheet = workbook.active; worksheet.title = '全部明细'
            worksheet.append(columns)
            for row in records:
                worksheet.append([_xlsx_cell(row.get(k)) for k in columns])
        worksheet.freeze_panes = 'A2'; worksheet.auto_filter.ref = worksheet.dimensions
        for cell in worksheet[1]:
            cell.font = Font(bold=True,color='FFFFFF'); cell.fill = PatternFill('solid',fgColor='173C4B')
        widths = ([14, 36, 48, 22, 64, 12, 24, 24, 24, 22, 14, 36, 26, 34, 34, 16, 24]
                  if human_comment_export else [45 if key in ('text','cleaned_text','source_url') else 22 for key in columns])
        for i, key in enumerate(xlsx_columns if human_comment_export else columns, 1):
            from openpyxl.utils import get_column_letter
            worksheet.column_dimensions[get_column_letter(i)].width = widths[i - 1]
        for row in worksheet:
            for cell in row:
                cell.alignment = Alignment(vertical='top',wrap_text=True)
        stream_bytes = io.BytesIO(); workbook.save(stream_bytes)
        path = output / f'{slug}_全部明细.xlsx'
        _atomic(path,stream_bytes.getvalue()); artifact(path,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    chart_blocks = []
    chart_paths = []
    for i, spec in enumerate(cloud_specs(payload)):
        # Chart labels are presentation metadata; analysis rows/scores remain unchanged.
        spec = {**spec, 'synthetic': synthetic}
        chart_blocks.append(_cloud_svg(spec) + ('<p>' + html.escape(spec['note']) + '</p>' if spec.get('note') else ''))
        path = output / f'{slug}_星云_{i+1}.png'
        _cloud_png(spec,path); artifact(path,'image/png'); chart_paths.append((spec,path))

    # Offline human view. Payload is escaped text, never injected as active markup.
    html_content = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + html.escape(str(title)) + '</title><style>body{font:15px/1.65 system-ui,Microsoft YaHei;margin:32px auto;max-width:1120px;padding:0 20px;color:#14262f}h1{font-size:28px}h2{font-size:21px}svg{width:100%;max-width:760px}table{border-collapse:collapse;font-size:13px}td,th{padding:10px;border:1px solid #d9d9d9;min-width:90px;white-space:pre-wrap;overflow-wrap:anywhere}th{background:#173c4b;color:white;text-align:left}.scroll{overflow:auto}.notice{background:#fff2d3;padding:16px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6f8;padding:20px}</style><h1>' + html.escape(str(title)) + '</h1>'
    if synthetic:
        html_content += '<p class="notice"><strong>模拟回测</strong> 本文件含合成样本，仅验证流程，不代表真实市场结论。</p>'
    html_content += _design_handoff_html(payload.get('design_brief'))
    html_content += ('<p>星云图只汇总已计算指标。Excel 保存结构化原始数据，完整来源、权重和限制在本页保留；Word仅作为原始证据副本，所有分析结果在软件前端展示。</p>'
                     if chart_blocks else '<p>本阶段交付实际记录、处理结果与依据，不要求评分先完成。完整明细和结构化附件可独立复核。</p>')
    human_payload = ({key:value for key,value in payload.items() if key != 'numeric_validation_summary'}
                     if isinstance(original_payload.get('wave2'),dict) else original_payload)
    if payload.get('numeric_validation_summary'):
        html_content += '<p>数值与排名核验：' + html.escape(payload['numeric_validation_summary']) + '</p>'
    if execution_context:
        html_content += '<h2>本次执行授权与衔接说明</h2><pre>' + html.escape(_json(execution_context)) + '</pre>'
    if raw_evidence_context is not None:
        source_view = {key: raw_evidence_context.get(key) for key in
                       ('availability', 'input_scope', 'dependencies', 'missing_dependencies', 'counts', 'sources')}
        html_content += '<h2>原始输入范围 来源与依赖</h2><pre>' + html.escape(_json(source_view)) + '</pre>'
    html_content += ''.join(chart_blocks) + '<h2>完整明细</h2>' + _table_html(records) + '<h2>方法 来源 与完整结果</h2><pre>' + html.escape(_json(human_payload)) + '</pre></html>'
    path = output / f'{slug}_审阅图表.html'; _atomic(path,html_content.encode('utf-8')); artifact(path,'text/html')

    raw_documents = _raw_word_exports(output, stage, title, original_payload, rows, raw_evidence_context, raw_word_cache)
    # Analysis, rankings, charts and planning remain in HTML/structured data.
    # Missing source data must never trigger a narrative Word fallback.
    artifacts.extend(raw_documents)
    return artifacts
