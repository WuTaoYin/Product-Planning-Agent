"""Versioned evidence analysis with explicit historical-provider compatibility."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from mvp.paths import resource_root

DEFAULT_PROVIDER = "evidence_v2"
LOGIC_VERSION = "evidence_v2.0"
METHOD_CONFIG = resource_root() / "config/pipeline/evidence_v2.json"
LEGACY_SCORING_CONFIG = resource_root() / "config/pipeline/scoring.json"


def method_info():
    config = json.loads(METHOD_CONFIG.read_text(encoding="utf-8"))
    if config.get("version") != LOGIC_VERSION or config.get("provider") != DEFAULT_PROVIDER:
        raise ValueError("分析逻辑配置与程序版本不一致")
    return {"default_provider": DEFAULT_PROVIDER, "logic_version": LOGIC_VERSION,
            "available_providers": [DEFAULT_PROVIDER, "legacy", "external"],
            "config_sha256": hashlib.sha256(METHOD_CONFIG.read_bytes()).hexdigest(),
            "status": config["status"], "composite_weights_calibrated": False,
            "historical_policy": config["historical_policy"]}


def selectable_candidate(result, row):
    if result.get("selection_policy") == "evidence_candidate_review":
        return (result.get("logic_version") == LOGIC_VERSION and row.get("eligible_for_selection") is True
                and bool(row.get("evidence_ids")))
    return row.get("eligible_for_selection", True) and row.get("potential_score") is not None


class ProviderNotReady(RuntimeError):
    pass


def input_snapshot(bundle, brief, wave, selected=None, research_context=None):
    body = {"schema_version": "research_analysis_input_v1", "wave": wave,
            "selected": selected, "brief": brief, "bundle": bundle}
    if research_context is not None:
        body["research_context"] = research_context
    content = json.dumps(body, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)
    body["input_snapshot_id"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return body


def analyze(provider, snapshot, *, use_llm=True, external_path=None):
    """Never re-label a saved legacy result as a new-method result."""
    wave = snapshot["wave"]
    if provider == DEFAULT_PROVIDER:
        info = method_info()
        from . import sampling
        context = snapshot.get("research_context") or {}
        bundle = snapshot["bundle"]
        plan = bundle.get("sampling_plan") or context.get("sampling_plan")
        policy_version = (context.get("sampling_policy") or bundle.get("sampling_policy")
                          or (plan or {}).get("version"))
        active = sampling.supports_policy(policy_version)
        policy_hash = (context.get("sampling_config_sha256") or (plan or {}).get("config_sha256"))
        if context.get("pain_cleaning_wave_comparability"):
            bundle["pain_cleaning_wave_comparability"] = context["pain_cleaning_wave_comparability"]
        if active:
            bundle = sampling.annotate_streams(bundle)
            bundle["sampling_policy"] = policy_version
            plan = bundle.get("sampling_plan") or context.get("sampling_plan")
            assessment = sampling.sampling_assessment(bundle, plan, context.get("previous_wave_summary"))
            # Prefer full collected texts for overlap; rejected/filtered texts
            # must not become novel simply because analysis excluded them.
            cross_wave = context.get("cross_wave_collection_audit") or assessment["cross_wave"]
            bundle["cross_wave_evidence_audit"] = cross_wave
            bundle["sampling_assessment"] = assessment
        if wave == 1:
            from .evidence_analysis import analyze_wave1
            result = analyze_wave1(bundle, snapshot["brief"], use_llm=use_llm)
        elif wave == 2:
            from .analysis import analyze_wave2
            result = analyze_wave2(bundle, snapshot["brief"], snapshot["selected"],
                                   use_llm=use_llm, evidence_only=True)
        else:
            raise ValueError("分析波次须为1或2")
        result["logic_version"] = LOGIC_VERSION
        result["analysis_provider"] = {"id": DEFAULT_PROVIDER, "provider_version": LOGIC_VERSION,
                                       "input_snapshot_id": snapshot["input_snapshot_id"],
                                       "method_config_sha256": info["config_sha256"]}
        if active:
            result["sampling_assessment"] = assessment
            result["sampling_policy"] = policy_version
            result["sampling_policy_info"] = sampling.policy_info(policy_version, policy_hash)
            result["cross_wave_evidence_audit"] = cross_wave
            result["analysis_provider"].update(sampling_policy_version=policy_version,
                sampling_config_sha256=sampling.policy_info(policy_version, policy_hash)["config_sha256"])
        return result
    if provider == "legacy":
        from . import analysis
        if wave == 1:
            result = analysis.analyze_wave1(snapshot["bundle"], snapshot["brief"], use_llm=use_llm)
        else:
            result = analysis.analyze_wave2(snapshot["bundle"], snapshot["brief"], snapshot["selected"], use_llm=use_llm)
        result["analysis_provider"] = {"id": "legacy", "input_snapshot_id": snapshot["input_snapshot_id"],
                                       "scoring_config_sha256": hashlib.sha256(LEGACY_SCORING_CONFIG.read_bytes()).hexdigest()}
        return result
    if provider != "external":
        raise ValueError("未知分析提供方")
    if not external_path or not Path(external_path).is_file():
        raise ProviderNotReady("评分模块尚未接入；采集、清洗和证据报告已保留")
    envelope = json.loads(Path(external_path).read_text(encoding="utf-8"))
    return validate_external_result(snapshot, envelope)


def validate_external_result(snapshot: dict, envelope: dict) -> dict:
    """Validate an enterprise scoring response against the frozen evidence."""
    if envelope.get("input_snapshot_id") != snapshot["input_snapshot_id"]:
        raise ValueError("外部评分结果与当前输入快照不匹配")
    if envelope.get("status") != "completed" or not envelope.get("provider_version"):
        raise ProviderNotReady("外部评分尚无完整的已版本化结果")
    result = envelope.get("result_payload")
    if not isinstance(result, dict):
        raise ValueError("外部评分结果须为JSON对象")
    ranking = result.get("ranking", [])
    if not isinstance(ranking, list):
        raise ValueError("外部评分排名须为数组")
    allowed = set(snapshot["brief"].get("categories", []))
    for row in ranking:
        if not isinstance(row, dict) or row.get("category") not in allowed:
            raise ValueError("外部评分返回未登记候选")
        for key in ("hot_score", "potential_score"):
            if row.get(key) is not None and (type(row[key]) not in (int, float) or not math.isfinite(row[key])):
                raise ValueError("外部评分数值类型无效")
    evidence = {r.get("evidence_id") for kind in ("products", "comments", "videos")
                for r in snapshot["bundle"].get(kind, []) if r.get("evidence_id")}
    if any(e not in evidence for e in envelope.get("evidence_refs", [])):
        raise ValueError("外部评分引用未知证据")
    return {**result, "analysis_provider": {"id": "external", "provider_version": envelope["provider_version"],
                                             "input_snapshot_id": snapshot["input_snapshot_id"]}}
