"""AI-VOC 消费者洞察（产品化升级，N6 洞察增强展示）。

基于真实消费者评价数据输出企业视角的洞察看板：
- 核心需求 TOP5 / 核心痛点 TOP5（含频次、占比、原文证据）
- 消费场景 / 关注属性 / 情绪倾向 / 高频关键词 / 典型消费者原声
- 每个结论保留原始评论证据（可点击查看原文）
- 证据链：原始数据、数据来源、采集时间、分析方法、可信等级

方法纪律：
- 语义分类（需求/痛点/场景）：LLM 已配置时调用大模型（analyze_consumer），
  未配置时使用确定性规则聚合，method 明确标注 rule_based_fallback，绝不冒充 AI 分析；
- 统计增强（情绪、关键词、占比、原声）：一律确定性代码计算，基于真实文本。
"""

from __future__ import annotations

import json
import hashlib
import re
from collections import Counter
from typing import Optional

from mvp import db
from mvp.services import llm_client
from mvp.services.cleaning import _find_column, load_dataset_frame
from mvp.services.review_rules import (
    VERSION as EVIDENCE_VERSION, MATCH_VERSION, clean_value, evidence_record,
    fallback_sentiment, finite_number, rule_semantics, unique_rows, verified_representative_topic, review_text_column,
)
from mvp.services.consumer_analysis import (
    KEYWORD_DICT,
    PAIN_KEYWORDS,
    SCENARIO_WORDS,
    _clean_text,
    _extract_reviews,
    _split_tags,
    analyze_consumer,
    apply_pain_semantic_audit,
)

# 确定性情感词典（仅用于统计倾向，不生成事实）
POSITIVE_LEXICON = [
    "好吃", "好喝", "满意", "喜欢", "推荐", "回购", "方便", "健康", "新鲜",
    "精致", "放心", "香", "甜", "糯", "正宗", "划算", "值得", "不错",
    "点赞", "惊喜", "赞", "细腻", "纯正", "地道", "营养",
    "好看", "漂亮", "时尚", "舒服", "舒适", "百搭", "合身", "实用",
    "有质感", "大气", "惊喜", "精致", "显瘦", "耐穿", "喜欢这个设计",
]
NEGATIVE_LEXICON = [
    "贵", "差", "难吃", "失望", "退货", "破损", "发霉", "过期", "漏", "坏",
    "慢", "服务差", "客服差", "油腻", "太甜", "发酸", "结块", "不新鲜",
    "变质", "欺诈", "假", "坑", "投诉", "生虫", "异味",
    "偏小", "偏大", "色差", "掉色", "起球", "太满", "太紧", "褪色", "缩水",
    "瑕疵", "线头", "勒", "廉价", "刺眼", "闷", "失望", "难看",
]

# 痛点关键词与场景关键词：与 consumer_analysis 共用（通用消费语义）
PAIN_KEYWORDS = PAIN_KEYWORDS
SCENARIO_WORDS = SCENARIO_WORDS

# 情感倾向真实列的值 → 标准标签（企业标注，优先级高于词典）
SENTIMENT_LABEL_MAP = {
    "正向": "positive", "正面": "positive", "积极": "positive", "positive": "positive",
    "负向": "negative", "负面": "negative", "消极": "negative", "negative": "negative",
    "中性": "neutral", "中性需求": "neutral", "neutral": "neutral", "": "neutral",
}


def _load_reviews(dataset_id: int):
    """Load source rows with stable dataset/row identities and real provenance."""
    ds = db.get_dataset(dataset_id)
    if ds is None:
        raise ValueError(f"数据集不存在: id={dataset_id}")
    if ds.dataset_type != "reviews":
        raise ValueError("AI-VOC 消费者洞察需要 reviews（消费者评价）数据集")
    df = load_dataset_frame(dataset_id, normalize=True)
    columns = [str(c) for c in df.columns]
    by_name = {name.casefold(): name for name in columns}
    def exact(*names):
        return next((by_name[name.casefold()] for name in names if name.casefold() in by_name), None)
    content_col = review_text_column(columns)
    if content_col == "review_text" and df[content_col].notna().sum() > 0:
        sample = [clean_value(value) for value in df[content_col].head(30) if clean_value(value)]
        if sample and all(re.fullmatch(r"^[\u4e00-\u9fffA-Za-z0-9_-]*\d{3,}$", value) for value in sample):
            alternative = exact("评价内容", "评论内容", "评语", "comment", "content")
            if alternative and alternative != content_col:
                content_col = alternative
    if content_col is None:
        raise ValueError("评价数据缺少文本列（如：评价内容/评论）")
    score_col = exact("rating", "评分", "score", "星级")
    need_col = exact("需求或痛点标签", "需求标签", "痛点标签", "need_tag", "need")
    scene_col = exact("使用场景", "场景", "scene")
    sentiment_col = exact("情感倾向", "情感", "sentiment")
    id_col = exact("review_id", "评价编号", "评论编号", "id", "编号")
    platform_col = exact("platform", "平台", "来源平台", "评论平台", "电商平台", "社交媒体平台")
    source_col = exact("source", "数据来源", "来源")
    url_col = exact("source_url", "来源链接", "评论链接", "url", "链接")
    url_basis = "explicit_source_url_column" if url_col else None
    # Older uploaded normalizations could put a 评论链接 column into review_text.
    # Recover only when a separate exact body exists and every nonempty value
    # in that mis-mapped column is an actual http(s) URL; never invent a URL.
    if not url_col and content_col != "review_text" and "review_text" in columns:
        values = [clean_value(value) for value in df["review_text"] if clean_value(value)]
        if values and all(re.fullmatch(r"https?://\S+", value, re.I) for value in values):
            url_col, url_basis = "review_text", "legacy_mismapped_url_column"
    date_col = exact("review_date", "date", "评价日期", "评论日期", "评价时间", "日期", "时间")
    product_col = exact("product_name", "商品名称", "产品名称", "品名")
    platform_names = {"jd", "京东", "taobao", "淘宝", "tmall", "天猫", "douyin", "抖音", "bilibili", "哔哩哔哩", "b站", "xiaohongshu", "小红书", "amazon", "亚马逊", "pinduoduo", "拼多多"}
    rows = []
    for source_row, (_, raw) in enumerate(df.iterrows(), 2):
        raw_text = raw.get(content_col)
        original = str(raw_text) if clean_value(raw_text) else ""
        text = _clean_text(original)
        if not text:
            continue
        value = lambda column: clean_value(raw.get(column)) if column else ""
        raw_label = value(sentiment_col)
        label = SENTIMENT_LABEL_MAP.get(raw_label) if raw_label else None
        if label is None:
            label = _sentiment_of(text)
        source = value(source_col)
        platform = value(platform_col)
        if not platform and source.casefold() in platform_names:
            platform = source
        if platform.casefold() in {"unknown", "none", "null", "未标注", "未知", "来源未标注"}:
            platform = ""
        rows.append({"text": text, "original_text": original, "score": finite_number(raw.get(score_col)) if score_col else None,
                     "sentiment_label": label, "sentiment_raw": raw_label,
                     "need_tag": value(need_col), "scene": value(scene_col),
                     "review_id": value(id_col) or f"R{source_row-1}",
                     "evidence_id": f"dataset:{dataset_id}:row:{source_row}",
                     "dataset_id": dataset_id, "source_row": source_row,
                     "source_row_basis": "standardized_dataset_row_header_is_one", "file_name": ds.file_name,
                     "file_source": source or ds.source or "企业上传评价文件", "source_kind": "uploaded_review_file",
                     "platform": platform or None, "source_url": value(url_col) or None,
                     "source_url_basis": url_basis if value(url_col) else None,
                     "review_date": value(date_col) or None, "product_name": value(product_col) or None})
    return rows


def _sentiment_of(text: str, label: Optional[str] = None) -> str:
    """Enterprise labels first, then the shared phrase/negation fallback."""
    if label in ("positive", "negative", "neutral"):
        return label
    return fallback_sentiment(text, POSITIVE_LEXICON)


# 属性级情感（V2 规则基线）：确定性 aspect 聚合，基于真实文本，不伪造未出现属性
_ATTR_POOL = [
    ("版型", ["版型", "尺码", "宽松", "修身", "合身", "肩膀", "领口", "穿着", "紧", "偏小", "偏大"]),
    ("面料", ["面料", "材质", "布料", "质感"]),
    ("透气性", ["透气", "闷", "闷热", "出汗", "凉爽", "轻薄"]),
    ("做工", ["做工", "缝线", "线头", "变形", "起球", "掉色", "缩水"]),
    ("文化设计", ["文化", "纹样", "图案", "元素", "设计", "特色", "河南", "图腾"]),
    ("包装", ["包装", "礼盒", "袋子"]),
    ("颜色", ["颜色", "配色", "色差"]),
    ("价格", ["价格", "价位", "贵", "性价比", "活动", "优惠"]),
]


def _rule_attribute_sentiments(rows: list, limit: int = 12) -> list:
    """Aggregate whole-review tendency for attribute-matching unique rows."""
    rows, _ = unique_rows(rows)
    out = []
    for attr, kws in _ATTR_POOL:
        members = []
        pos = neg = 0
        for r in rows:
            t = (r.get("text") or "").lower()
            matched = [k for k in kws if k in t]
            if not matched:
                continue
            lab = r.get("sentiment_label")
            if lab == "positive":
                pos += 1
            elif lab == "negative":
                neg += 1
            members.append(evidence_record(r, [{"method": "observed_attribute_keyword",
                                                 "expression": "、".join(matched)}]))
        if not members:
            continue
        if pos > neg:
            sent = "positive"
        elif neg > pos:
            sent = "negative"
        else:
            sent = "neutral"
        out.append({
            "attribute": attr,
            "sentiment": sent,
            "count": len(members), "denominator": len(rows),
            "ratio": round(len(members) / len(rows), 6) if rows else None,
            "statistical_unit": "comment", "count_basis": "full_dataset_row_membership",
            "sentiment_basis": "whole_review_tendency_not_aspect_sentiment",
            "limitation": "命中该属性的评论整体情绪聚合，不是对该属性单独进行的情感判定。",
            "evidence": members[:5], "reviews": members,
            "evidence_ids": [row["evidence_id"] for row in members],
        })
    return out[:limit]


def _rule_semantics(rows) -> dict:
    return rule_semantics(rows, KEYWORD_DICT, SCENARIO_WORDS, _split_tags)


def _top_keywords(rows, limit=12) -> list:
    texts = [r["text"] for r in rows]
    counter = Counter()
    for t in texts:
        tl = t.lower()
        for cat, kws in KEYWORD_DICT.items():
            for k in kws:
                if k.lower() in tl:
                    counter[k] += 1
    return [{"keyword": k, "count": c} for k, c in counter.most_common(limit)]


def _sentiment_summary(rows) -> dict:
    """情绪占比：企业标注“情感倾向”列优先，未标注时回退情感词典。"""
    labeled = [r for r in rows if r.get("sentiment_raw", "") in SENTIMENT_LABEL_MAP and r.get("sentiment_raw")]
    if labeled:
        method = f"企业标注情感倾向列（{len(labeled)}/{len(rows)} 条已标注，确定性代码）"
    else:
        method = "规则情感词典统计（确定性代码）"
    counter = Counter(_sentiment_of(r["text"], r.get("sentiment_label")) for r in rows)
    n = max(len(rows), 1)
    return {
        "positive": round(counter["positive"] / n, 3),
        "neutral": round(counter["neutral"] / n, 3),
        "negative": round(counter["negative"] / n, 3),
        "counts": {"positive": counter["positive"], "neutral": counter["neutral"], "negative": counter["negative"]},
        "method": method,
    }


def _typical_quotes(rows, semantics, limit=8) -> list:
    """Full original records, selected by row identity rather than text prefix."""
    rows, _ = unique_rows(rows)
    lookup = {row["evidence_id"]: row for row in rows}
    quotes, seen = [], set()
    def add(row, reason):
        if row["evidence_id"] in seen:
            return
        seen.add(row["evidence_id"])
        record = evidence_record(row)
        record.update(quote=record["text"], quote_full_length=len(record["text"]), reason=reason,
                      sentiment=_sentiment_of(row["text"], row.get("sentiment_label")))
        quotes.append(record)
    for group, label, count in (("requirements", "category", 2), ("pain_points", "pain", 1)):
        for topic in semantics[group][:5]:
            for record in topic.get("reviews", [])[:count]:
                row = lookup.get(record["evidence_id"])
                if row:
                    reason = (f"「{topic[label]}」已做逐证据模型复核与语境检查；非人工真值；完整数据行"
                              if topic.get("review_status") == "model_reviewed_not_ground_truth" else
                              f"模型选作「{topic[label]}」主题代表摘录；主题关系待独立核验；完整数据行"
                              if topic.get("statistical_unit") == "verified_evidence"
                              else f"命中「{topic[label]}」主题规则线索；完整数据行")
                    add(row, reason)
    scored = [row for row in rows if finite_number(row.get("score")) is not None]
    if scored:
        add(max(scored, key=lambda row: row["score"]), "高分评价代表原声")
        add(min(scored, key=lambda row: row["score"]), "低分评价代表原声")
    return quotes[:limit]


def _assemble_voc(
    rows: list, dataset_id: int, configured: bool, semantic_method: str,
    llm_categories: Optional[list] = None, llm_pain: Optional[list] = None,
    llm_scenarios: Optional[list] = None, llm_attribute_sentiments: Optional[list] = None,
    log_execution: bool = True, analysis_context: Optional[dict] = None,
    model_input_coverage: Optional[dict] = None,
    analysis_metadata: Optional[dict] = None,
) -> dict:
    """Reconstruct auditable uploaded-review evidence, never model prevalence."""
    normalized = []
    for row in rows:
        item = dict(row)
        item["score"] = finite_number(item.get("score"))
        item["sentiment_label"] = _sentiment_of(item["text"], item.get("sentiment_label"))
        normalized.append(item)
    rows, identity_audit = unique_rows(normalized)
    semantics = _rule_semantics(rows)
    is_model = semantic_method.startswith("llm")
    metadata = analysis_metadata if isinstance(analysis_metadata, dict) else {}
    rejected = []
    saved_items = [item for items in (llm_categories, llm_pain, llm_scenarios, llm_attribute_sentiments)
                   for item in (items or []) if isinstance(item, dict)]
    coverage = dict(metadata.get("model_input_coverage") or model_input_coverage or next((item["analysis_coverage"] for item in saved_items
                                                if isinstance(item.get("analysis_coverage"), dict)), {}))
    if not coverage:
        coverage = {"status": "historical_input_scope_not_recorded" if is_model else "not_applicable_rule_full_rows",
                    "input_review_count": None if is_model else len(rows),
                    "input_review_limit_in_current_code": 150 if is_model else None}
    available_rows = rows
    recorded_ids = coverage.get("input_evidence_ids")
    if is_model and isinstance(recorded_ids, list):
        lookup = {row["evidence_id"]: row for row in rows}
        available_rows = [lookup[identity] for identity in recorded_ids if identity in lookup]
        current = [{"evidence_id": row["evidence_id"], "text": row["text"]} for row in available_rows]
        actual_hash = hashlib.sha256(json.dumps(current, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        matches = len(available_rows) == len(recorded_ids) and actual_hash == coverage.get("input_text_sha256")
        coverage["current_source_match_status"] = ("recorded_input_matches_current_rows" if matches else "recorded_input_missing_or_changed")
        if not matches:
            # A changed input cannot validate citations from the saved run.
            # Do not relabel an available current quote as verified old evidence.
            available_rows = []
    def verified(items, field, limit):
        output = []
        if not isinstance(items, list):
            rejected.append({"kind": field, "reason": "invalid_topic_list"})
            return output
        for item in items[:limit]:
            try:
                if coverage.get("current_source_match_status") == "recorded_input_missing_or_changed":
                    raise ValueError("recorded_model_input_missing_or_changed")
                output.append(verified_representative_topic(item, field, available_rows))
            except ValueError as error:
                rejected.append({"kind": field, "label": item.get(field) if isinstance(item, dict) else None,
                                 "reason": str(error)})
        return output
    if is_model:
        core_requirements = verified(llm_categories or [], "category", 5)
        audit = metadata.get("semantic_audit")
        audit = audit if isinstance(audit, dict) else {}
        proposed = audit.get("raw_pain_topics")
        proposed = proposed if isinstance(proposed, list) else llm_pain or []
        # A valid semantic record is still scoped to the exact recorded input.
        # Legacy caches without that scope may be displayed only as pending.
        current_audit = audit if coverage.get("current_source_match_status") == "recorded_input_matches_current_rows" else None
        reviewed = apply_pain_semantic_audit(verified(proposed, "pain", 5), available_rows, current_audit)
        core_pain_points = reviewed["pain_points"]
        if coverage.get("current_source_match_status") == "recorded_input_missing_or_changed":
            reviewed["semantic_review"].update(status="pending_review",
                source_validation_status="recorded_input_missing_or_changed",
                reason="来源已变化，保存的语义复核不能复用；未用当前原文替代旧证据。")
        scenarios_out = verified(llm_scenarios or [], "scenario", 8)
        attribute_sentiments = verified(llm_attribute_sentiments or [], "attribute", 12)
    else:
        core_requirements = semantics["requirements"][:5]
        core_pain_points = semantics["pain_points"][:5]
        scenarios_out = semantics["scenarios"][:8]
        attribute_sentiments = _rule_attribute_sentiments(rows)
        reviewed = {"pending_pain_points": semantics.get("pending_pain_points", []),
                    "feedback_signals": semantics.get("feedback_signals", []),
                    "semantic_review": semantics.get("semantic_review", {"status": "rule_observation_not_model_reviewed"})}
    attribute_focus = [{"attribute": item["category"], "count": item["count"], "ratio": item["ratio"],
                        "denominator": item["denominator"], "count_basis": item["count_basis"]}
                       for item in semantics["requirements"][:8]]
    ds = db.get_dataset(dataset_id)
    if ds is None:
        raise ValueError("评价数据集不存在")
    evidence_chain = {"source": ds.source or "企业上传消费者评价数据", "file_name": ds.file_name,
                      "dataset_id": dataset_id, "project_id": ds.project_id,
                      "collect_time": ds.collect_time or None, "record_count": len(rows),
                      "method": semantic_method, "trusted_level": ds.trusted_level or "待验证",
                      "analysis_time": None, "record_identity": "dataset_id_and_standardized_dataset_row",
                      "source_row_basis": "standardized_dataset_row_header_is_one",
                      "platform_policy": "retain_explicit_platform_never_infer_from_file_or_theme"}
    if log_execution:
        db.add_execution_log("N6", "AI-VOC消费者洞察", "success",
            f"VOC 洞察完成：{len(rows)}条评价，语义方法={semantic_method}",
            json.dumps({"method": semantic_method, "review_count": len(rows), "logic_version": EVIDENCE_VERSION}, ensure_ascii=False))
    unit = "verified_evidence" if is_model else "comment"
    provenance = {"statistic_reconstruction_version": EVIDENCE_VERSION,
                  "stored_analysis_outputs_overwritten": False,
                  "model_topic_validation": "pain_membership_model_review_and_local_context_guard_not_truth" if is_model else "rule_context_guard_not_model_review",
                  **(analysis_context or {})}
    source_status = ("source_input_changed_rejected" if coverage.get("current_source_match_status") == "recorded_input_missing_or_changed"
                     else "partial_rejected" if rejected else "passed_current_source_identity_checks")
    return {"dataset_id": dataset_id, "review_count": len(rows), "llm_configured": bool(configured),
            "logic_version": EVIDENCE_VERSION, "pain_method_version": MATCH_VERSION,
            "semantic_method": semantic_method, "statistical_unit": unit,
            "count_basis": "verified_representative_evidence_only" if is_model else "full_dataset_row_membership",
            "core_requirements": core_requirements, "core_pain_points": core_pain_points, "scenarios": scenarios_out,
            "pending_pain_points": reviewed["pending_pain_points"],
            "feedback_signals": reviewed["feedback_signals"], "semantic_review": reviewed["semantic_review"],
            "attribute_focus": attribute_focus, "attribute_sentiments": attribute_sentiments,
            "sentiment": _sentiment_summary(rows), "top_keywords": _top_keywords(rows),
            "typical_quotes": _typical_quotes(rows, {"requirements": core_requirements, "pain_points": core_pain_points}),
            "evidence_chain": evidence_chain, "identity_audit": identity_audit,
            "source_validation_audit": {"rejected_topics": rejected, "status": source_status,
                                        "semantic_validation": "pain_membership_reviewed_when_current_source_bound_audit_exists_other_topics_source_only"},
            "model_input_coverage": coverage, "method_provenance": provenance,
            "denominator_note": ("数量仅为唯一核实到原始行的模型代表证据数，代表摘录不是全量归类；不计算主题占比或分母。核心痛点另须通过当前来源绑定的逐证据模型复核与语境检查，仍非人工真值；未复核项单列待审。模型历史输入范围如未记录则保持未知。" if is_model else
                "分母为本次标准化数据集中有文本且身份无冲突的唯一数据行；表头计为第1行，该行号不保证等于原上传文件物理行。同一行在同一主题只计一次，不同数据行的相同文字分别保留。规则仅识别明确问题表达并处理局部否定，多标签可重叠；不代表独立消费者或市场发生率。")}


def build_voc(dataset_id: Optional[int] = None, force_llm: bool = False, project_id: Optional[int] = None) -> dict:
    """构建 AI-VOC 消费者洞察（真实数据 + 明确方法标注）。只读当前项目评价数据。"""
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    if dataset_id is None:
        d = project_svc.latest_dataset_of_type("reviews", pid)
        dataset_id = d["id"]
    else:
        project_svc.resolve_dataset(dataset_id, pid)
    rows = _load_reviews(dataset_id)
    if not rows:
        raise ValueError("评价数据为空或无可分析文本")

    configured = llm_client.check_configured()
    semantic_method = ""
    llm_categories = None  # LLM 模式下的需求分类（含 evidence）
    llm_pain = None
    llm_scenarios = None
    llm_attribute_sentiments = None
    result = {}

    if configured:
        # LLM 已配置：语义分类调用大模型（含原文依据），失败则降级
        try:
            result = analyze_consumer(dataset_id, force_llm=force_llm, project_id=pid)
            semantic_method = result.get("method", "llm")
            llm_categories = result.get("requirement_categories") or []
            llm_pain = result.get("pain_points") or []
            llm_scenarios = result.get("scenarios") or []
            llm_attribute_sentiments = result.get("attribute_sentiments") or []
        except Exception as e:
            if force_llm:
                raise
            semantic_method = f"rule_based_fallback (llm_error: {str(e)[:60]})"
    else:
        semantic_method = "rule_based_fallback (llm_not_configured)"

    return _assemble_voc(
        rows=rows,
        dataset_id=dataset_id,
        configured=configured,
        semantic_method=semantic_method,
        llm_categories=llm_categories,
        llm_pain=llm_pain,
        llm_scenarios=llm_scenarios,
        llm_attribute_sentiments=llm_attribute_sentiments,
        log_execution=True,
        model_input_coverage=result.get("model_input_coverage"),
        analysis_metadata=result.get("analysis_metadata"),
        analysis_context={"result_origin": "explicit_build_current_reconstruction",
                          "saved_analysis_id": result.get("id"), "saved_model_used": result.get("model_used"),
                          "saved_analysis_time": result.get("created_at"),
                          "model_execution_policy": "explicit_build_model_if_configured"},
    )


def get_latest_voc(project_id: Optional[int] = None) -> dict:
    """最近一次消费者分析（若存在）的 VOC 洞察：只读已保存分析记录并重建增强字段。

    不重新调用 LLM：核心需求/痛点/场景直接使用 consumer_analysis 中已持久化的
    LLM/规则分类结果（含原文证据），统计增强（情绪/关键词/占比/原声）由确定性代码
    基于同一数据集重建。避免 GET 请求触发 40-60s 的完整分析，防止长请求经
    Cloudflare 免费隧道转发时超时/断连（此前页面「加载失败：530」的根因之一）。
    """
    from mvp.services import project as project_svc
    pid = project_id if project_id is not None else project_svc.get_active_project_id()
    analysis = db.get_latest_consumer_analysis(project_id=pid)
    if analysis is None:
        return {"voc": None}
    dataset_id = analysis.dataset_id
    try:
        project_svc.resolve_dataset(dataset_id, pid)
        rows = _load_reviews(dataset_id)
        if not rows:
            return {"voc": None, "error": "评价数据为空或无可分析文本"}
        configured = llm_client.check_configured()
        method = (analysis.model_used or "").strip()
        # analyze_consumer 持久化规则：LLM 成功时 model_used 保存模型名（doubao-*），
        # 降级/未配置时保存 rule_based_fallback 标注；据此还原语义方法，不重跑 LLM。
        if method and not method.startswith("rule_based_fallback"):
            semantic_method = "llm"
        elif method:
            semantic_method = method
        else:
            semantic_method = "rule_based_fallback (llm_not_configured)"
        a = analysis.to_dict()
        voc = _assemble_voc(
            rows=rows,
            dataset_id=dataset_id,
            configured=configured,
            semantic_method=semantic_method,
            llm_categories=a.get("requirement_categories") or [],
            llm_pain=a.get("pain_points") or [],
            llm_scenarios=a.get("scenarios") or [],
            llm_attribute_sentiments=a.get("attribute_sentiments") or [],
            log_execution=False,  # 只读重建，不重复写执行日志
            analysis_metadata=a.get("analysis_metadata"),
            analysis_context={"result_origin": "read_only_reconstruction",
                              "saved_analysis_id": analysis.id, "saved_model_used": analysis.model_used,
                              "saved_analysis_time": a.get("created_at"),
                              "model_execution_policy": "read_only_no_model_call"},
        )
    except Exception as e:
        return {"voc": None, "error": str(e), "availability": "saved_analysis_source_unavailable"}
    return {"voc": voc}
