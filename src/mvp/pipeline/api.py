"""API boundary for research orchestration; no secrets or arbitrary commands accepted."""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from mvp import db
from mvp.paths import resource_root
from mvp.services import dsh_dispatch
from . import engine, store
from .analysis_gateway import DEFAULT_PROVIDER, method_info
from .collection_view import CHART_PRICE_BANDS

router = APIRouter(prefix="/api/v1/research", tags=["双波商品调研"])
ROOT = resource_root()


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: int = Field(gt=0)
    category: str = Field(min_length=1, max_length=100)
    mode: Literal["live", "existing", "backtest"] = "live"
    settings: dict = Field(default_factory=dict)
    survey_path: str | None = None


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selected: str = Field(min_length=1, max_length=100)
    collection_plan: "CollectionPlanInput | None" = None


class DesignDirectionRequest(BaseModel):
    """A proposed design direction is separate from an observed research result."""
    model_config = ConfigDict(extra="forbid")
    culture_ip: str = Field(min_length=1, max_length=200)
    product: str = Field(min_length=1, max_length=100)
    style: str = Field(min_length=1, max_length=100)
    prototype_id: str | None = Field(default=None, max_length=120)
    product_value: str | None = Field(default=None, max_length=100)
    style_value: str | None = Field(default=None, max_length=100)

    @field_validator("culture_ip", "product", "style")
    @classmethod
    def nonempty_design_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("设计方向不能为空")
        return value.strip()


class CollectionPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: str = Field(min_length=32, max_length=32)
    keywords: list[str] = Field(min_length=1, max_length=6)
    target_comments_per_platform: int = Field(ge=1, le=5000, strict=True)
    items_per_keyword: int = Field(ge=1, le=40, strict=True)
    comments_per_item: int = Field(ge=1, le=5000, strict=True)

    @field_validator("keywords", mode="before")
    @classmethod
    def clean_keywords(cls, value):
        if (not isinstance(value, list) or any(not isinstance(word, str) or not word.strip()
                                               or len(word.strip()) > 150 for word in value)):
            raise ValueError("采集关键词须为1到6项，每项1到150字符")
        return list(dict.fromkeys(" ".join(word.strip().split()) for word in value))


class ScopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=1500)
    geography: str = Field(min_length=1, max_length=100)
    exclusions: list[str] = Field(default_factory=list, max_length=30)
    collection_plan: CollectionPlanInput | None = None


class CollectionKeywordsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wave: Literal[1, 2]
    category: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, min_length=1, max_length=1500)
    geography: str | None = Field(default=None, min_length=1, max_length=100)
    exclusions: list[str] = Field(default_factory=list, max_length=30)
    selected: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("wave", mode="before")
    @classmethod
    def strict_wave(cls, value):
        if type(value) is not int:
            raise ValueError("wave must be an integer")
        return value


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_fallback: Literal["native_only", "caption", "transcript", "manual_summary"] | None = None
    allow_partial_sources: bool | None = None


class CommentRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platforms: list[Literal["jd", "taobao", "tmall", "douyin", "bilibili", "xiaohongshu", "weibo"]] = Field(min_length=1, max_length=7)


class SourceRetryRequest(CommentRetryRequest):
    wave: Literal[1, 2]

    @field_validator("wave", mode="before")
    @classmethod
    def strict_wave(cls, value):
        if type(value) is not int:
            raise ValueError("wave must be an integer")
        return value


class SamplingAppendRequest(SourceRetryRequest):
    comments_per_item: int = Field(gt=0, le=5000, strict=True)
    items_per_keyword: int | None = Field(default=None, gt=0, le=40, strict=True)
    keywords: list[str] | None = Field(default=None, min_length=1, max_length=100)


class FeedbackPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collect_ecommerce_reviews: bool = False
    analyze_expectations: bool = True


class CollectionRoutesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_routes: dict

    @field_validator("collection_routes", mode="before")
    @classmethod
    def strict_routes(cls, value):
        from .collectors import validate_collection_routes
        return validate_collection_routes(value)


class ReportRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stages: list[str] | None = Field(default=None, min_length=1, max_length=80)


class AnalysisRepairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=5, max_length=1500)


def _handle(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, str(exc).strip("'")) from exc
    except ValueError as exc:
        raise HTTPException(400, store.redact(str(exc))) from exc


def _check_settings(settings: dict) -> dict:
    allowed = {"use_llm", "platforms", "allow_partial_sources", "video_fallback", "survey_codebook", "survey_enabled", "survey_enabled_wave2",
               "include_existing", "max_keywords", "items_per_keyword", "comments_per_item",
               "timeout_seconds", "market_dataset_ids", "target_comments_per_platform", "collect_ecommerce_reviews", "analyze_expectations",
               "analysis_provider", "industrial_analysis", "comment_sentiment_enabled", "selection_mode", "selection_authorization",
               "sampling_policy", "sampling_config_sha256", "diagnostic_keywords", "collection_routes", "initial_workbench_collection", "research_track", "collection_channel"}
    unknown = set(settings) - allowed
    if unknown:
        raise ValueError("未知任务设置：" + ", ".join(sorted(unknown)))
    track = settings.get("research_track")
    channel = settings.get("collection_channel")
    channel_platforms = {"social": {"douyin", "xiaohongshu", "bilibili", "weibo"},
                         "commerce": {"taobao", "tmall", "jd"}}
    if "collection_channel" in settings:
        if not isinstance(channel, str) or channel not in channel_platforms:
            raise ValueError("collection_channel须为social或commerce")
        for flag in ("include_existing", "collect_ecommerce_reviews", "survey_enabled", "survey_enabled_wave2"):
            if flag in settings and type(settings[flag]) is not bool:
                raise ValueError(flag + "必须是布尔值")
        platforms = settings.get("platforms", sorted(channel_platforms[channel]))
        if (not isinstance(platforms, list) or not platforms
                or any(not isinstance(platform, str) or platform not in channel_platforms[channel] for platform in platforms)):
            raise ValueError("独立采集任务的平台须全部属于当前collection_channel")
        if settings.get("collect_ecommerce_reviews") is True:
            raise ValueError("独立采集不混入电商评价，collect_ecommerce_reviews须为false")
        if settings.get("include_existing") is True:
            raise ValueError("独立采集不读取其他任务历史数据，include_existing须为false")
        if settings.get("survey_enabled") is True or settings.get("survey_enabled_wave2") is True:
            raise ValueError("独立社媒或电商采集不启用问卷")
        settings = {**settings, "platforms": list(dict.fromkeys(platforms)), "include_existing": False,
                    "collect_ecommerce_reviews": False, "survey_enabled": False, "survey_enabled_wave2": False}
    if "research_track" in settings and track not in ("category", "product"):
        raise ValueError("research_track须为category或product")
    if track and settings.get("selection_mode", "manual") != "manual":
        raise ValueError("独立研究须由用户确认研究范围")
    if track and "initial_workbench_collection" in settings:
        raise ValueError("独立研究请在范围确认时提交采集计划")
    if "collection_routes" in settings:
        from .collectors import validate_collection_routes
        validate_collection_routes(settings["collection_routes"])
    for flag in ("use_llm", "allow_partial_sources", "include_existing", "collect_ecommerce_reviews", "analyze_expectations", "industrial_analysis", "comment_sentiment_enabled", "survey_enabled", "survey_enabled_wave2"):
        if flag in settings and not isinstance(settings[flag], bool):
            raise ValueError(flag + "必须是布尔值")
    from . import sampling
    provider = settings.get("analysis_provider", DEFAULT_PROVIDER)
    if provider not in (DEFAULT_PROVIDER, "legacy", "external"):
        raise ValueError("analysis_provider须为evidence_v2、legacy或external")
    policy = settings.get("sampling_policy", sampling.POLICY_VERSION if provider == DEFAULT_PROVIDER else None)
    if policy is not None and not sampling.supports_policy(policy):
        raise ValueError("不支持的采样策略版本")
    if policy and provider != DEFAULT_PROVIDER:
        raise ValueError("新采样策略须配合evidence_v2分析，历史提供方保持原口径")
    for name, low, high in (("max_keywords", 1, 100 if policy else 6),
                            ("items_per_keyword", 1, 40 if policy else 20),
                            ("comments_per_item", 1, 5000), ("timeout_seconds", 5, 240),
                            ("target_comments_per_platform", 1, 5000)):
        if name in settings and (type(settings[name]) is not int or not low <= settings[name] <= high):
            raise ValueError(f"{name}须为{low}到{high}的整数")
    if "platforms" in settings:
        from .collectors import get_capabilities
        known = {p["id"] for p in get_capabilities()["platforms"]}
        platforms = settings["platforms"]
        if not isinstance(platforms, list) or not platforms or any(not isinstance(p, str) or p not in known for p in platforms):
            raise ValueError("platforms须为非空的受支持平台编号列表")
    if "initial_workbench_collection" in settings:
        from .sampling_append import SUPPORTED_PLATFORMS
        spec = settings["initial_workbench_collection"]
        if not isinstance(spec, dict) or set(spec) != {"keyword", "platforms"}:
            raise ValueError("快捷采集须提供检索词与平台")
        keyword, platforms = spec["keyword"], spec["platforms"]
        if not isinstance(keyword, str) or not 1 <= len(keyword.strip()) <= 150:
            raise ValueError("快捷采集关键词须为1至150个字符")
        if (not isinstance(platforms, list) or not platforms or len(platforms) > len(SUPPORTED_PLATFORMS)
                or any(not isinstance(p, str) or p not in SUPPORTED_PLATFORMS for p in platforms)
                or not set(platforms).issubset(settings.get("platforms", SUPPORTED_PLATFORMS))):
            raise ValueError("快捷采集平台必须属于当前任务")
        settings = {**settings, "initial_workbench_collection": {
            "keyword": keyword.strip(), "platforms": list(dict.fromkeys(platforms))}}
    if "market_dataset_ids" in settings:
        ids = settings["market_dataset_ids"]
        if not isinstance(ids, list) or any(type(n) is not int or n <= 0 for n in ids):
            raise ValueError("market_dataset_ids须为正整数列表")
    if "survey_codebook" in settings and not isinstance(settings["survey_codebook"], dict):
        raise ValueError("survey_codebook须为选项映射对象")
    if settings.get("video_fallback", "caption") not in ("native_only", "caption", "transcript", "manual_summary"):
        raise ValueError("不支持的视频替代方式")
    saved_hash = settings.get("sampling_config_sha256")
    if saved_hash is not None:
        if not policy:
            raise ValueError("采样配置摘要须同时声明采样策略版本")
        sampling.policy_info(policy, saved_hash)
    diagnostics = settings.get("diagnostic_keywords", [])
    if (not isinstance(diagnostics, list) or len(diagnostics) > 100
            or any(not isinstance(v, str) or not v.strip() or len(v) > 150 for v in diagnostics)):
        raise ValueError("diagnostic_keywords须为至多100个、每项1到150字符的诊断关键词")
    if diagnostics and not policy:
        raise ValueError("诊断关键词分流须启用新采样策略")
    if settings.get("selection_mode", "manual") not in ("manual", "delegated"):
        raise ValueError("selection_mode须为manual或delegated")
    authorization = settings.get("selection_authorization")
    if authorization is not None and (not isinstance(authorization, str) or not authorization.strip() or len(authorization) > 1500):
        raise ValueError("选品授权须为1到1500字符的明确指令")
    if settings.get("selection_mode") == "delegated" and not authorization:
        raise ValueError("委托选品须保存用户明确授权，默认仍为人工确认")
    return {"use_llm": True, "video_fallback": "caption", "allow_partial_sources": False, "survey_enabled": False, "survey_enabled_wave2": not track,
            "collect_ecommerce_reviews": bool(policy) and not track, "analyze_expectations": True,
            "analysis_provider": DEFAULT_PROVIDER, "industrial_analysis": False, "comment_sentiment_enabled": True, "selection_mode": "manual",
            "platforms": ["jd", "taobao", "tmall", "douyin", "bilibili", "xiaohongshu", "weibo"],
            **settings, **({"sampling_policy": policy, "sampling_config_sha256": sampling.policy_info(
                              policy, settings.get("sampling_config_sha256"))["config_sha256"]}
                          if policy else {})}


@router.get("/capabilities")
def capabilities():
    from .collectors import get_capabilities
    from .sampling import policy_info
    from mvp.services.llm_client import get_llm_config
    cfg = get_llm_config()
    return {"collectors": get_capabilities(),
            "llm": {"configured": cfg["configured"], "provider": cfg.get("provider"), "model": cfg.get("model")},
            "modes": {"live": "实时采集；受限时保留原因并等待", "existing": "项目历史数据；不冒充本次网络采集",
                      "backtest": "模拟回测；不用于真实选品"},
            "workflow": "two_wave_v1", "enterprise_costs_in_scope": False,
            "analysis_method": method_info(),
            "research_sampling": policy_info()}


@router.get("/runs")
def runs(project_id: int | None = None):
    return {"runs": store.list_runs(project_id)}


@router.post("/runs", status_code=201)
def create_run(payload: RunRequest):
    category = payload.category.strip()
    if not category:
        raise HTTPException(400, "请输入品类")
    if os.environ.get("MVP_PREVIEW_MODE") == "1" and payload.mode == "live":
        raise HTTPException(403, "本地演示包仅开放历史数据与模拟回测，不执行在线采集")
    if payload.survey_path:
        path = Path(payload.survey_path).resolve()
        user_data = Path(os.environ.get("MVP_DATA_DIR", db.DATA_DIR)).resolve()
        if not (path.is_relative_to(ROOT) or path.is_relative_to(user_data)) or not path.is_file():
            raise HTTPException(400, "问卷文件须位于项目目录内；其他位置请使用文件上传")
    settings = _handle(_check_settings, payload.settings)
    return {"run": _handle(store.create, payload.project_id, category, payload.mode, settings, payload.survey_path,
                           require_category_confirmation=True)}


@router.post("/runs/{run_id}/scope")
def confirm_scope(run_id: str, payload: ScopeRequest):
    return {"run": _handle(engine.confirm_scope, run_id, payload.category, payload.description,
                           payload.geography, payload.exclusions,
                           collection_plan=payload.collection_plan.model_dump() if payload.collection_plan else None)}


@router.post("/runs/{run_id}/collection-keywords")
def collection_keywords(run_id: str, payload: CollectionKeywordsRequest):
    state = _handle(store.get, run_id)
    track = state.get("settings", {}).get("research_track")
    scope_draft = payload.wave == 1 or track == "product"
    plan_wave = 2 if track == "product" else payload.wave
    if track == "category" and payload.wave != 1:
        raise HTTPException(400, "大类研究只包含品类采集")
    if scope_draft:
        if state.get("status") != "waiting_category_confirmation" or state.get("category_scope", {}).get("status") != "pending":
            raise HTTPException(409, "采集关键词只能在研究范围确认前生成。")
        if not payload.category or not payload.description or not payload.geography:
            raise HTTPException(400, "请先填写研究对象、纳入范围和地域。")
        from .scope import confirmed
        scope = _handle(confirmed, payload.category, payload.description, payload.geography, payload.exclusions)
        category = scope["category"]
        selected = category if track == "product" else None
    else:
        if state.get("status") != "waiting_product_confirmation":
            raise HTTPException(409, "第二波关键词只能在第一波完成、等待选品时生成。")
        if not payload.selected:
            raise HTTPException(400, "请先选择一个第二波研究产品。")
        from .analysis_gateway import selectable_candidate
        wave1 = state.get("results", {}).get("wave1", {})
        candidates = {str(row.get("category", row.get("name", ""))) for row in wave1.get("ranking", [])
                      if selectable_candidate(wave1, row)}
        if payload.selected not in candidates:
            raise HTTPException(400, "请选择第一波结果中可确认的产品。")
        category, scope, selected = state["category"], state.get("category_scope", {}), payload.selected

    request_id = uuid.uuid4().hex

    def begin_draft(current):
        if scope_draft:
            valid = (current.get("status") == "waiting_category_confirmation"
                     and current.get("category_scope", {}).get("status") == "pending")
        else:
            valid = current.get("status") == "waiting_product_confirmation"
            valid = valid and payload.selected in {
                str(row.get("category", row.get("name", "")))
                for row in current.get("results", {}).get("wave1", {}).get("ranking", [])
                if selectable_candidate(current.get("results", {}).get("wave1", {}), row)
            }
        if not valid:
            raise ValueError("任务节点已变化，请刷新后重新生成关键词")
        current.setdefault("collection_plan_draft_requests", {})[str(plan_wave)] = request_id

    _handle(store.mutate, run_id, begin_draft)

    from . import analysis
    suggestion = _handle(analysis.suggest_collection_keywords, category, scope, selected,
                         bool(state.get("settings", {}).get("use_llm", True)))
    from .collection_plan import context_for, context_sha256
    context = context_for(plan_wave, category, scope, selected)
    draft = {"draft_id": uuid.uuid4().hex, "wave": plan_wave, "context": context,
             "context_sha256": context_sha256(context), "keywords": suggestion["keywords"],
             "generation": {**suggestion["generation"], "generated_at": store.utcnow()}}

    def save_draft(current):
        if scope_draft:
            valid = (current.get("status") == "waiting_category_confirmation"
                     and current.get("category_scope", {}).get("status") == "pending")
        else:
            valid = current.get("status") == "waiting_product_confirmation"
            valid = valid and payload.selected in {
                str(row.get("category", row.get("name", "")))
                for row in current.get("results", {}).get("wave1", {}).get("ranking", [])
                if selectable_candidate(current.get("results", {}).get("wave1", {}), row)
            }
        if not valid:
            raise ValueError("任务节点已变化，请刷新后重新生成关键词")
        if current.get("collection_plan_draft_requests", {}).get(str(plan_wave)) != request_id:
            raise ValueError("已有更新的关键词建议，请使用最新结果并重试")
        current.setdefault("collection_plan_drafts", {})[str(plan_wave)] = draft

    _handle(store.mutate, run_id, save_draft)
    return {"draft_id": draft["draft_id"], "wave": plan_wave,
            "context": context, "keywords": draft["keywords"], "generation": draft["generation"]}


@router.post("/runs/{run_id}/scope-options")
def scope_options(run_id: str, refresh: bool = False):
    state = _handle(store.get, run_id)
    if state.get("status") != "waiting_category_confirmation" or state.get("category_scope", {}).get("status") != "pending":
        raise HTTPException(409, "当前任务不在研究范围确认节点，不能生成范围选项。")
    from . import scope
    original_request = state["category_scope"].get("original_request", state["category"])
    track = state.get("settings", {}).get("research_track")
    cached = state["category_scope"].get("ai_options")
    cached_generation = state["category_scope"].get("ai_options_generation", {})
    if not isinstance(cached_generation, dict):
        cached_generation = {}
    if (not refresh and cached and cached_generation.get("original_request") == original_request
            and cached_generation.get("research_track") == track):
        try:
            options = scope.normalize_options(cached, research_track=track)
        except ValueError:
            pass  # A malformed/old cache must not make regeneration impossible.
        else:
            return {"options": options, "generation": {**cached_generation, "cached": True}}
    try:
        options = (scope.generate_options(original_request, research_track=track)
                   if track else scope.generate_options(original_request))
    except RuntimeError as exc:
        raise HTTPException(503, store.redact(str(exc))) from exc
    except ValueError as exc:
        raise HTTPException(502, store.redact(str(exc))) from exc
    from mvp.services.llm_client import get_llm_config
    config = get_llm_config()
    generation = {"schema_version": 1, "source": "model", "purpose": "scope_draft",
                  "requires_user_confirmation": True, "provider": config.get("provider"),
                  "model": config.get("model"), "generated_at": store.utcnow(),
                  "original_request": original_request}
    if track:
        generation["research_track"] = track

    def save_if_still_pending(current):
        boundary = current.get("category_scope", {})
        if (current.get("status") != "waiting_category_confirmation" or boundary.get("status") != "pending"
                or boundary.get("original_request", current.get("category")) != original_request):
            raise ValueError("研究范围已经更新，旧建议未保存；请重新读取当前任务。")
        boundary["ai_options"] = options
        boundary["ai_options_generation"] = generation

    try:
        store.mutate(run_id, save_if_still_pending)
    except ValueError as exc:
        raise HTTPException(409, store.redact(str(exc))) from exc
    return {"options": options, "generation": {**generation, "cached": False}}


@router.get("/runs/{run_id}")
def detail(run_id: str):
    return {"run": _handle(store.get, run_id)}


@router.get("/runs/{run_id}/design-brief")
def design_brief(run_id: str):
    from .design_handoff import get_design_brief
    return {"design_brief": _handle(get_design_brief, run_id)}


@router.post("/runs/{run_id}/design-brief")
def design_direction(run_id: str, payload: DesignDirectionRequest):
    from .design_handoff import save_design_direction
    return {"design_brief": _handle(save_design_direction, run_id, payload.model_dump(exclude_none=True))}


@router.get("/runs/{run_id}/design-brief/raw-word")
def design_direction_word(run_id: str):
    """Export actual design inputs; generated research prose stays in HTML."""
    import tempfile
    from .raw_evidence_word import DOCX_MEDIA_TYPE, make_raw_evidence_documents

    state = _handle(store.get, run_id)
    direction = state.get("design_direction")
    if not direction:
        raise HTTPException(404, "请先保存设计方向，才有可导出的实际操作输入")
    raw = {"run_id": run_id, "design_direction": direction}
    context = {"synthetic": state.get("synthetic", False), "_raw_evidence_sets": [{
        "phase": "raw", "record_type": "records", "data_scope": "operation_input",
        "label": "用户实际保存的设计输入；预设方案与市场调查结论分别记录。",
        "records": [{"raw": raw}]}]}
    with tempfile.TemporaryDirectory(prefix="design-input-word-") as folder:
        exports = make_raw_evidence_documents(folder, "design_direction", "设计方向原始输入", context)
        document = next(item for item in exports if item.get("media_type") == DOCX_MEDIA_TYPE)
        content = Path(document["path"]).read_bytes()
    return Response(content, media_type=DOCX_MEDIA_TYPE, headers={
        "Content-Disposition": 'attachment; filename="design-direction-raw.docx"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/runs/{run_id}/stages")
def stage_index(run_id: str):
    """List workflow nodes and current registered presentation/source files."""
    state = _handle(store.get, run_id)
    by_key = {stage.get("key"): stage for stage in state.get("stages", []) if stage.get("key")}
    artifact_keys = {item.get("stage") for item in state.get("artifacts", []) if item.get("stage")}
    keys = list(dict.fromkeys([*(s.get("key") for s in state.get("stages", [])),
                               *state.get("results", {}).keys(), *sorted(artifact_keys)]))
    result = []
    for key in keys:
        if not isinstance(key, str):
            continue
        items = [item for item in state.get("artifacts", []) if item.get("stage") == key]
        html_item = next((item for item in items if item.get("media_type") == "text/html"), None)
        raw_words = [{name: item.get(name) for name in
                      ("id", "name", "stage", "phase", "record_type", "record_count", "record_range",
                       "volume", "volume_count", "sha256", "snapshot_id", "raw_evidence_sources")}
                     for item in items if item.get("raw_evidence") is True and item.get("media_type") == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"]
        node = by_key.get(key, {})
        report = next((item for item in items if item.get("media_type") == "application/json"), None)
        # Readiness is independent of workflow status: pending/running nodes
        # need not have produced a result, while a saved result can remain
        # readable during recovery. Snapshot integrity is checked by detail.
        snapshots = {item.get("snapshot_id") for item in items if item.get("snapshot_id")}
        snapshot_id = next(iter(snapshots)) if len(snapshots) == 1 else None
        result_available = bool(snapshots or html_item or state.get("results", {}).get(key) is not None)
        result.append({"stage": key, "title": node.get("title") or (report or {}).get("title") or key.replace("_", " "),
                       "status": node.get("status") or ("completed" if html_item else "pending"),
                       "message": node.get("message", ""), "snapshot_id": snapshot_id,
                       "html_available": bool(html_item), "result_available": result_available,
                       "preview_href": f"/api/v1/research/runs/{run_id}/artifacts/{html_item['id']}/preview" if html_item else None,
                       "raw_words": raw_words})
    return {"stages": result}


@router.get("/runs/{run_id}/stages/{stage}")
def stage_result(run_id: str, stage: str):
    """Read the current stage's registered immutable result snapshot."""
    if not re.fullmatch(r"[\w-]{1,70}", stage):
        raise HTTPException(404, "阶段不存在")
    state = _handle(store.get, run_id)
    items = [item for item in state.get("artifacts", []) if item.get("stage") == stage]
    html_item = next((item for item in items if item.get("media_type") == "text/html"), None)
    raw_words = [{name: item.get(name) for name in
                  ("id", "name", "stage", "phase", "record_type", "record_count", "record_range",
                   "volume", "volume_count", "sha256", "snapshot_id", "raw_evidence_sources")}
                 for item in items if item.get("raw_evidence") is True and item.get("media_type") == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"]
    snapshots = {item.get("snapshot_id") for item in items if item.get("snapshot_id")}
    if len(snapshots) > 1:
        raise HTTPException(409, "当前阶段有多个报告快照，无法确认展示版本")
    snapshot_id = next(iter(snapshots), None)
    if snapshot_id:
        run_root = store.run_dir(run_id).resolve()
        path = (run_root / "history" / f"{stage}_{snapshot_id}.json").resolve()
        if not path.is_relative_to(run_root / "history") or not path.is_file():
            raise HTTPException(409, "阶段历史快照缺失")
        try:
            snapshot = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            raise HTTPException(409, "阶段历史快照无法读取")
        if snapshot.get("snapshot_id") != snapshot_id or snapshot.get("stage") != stage:
            raise HTTPException(409, "阶段历史快照身份不匹配")
        structured_item = next((item for item in items if item.get("media_type") == "application/json"), None)
        if structured_item:
            structured_path = Path(structured_item["path"]).resolve()
            if (not structured_path.is_relative_to(run_root) or not structured_path.is_file()
                    or hashlib.sha256(structured_path.read_bytes()).hexdigest() != structured_item.get("sha256")):
                raise HTTPException(409, "阶段结构化报告校验失败")
            try:
                structured = json.loads(structured_path.read_text("utf-8"))
            except (OSError, ValueError):
                raise HTTPException(409, "阶段结构化报告无法读取")
            if (structured.get("payload") != snapshot.get("payload") or
                    snapshot.get("rows") is not None and structured.get("rows") != snapshot.get("rows")):
                raise HTTPException(409, "阶段报告与登记历史快照内容不匹配")
        payload, rows, origin = snapshot.get("payload"), snapshot.get("rows"), "registered_snapshot"
    else:
        payload, rows, origin = state.get("results", {}).get(stage), None, "run_results"
    if payload is None and not html_item:
        raise HTTPException(404, "阶段结果尚未生成")
    report_title = next((item.get("title") for item in items if item.get("media_type") == "application/json"), None)
    return {"stage": stage, "title": next((n.get("title") for n in state.get("stages", []) if n.get("key") == stage), report_title or stage),
            "status": next((n.get("status") for n in state.get("stages", []) if n.get("key") == stage), "completed" if html_item else "pending"),
            "snapshot_id": snapshot_id, "result_origin": origin, "payload": payload, "rows": rows,
            "preview_href": f"/api/v1/research/runs/{run_id}/artifacts/{html_item['id']}/preview" if html_item else None,
            "raw_words": raw_words, "synthetic": bool(state.get("synthetic"))}


@router.get("/runs/{run_id}/voc")
def run_voc(run_id: str, wave: int = Query(default=2, ge=1, le=2),
            view: Literal["analysis", "reference"] = "analysis"):
    if view == "reference":
        from .run_reference_voc import get_reference_voc
        return _handle(get_reference_voc, run_id, wave)
    from .run_voc import get_voc
    return _handle(get_voc, run_id, wave)


@router.get("/runs/{run_id}/collection")
def collection_view(run_id: str, wave: int = Query(default=1, ge=1, le=2),
                    offset: int = Query(default=0, ge=0), limit: int = Query(default=24, ge=1, le=200),
                    category: str | None = Query(default=None, max_length=150),
                    price_band: int | None = Query(default=None, ge=0, lt=len(CHART_PRICE_BANDS))):
    from .collection_view import CollectionReadError, read_collection

    try:
        return _handle(read_collection, run_id, wave, category, offset, limit, price_band=price_band)
    except CollectionReadError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runs/{run_id}/collection/{kind}.xlsx")
def collection_xlsx(run_id: str, kind: Literal["comments", "products"],
                    wave: int = Query(default=1, ge=1, le=2),
                    category: str | None = Query(default=None, max_length=150),
                    price_band: int | None = Query(default=None, ge=0, lt=len(CHART_PRICE_BANDS))):
    from .collection_view import CollectionReadError, XLSX_MEDIA_TYPE, collection_workbook, read_collection

    try:
        rows, synthetic, research_track = _handle(read_collection, run_id, wave, category,
                                                  export_kind=kind, price_band=price_band)
    except CollectionReadError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not rows:
        raise HTTPException(404, "当前批次暂无可导出的记录")
    label = "评论明细" if kind == "comments" else "商品明细"
    prefix = "单品深研" if research_track == "product" else f"第{wave}波"
    filename = quote(f"{prefix}_{label}.xlsx")
    return Response(collection_workbook(kind, rows, wave=wave, synthetic=synthetic, research_track=research_track),
                    media_type=XLSX_MEDIA_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                             "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/runs/{run_id}/start")
def start(run_id: str):
    return _handle(dsh_dispatch.submit, run_id, "start")


@router.post("/runs/{run_id}/confirm")
def confirm(run_id: str, payload: ConfirmRequest):
    dispatch = _handle(dsh_dispatch.get_dispatch, run_id) or {}
    if dispatch.get("status") in ("queued", "running", "unknown") or dispatch.get("requires_reconciliation"):
        raise HTTPException(409, "请先等待内部调度结束或核对不确定的执行结果；选品尚未提交")
    _handle(engine.confirm, run_id, payload.selected, auto_start=False, retry_saved=True,
            collection_plan=payload.collection_plan.model_dump() if payload.collection_plan else None)
    return _handle(dsh_dispatch.submit, run_id, "start")


@router.post("/runs/{run_id}/resume")
def resume(run_id: str, payload: ResumeRequest | None = None):
    state = _handle(store.get, run_id)
    dispatch = _handle(dsh_dispatch.get_dispatch, run_id)
    if state["status"] == "running" or (dispatch or {}).get("status") in ("queued", "running"):
        return {"run": state}
    if (dispatch or {}).get("status") == "unknown" or (dispatch or {}).get("requires_reconciliation"):
        raise HTTPException(409, "上次调度结果需要核对；未修改任务设置，也未重新执行")
    if state["status"] in {"completed", "completed_with_gaps", "cancelled"}:
        raise HTTPException(400, "任务已经结束；新调研请创建新任务")
    if (payload and payload.video_fallback == "caption" and state["status"] == "waiting_video_fallback"
            and state["settings"].get("video_fallback", "native_only") == "native_only"
            and state["mode"] == "live" and not state.get("synthetic")):
        _handle(engine.prepare_caption_resume, run_id, payload.allow_partial_sources)
        return _handle(dsh_dispatch.submit, run_id, "resume")
    if payload:
        def change(s):
            pending = s.get("agent_dispatch") or {}
            if s["status"] == "running" or pending.get("status") in ("queued", "running", "unknown") or pending.get("requires_reconciliation"):
                raise ValueError("内部调度状态已变化，请刷新后再修改设置")
            if payload.video_fallback is not None:
                s["settings"]["video_fallback"] = payload.video_fallback
                store.event(s, f"用户指定视频处理：{payload.video_fallback}")
            if payload.allow_partial_sources is not None:
                s["settings"]["allow_partial_sources"] = payload.allow_partial_sources
                store.event(s, f"用户指定缺渠道继续：{payload.allow_partial_sources}")
        _handle(store.mutate, run_id, change)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.get("/runs/{run_id}/agent")
def agent_dispatch(run_id: str):
    _handle(store.get, run_id)
    return {"run_id": run_id, "dispatch": _handle(dsh_dispatch.get_dispatch, run_id)}


@router.post("/runs/{run_id}/retry-comments")
def retry_comments(run_id: str, payload: CommentRetryRequest):
    _handle(engine.prepare_comment_retry, run_id, payload.platforms)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.post("/runs/{run_id}/retry-sources")
def retry_sources(run_id: str, payload: SourceRetryRequest):
    _handle(engine.prepare_source_retry, run_id, payload.wave, payload.platforms)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.post("/runs/{run_id}/feedback-policy")
def feedback_policy(run_id: str, payload: FeedbackPolicyRequest):
    _handle(engine.update_feedback_policy, run_id, payload.collect_ecommerce_reviews, payload.analyze_expectations)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.post("/runs/{run_id}/collection-routes")
def collection_routes(run_id: str, payload: CollectionRoutesRequest):
    return {"run": _handle(engine.update_collection_routes, run_id, payload.collection_routes)}


@router.post("/runs/{run_id}/append-sampling")
def append_sampling(run_id: str, payload: SamplingAppendRequest):
    _handle(engine.prepare_sampling_append, run_id, payload.wave, payload.platforms,
            payload.comments_per_item, payload.keywords, payload.items_per_keyword)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.post("/runs/{run_id}/refresh-expectations")
def refresh_expectations(run_id: str):
    _handle(engine.prepare_expectation_refresh, run_id)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.post("/runs/{run_id}/refresh-reports")
def refresh_reports(run_id: str, payload: ReportRefreshRequest):
    # Presentation export only: no workflow dispatch, scoring, or collection.
    from .report_refresh import refresh_reports as refresh
    return _handle(refresh, run_id, payload.stages)


@router.post("/runs/{run_id}/repair-analysis")
def repair_analysis(run_id: str, payload: AnalysisRepairRequest):
    from .analysis_repair import prepare_analysis_repair
    _handle(prepare_analysis_repair, run_id, payload.reason)
    return _handle(dsh_dispatch.submit, run_id, "resume")


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: str):
    return {"run": _handle(engine.cancel, run_id)}


@router.post("/runs/{run_id}/inputs", status_code=201)
async def upload_input(run_id: str, file: UploadFile = File(...),
                       kind: Literal["product", "comment", "video", "survey", "survey_wave2"] = Form(...),
                       platform: str = Form("用户导入")):
    state = _handle(store.get, run_id)
    dispatch = _handle(dsh_dispatch.get_dispatch, run_id)
    from .questionnaire import allows_supplement
    supplement = kind == "survey_wave2" and allows_supplement(state, 2)
    if ((not supplement and state["status"] in ("running", "completed", "completed_with_gaps", "cancelled"))
            or (dispatch or {}).get("status") in ("queued", "running")):
        raise HTTPException(409, "请在任务等待期间补充输入；已结束任务请新建")
    extension = Path(file.filename or "data.csv").suffix.lower()
    if extension not in (".json", ".csv", ".xlsx", ".txt"):
        raise HTTPException(400, "支持CSV、JSON、XLSX和TXT文件")
    content = await file.read(25 * 1024 * 1024 + 1)
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(413, "文件超过25MB，请分批导入")
    if not content:
        raise HTTPException(400, "文件为空")
    directory = store.run_dir(run_id) / "inputs"
    directory.mkdir(exist_ok=True)
    path = directory / (uuid.uuid4().hex + extension)
    path.write_bytes(content)
    item = {"id": uuid.uuid4().hex, "path": str(path), "kind": kind,
            "platform": platform[:100], "name": Path(file.filename or path.name).name,
            "created_at": store.utcnow()}
    try:
        if kind in {"survey", "survey_wave2"} and extension in (".xlsx", ".csv"):
            from .survey_sources import adopt_answers, prepare_upload
            wave = 1 if kind == "survey" else 2
            item = _handle(prepare_upload, run_id, path, item["name"], wave=wave)
            _handle(adopt_answers, run_id, item, wave)
        else:
            if supplement:
                raise HTTPException(400, "请选择 XLSX 或 CSV 问卷结果表")
            _handle(engine.invalidate_for_input, run_id, kind, input_item=item)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"input": item}


@router.get("/runs/{run_id}/artifacts/{artifact_id}")
def artifact(run_id: str, artifact_id: str):
    state = _handle(store.get, run_id)
    item = next((a for a in state["artifacts"] if a["id"] == artifact_id), None)
    if not item:
        raise HTTPException(404, "产物不存在或输入变化后已失效")
    path = Path(item["path"]).resolve()
    if not path.is_relative_to(store.run_dir(run_id)) or not path.is_file():
        raise HTTPException(404, "产物文件不存在")
    # HTML generated by this app contains no external scripts; use a sandboxed preview.
    if item.get("sha256") and hashlib.sha256(path.read_bytes()).hexdigest() != item.get("sha256"):
        raise HTTPException(409, "登记产物校验失败")
    response = FileResponse(path, media_type=item.get("media_type"), filename=item.get("name", path.name))
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/runs/{run_id}/artifacts/{artifact_id}/preview")
def artifact_preview(run_id: str, artifact_id: str):
    state = _handle(store.get, run_id)
    item = next((a for a in state["artifacts"] if a["id"] == artifact_id), None)
    if not item or item.get("media_type") != "text/html":
        raise HTTPException(404, "阶段HTML不存在")
    path = Path(item["path"]).resolve()
    if not path.is_relative_to(store.run_dir(run_id)) or not path.is_file():
        raise HTTPException(404, "阶段HTML文件不存在")
    if hashlib.sha256(path.read_bytes()).hexdigest() != item.get("sha256"):
        raise HTTPException(409, "阶段HTML校验失败")
    response = FileResponse(path, media_type="text/html", headers={"Content-Disposition": "inline"})
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
    return response
