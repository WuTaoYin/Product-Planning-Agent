"""Read-only, run-bound first-wave original-comment reference projection.

Reference visibility does not change cleaning decisions, analysis findings,
rankings or the product-confirmation gate. Never reads the global sample pool.
"""
from __future__ import annotations

import hashlib
import uuid
from collections import Counter
from pathlib import Path

from mvp.services.sample_reference_topics import VERSION, build_reference_topics
from mvp.services.reference_evidence import _comment_row, _product_heat

from . import store
from .feedback_policy import is_ecommerce_review
from .raw_evidence_context import load_raw_evidence_context
from .run_voc import SOCIAL, SYNTHETIC_SOURCE, _is_synthetic_fixture, _report


def _statuses(state):
    return {item.get("key"): item.get("status") for item in state.get("stages", [])}


def _bound_context(state, root, stage):
    payload, report = _report(state, root, stage)
    context = load_raw_evidence_context(state, root, stage, payload, verify_existing=True)
    bindings = [source for item in state.get("artifacts", []) if item.get("stage") == stage
                for source in item.get("raw_evidence_sources", []) if source.get("kind") == "bundle"]
    if not bindings:
        raise ValueError("当前阶段缺少已登记的原始采集来源，不能生成参考星云")
    return context, report


def get_reference_voc(run_id: str, wave: int = 1) -> dict:
    if type(wave) is not int or wave != 1:
        raise ValueError("原始样本参考仅支持第一波；第二波沿用已选产品分析范围")
    uuid.UUID(run_id)
    state = store.get(run_id)
    if state.get("id") != run_id:
        raise ValueError("任务身份与请求不一致")
    statuses = _statuses(state)
    dispatch = state.get("agent_dispatch") or {}
    source = {
        "project": {"id": state.get("project_id")}, "run_id": run_id, "wave": 1,
        "status": state.get("status"), "stage_status": statuses.get("collection_wave1"),
        "cleaning_status": statuses.get("cleaning_wave1"), "mode": state.get("mode"),
        "category": state.get("category"), "selected": None,
        "reference_only": True, "usable_as_real_finding": False,
        "projection_scope": "registered_wave_original_reference",
        "schema_version": "research_run_reference_voc_v1",
        "synthetic": bool(state.get("synthetic")),
    }
    response = {"voc": None, "data_source": source}
    if statuses.get("collection_wave1") != "completed":
        source["availability"] = "waiting_current_wave_completion"
        return response
    if dispatch.get("status") == "unknown" or dispatch.get("requires_reconciliation"):
        source["availability"] = "requires_reconciliation"
        return response

    from .archive import resolve_run_path
    root = resolve_run_path(state, legacy_root=store.root_dir()).resolve()
    original, original_ref = _bound_context(state, root, "collection_wave1")
    raw = [row for group in original["sets"]
           if group["record_type"] == "comments" and group["phase"] == "raw"
           for row in group["records"]]
    product_count = sum(len(group["records"]) for group in original["sets"]
                        if group["record_type"] == "products" and group["phase"] == "raw")
    raw_ids = [row.get("evidence_id") for row in raw]
    if any(not isinstance(identity, str) or not identity for identity in raw_ids) or len(set(raw_ids)) != len(raw_ids):
        raise ValueError("原始评论证据编号缺失或重复，不能绑定参考星云")

    decisions, report_refs = {}, [original_ref]
    contexts = [original]
    if statuses.get("cleaning_wave1") == "completed":
        cleaned, clean_ref = _bound_context(state, root, "cleaning_wave1")
        contexts.append(cleaned)
        report_refs.append(clean_ref)
        for group in cleaned["sets"]:
            if group["record_type"] != "comments":
                continue
            for row in group["records"]:
                decisions[row["evidence_id"]] = {"keep": row.get("keep"), "phase": group["phase"]}
        if set(decisions) != set(raw_ids):
            raise ValueError("已登记清洗记录与本波原始评论范围不一致")

    records, excluded = [], Counter()
    uploaded_sample = (state.get("sample_import") or {}).get("role") == "default_comment_sample"
    platforms = {**SOCIAL, "zhihu": "zhihu", "kuaishou": "kuaishou"} if uploaded_sample else SOCIAL
    for row in raw:
        platform = platforms.get(str(row.get("platform") or "").strip().lower())
        if platform is None and state.get("synthetic") is True and _is_synthetic_fixture(row):
            platform = SYNTHETIC_SOURCE
        if not platform or is_ecommerce_review(row, {"sources": []}):
            excluded["non_social_or_ecommerce"] += 1
            continue
        record = _comment_row(row)
        if record is None:
            excluded["empty_text"] += 1
            continue
        parent = row.get("_raw_evidence_parent") or {}
        decision = decisions.get(row["evidence_id"], {})
        record.update({
            "platform": platform, "source": platform, "wave": 1,
            "source_kind": ("registered_wave_synthetic_comment_reference" if platform == SYNTHETIC_SOURCE
                            else "registered_wave_social_comment_reference"),
            "review_status": "not_reviewed", "usable_as_research_finding": False,
            "cleaning_keep": decision.get("keep"), "keep": decision.get("keep"),
            "cleaning_status": decision.get("phase", "not_registered"),
            "published_at": row.get("published_at"), "collected_at": row.get("collected_at"),
            "parent_evidence_id": row.get("parent_evidence_id") or parent.get("evidence_id"),
            "parent_id": row.get("product_id"),
            "parent_title": row.get("parent_title") or parent.get("title") or "",
            "parent_heritage_quote": row.get("parent_heritage_quote") or "",
        })
        records.append(record)
    requirements, pains = build_reference_topics(records)
    classified = {identity for topic in requirements + pains for identity in topic["evidence_ids"]}
    source.update(availability="available" if records else "no_original_social_comments",
                  input_comment_count=len(raw), reference_comment_count=len(records),
                  product_count=product_count, report_snapshots=report_refs,
                  excluded_counts=dict(excluded))
    source["synthetic"] = bool(source["synthetic"] or any(row.get("synthetic") for group in original["sets"] for row in group["records"]))
    if records:
        response["voc"] = {
            "review_count": len(records), "cleaned_comments": records, "typical_quotes": records,
            "core_requirements": requirements, "core_pain_points": pains,
            "product_mention_heat": _product_heat(records),
            "semantic_method": "rule_based_original_reference_observation",
            "logic_version": VERSION, "statistical_unit": "comment",
            "projection_scope": source["projection_scope"], "reference_only": True,
            "synthetic": source["synthetic"], "usable_as_real_finding": False,
            "unclassified": {"unmatched_reference_count": len(records) - len(classified)},
            "denominator_note": "第一波已登记原始社媒评论参考，包含已保留、已剔除及尚未判定原文，并逐条保留既有清洗状态。关注、咨询、喜好、期待、担忧和负面表达分开归类；一条也展示。多主题可重叠，不是已确认需求、痛点或总体市场发生率。",
            "evidence_chain": {"run_id": run_id, "wave": 1, "reports": report_refs,
                               "sources": original["sources"], "policy": "registered_wave_original_reference_v1"},
        }
    for context in contexts:
        for item in context["sources"]:
            if hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("原始来源在读取期间已变化，请刷新重试")
    latest = store.get(run_id)
    if (latest.get("artifacts") != state.get("artifacts") or _statuses(latest) != statuses
            or latest.get("agent_dispatch") != state.get("agent_dispatch")
            or latest.get("project_id") != state.get("project_id")):
        raise ValueError("任务登记在读取期间已变化，请刷新重试")
    return response
