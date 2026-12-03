"""Read-only galaxy projection of a completed, registered research wave.

This adapter does not collect, clean, score, dispatch, or persist anything.  Its
evidence comes from the currently registered report snapshots and the matching
analysis input, never from an unregistered file left by a previous execution.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from . import store
from .analysis import (COMMENT_CONTEXT_POLICY, PAIN_SEMANTIC_POLICY, PAIN_AGGREGATION_POLICY,
                       _comment_parent_context, _validate_comment_context, _reviewed_pains,
                       _wave2_comment_scope_status, _wave2_parent_aliases, _wave2_parent_content_id, _wave2_platform)
from .feedback_policy import is_ecommerce_review
from .galaxy_evidence import pending_feedback, sales_distribution
from .comment_sentiment import read_comment_sentiment

SOCIAL = {"douyin": "douyin", "抖音": "douyin", "bilibili": "bilibili", "b站": "bilibili",
          "哔哩哔哩": "bilibili", "xiaohongshu": "xiaohongshu", "小红书": "xiaohongshu", "xhs": "xiaohongshu",
          "weibo": "weibo", "微博": "weibo"}
SYNTHETIC_SOURCE = "synthetic_fixture"
_VOC_CACHE = {}
_VOC_CACHE_LOCK = threading.RLock()
_VOC_CACHE_LIMIT = 24


def _cache_key(state, run_id, wave):
    stages = tuple(sorted((item.get("key"), item.get("status"))
                          for item in state.get("stages", []) if item.get("key")))
    snapshots = tuple(sorted((item.get("stage"), item.get("snapshot_id"), item.get("sha256"))
                             for item in state.get("artifacts", [])
                             if item.get("stage") in {f"wave{wave}", "cleaning_wave1" if wave == 1 else "cleaning"}))
    return (run_id, wave, state.get("selected"), state.get("updated_at"), stages, snapshots)


def _hash(content):
    return hashlib.sha256(content).hexdigest()


def _report(state, root, stage):
    registered = [a for a in state.get("artifacts", []) if a.get("stage") == stage]
    ids = {a.get("snapshot_id") for a in registered}
    if len(ids) != 1 or not re.fullmatch(r"[a-fA-F0-9]{32}", str(next(iter(ids), ""))):
        raise ValueError("当前节点没有唯一的已登记报告快照")
    sid = next(iter(ids))
    history = root / "history" / f"{stage}_{sid}.json"
    json_items = [a for a in registered if a.get("media_type") == "application/json"]
    if not history.is_file() or len(json_items) != 1:
        raise ValueError("当前节点的已登记结构化报告不可用")
    artifact = json_items[0]
    path = Path(artifact.get("path", "")).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("已登记结构化报告不在当前任务目录内")
    content = path.read_bytes()
    if _hash(content) != artifact.get("sha256"):
        raise ValueError("已登记结构化报告完整性校验失败")
    try:
        snapshot, exported = json.loads(history.read_bytes()), json.loads(content)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("已登记结构化报告无法读取") from exc
    if not isinstance(snapshot, dict) or not isinstance(exported, dict):
        raise ValueError("当前登记报告须为结构化对象")
    if (snapshot.get("snapshot_id") != sid or snapshot.get("stage") != stage
            or exported.get("stage") != stage or not isinstance(snapshot.get("payload"), dict)
            or snapshot["payload"] != exported.get("payload")
            or snapshot.get("rows") is not None and snapshot["rows"] != exported.get("rows")):
        raise ValueError("当前登记与历史快照不一致")
    return snapshot["payload"], {"stage": stage, "snapshot_id": sid, "artifact_id": artifact["id"],
        "sha256": artifact["sha256"], "url": f"/api/v1/research/runs/{state['id']}/artifacts/{artifact['id']}"}


def _analysis_input(state, root, wave, analysis, clean_rows):
    path = root / f"analysis_input_w{wave}.json"
    try:
        snapshot = json.loads(path.read_bytes())
    except (OSError, ValueError, UnicodeError) as exc:
        raise ValueError("当前分析输入快照不可用") from exc
    if not isinstance(snapshot, dict):
        raise ValueError("当前分析输入快照须为结构化对象")
    sid = snapshot.get("input_snapshot_id")
    body = {key: value for key, value in snapshot.items() if key != "input_snapshot_id"}
    calculated = _hash(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str,
                                  allow_nan=False).encode("utf-8"))
    if (snapshot.get("wave") != wave or calculated != sid
            or sid != (analysis.get("analysis_provider") or {}).get("input_snapshot_id")
            or wave == 2 and snapshot.get("selected") != state.get("selected")):
        raise ValueError("当前分析结果与输入快照不匹配")
    bundle = snapshot.get("bundle")
    if not isinstance(bundle, dict) or not isinstance(bundle.get("comments"), list):
        raise ValueError("当前分析输入没有合法评论明细")
    by_id = {r.get("evidence_id"): r for r in clean_rows if isinstance(r, dict)}
    if len(by_id) != len(clean_rows) or None in by_id:
        raise ValueError("清洗快照的评论证据编号不唯一")
    comments = bundle["comments"]
    if any(not isinstance(r, dict) for r in comments):
        raise ValueError("当前分析输入的评论记录无效")
    if len({r.get("evidence_id") for r in comments}) != len(comments) or any(
            row != by_id.get(row.get("evidence_id")) for row in comments):
        raise ValueError("当前分析评论与已登记清洗原文不一致")
    return bundle, sid


def _is_synthetic_fixture(row):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    basis = row.get("original_text_basis") or raw.get("original_text_basis")
    return (row.get("synthetic") is True and row.get("platform") == SYNTHETIC_SOURCE
            and isinstance(row.get("source_url"), str) and row["source_url"].startswith("synthetic://")
            and basis == "synthetic_authored_demo_text")


def _source(row, bundle, *, allow_synthetic=False):
    source = next((s for s in bundle.get("sources", [])
                   if row.get("source_id") and s.get("source_id") == row["source_id"]), {})
    if (allow_synthetic and _is_synthetic_fixture(row) and source.get("synthetic") is True
            and source.get("platform") == SYNTHETIC_SOURCE
            and str(source.get("source_url") or "").startswith("synthetic://")):
        return SYNTHETIC_SOURCE
    return SOCIAL.get(str(row.get("platform") or "").strip().lower()) or SOCIAL.get(
        str(source.get("platform") or "").strip().lower())


def _record(row, platform, wave):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    return {"review_id": row["evidence_id"], "id": row["evidence_id"], "evidence_id": row["evidence_id"],
            "quote": row.get("original_text", row.get("text", "")), "text": row.get("original_text", row.get("text", "")),
            "sentiment": row.get("sentiment"), "reason": row.get("reason"), "score": None,
            "source": platform, "platform": platform, "source_label": row.get("platform"),
            "platform_label": row.get("platform_label") or raw.get("platform_label"),
            "source_url": row.get("source_url"),
            "product_id": row.get("product_id"), "category": row.get("category"), "wave": wave,
            "pain_points": list(row.get("pain_points") or []), "context_relevance": row.get("context_relevance"),
            "pain_points_proposed": list(row.get("pain_points_proposed", row.get("pain_points_raw", row.get("pain_points", []))) or []),
            "pain_claim_audit": list(row.get("pain_claim_audit") or []),
            "pain_semantic_policy": row.get("pain_semantic_policy"),
            "pain_semantic_status": row.get("pain_semantic_status", "legacy_unreviewed"),
            "context_reason": row.get("context_reason"), "parent_evidence_id": row.get("parent_evidence_id"),
            "context_quote": row.get("context_quote"), "parent_quote": row.get("parent_quote"),
            "parent_title": row.get("parent_title"), "published_at": row.get("published_at"),
            "collected_at": row.get("collected_at"),
            "synthetic": bool(row.get("synthetic")), "historical": bool(row.get("historical"))}


def get_voc(run_id: str, wave: int = 2) -> dict:
    if type(wave) is not int or wave not in (1, 2):
        raise ValueError("wave须为1或2")
    state = store.get(run_id)
    stage = f"wave{wave}"
    clean_stage = "cleaning_wave1" if wave == 1 else "cleaning"
    statuses = {s.get("key"): s.get("status") for s in state.get("stages", [])}
    dispatch = state.get("agent_dispatch") or {}
    source = {"project": {"id": state.get("project_id")}, "run_id": run_id, "wave": wave,
              "status": state.get("status"), "stage_status": statuses.get(stage),
              "cleaning_status": statuses.get(clean_stage), "mode": state.get("mode"),
              "category": state.get("category"), "selected": state.get("selected") if wave == 2 else None,
              "synthetic": bool(state.get("synthetic")), "requires_reconciliation": dispatch.get("requires_reconciliation", False),
              "dispatch_status": dispatch.get("status"), "schema_version": "research_run_voc_v1"}
    response = {"voc": None, "data_source": source}
    if statuses.get(stage) != "completed" or statuses.get(clean_stage) != "completed":
        source["availability"] = "waiting_current_wave_completion"
        return response
    if dispatch.get("status") == "unknown" or dispatch.get("requires_reconciliation"):
        source["availability"] = "requires_reconciliation"
        return response
    cache_key = _cache_key(state, run_id, wave)
    with _VOC_CACHE_LOCK:
        cached = _VOC_CACHE.get(cache_key)
    if cached is not None:
        return cached
    # Do not call run_dir here: a read-only request must not create directories.
    uuid.UUID(run_id)
    from .archive import resolve_run_path
    root = resolve_run_path(state, legacy_root=store.root_dir()).resolve()
    clean, clean_ref = _report(state, root, clean_stage)
    analysis, analysis_ref = _report(state, root, stage)
    result = (state.get("results") or {}).get(stage)
    if not isinstance(result, dict) or any(analysis.get(key) != value for key, value in result.items()):
        raise ValueError("当前节点结果与登记报告不一致")
    clean_rows = clean.get("rows")
    if not isinstance(clean_rows, list):
        raise ValueError("清洗报告缺少完整评论明细")
    bundle, input_id = _analysis_input(state, root, wave, analysis, clean_rows)
    content_method = wave == 2 and analysis.get("pain_method_version") == "observed_parent_content_ordinal_v2"
    guarded_projection = (analysis.get("pain_semantic_policy") == PAIN_SEMANTIC_POLICY
                          or clean.get("pain_semantic_policy") == PAIN_SEMANTIC_POLICY)
    aliases = _wave2_parent_aliases(bundle.get("videos", [])) if content_method else {}
    logic_version = analysis.get("logic_version") or (analysis.get("analysis_provider") or {}).get("logic_version")
    source.update(logic_version=logic_version or "legacy_unversioned",
                  analysis_provider=analysis.get("analysis_provider"),
                  pain_method_version=analysis.get("pain_method_version"),
                  statistical_unit="parent_content" if content_method else "comment",
                  projection_scope="all_eligible_comments" if content_method else "social_comments_only",
                  signal_validation=analysis.get("signal_validation"))
    pain_review = analysis.get("pain_semantic_review") or {
        "policy": PAIN_SEMANTIC_POLICY if guarded_projection else None,
        "status": "reviewed_with_pending_separate" if guarded_projection else "legacy_unreviewed",
        "validation_scope": "model_review_and_local_context_checks_not_independent_semantic_truth" if guarded_projection else "historical_snapshot_not_reaudited"}
    source["pain_semantic_review"] = pain_review
    context = {"selected": state.get("selected") if wave == 2 else None, "parent_contents": bundle.get("videos", [])}
    records, eligible_rows, excluded = [], [], Counter()
    expectation_groups = defaultdict(dict)
    expectation_comment_ids = set()
    for row in bundle["comments"]:
        if row.get("keep") is not True:
            excluded["not_retained"] += 1
            continue
        if not content_method and is_ecommerce_review(row, bundle):
            excluded["ecommerce_review"] += 1
            continue
        if content_method:
            platform = _wave2_platform(row.get("platform"))
            if platform == SYNTHETIC_SOURCE and not (state.get("synthetic") is True and _is_synthetic_fixture(row)):
                platform = None
        else:
            platform = _source(row, bundle, allow_synthetic=state.get("synthetic") is True)
        if not platform:
            excluded["unrecognized_social_source"] += 1
            continue
        if wave == 2 and row.get("category") != state.get("selected"):
            excluded["other_product_category"] += 1
            continue
        if (row.get("research_context_policy") != COMMENT_CONTEXT_POLICY
                or row.get("context_relevance") not in {"direct", "contextual"}
                or row.get("analysis_method") not in {"llm_semantic_cleaning", "rule_based_backtest"}):
            excluded["unapproved_comment_context"] += 1
            continue
        review_problem = None
        if guarded_projection and row.get("analysis_method") == "llm_semantic_cleaning":
            _, review_problem = _reviewed_pains(row,
                allow_mixed_review=analysis.get("pain_aggregation_policy") == PAIN_AGGREGATION_POLICY)
        parent_content_id = None
        if content_method:
            if row.get("analysis_method") == "rule_based_backtest" and not row.get("synthetic"):
                excluded["real_data_rule_based_only"] += 1
                continue
            if _wave2_comment_scope_status(row) != "eligible":
                excluded["unapproved_comment_context"] += 1
                continue
            parent_content_id = _wave2_parent_content_id({**row, "platform": platform}, aliases)
            if parent_content_id is None:
                excluded["parent_content_id_missing"] += 1
                continue
        original = row.get("original_text", row.get("text", ""))
        if not isinstance(original, str) or not original.strip() or original != row.get("text"):
            raise ValueError("评论原文不完整或与清洗文本混用")
        validated_source = {**row, "research_parent_context": _comment_parent_context(row, context)}
        _validate_comment_context(row, validated_source, context)
        record = _record(row, platform, wave)
        if content_method:
            record["parent_content_id"] = parent_content_id
        if not review_problem:
            eligible_rows.append(row)
            records.append(record)
        else:
            excluded[review_problem] += 1
        # A pending pain assertion does not invalidate an independently audited
        # consumer expectation from the same scope-validated original comment.
        if platform not in set(SOCIAL.values()):
            continue
        expectation_comment_ids.add(row["evidence_id"])
        wishes = row.get("consumer_expectations")
        audit_rows = row.get("consumer_expectation_audit")
        if (not isinstance(wishes, list) or row.get("consumer_expectation_audit_status") != "completed"
                or not isinstance(audit_rows, list)):
            continue
        audited = {(item.get("desired_outcome"), item.get("evidence_quote")) for item in audit_rows
                   if isinstance(item, dict) and item.get("audit_decision") == "confirmed_expectation"}
        for wish in wishes:
            if not isinstance(wish, dict):
                continue
            dimension = wish.get("dimension")
            outcome = wish.get("desired_outcome")
            kind = wish.get("kind")
            quote = wish.get("evidence_quote")
            if (not isinstance(dimension, str) or not dimension.strip()
                    or not isinstance(outcome, str) or not outcome.strip()
                    or kind not in {"explicit", "inferred_from_pain"}
                    or not isinstance(quote, str) or not quote.strip() or quote not in original
                    or (outcome.strip(), quote) not in audited):
                continue
            members = expectation_groups[dimension.strip()]
            evidence = members.setdefault(row["evidence_id"], {**record, "expectations": []})
            entry = {"dimension": dimension.strip(), "desired_outcome": outcome.strip(),
                     "kind": kind, "evidence_quote": quote}
            if entry not in evidence["expectations"]:
                evidence["expectations"].append(entry)
    source.update(availability="available" if records else ("no_eligible_comments" if content_method else "no_eligible_social_comments"),
                  input_snapshot_id=input_id, report_snapshots=[clean_ref, analysis_ref],
                  input_comment_count=len(bundle["comments"]), excluded_counts=dict(excluded))
    if content_method:
        audit = analysis.get("comment_scope_audit") or {}
        if (not isinstance(audit.get("eligible_evidence_ids"), list)
                or set(audit["eligible_evidence_ids"]) != {r["evidence_id"] for r in records}
                or audit.get("eligible_comment_count") != len(records)
                or audit.get("eligible_parent_content_count") != len({r["parent_content_id"] for r in records})):
            raise ValueError("单品痛点合格评论范围与当前证据不一致")
    synthetic = bool(state.get("synthetic") or bundle.get("synthetic") or analysis.get("synthetic")
                     or any(r.get("synthetic") for r in eligible_rows))
    source["synthetic"] = synthetic
    source["usable_as_real_finding"] = not synthetic
    content_ids = {r["parent_content_id"] for r in records} if content_method else set()
    grouped = defaultdict(list)
    for record in records:
        for pain in dict.fromkeys(record["pain_points"]):
            if isinstance(pain, str) and pain.strip():
                grouped[pain].append(record)
    clusters = []
    pains = analysis.get("pain_ranking", []) if wave == 2 else [{"pain": pain} for pain in grouped]
    if wave == 2:
        if (not isinstance(pains, list) or any(not isinstance(p, dict) for p in pains)
                or len({p.get("pain") for p in pains}) != len(pains)
                or {p.get("pain") for p in pains} != set(grouped)):
            raise ValueError("单品痛点主题与当前合格社媒评论不一致")
    for pain in pains:
        label = pain["pain"]
        members = grouped[label]
        count, denominator = len(members), len(records)
        ratio = round(count / denominator, 6)
        if wave == 2:
            if content_method:
                member_contents = {r["parent_content_id"] for r in members}
                count, denominator = len(member_contents), len(content_ids)
                ratio = round(count / denominator, 6)
                recorded_share = pain.get("share")
                share_matches = recorded_share == ratio
                if (analysis.get("pain_scoring_status") == "not_scored_unvalidated_weights"
                        and pain.get("score") is None and pain.get("rank") is None):
                    share_matches = recorded_share is None or share_matches
                if (pain.get("count") != len(members) or pain.get("comment_count") != len(members)
                        or pain.get("comment_denominator") != len(records)
                        or pain.get("content_count") != count or pain.get("content_denominator") != denominator
                        or pain.get("denominator") != denominator or not share_matches
                        or set(pain.get("parent_content_ids", [])) != member_contents
                        or set(pain.get("evidence_ids", [])) != {r["evidence_id"] for r in members}
                        or pain.get("score") is not None or pain.get("rank") is not None):
                    raise ValueError("单品痛点父内容计数、分母或证据链与当前评论不一致")
            else:
                if (pain.get("count") != count or pain.get("denominator") != len(records)
                        or set(pain.get("evidence_ids", [])) != {r["evidence_id"] for r in members}
                        or pain.get("share") != ratio):
                    raise ValueError("单品痛点计数、分母或证据链与当前评论不一致")
                count, ratio = pain["count"], pain["share"]
        clusters.append({"id": "pain:" + _hash(label.encode("utf-8"))[:16], "pain": label,
                         "count": count, "ratio": ratio, "denominator": denominator,
                         "statistical_unit": "parent_content" if content_method else "comment",
                         "comment_count": len(members), "comment_denominator": len(records),
                         "evidence": [r["text"] for r in members], "evidence_ids": [r["evidence_id"] for r in members],
                         "reviews": members, "source_count": len({r["platform"] for r in members}),
                         **({key: pain.get(key) for key in ("score", "rank", "coverage")} if wave == 2 else {}),
                         **({key: pain.get(key) for key in ("content_count", "content_denominator", "parent_content_ids",
                              "severity_median_interval", "severity_comment_distribution", "source_replication")} if content_method else {})})
    if wave == 1:
        clusters.sort(key=lambda p: (-p["count"], p["pain"]))
    requirements = []
    for dimension, members in sorted(expectation_groups.items()):
        reviews = []
        for evidence in members.values():
            wishes = evidence.pop("expectations")
            quotes = list(dict.fromkeys(item["evidence_quote"] for item in wishes))
            reviews.append({**evidence, "matched_text": quotes,
                "membership_basis": "verified_llm_quote", "review_status": "approved",
                "consumer_expectations": wishes,
                "reason": "AI复核确认的消费者期望；原文依据：“" + "；".join(quotes) + "”。期望不是已实现产品能力。"})
        count = len(reviews)
        requirements.append({"category": dimension, "count": count,
            "ratio": round(count / len(expectation_comment_ids), 6) if expectation_comment_ids else None,
            "share": round(count / len(expectation_comment_ids), 6) if expectation_comment_ids else None,
            "denominator": len(expectation_comment_ids), "statistical_unit": "comment",
            "comment_count": count, "comment_denominator": len(expectation_comment_ids),
            "desired_outcomes": list(dict.fromkeys(
                item["desired_outcome"] for review in reviews
                for item in review["consumer_expectations"])),
            "evidence_ids": [review["evidence_id"] for review in reviews], "reviews": reviews})
    methods = sorted({r.get("analysis_method") for r in eligible_rows})
    response["voc"] = {"core_pain_points": clusters, "typical_quotes": records, "review_count": len(records),
        "projection_scope": "all_eligible_comments" if content_method else "social_comments_only",
        "statistical_unit": "parent_content" if content_method else "comment",
        "parent_content_count": len(content_ids) if content_method else None,
        "logic_version": logic_version or "legacy_unversioned", "pain_method_version": analysis.get("pain_method_version"),
        "signal_validation": analysis.get("signal_validation"), "pain_scoring_status": analysis.get("pain_scoring_status"),
        "pain_semantic_review": pain_review,
        "semantic_method": "+".join(methods) if methods else "none_no_eligible_comments", "evidence_chain": {"run_id": run_id, "wave": wave,
            "input_snapshot_id": input_id, "reports": [clean_ref, analysis_ref],
            "policy": "all_eligible_retained_comment_context_v2" if content_method else "social_only_retained_comment_context_v1"},
        "unclassified": {"no_pain_tag_count": sum(not r["pain_points"] for r in records),
                         "missing_product_category_count": sum(not r.get("category") for r in records)},
        "core_requirements": requirements,
        "requirements_method": "confirmed_consumer_expectations_with_exact_comment_quotes",
        "requirements_denominator": {"count": len(expectation_comment_ids), "unit": "eligible_social_comment",
            "note": "只统计本波合格社媒评论，不含电商评论。"},
        "requirements_denominator_note": "需求主题仅汇总本波已保留、通过范围核验的社媒评论中已通过消费者期望复核、且引文可在同条原文中核对的记录；独立期望不因同评论的痛点待核而隐藏。count为评论数，分母为本波通过范围核验的社媒评论，不含电商评论，与已确认痛点分母可不同。它描述当前样本，不代表消费者总体比例、未满足需求或产品可行性。",
        "denominator_note": (("展示本波全部合格评论（若启用了电商评价则包含在内）。痛点数值和份额按已选产品的不同合格父内容计算，同一内容内多条评论只计一次；需求按已复核的评论原文计数。评论原文与评论数另列。多标签可重叠，不代表独立用户或消费者总体发生率；综合分和三源权重仍待验证。") if content_method else
                             "分母为本波已保留且通过逐条范围核验的社媒评论；第二波另限已选产品。需求只汇总带精确原文依据的已复核期望，按评论计数。多标签主题占比不可相加，不代表用户总体发生率。"),
        "synthetic": synthetic, "usable_as_real_finding": not synthetic,
        "limitations": list(analysis.get("caveats", []))}
    response["voc"].update(pending_feedback(bundle, wave, state.get("selected"),
        {row["evidence_id"] for row in records}, _record))
    response["voc"]["sales_distribution"] = sales_distribution(bundle, wave, state.get("selected"))
    response["voc"]["comment_sentiment"] = read_comment_sentiment(
        root, bundle, wave, state.get("selected") if wave == 2 else None, input_id)
    # Recheck publication identity after file reads so a concurrent repair cannot
    # expose a formerly registered report as the current formal result.
    latest = store.get(run_id)
    if (latest.get("artifacts") != state.get("artifacts")
            or {s.get("key"): s.get("status") for s in latest.get("stages", [])} != statuses
            or latest.get("results", {}).get(stage) != result):
        raise ValueError("任务结果在读取期间已变化，请刷新后重试")
    with _VOC_CACHE_LOCK:
        if len(_VOC_CACHE) >= _VOC_CACHE_LIMIT:
            _VOC_CACHE.pop(next(iter(_VOC_CACHE)))
        _VOC_CACHE[cache_key] = response
    return response
