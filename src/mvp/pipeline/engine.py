"""Resumable two-wave execution with explicit manual or delegated product choice."""
from __future__ import annotations

import copy
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store

_RAW_WORD_CACHES: dict[str, dict] = {}

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="research")
_running: dict = {}
_guard = threading.RLock()
ROOT = Path(__file__).resolve().parents[3]


class Cancelled(Exception):
    pass


class StageExecutionError(RuntimeError):
    def __init__(self, stage: str, error: Exception):
        self.stage = stage
        super().__init__(f"{type(error).__name__}: {error}")


def _check(run_id: str) -> dict:
    state = store.get(run_id)
    if state["status"] == "cancelled":
        raise Cancelled()
    return state


def _stage(run_id: str, key: str, status: str, message: str = "", result=None) -> None:
    def change(state):
        if state["status"] == "cancelled":
            raise Cancelled()
        stage = next(s for s in state["stages"] if s["key"] == key)
        stage.update(status=status, message=store.redact(message))
        if status == "running":
            stage["started_at"] = store.utcnow()
        if status in ("completed", "failed", "skipped"):
            stage["finished_at"] = store.utcnow()
        if result is not None:
            state["results"][key] = result
        store.event(state, f"{stage['title']}：{message or status}",
                    "error" if status == "failed" else "info", stage=key)
    store.mutate(run_id, change)


def _done(state: dict, key: str) -> bool:
    return any(s["key"] == key and s["status"] == "completed" for s in state["stages"])


def _ensure_stage(run_id: str, key: str, title: str, before: str) -> None:
    def add(state):
        if any(s["key"] == key for s in state["stages"]):
            return
        index = next((i for i, s in enumerate(state["stages"]) if s["key"] == before), len(state["stages"]))
        state["stages"].insert(index, {"key": key, "title": title, "status": "pending", "message": "",
                                      "started_at": None, "finished_at": None})
    store.mutate(run_id, add)


def _wait(run_id: str, status: str, message: str, stage: str) -> None:
    _stage(run_id, stage, "waiting", message)
    def change(state):
        if state["status"] == "cancelled":
            raise Cancelled()
        state["status"] = status
        state["waiting_reason"] = message
        store.event(state, message, "warning")
    store.mutate(run_id, change)


def _summary(bundle: dict) -> dict:
    counts = {kind: {"historical": sum(bool(r.get("historical")) for r in bundle.get(kind, [])),
                     "synthetic": sum(bool(r.get("synthetic")) for r in bundle.get(kind, [])),
                     "current_source": sum(not r.get("historical") and not r.get("synthetic") for r in bundle.get(kind, []))}
              for kind in ("products", "comments", "videos")}
    return {"product_count": len(bundle.get("products", [])),
            "comment_count": len(bundle.get("comments", [])),
            "video_count": len(bundle.get("videos", [])),
            "sources": bundle.get("sources", []),
            "limitations": bundle.get("limitations", []),
            "historical": any(c["historical"] for c in counts.values()), "acquisition_counts": counts,
            "synthetic": bundle.get("synthetic", False),
            **({"sampling_plan": bundle["sampling_plan"]} if bundle.get("sampling_plan") else {}),
            "video_fallback_required": bundle.get("video_fallback_required", False),
            "video_screening_pending": bundle.get("video_screening_pending", False)}


def _report(run_id: str, key: str, title: str, payload: dict, rows=None) -> None:
    state = _check(run_id)
    artifacts = _prepare_report(state, key, title, payload, rows=rows)
    def save(current):
        if current["status"] == "cancelled":
            raise Cancelled()
        current["artifacts"] = [a for a in current["artifacts"] if a.get("stage") != key] + artifacts
    store.mutate(run_id, save)
    if key == "planning":
        _RAW_WORD_CACHES.pop(run_id, None)


def _prepare_report(state: dict, key: str, title: str, payload: dict, rows=None) -> list[dict]:
    """Build immutable report files before committing their references."""
    from .reports import generate_report, seed_registered_raw_word_cache
    run_id = state["id"]
    envelope = {"run_id": run_id, "project_id": state["project_id"],
                "category": state["category"], "mode": state["mode"],
                "synthetic": state["synthetic"], "generated_at": store.utcnow(), **payload}
    snapshot_id = uuid.uuid4().hex
    # Published artifacts are immutable snapshots. A fresh worker may reject a
    # raw Word cache and regenerate the same stage while another stage still
    # references the older files, so no report type may share a retry path.
    output = store.run_dir(run_id) / "artifacts" / f"{key}_{snapshot_id}"
    output.mkdir(parents=True, exist_ok=False)
    store.write_json(store.run_dir(run_id) / "history" / f"{key}_{snapshot_id}.json",
                     {"snapshot_id": snapshot_id, "stage": key, "payload": envelope, "rows": rows})
    from .raw_evidence_context import load_raw_evidence_context
    raw_context = load_raw_evidence_context(state, store.run_dir(run_id), key, envelope, rows)
    raw_word_cache = _RAW_WORD_CACHES.get(run_id)
    if raw_word_cache is None:
        raw_word_cache = _RAW_WORD_CACHES.setdefault(run_id,
            seed_registered_raw_word_cache(state.get("artifacts", []), store.run_dir(run_id)))
    artifacts = generate_report(str(output), key, title, envelope, rows=rows,
                                raw_evidence_context=raw_context,
                                raw_word_cache=raw_word_cache)
    for item in artifacts:
        p = Path(item["path"]).resolve()
        if not p.is_relative_to(store.run_dir(run_id)) or not p.is_file():
            raise RuntimeError("报告文件未正确生成")
        item["stage"] = key
        item["name"] = item.get("name", p.name)
        item["created_at"] = store.utcnow()
        item["snapshot_id"] = snapshot_id
    return artifacts


def _load_bundle(run_id: str, wave: int) -> dict:
    return json.loads((store.run_dir(run_id) / f"bundle_w{wave}.json").read_text(encoding="utf-8"))


def _stage_bundle_source_matches(state: dict, run_id: str, stage: str, wave: int) -> bool:
    """Do not reuse derived cleaning whose registered bundle input has changed."""
    import hashlib

    bundle_path = (store.run_dir(run_id) / f"bundle_w{wave}.json").resolve()
    try:
        current_sha = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    except OSError:
        return True
    bound = []
    for artifact in state.get("artifacts", []):
        if artifact.get("stage") != stage:
            continue
        for source in artifact.get("raw_evidence_sources", []):
            if source.get("kind") != "bundle":
                continue
            try:
                source_path = Path(source.get("path", "")).resolve()
            except (OSError, TypeError, ValueError):
                continue
            if source_path == bundle_path:
                bound.append(source.get("sha256"))
    return not bound or all(value == current_sha for value in bound)


def _collection_progress(run_id: str, wave: int, detail: dict) -> None:
    """Publish the software's actual ordered actions, never inferred UI progress."""
    state = _check(run_id)
    detail = dict(detail)
    platform = detail["platform"]
    key = f"wave{wave}"
    if "comment_rows" in detail:
        from .acceptance import sanitize
        records = detail.pop("comment_rows")
        store.write_json(store.run_dir(run_id)/f"comment_checkpoint_{key}_{platform}.json", sanitize(records))
    def change(state):
        if state["status"] == "cancelled":
            raise Cancelled()
        progress = state.setdefault("collection_progress", {}).setdefault(key, {})
        current = progress.setdefault(platform, {"platform": platform, "actual_comments": 0})
        current.update(detail)
        plan = state.get("collection_plans", {}).get(str(wave), {})
        current["target"] = plan.get("target_comments_per_platform",
                                     state["settings"].get("target_comments_per_platform"))
        if detail.get("phase") != "screening_content":
            store.event(state, f'{platform}：{detail.get("message", detail["phase"])}', stage=f"collection_wave{wave}")
    store.mutate(run_id, change)
    store.write_json(store.run_dir(run_id)/f"progress_{key}_{platform}.json", store.get(run_id)["collection_progress"][key][platform])
    if detail.get("phase") == "content_reviewed":
        _report(run_id, f"content_review_w{wave}_{platform}", f"第{wave}波 {platform} 内容相关性审核报告",
                {"summary": {"content_count": len(detail.get("reviews", [])), "approved_count": detail.get("approved_count", 0),
                             "policy": ("软件先按发布标题或文案检索并审核相关性，再决定是否采评论；不读取视频总结"
                                        if state["settings"].get("video_fallback") == "caption"
                                        else "软件先按任务指定的内容依据审核相关性，再决定是否采评论")}}, rows=detail.get("reviews", []))


def _publish_live_acceptance(run_id: str) -> None:
    """The software publishes its own actual counts and per-platform Word files."""
    state = _check(run_id)
    plan = state.get("collection_plans", {}).get("1", {})
    target = plan.get("target_comments_per_platform", state["settings"].get("target_comments_per_platform"))
    if state["mode"] != "live" or not target or not (store.run_dir(run_id)/"bundle_w1.json").is_file():
        return
    from .acceptance import export
    import hashlib
    destination = store.run_dir(run_id)/"artifacts"/"acceptance"
    result, directory = export(run_id, target=target, destination=destination)
    media = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             ".csv": "text/csv", ".json": "application/json", ".html": "text/html"}
    artifacts = [{"id": "acceptance-"+hashlib.sha256(p.name.encode()).hexdigest()[:20],
                  "stage": "acceptance", "name": p.name, "path": str(p.resolve()),
                  "media_type": media[p.suffix], "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                  "synthetic": False, "created_at": store.utcnow()}
                 for p in directory.iterdir() if p.is_file() and p.suffix in media]
    def save(current):
        current["artifacts"] = [a for a in current["artifacts"] if a.get("stage") != "acceptance"] + artifacts
        current["results"]["acceptance"] = {k: result[k] for k in ("target_total", "actual_unique_total", "all_platforms_passed", "platforms")}
        store.event(current, "软件已生成逐平台Word、完整评论表与实际达标验收报告", stage="acceptance")
    store.mutate(run_id, save)


def _wave_collection_settings(state: dict, wave: int) -> dict:
    settings = {**state["settings"], "input_paths": state["inputs"],
                "run_id": state["id"], "wave": wave}
    plan = state.get("collection_plans", {}).get(str(wave))
    if isinstance(plan, dict):
        keywords = list(plan.get("keywords", []))
        settings.update(collection_keywords=keywords, max_keywords=len(keywords),
                        target_comments_per_platform=plan["target_comments_per_platform"],
                        items_per_keyword=plan["items_per_keyword"],
                        comments_per_item=plan["comments_per_item"])
    initial = settings.get("initial_workbench_collection")
    if wave == 1 and isinstance(initial, dict) and state["mode"] == "live":
        keyword = initial["keyword"]
        settings.update(platforms=initial["platforms"], collection_keywords=[keyword], max_keywords=1,
                        sampling_entries=[{"keyword": keyword, "intent": "user_confirmed_keyword",
                                           "sampling_stream": "general"}])
    return settings


def _collect(run_id: str, wave: int, brief: dict) -> dict:
    from .collectors import collect_bundle
    state = _check(run_id)
    key = f"collection_wave{wave}"
    append_request = state.get("sampling_append_request")
    if append_request and append_request["wave"] == wave:
        from .sampling_append import append_bundle
        request_id = append_request["id"]
        _stage(run_id, key, "running", "执行追加采样；合并去重并保留已有电商评价与其他来源")
        bundle = append_bundle(_load_bundle(run_id, wave), state["category"], brief, state["project_id"],
            str(store.run_dir(run_id) / f"sampling_append_w{wave}_{request_id}"), request=append_request,
            selected=state.get("selected") if wave == 2 else None,
            settings={**append_request.get("settings_snapshot", state["settings"]), "run_id": run_id, "wave": wave},
            checkpoint=lambda: _check(run_id),
            progress=lambda detail: _collection_progress(run_id, wave, {**detail, "sampling_append_id": request_id}))
        store.write_json(store.run_dir(run_id) / f"bundle_w{wave}.json", bundle)
        _report(run_id, key, f"第{wave}波追加采样与来源报告", _summary(bundle), rows=bundle.get("products", []))
        _report(run_id, f"videos_wave{wave}", f"第{wave}波内容相关性报告",
                {**_summary(bundle), "videos": bundle.get("videos", [])}, rows=bundle.get("videos", []))
        _stage(run_id, key, "completed", "追加批次已保存；实际新增与重复观察分别留痕", result=_summary(bundle))
        def finish_append(s):
            if s.get("sampling_append_request", {}).get("id") == request_id:
                request = s.pop("sampling_append_request")
                history = next((h for h in bundle.get("sampling_append_history", []) if h.get("id") == request_id), {})
                s.setdefault("sampling_append_history", []).append({**request, "status": "completed",
                    "completed_at": store.utcnow(), "collection_result": history})
                store.event(s, f"第{wave}波追加采样完成；将重新核算本波证据", stage=key)
        store.mutate(run_id, finish_append)
        return bundle
    source_retry = state.get("source_retry_request")
    if source_retry and source_retry["wave"] == wave:
        from .collectors import retry_sources, _retry_platform
        bundle = _load_bundle(run_id, wave)
        request_id = source_retry["id"]
        _stage(run_id, key, "running", "重试指定平台搜索、内容审核和任务已启用的评论/评价；保留其他来源")
        if not any(h.get("id") == request_id for h in bundle.get("source_retry_history", [])):
            if source_retry.get("policy_change") == {"from": "native_only", "to": "caption"}:
                # The byte-exact pre-retry snapshot preserves the old evidence.
                # It must not remain active if fresh caption acquisition fails.
                bundle = copy.deepcopy(bundle)
                sources = {str(s.get("source_id", "")): str(s.get("platform", "")) for s in bundle.get("sources", [])}
                archived = {"source_retry_id": request_id, "policy_change": source_retry["policy_change"]}
                for kind in ("videos", "comments"):
                    archived[kind] = [r for r in bundle.get(kind, []) if _retry_platform(r, sources) in source_retry["platforms"]]
                    bundle[kind] = [r for r in bundle.get(kind, []) if _retry_platform(r, sources) not in source_retry["platforms"]]
                bundle.setdefault("archived_video_policy_evidence", []).append(archived)
            settings = _wave_collection_settings(state, wave)
            bundle = retry_sources(bundle, state["category"], brief, state["project_id"],
                str(store.run_dir(run_id) / f"source_retry_w{wave}_{request_id}"),
                platforms=source_retry["platforms"], retry_id=request_id,
                selected=state.get("selected") if wave == 2 else None, settings=settings,
                checkpoint=lambda: _check(run_id), progress=lambda detail: _collection_progress(run_id, wave, {**detail, "source_retry_id": request_id}))
            store.write_json(store.run_dir(run_id) / f"bundle_w{wave}.json", bundle)
        _report(run_id, key, f"第{wave}波商品采集与来源报告", _summary(bundle), rows=bundle.get("products", []))
        _report(run_id, f"videos_wave{wave}", f"第{wave}波视频内容与相关性报告", {**_summary(bundle), "videos": bundle.get("videos", [])}, rows=bundle.get("videos", []))
        _stage(run_id, key, "completed", "指定来源重试已完成；保留旧证据、问卷及未重试平台", result=_summary(bundle))
        def finish_retry(s):
            if s.get("source_retry_request", {}).get("id") == request_id:
                audit = {**s.pop("source_retry_request"), "status": "completed", "completed_at": store.utcnow(), "result_counts": bundle.get("counts", {})}
                s.setdefault("source_retry_history", []).append(audit)
                store.event(s, f"第{wave}波指定来源重试完成：" + "、".join(source_retry["platforms"]), stage=key)
        store.mutate(run_id, finish_retry)
        return bundle
    if _done(state, key) or (wave == 1 and state.get("comment_retry_request") and
                            (store.run_dir(run_id) / "bundle_w1.json").is_file()):
        bundle = _load_bundle(run_id, wave)
        request = state.get("comment_retry_request")
        if request and wave == 1:
            from .comment_recovery import retry
            _stage(run_id, key, "running", "复用原始内容审核，只重试指定平台评论")
            bundle = retry(bundle, brief, state["settings"], request["platforms"],
                           checkpoint=lambda: _check(run_id),
                           progress=lambda detail: _collection_progress(run_id, wave, detail))
            store.write_json(store.run_dir(run_id) / f"bundle_w{wave}.json", bundle)
            _report(run_id, key, f"第{wave}波商品采集与来源报告", _summary(bundle), rows=bundle.get("products", []))
            _stage(run_id, key, "completed", "指定评论节点重试完成，原始来源与重试记录均已保留", result=_summary(bundle))
            def recovered(s):
                s.pop("comment_retry_request", None)
            store.mutate(run_id, recovered)
        return bundle
    _stage(run_id, key, "running", "采集与导入独立运行，受阻来源单独记录")
    settings = _wave_collection_settings(state, wave)
    bundle = collect_bundle(state["category"], brief, state["project_id"],
                            str(store.run_dir(run_id) / f"collection_w{wave}"),
                            mode=state["mode"], selected=state.get("selected") if wave == 2 else None,
                            settings=settings, checkpoint=lambda: _check(run_id),
                            progress=lambda detail: _collection_progress(run_id, wave, detail))
    bundle["synthetic"] = state["synthetic"]
    if not state["synthetic"]:
        for entity in ("products", "comments", "videos"):
            if any(row.get("synthetic") for row in bundle.get(entity, [])):
                raise ValueError("真实任务拒绝混入模拟数据，请创建独立回测任务")
    store.write_json(store.run_dir(run_id) / f"bundle_w{wave}.json", bundle)
    payload = _summary(bundle)
    _report(run_id, key, f"第{wave}波商品采集与来源报告", payload, rows=bundle.get("products", []))
    _report(run_id, f"videos_wave{wave}", f"第{wave}波视频内容与相关性报告",
            {**payload, "videos": bundle.get("videos", [])}, rows=bundle.get("videos", []))
    _stage(run_id, key, "completed", "采集记录已保存；具体可用性见来源状态", result=payload)
    return bundle


def _source_gate(run_id: str, bundle: dict, wave: int) -> bool:
    state = _check(run_id)
    key = f"collection_wave{wave}"
    channel = state["settings"].get("collection_channel")
    if channel == "commerce":
        if not bundle.get("products"):
            _wait(run_id, "waiting_sources", "没有取得当前电商任务的商品，请检查平台来源后继续", key)
            return False
        return True
    caption_only = state["settings"].get("video_fallback") == "caption"
    if wave == 2 and channel != "social" and not bundle.get("products"):
        _wait(run_id, "waiting_sources", "没有可分析商品，请处理平台登录或上传真实商品数据后继续", key)
        return False
    if (wave == 2 and bundle.get("video_fallback_required")
            and state["settings"].get("video_fallback", "native_only") == "native_only"):
        _wait(run_id, "waiting_video_fallback",
              "平台原生视频总结不可用或内容不足。已保留采集记录；需要确认替代分析方式后继续，未擅自改用付费/转写服务。", key)
        return False
    if bundle.get("video_screening_pending"):
        if wave == 2 and not state["settings"].get("allow_partial_sources", False):
            _wait(run_id, "waiting_sources", ("发布标题或文案的相关性尚未通过AI校验；请检查模型或补充真实发布文案后重试来源"
                  if caption_only else "视频内容相关性尚未通过AI校验；请检查模型或补充任务指定的内容依据后重新采集"), key)
            return False
        bundle.setdefault("limitations", []).append("部分内容未通过完整AI审核，不采其评论且不参与融合分析；仅已审核来源进入分析。")
    has_social = any(v.get("summary") and v.get("relevance") == "relevant" for v in bundle.get("videos", []))
    if wave == 2 and not has_social and not state["synthetic"] and not state["settings"].get("allow_partial_sources", False):
        _wait(run_id, "waiting_sources", ("缺少通过相关性审核的社媒发布标题或文案。请补充真实发布文案后重试来源，或明确选择以缺渠道结果继续。"
              if caption_only else "缺少可用社交内容证据。可补充任务指定的内容依据，或明确选择以缺渠道结果继续。"), key)
        return False
    if wave == 1:
        if bundle.get("video_fallback_required") and state["settings"].get("video_fallback", "native_only") == "native_only":
            bundle.setdefault("limitations", []).append("视频原生内容材料不足；没有擅自转用其他摘要，本轮仍独立交付可用电商与其他被动来源。")
        if bundle.get("video_screening_pending"):
            bundle.setdefault("limitations", []).append("部分社媒文案尚待相关性审核，这些内容不计入融合；其余已审核来源继续处理。")
        if not has_social and not state["synthetic"]:
            bundle.setdefault("limitations", []).append("没有通过审核的社媒内容；社媒维度标未知，电商/商品证据仍单独清洗交付。")
    return True


def _survey(run_id: str, defer_wait: bool = False, wave: int = 1) -> dict:
    from .survey import load_survey, generate_synthetic_survey
    if wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")
    state = _check(run_id)
    key = "survey" if wave == 1 else "survey_wave2"
    if wave == 2 and not state.get("selected"):
        raise ValueError("请先确认具体产品，再处理第二波消费者问卷")
    enabled_key = "survey_enabled" if wave == 1 else "survey_enabled_wave2"
    if state["settings"].get(enabled_key, wave == 2) is False:
        survey = {"status": "disabled", "category": state.get("selected") if wave == 2 else state["category"], "sample_size": 0,
                  "rows": [], "synthetic": False, "reason": "user_disabled",
                  "prediction_status": "not_collected_by_choice", "limitations": [], "wave": wave,
                  "note": "本次未启用消费者问卷。"}
        if wave == 2:
            survey["selected_product"] = state.get("selected")
        _stage(run_id, key, "skipped", f"第{wave}波未启用消费者问卷", result=survey)
        return survey
    if _done(state, key):
        return state["results"][key]
    _stage(run_id, key, "running", "按问卷编码、适用题目和固定统计口径处理")
    selected = state.get("selected") if wave == 2 else None
    category = selected or state["category"]
    if state["synthetic"]:
        survey = generate_synthetic_survey(category, count=120)
    else:
        input_kind = "survey" if wave == 1 else "survey_wave2"
        path_key = "survey_path" if wave == 1 else "survey_path_wave2"
        codebook_key = "survey_codebook" if wave == 1 else "survey_codebook_wave2"
        survey_inputs = [x for x in state["inputs"] if x["kind"] == input_kind]
        path = survey_inputs[-1]["path"] if survey_inputs else state.get(path_key)
        if wave == 1 and not path and "survey_enabled" not in state["settings"]:
            path = str(ROOT / "调研资料" / "407份.xlsx")
        if not path and state["settings"].get(enabled_key, wave == 2) is True:
            from .survey_workflow import schedule_generation
            schedule_generation(run_id, wave=wave)
            survey = {"status": "awaiting_responses", "category": category,
                      "rows": [], "sample_size": 0, "synthetic": False,
                      "wave": wave, "selected_product": selected,
                      "limitations": ["已生成或正在生成本波问卷，等待导入真实答卷；答卷进入分析后才完成本波。"]}
        else:
            survey = load_survey(path, category, codebook=state["settings"].get(codebook_key), synthetic=False)
    survey = {**survey, "wave": wave, **({"selected_product": selected} if wave == 2 else {})}
    _report(run_id, key, ("问卷质量与消费者统计报告" if wave == 1 else "第二波已选单品问卷质量与消费者统计报告"),
            survey, rows=survey.get("rows", []))
    if survey.get("status") != "ready" and survey.get("status") != "disabled":
        def save_pending(s):
            if s["status"] == "cancelled":
                raise Cancelled()
            s["results"][key] = survey
        store.mutate(run_id, save_pending)
        if not defer_wait:
            _wait(run_id, "waiting_survey", ("第一波问卷缺失或不适用，等待匹配问卷；已采网络数据保留" if wave == 1
                  else "第二波已选单品消费者问卷尚无可用答卷；第二波采集已保留，导入问卷结果后继续"), key)
        return survey
    _stage(run_id, key, "completed", "问卷统计与明细已保存", result=survey)
    return survey


def _first_wave_inputs(run_id: str, brief: dict) -> tuple[dict, dict]:
    """Independent active/passive channels join before any upload/wait state.

    Keep the run running until both finish, so a questionnaire upload cannot
    invalidate files while collection is still writing them.
    """
    outcomes, errors = {}, []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="research-input") as channels:
        jobs = {
            "collection_wave1": channels.submit(_collect, run_id, 1, brief),
            "survey": channels.submit(_survey, run_id, True),
        }
        for key, job in jobs.items():
            try:
                outcomes[key] = job.result()
            except Cancelled:
                errors.append(Cancelled())
            except Exception as exc:
                _stage(run_id, key, "failed", store.redact(f"{type(exc).__name__}: {exc}"))
                errors.append(StageExecutionError(key, exc))
    _check(run_id)
    if errors:
        raise errors[0]
    survey = outcomes["survey"]
    if survey.get("status") not in {"ready", "disabled"}:
        _stage(run_id, "survey", "waiting", "没有匹配的问卷样本；先继续交付被动调研，问卷结论标为待补")
        bundle = outcomes["collection_wave1"]
        note = "问卷缺失或与当前品类不匹配；本波仍继续清洗和分析商品、社媒及电商被动证据，问卷不参与候选判断。"
        if note not in bundle.setdefault("limitations", []):
            bundle["limitations"].append(note)
        store.write_json(store.run_dir(run_id) / "bundle_w1.json", bundle)
        summary = _summary(bundle)
        _report(run_id, "collection_wave1", "第一波商品采集与来源报告", summary, rows=bundle.get("products", []))
        def record_passive_ready(s):
            s["results"]["collection_wave1"] = summary
            store.event(s, "匹配问卷缺失；保留问卷待办并继续被动来源分析", stage="survey")
        store.mutate(run_id, record_passive_ready)
    return outcomes["collection_wave1"], survey


def _analysis_bundle(bundle: dict) -> dict:
    # Full source report retains rejected/unread videos. Only screened content
    # may contribute to product ranking, pains and recommendations.
    aliases = {"哔哩哔哩": "bilibili", "b站": "bilibili", "抖音": "douyin", "小红书": "xiaohongshu",
               "微博": "weibo", "知乎": "zhihu", "快手": "kuaishou"}
    social = set(aliases.values())
    def platform(row):
        value = str(row.get("platform", "")).lower()
        return next((canonical for name, canonical in aliases.items() if name in value), value)
    readable = [v for v in bundle.get("videos", []) if v.get("relevance") == "relevant"]
    parents, urls = set(), set()
    for video in readable:
        raw = video.get("raw") or {}
        for value in (video.get("id"), raw.get("bvid"), raw.get("aweme_id"), raw.get("note_id")):
            if value:
                parents.add((platform(video), str(value)))
        if video.get("source_url"):
            urls.add((platform(video), video["source_url"]))
    comments, excluded = [], []
    source_channels = {s.get("source_id"): s.get("channel") for s in bundle.get("sources", [])}
    for comment in bundle.get("comments", []):
        name = platform(comment)
        raw = comment.get("raw") or {}
        identifiers = [comment.get("video_id"), comment.get("product_id"), raw.get("video_id"),
                       raw.get("bvid"), raw.get("aweme_id"), raw.get("note_id")]
        is_product_review = source_channels.get(comment.get("source_id")) == "ecommerce" or comment.get("content_kind") == "product_review"
        eligible = is_product_review or name not in social or any((name, str(v)) in parents for v in identifiers if v)
        eligible = eligible or (name, comment.get("source_url")) in urls
        (comments if eligible else excluded).append(comment)
    limits = list(bundle.get("limitations", []))
    if excluded:
        limits.append(f"{len(excluded)}条社交评论无法关联到已通过内容审核的父视频/帖子，保留在完整清洗附件，不纳入融合分析。")
    return {**bundle, "videos": readable, "comments": comments, "limitations": limits,
            "excluded_social_comment_evidence": [c.get("evidence_id") for c in excluded]}


def _clean(run_id: str, wave: int, bundle: dict) -> dict:
    from .analysis import clean_comments, clean_products
    state = _check(run_id)
    from .feedback_policy import split_comments
    comments, archived = split_comments(bundle, state["settings"].get("collect_ecommerce_reviews", False))
    bundle = {**bundle, "comments": comments, "limitations": list(bundle.get("limitations", []))}
    if archived:
        bundle["limitations"].append(f"按用户最新口径，{len(archived)}条早期电商试采评价仅保留在原始快照，不参与清洗、痛点、消费者期望或排名。")
    key = "cleaning_wave1" if wave == 1 else "cleaning"
    products_key = f"products_cleaning_wave{wave}"
    product_path = store.run_dir(run_id) / f"products_cleaning_w{wave}.json"
    if (products_key in state["results"] and product_path.is_file()
            and _stage_bundle_source_matches(state, run_id, products_key, wave)):
        product_result = json.loads(product_path.read_text(encoding="utf-8"))
    else:
        _stage(run_id, key, "running", "DeepSeek审查商品相关性与属性冲突；价格和销量原值不改写")
        product_result = clean_products(bundle.get("products", []),
                                        {**state["results"]["brief"], "selected": state.get("selected") if wave == 2 else None},
                                        use_llm=state["settings"].get("use_llm", True), checkpoint=lambda: _check(run_id),
                                        batch_cache_dir=store.run_dir(run_id) / f"product_cleaning_batches_w{wave}")
        from .product_taxonomy import apply_reviewed_product_categories
        product_result = apply_reviewed_product_categories(product_result,
            {**state["results"]["brief"], "selected": state.get("selected") if wave == 2 else None})
        store.write_json(product_path, product_result)
        _report(run_id, products_key, f"第{wave}波商品语义清洗与属性核验报告",
                product_result, rows=product_result.get("rows", []))
        pstatus = product_result.get("summary", {}).get("semantic_status")
        if state["settings"].get("use_llm", True) and pstatus in ("failed", "pending", "partial"):
            raise RuntimeError(f"DeepSeek商品语义清洗未完整完成（{pstatus}），原始数值和核验报告已保存")
        def save_products(s):
            if s["status"] == "cancelled":
                raise Cancelled()
            s["results"][products_key] = product_result.get("summary", {})
        store.mutate(run_id, save_products)
    state = _check(run_id)
    bundle["products"] = [row for row in product_result.get("rows", []) if row.get("keep") is True]
    bundle["product_cleaning"] = product_result.get("summary", {})
    cleaning_path = store.run_dir(run_id) / f"cleaning_w{wave}.json"
    if (_done(state, key) and cleaning_path.is_file()
            and _stage_bundle_source_matches(state, run_id, key, wave)):
        cleaned = json.loads(cleaning_path.read_text(encoding="utf-8"))
    else:
        _stage(run_id, key, "running", "脚本去重与校验；DeepSeek语义标注保留理由和原文")
        def cleaning_progress(detail):
            def save(s):
                if s["status"] == "cancelled":
                    raise Cancelled()
                s.setdefault("cleaning_progress", {})[f"wave{wave}"] = {**detail, "updated_at": store.utcnow()}
                stage = next(t for t in s["stages"] if t["key"] == key)
                stage["message"] = f"DeepSeek评论清洗 {detail['semantic_completed_count']}/{detail['semantic_candidate_count']}；有效批次已保存，可断点恢复"
            store.mutate(run_id, save)
        cleaned = clean_comments(bundle.get("comments", []), use_llm=state["settings"].get("use_llm", True),
                                 checkpoint=lambda: _check(run_id),
                                 batch_cache_dir=store.run_dir(run_id) / f"cleaning_batches_w{wave}", progress=cleaning_progress,
                                 require_expectations=state["settings"].get("analyze_expectations", False),
                                 research_context={"category": state["category"], "selected": state.get("selected") if wave == 2 else None,
                                     "scope": state.get("category_scope"), "product_forms": state["results"]["brief"].get("categories", []),
                                     "parent_contents": _analysis_bundle(bundle).get("videos", [])})
        store.write_json(store.run_dir(run_id) / f"cleaning_w{wave}.json", cleaned)
        _report(run_id, key, f"第{wave}波评论清洗报告", cleaned, rows=cleaned.get("rows", []))
        summary = cleaned.get("summary", {})
        semantic_status = summary.get("semantic_status", cleaned.get("semantic_status"))
        if state["settings"].get("use_llm", True) and semantic_status in ("failed", "pending", "partial"):
            raise RuntimeError(f"DeepSeek语义清洗未完整完成（{semantic_status}），已保留原文和诊断报告，请恢复重试")
        pending_pain = int(summary.get("pain_pending_review_comment_count") or 0)
        message = (f"评论抽取与语义审计已完成；{pending_pain}条评论含待核痛点，保留原文且不纳入确定性痛点统计"
                   if semantic_status == "completed_with_pending_pain_review" else "完整评论附件和判定理由已生成")
        _stage(run_id, key, "completed", message, result=summary)
    bundle["comments"] = cleaned.get("rows", [])
    bundle["cleaning"] = cleaned
    if state["settings"].get("analyze_expectations", False):
        from .expectations import summarize, apply_audit, AUDIT_POLICY
        expectation_key = f"expectations_wave{wave}"
        previous_expectations = state["results"].get(expectation_key)
        audit_stale = (state["settings"].get("use_llm", True) and
                       (previous_expectations or {}).get("audit_summary", {}).get("policy") != AUDIT_POLICY)
        if previous_expectations is None or audit_stale:
            store.mutate(run_id, lambda s: store.event(s, "复核消费者期望：区分单纯赞美、明确诉求及有痛点依据的推断", stage=expectation_key))
            def expectation_progress(detail):
                def save(s):
                    if s["status"] == "cancelled":
                        raise Cancelled()
                    s.setdefault("expectation_progress", {})[f"wave{wave}"] = {**detail, "updated_at": store.utcnow()}
                store.mutate(run_id, save)
            expectations = summarize(_analysis_bundle(bundle)["comments"], use_llm=state["settings"].get("use_llm", True),
                brief=state["results"]["brief"], cache_dir=store.run_dir(run_id) / f"expectation_audit_batches_w{wave}",
                checkpoint=lambda: _check(run_id), progress=expectation_progress)
            _report(run_id, expectation_key, f"第{wave}波消费者期望与原文依据报告", expectations, rows=expectations["rows"])
            def save_expectations(s):
                s["results"][expectation_key] = expectations
                # A changed semantic policy must refresh the downstream summary.
                result_key = f"wave{wave}"
                s["results"].pop(result_key, None)
                for stage in s["stages"]:
                    if stage['key'] == result_key:
                        stage.update(status='pending', message='消费者期望复核已更新，重新生成融合结论')
            store.mutate(run_id, save_expectations)
        else:
            expectations = state["results"][expectation_key]
        if expectations.get('audit_summary', {}).get('status') == 'completed':
            cleaned['rows'] = apply_audit(cleaned['rows'], expectations)
            cleaned['summary']['consumer_expectation_audit_status'] = 'completed'
            cleaned['summary']['confirmed_consumer_expectation_count'] = expectations['summary']['expectation_count']
            store.write_json(store.run_dir(run_id) / f"cleaning_w{wave}.json", cleaned)
            _report(run_id, key, f"第{wave}波评论清洗报告", cleaned, rows=cleaned['rows'])
            store.mutate(run_id, lambda s: s['results'].update({key: cleaned['summary']}))
            bundle['comments'] = cleaned['rows']
            bundle['cleaning'] = cleaned
        bundle["consumer_expectations"] = expectations
    return bundle


def _research_context(run_id: str, wave: int, brief: dict, bundle: dict) -> dict | None:
    from . import sampling
    state = _check(run_id)
    if not sampling.enabled(state["settings"]):
        return None
    version = state["settings"].get("sampling_policy", sampling.POLICY_VERSION)
    saved_hash = state["settings"].get("sampling_config_sha256")
    try:
        policy = sampling.policy_info(version, saved_hash)
    except ValueError as exc:
        raise ValueError(f"任务冻结的{exc}") from exc
    plan = bundle.get("sampling_plan") or sampling.build_plan(state["category"], brief,
        state.get("selected") if wave == 2 else None, state["settings"])
    previous = None
    baseline = None
    if wave == 2:
        raw = store.run_dir(run_id) / "bundle_w1.json"
        snapshot = store.run_dir(run_id) / "analysis_input_w1.json"
        if raw.is_file():
            previous = sampling.wave_fingerprints(json.loads(raw.read_text(encoding="utf-8")))
            baseline = "wave1_full_collection"
        elif snapshot.is_file():
            previous = sampling.wave_fingerprints(json.loads(snapshot.read_text(encoding="utf-8"))["bundle"])
            baseline = "wave1_analysis_subset_only"
    raw_current = store.run_dir(run_id) / f"bundle_w{wave}.json"
    current = json.loads(raw_current.read_text(encoding="utf-8")) if raw_current.is_file() else bundle
    return {"sampling_policy": version, "sampling_plan": plan,
            "sampling_config_sha256": policy["config_sha256"], "previous_wave_summary": previous,
            "baseline_scope": baseline, "current_scope": "full_collection" if raw_current.is_file() else "analysis_subset_only",
            "cross_wave_collection_audit": {**sampling.compare_waves(current, previous), "baseline_scope": baseline,
                "current_scope": "full_collection" if raw_current.is_file() else "analysis_subset_only"},
            "collection_assessment": sampling.sampling_assessment(current, plan, previous)}


def _evidence_stages(run_id: str, wave: int, brief: dict, bundle: dict) -> None:
    """Publish useful data before calling either scoring provider."""
    from .evidence_summary import summarize
    key = f"evidence_wave{wave}"
    _ensure_stage(run_id, key, f"第{wave}波：描述统计与证据交付", f"wave{wave}")
    state = _check(run_id)
    if not _done(state, key):
        _stage(run_id, key, "running", "先交付真实数据与清洗统计，不依赖评分")
        result = summarize(bundle, bundle.get("cleaning"))
        _report(run_id, key, f"第{wave}波研究数据质量与描述统计", result, rows=result["rows"])
        coverage_rows = result.get("comment_coverage_by_platform", [])
        if coverage_rows:
            _report(run_id, f"comment_coverage_wave{wave}", f"第{wave}波评论采样覆盖与来源质量",
                    {"comment_coverage_by_platform": coverage_rows,
                     "limitations": ["评论条数需结合审核通过父内容数和实际有评论的父内容数解释；评论不是独立消费者人数。"]},
                    rows=coverage_rows)
        _stage(run_id, key, "completed", "统计表、来源状态和阶段文件已保存", result=result)
    context = _research_context(run_id, wave, brief, bundle)
    if context:
        from . import sampling
        from .analysis_gateway import input_snapshot
        key = f"sampling_wave{wave}"
        _ensure_stage(run_id, key, f"第{wave}波：采样覆盖与原文重用核验", f"wave{wave}")
        audit_input_id = input_snapshot(bundle, brief, wave, state.get("selected") if wave == 2 else None,
                                       research_context=context)["input_snapshot_id"]
        saved = _check(run_id)
        if not _done(saved, key) or saved["results"].get(key, {}).get("input_snapshot_id") != audit_input_id:
            _stage(run_id, key, "running", "分别检查平台、采样流、清洗后证据及跨波原文重合")
            result = {"input_snapshot_id": audit_input_id, "sampling_plan": context["sampling_plan"],
                      "collection_assessment": context["collection_assessment"],
                      "analysis_assessment": sampling.sampling_assessment(bundle, context["sampling_plan"], context["previous_wave_summary"]),
                      "cross_wave_evidence_audit": context["cross_wave_collection_audit"],
                      "baseline_scope": context["baseline_scope"]}
            store.write_json(store.run_dir(run_id) / f"sampling_w{wave}.json", result)
            _report(run_id, key, f"第{wave}波采样覆盖与跨波证据核验", result,
                    rows=result["analysis_assessment"]["strata"])
            _stage(run_id, key, "completed", "描述性核验已保存；不将检查点或原文重复认作验证通过", result=result)
    if not state["settings"].get("industrial_analysis", False):
        return
    from .industrial import build_industrial_analysis
    key = f"industrial_wave{wave}"
    _ensure_stage(run_id, key, f"第{wave}波：需求与工业流程对照", f"wave{wave}")
    state = _check(run_id)
    if _done(state, key):
        bundle["industrial_evidence"] = state["results"][key]
        return
    _stage(run_id, key, "running", "把原文需求映射到工程假设、风险及验证任务")
    result = build_industrial_analysis(brief, bundle, bundle.get("cleaning", {}),
        bundle.get("consumer_expectations"), selected=state.get("selected") if wave == 2 else None,
        use_llm=state["settings"].get("use_llm", True), checkpoint=lambda: _check(run_id),
        cache_dir=store.run_dir(run_id) / f"industrial_batches_w{wave}")
    store.write_json(store.run_dir(run_id) / f"industrial_w{wave}.json", result)
    _report(run_id, key, f"第{wave}波需求与工业流程对照报告", result, rows=result["rows"])
    if result.get("llm_status") in ("partial", "failed"):
        raise StageExecutionError(key, RuntimeError("工业对照存在待复核批次；阶段文件与成功批次已保留，可恢复重试"))
    _stage(run_id, key, "completed", "工程假设和验证任务已交付；未执行实物验证", result=result)
    bundle["industrial_evidence"] = result


def _analyze(run_id: str, wave: int, bundle: dict, brief: dict):
    from .analysis_gateway import analyze, input_snapshot, ProviderNotReady
    state = _check(run_id)
    key = f"scoring_wave{wave}"
    _ensure_stage(run_id, key, f"第{wave}波：分析提供方接入", f"wave{wave}")
    context = _research_context(run_id, wave, brief, bundle)
    if wave == 2:
        from .analysis import audit_cleaning_wave_comparability
        previous_path = store.run_dir(run_id) / "cleaning_w1.json"
        current = bundle.get("cleaning") if isinstance(bundle.get("cleaning"), dict) else {"rows": bundle.get("comments", [])}
        previous = json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.is_file() else {}
        comparability = audit_cleaning_wave_comparability(previous, current)
        context = {**(context or {}), "pain_cleaning_wave_comparability": comparability}
    snapshot = input_snapshot(bundle, brief, wave, state.get("selected") if wave == 2 else None,
                              research_context=context)
    store.write_json(store.run_dir(run_id) / f"analysis_input_w{wave}.json", snapshot)
    # Providers may annotate their working bundle. Attribute sentiment must
    # remain bound to the original input that was just frozen on disk.
    sentiment_bundle = copy.deepcopy(snapshot["bundle"])
    sentiment_input_id = snapshot["input_snapshot_id"]
    sentiment_selected = snapshot.get("selected")
    provider = state["settings"].get("analysis_provider", "legacy")
    _stage(run_id, key, "running", f"使用{provider}分析提供方；数据快照已保存")
    try:
        result = analyze(provider, snapshot, use_llm=state["settings"].get("use_llm", True),
                         external_path=store.run_dir(run_id) / f"external_result_w{wave}.json")
    except ProviderNotReady as exc:
        _report(run_id, key, f"第{wave}波分析接入状态", {"provider": provider, "status": "waiting", "message": str(exc)})
        _stage(run_id, f"wave{wave}", "waiting", "数据与证据已交付，等待分析提供方")
        _wait(run_id, "waiting_scoring", str(exc), key)
        return None
    except Exception as exc:
        raise StageExecutionError(key, exc) from exc
    from mvp.services import llm_client
    from .comment_sentiment import POLICY_VERSION as SENTIMENT_POLICY, materialize_reviewed_bundle
    settings = state["settings"]
    sentiment = {"policy": SENTIMENT_POLICY, "status": "disabled", "method": "not_materialized",
                 "input_snapshot_id": sentiment_input_id, "wave": wave, "selected": sentiment_selected,
                 "summary": {"analyzed_comment_count": 0}}
    synthetic = bool(state.get("synthetic") or sentiment_bundle.get("synthetic") or any(
        row.get("synthetic") for kind in ("products", "comments", "videos")
        for row in sentiment_bundle.get(kind, []) if isinstance(row, dict)))
    if not settings.get("use_llm", True):
        sentiment.update(reason="llm_disabled", note="本次未启用AI，未生成评论属性情感。")
    elif not settings.get("comment_sentiment_enabled", True):
        sentiment.update(reason="comment_sentiment_disabled", note="本次关闭了评论属性情感生成。")
    elif synthetic:
        sentiment.update(reason="synthetic_input", note="模拟样本未调用模型生成评论属性情感。")
    elif not llm_client.check_configured():
        sentiment.update(status="not_materialized", reason="llm_not_configured",
                         note="尚未配置AI，未生成评论属性情感。")
    else:
        def sentiment_progress(completed, total, errors):
            _check(run_id)
            suffix = f"；{errors}条待重试" if errors else ""
            _stage(run_id, key, "running", f"评论属性情感 {completed}/{total}；有效批次已保存{suffix}")
        _check(run_id)
        _stage(run_id, key, "running", "分析提供方已返回；正在生成评论属性情感")
        try:
            sentiment = materialize_reviewed_bundle(store.run_dir(run_id), sentiment_bundle, wave,
                sentiment_selected, sentiment_input_id, progress=sentiment_progress)
        except Cancelled:
            raise
        except Exception as exc:
            raise StageExecutionError(key, RuntimeError(
                f"评论属性情感生成未完整完成；有效批次已保留，可恢复重试（{type(exc).__name__}）")) from exc
        if (not isinstance(sentiment, dict) or sentiment.get("status") != "completed"
                or sentiment.get("input_snapshot_id") != sentiment_input_id):
            raise StageExecutionError(key, RuntimeError(
                "评论属性情感生成未完整完成；有效批次已保留，可恢复重试"))
        sentiment = {**sentiment, "wave": wave, "selected": sentiment_selected}
    _check(run_id)
    result["comment_sentiment"] = sentiment
    _report(run_id, key, f"第{wave}波分析接入状态", {"provider": provider, "status": "completed",
            "analysis_provider": result.get("analysis_provider"), "comment_sentiment": sentiment})
    _stage(run_id, key, "completed", "分析提供方已返回结果", result={
        **(result.get("analysis_provider") or {}), "comment_sentiment": sentiment})
    return result


def _delegated_selection(run_id: str) -> None:
    from .analysis_gateway import selectable_candidate
    state = _check(run_id)
    settings = state["settings"]
    authorization = settings.get("selection_authorization")
    if settings.get("selection_mode") != "delegated" or not isinstance(authorization, str) or not authorization.strip():
        raise ValueError("缺少本任务的明确委托选品授权")
    result = state["results"].get("wave1", {})
    selected = result.get("recommendation", {}).get("category")
    eligible = {r.get("category") for r in result.get("ranking", [])
                if selectable_candidate(result, r)}
    if selected not in eligible or not _done(state, "wave1"):
        raise ValueError("委托选品只能使用已完成第一波中有证据的推荐候选")
    def choose(s):
        if s["status"] == "cancelled":
            raise Cancelled()
        if s.get("selected"):
            raise ValueError("选品已有决定，不能自动覆盖")
        decision = {"selected": selected, "actor": "delegated_agent", "time": store.utcnow(),
                    "reason": "按本任务现有分析逻辑的第一波推荐进入第二波验证；该决定不是用户人工确认。",
                    "authorization": authorization}
        s["selected"] = selected
        s["decision"] = decision
        s["selection_decision"] = decision
        stage = next(t for t in s["stages"] if t["key"] == "selection")
        stage.update(status="completed", message=f"按用户委托选定：{selected}", finished_at=store.utcnow())
        store.event(s, f"用户已授权本任务委托选品：{selected}", actor="delegated_agent", stage="selection")
    store.mutate(run_id, choose)
    _report(run_id, "selection", "委托选品决定与授权记录", store.get(run_id)["selection_decision"])
    from .survey_workflow import schedule_generation
    schedule_generation(run_id, wave=2)


def _finish_research(run_id: str, message: str) -> None:
    def finish(s):
        if s["status"] == "cancelled":
            raise Cancelled()
        limitations = s["results"].get("collection_wave1", {}).get("limitations", []) + s["results"].get("collection_wave2", {}).get("limitations", [])
        s["status"] = "completed_with_gaps" if limitations or s["settings"].get("allow_partial_sources") else "completed"
        s.pop("waiting_reason", None)
        s.pop("error", None)
        store.event(s, message + ("（模拟回测）" if s["synthetic"] else "，数据限制详见报告"))
    store.mutate(run_id, finish)
    _publish_live_acceptance(run_id)


def _execute_collection_channel(run_id: str, brief: dict, channel: str, wave: int) -> None:
    """One channel owns its bundle, cleaning, reports and completion boundary."""
    from .taxonomy import classify_bundle

    bundle = _collect(run_id, wave, brief)
    # Raw collection stays in bundle_wN.json. Only this channel's entities enter analysis.
    bundle = {**bundle, "products": list(bundle.get("products", [])) if channel == "commerce" else [],
              "comments": list(bundle.get("comments", [])) if channel == "social" else [],
              "videos": list(bundle.get("videos", [])) if channel == "social" else []}
    if channel == "commerce" and wave == 1:
        from .product_taxonomy import discover_product_forms
        discovery = discover_product_forms(bundle["products"], brief.get("categories", []))
        brief = {**brief, "categories": discovery["categories"], "product_form_discovery": discovery}
        _report(run_id, "product_form_discovery", "商品原文中的产品形态发现台账", discovery, rows=discovery["records"])
        _stage(run_id, "brief", "completed", "按当前电商商品原文补齐并冻结候选形态", result=brief)
    bundle = classify_bundle(bundle, brief)
    if not _source_gate(run_id, bundle, wave):
        return
    if channel == "social" and not bundle.get("comments"):
        _wait(run_id, "waiting_sources", "当前社媒任务没有取得评论，补齐来源后再生成痛点分析", f"collection_wave{wave}")
        return
    bundle = _clean(run_id, wave, bundle)
    bundle = _analysis_bundle(bundle)
    _evidence_stages(run_id, wave, brief, bundle)
    if channel == "commerce" and not bundle.get("products"):
        _wait(run_id, "waiting_sources", "商品清洗后没有保留的相关商品，请核查当前电商来源", "cleaning_wave1" if wave == 1 else "cleaning")
        return
    if channel == "social" and not any(row.get("keep") for row in bundle.get("comments", [])):
        _wait(run_id, "waiting_sources", "评论清洗完成，但没有保留的相关原文，不生成无依据痛点", "cleaning_wave1" if wave == 1 else "cleaning")
        return
    key = f"wave{wave}"
    _stage(run_id, key, "running", "整理社媒评论与痛点证据" if channel == "social" else "整理电商商品、价格与候选依据")
    result = _analyze(run_id, wave, bundle, brief)
    if result is None:
        return
    result["collection_channel"] = channel
    result["channel_scope"] = "social_feedback_only" if channel == "social" else "commerce_products_only"
    title = "社交媒体评论痛点分析" if channel == "social" else "电商商品与候选分析"
    _report(run_id, key, title, result, rows=result.get("pain_ranking" if channel == "social" else "ranking", []))
    _stage(run_id, key, "completed", title + "已保存", result=result)
    # Independent channel jobs do not wait for questionnaires or product planning.
    state = _check(run_id)
    for skipped in ("survey", "survey_wave2", "planning"):
        if any(stage["key"] == skipped and stage["status"] == "pending" for stage in state["stages"]):
            _stage(run_id, skipped, "skipped", "独立采集任务不包含此节点")
    _finish_research(run_id, title + "完成")


def execute(run_id: str) -> None:
    """Synchronous worker entry; exposed separately for meaningful integration testing."""
    from .analysis import build_brief
    current_key = "brief"
    _RAW_WORD_CACHES.pop(run_id, None)
    try:
        state = _check(run_id)
        if state.get("category_scope", {}).get("status") == "pending":
            _wait(run_id, "waiting_category_confirmation", "请先确认研究品类和范围，再开始采集分析", "scope")
            return
        def clear_retry_error(s):
            if s["status"] == "cancelled":
                raise Cancelled()
            s.pop("error", None)
        store.mutate(run_id, clear_retry_error)
        use_llm = state["settings"].get("use_llm", True)
        track = state["settings"].get("research_track")
        if not _done(state, "brief"):
            _stage(run_id, "brief", "running", "生成品类树、关键词与研究假设")
            scope = state.get("category_scope")
            brief = build_brief(state["category"], use_llm=use_llm, **({"scope": scope} if scope else {}))
            _report(run_id, "brief", "研究任务书", brief)
            _stage(run_id, "brief", "completed", "研究范围已保存", result=brief)
        brief = store.get(run_id)["results"]["brief"]
        from .taxonomy import normalize_brief, classify_bundle, VERSION as taxonomy_version
        normalized_brief = normalize_brief(brief)
        if track == "product":
            normalized_brief["categories"] = [state["selected"]]
        survey_flag = "survey_enabled_wave2" if track == "product" else "survey_enabled"
        if state["settings"].get(survey_flag, True) is False:
            normalized_brief["required_channels"] = [channel for channel in normalized_brief.get("required_channels", []) if channel != "questionnaire"]
            normalized_brief["survey_status"] = "disabled"
        selection_mode = state["settings"].get("selection_mode", "manual")
        normalized_brief["selection_mode"] = selection_mode
        normalized_brief["selection_requires_confirmation"] = not track and selection_mode != "delegated"
        if selection_mode == "delegated" and state["settings"].get("selection_authorization"):
            normalized_brief["selection_authorization"] = state["settings"]["selection_authorization"]
        else:
            normalized_brief.pop("selection_authorization", None)
        if "collect_ecommerce_reviews" in state["settings"]:
            normalized_brief["feedback_policy"] = {"collect_ecommerce_reviews": state["settings"]["collect_ecommerce_reviews"],
                "retain_product_prices": True, "analyze_expectations": state["settings"].get("analyze_expectations", False)}
        from . import sampling
        if sampling.enabled(state["settings"]):
            wave = 2 if track == "product" else 1
            collection_settings = _wave_collection_settings(state, wave) if track else state["settings"]
            normalized_brief["research_sampling_plan"] = sampling.build_plan(
                state["category"], normalized_brief, selected=state.get("selected") if wave == 2 else None,
                settings=collection_settings)
        if normalized_brief != brief:
            brief = normalized_brief
            _report(run_id, "brief", "研究任务书", brief)
            _stage(run_id, "brief", "completed", "研究边界保留，候选产品形态已标准化", result=brief)

        channel = state["settings"].get("collection_channel")
        if channel in ("social", "commerce"):
            current_key = "collection_wave2" if track == "product" else "collection_wave1"
            _execute_collection_channel(run_id, brief, channel, 2 if track == "product" else 1)
            return

        if track != "product":
            current_key = "collection_wave1"
            bundle, survey = _first_wave_inputs(run_id, brief)
            if survey.get("status") == "disabled":
                bundle["survey"] = survey
            elif survey.get("status") != "ready":
                bundle["survey"] = {"status": "pending", "category": state["category"], "sample_size": 0,
                    "prediction_status": "pending_matching_questionnaire", "source_status": survey.get("status"),
                    "limitations": ["当前没有适用问卷；以下被动证据单独分析，不将旧品类问卷移用于当前品类。"]}
            if survey.get("status") == "ready" and state.get("category_scope") and survey.get("category") != state["category"]:
                survey = {**survey, "scope_applicability": "broader_category_context_only",
                          "sampling_limitations": (survey.get("sampling_limitations", "") +
                            " 本问卷原始主题为" + str(survey.get("category")) + "，对当前细分类目仅作为上位品类背景证据；未证明能代表当前细分研究范围的全部消费者。")}
            from .product_taxonomy import discover_product_forms
            discovery = discover_product_forms(bundle.get("products", []), brief.get("categories", []))
            if (discovery["categories"] != brief.get("categories")
                    or not any(a.get("stage") == "product_form_discovery" for a in store.get(run_id).get("artifacts", []))):
                brief = {**brief, "categories": discovery["categories"], "product_form_discovery": discovery}
                _report(run_id, "product_form_discovery", "商品原文中的产品形态发现台账", discovery, rows=discovery["records"])
                _stage(run_id, "brief", "completed", "依据全部采集商品原文补齐候选形态；在排名前冻结", result=brief)
            bundle = classify_bundle(bundle, brief)
            current = _check(run_id)
            if current["results"].get("taxonomy_wave1", {}).get("version") != taxonomy_version:
                _report(run_id, "taxonomy_wave1", "第一波产品形态分类与原始标签对照", bundle["taxonomy"], rows=bundle["taxonomy"]["assignments"])
                def save_taxonomy(s):
                    # A retried stage reuses raw collection, but never older-label analytics.
                    for key in ("products_cleaning_wave1", "cleaning_wave1", "expectations_wave1", "evidence_wave1",
                                "sampling_wave1", "industrial_wave1", "scoring_wave1", "wave1"):
                        s["results"].pop(key, None)
                        for stage in s["stages"]:
                            if stage["key"] == key:
                                stage.update(status="pending", message="按已保存的产品形态分类重新分析")
                    s["results"]["taxonomy_wave1"] = bundle["taxonomy"]
                store.mutate(run_id, save_taxonomy)
            current_key = "collection_wave1"
            if not _source_gate(run_id, bundle, 1):
                _publish_live_acceptance(run_id)
                return
            store.write_json(store.run_dir(run_id) / "bundle_w1.json", bundle)
            collection_summary = _summary(bundle)
            _report(run_id, "collection_wave1", "第一波商品采集与来源报告", collection_summary,
                    rows=bundle.get("products", []))
            store.mutate(run_id, lambda s: s["results"].update(collection_wave1=collection_summary))
            if survey.get("status") == "ready":
                bundle["survey"] = survey
            current_key = "cleaning_wave1"
            bundle = _clean(run_id, 1, bundle)
            bundle = _analysis_bundle(bundle)
            _evidence_stages(run_id, 1, brief, bundle)
            if not bundle.get("products"):
                _wait(run_id, "waiting_sources", "被动数据与清洗质量报告已交付，但没有可进入候选比较的匹配商品；请修复商品来源后重试", current_key)
                return
            current_key = "wave1"
            state = _check(run_id)
            if not _done(state, "wave1"):
                from .analysis_gateway import DEFAULT_PROVIDER, selectable_candidate
                new_method = state["settings"].get("analysis_provider") == DEFAULT_PROVIDER
                _stage(run_id, "wave1", "running", "汇总三类证据、可比口径与待验证门槛" if new_method else "计算完整排名、指标贡献、权重敏感性与模型解释")
                result = _analyze(run_id, 1, bundle, brief)
                if result is None:
                    return
                new_method = result.get("selection_policy") == "evidence_candidate_review"
                eligible_rows = [row for row in result.get("ranking", []) if selectable_candidate(result, row)]
                if track != "category" and (
                    not eligible_rows or (not new_method and not result.get("recommendation", {}).get("category"))
                ):
                    _wait(run_id, "waiting_sources", "没有可进入下一波研究的具体商品证据，请补充数据", "wave1")
                    return
                _report(run_id, "wave1", "第一波三源证据与研究候选报告" if new_method else "第一波品类完整排名与选品报告", result, rows=result.get("ranking"))
                if use_llm and not new_method and result.get("recommendation", {}).get("llm_status") != "completed":
                    raise RuntimeError("DeepSeek选品解释未完成，已保存统计与排名；请检查配置/数据后恢复重试")
                _stage(run_id, "wave1", "completed", "证据候选和待验证门槛已保存；未计算未经验证的潜力综合分" if new_method else "完整排名和两张摘要云图已生成", result=result)
            if track == "category":
                _finish_research(run_id, "大类分类与候选分析完成")
                return
            state = _check(run_id)
            if not state.get("selected"):
                if (state["settings"].get("selection_mode") == "delegated"
                        and state["results"].get("wave1", {}).get("recommendation", {}).get("category")):
                    _delegated_selection(run_id)
                    state = _check(run_id)
                else:
                    _wait(run_id, "waiting_product_confirmation", "第一波证据已交付，请确认一个研究候选进入第二波；这不等于已通过销量、竞争或盈利验证", "selection")
                    _publish_live_acceptance(run_id)
                    return

        current_key = "collection_wave2"
        bundle2 = _collect(run_id, 2, brief)
        bundle2 = classify_bundle(bundle2, brief)
        if not _source_gate(run_id, bundle2, 2):
            return
        current_key = "survey_wave2"
        survey2 = _survey(run_id, wave=2)
        if survey2.get("status") == "disabled":
            bundle2["survey"] = survey2
        elif survey2.get("status") != "ready":
            def save_wave2_survey(s):
                if s["status"] == "cancelled":
                    raise Cancelled()
                s["results"]["survey_wave2"] = survey2
            store.mutate(run_id, save_wave2_survey)
            current = _check(run_id)
            if current["status"] != "waiting_survey":
                _wait(run_id, "waiting_survey", "第二波已选单品消费者问卷尚无可用答卷；第二波采集已保留，导入问卷结果后继续", "survey_wave2")
            return
        else:
            bundle2["survey"] = survey2
        current_key = "cleaning"
        bundle2 = _clean(run_id, 2, bundle2)
        bundle2 = _analysis_bundle(bundle2)
        if not bundle2.get("products"):
            _wait(run_id, "waiting_sources", "单品AI清洗后没有保留的相关商品，不能推断售价；请补充数据", current_key)
            return
        if not any(c.get("keep") for c in bundle2.get("comments", [])) and not state["settings"].get("allow_partial_sources", False):
            _wait(run_id, "waiting_sources", "单品清洗后缺少有效评论，无法形成痛点证据；请补充评论或明确以缺渠道结果继续", current_key)
            return
        _evidence_stages(run_id, 2, brief, bundle2)
        current_key = "wave2"
        state = _check(run_id)
        if not _done(state, "wave2"):
            _stage(run_id, "wave2", "running", "完整竞品、痛点、人群、价格和差异化分析")
            result = _analyze(run_id, 2, bundle2, brief)
            if result is None:
                return
            _report(run_id, "wave2", "第二波单品深挖与优化报告", result, rows=result.get("pain_ranking", []))
            if use_llm and result.get("concept", {}).get("llm_status") != "completed":
                raise RuntimeError("DeepSeek产品定义未完成，已保存统计明细；请恢复重试")
            _stage(run_id, "wave2", "completed", "单品分析、完整明细与摘要图已保存", result=result)

        current_key = "planning"
        state = _check(run_id)
        if not _done(state, "planning"):
            _stage(run_id, "planning", "running", "汇总产品定义与企划书，附完整来源和待验证事项")
            planning = {"selected": state["selected"], "brief": brief,
                        "selection_decision": state.get("selection_decision", state.get("decision")),
                        "industrial_wave2": state["results"].get("industrial_wave2"),
                        "sampling_wave2": state["results"].get("sampling_wave2"),
                        "wave2": state["results"]["wave2"],
                        "concept": state["results"]["wave2"].get("concept"),
                        "sources_wave2": state["results"]["collection_wave2"],
                        "survey": {k: v for k, v in (survey2 if track == "product" else survey).items() if k != "rows"},
                        "survey_wave2": {k: v for k, v in survey2.items() if k != "rows"},
                        "validation": {"prototype": "未执行：打样留接口", "launch": "未执行：上市留接口",
                                       "cost_and_roi": "待验证：本轮未使用企业成本，不能计算已验证利润/ROI"}}
            if track != "product":
                planning.update(
                    wave1=state["results"]["wave1"],
                    industrial_wave1=state["results"].get("industrial_wave1"),
                    sampling_wave1=state["results"].get("sampling_wave1"),
                    sources_wave1=state["results"]["collection_wave1"],
                    survey_wave1=planning["survey"],
                )
            from .design_handoff import get_design_brief
            # Cleaning results in run state are summaries. Read the currently
            # registered full snapshots so the static handoff retains original
            # comments and the same source identities as the live design view.
            planning["design_brief"] = get_design_brief(run_id)
            _report(run_id, "planning", "新品商品企划书", planning)
            _stage(run_id, "planning", "completed", "产品定义、设计衔接材料和企划书已交付；设计评审、打样/上市待执行",
                   result={**planning["validation"], "design_brief": planning["design_brief"]})
        _finish_research(run_id, "单品研究完成" if track == "product" else "双波流程完成")
    except Cancelled:
        _RAW_WORD_CACHES.pop(run_id, None)
        return
    except Exception as exc:
        failed_parent_key = current_key
        current_key = getattr(exc, "stage", current_key)
        message = store.redact(f"{type(exc).__name__}: {exc}")[:1200]
        try:
            _stage(run_id, current_key, "failed", message)
            def fail(s):
                if s["status"] == "cancelled":
                    raise Cancelled()
                # A nested provider error names its own stage. The enclosing
                # wave has stopped too; leaving it running would advertise a
                # live worker and block safe recovery of the failed task.
                if failed_parent_key != current_key:
                    parent = next((t for t in s["stages"] if t["key"] == failed_parent_key), None)
                    if parent is not None and parent.get("status") == "running":
                        parent.update(status="failed", message=message, finished_at=store.utcnow())
                        store.event(s, message, "error", stage=failed_parent_key)
                s["status"] = "failed"
                s["error"] = message
                store.event(s, message, "error", stage=current_key)
            store.mutate(run_id, fail)
            try:
                _publish_live_acceptance(run_id)
            except Exception as report_error:
                store.mutate(run_id, lambda s: store.event(s, "逐平台验收文件尚未生成：" + type(report_error).__name__, "warning"))
        except Cancelled:
            pass
        _RAW_WORD_CACHES.pop(run_id, None)


def start(run_id: str) -> dict:
    with _guard:
        state = store.get(run_id)
        if state.get("category_scope", {}).get("status") == "pending":
            raise ValueError("请先回答品类问题并确认研究范围；尚未启动采集或分析")
        if state["status"] == "waiting_product_confirmation":
            raise ValueError("请先确认具体选品")
        if state["status"] in ("cancelled", "completed", "completed_with_gaps"):
            raise ValueError("任务已经结束；新调研请创建新任务")
        future = _running.get(run_id)
        if state["status"] == "running" and (not future or future.done()):
            raise ValueError("任务正在其他执行器运行；请等待完成，服务异常中断后再恢复")
        if future and not future.done():
            # A user can confirm in the small interval between the worker saving
            # its waiting state and returning. Resume only after that worker exits.
            if state["status"] == "created":
                future.add_done_callback(lambda _: _continue_if_created(run_id))
            return state
        def begin(s):
            if s.get("category_scope", {}).get("status") == "pending":
                raise ValueError("研究范围尚未确认，不能启动")
            if s["status"] in ("cancelled", "completed", "completed_with_gaps", "waiting_product_confirmation"):
                raise ValueError("任务状态已变化，请刷新后检查确认节点或新建任务")
            store.claim_execution(s)
            s["status"] = "running"
            s.pop("error", None)
            s.pop("waiting_reason", None)
            store.event(s, "任务启动/恢复")
        state = store.mutate(run_id, begin)
        _running[run_id] = _pool.submit(execute, run_id)
        return state


def _continue_if_created(run_id: str) -> None:
    if store.get(run_id)["status"] == "created":
        start(run_id)


def _persist_collection_plan(s: dict, wave: int, payload: dict | None,
                             category: str, scope: dict, selected: str | None = None) -> None:
    if payload is None:
        return
    from .collection_plan import confirm_plan
    plan = confirm_plan(s, wave, payload, category, scope, selected)
    s.setdefault("collection_plans", {})[str(wave)] = plan
    store.event(s, f"第{wave}波采集计划已确认：{len(plan['keywords'])}个关键词，"
                   f"每平台目标{plan['target_comments_per_platform']}条评论")


def confirm_scope(run_id: str, category: str, description: str, geography: str,
                  exclusions: list[str], actor: str = "user", *,
                  collection_plan: dict | None = None) -> dict:
    from .scope import confirmed
    decision = confirmed(category, description, geography, exclusions)
    def choose(s):
        if s["status"] != "waiting_category_confirmation" or s.get("category_scope", {}).get("status") != "pending":
            raise ValueError("任务不在品类确认节点；已开始的研究请创建新任务修改范围")
        dispatch = s.get("agent_dispatch") or {}
        if dispatch.get("status") in ("queued", "running", "unknown") or dispatch.get("requires_reconciliation"):
            raise ValueError("内部调度仍在进行或待核对，暂不能修改研究范围")
        original = s["category_scope"].get("original_request", s["category"])
        s["category_scope"] = {**decision, "original_request": original,
                               "confirmed_by": actor, "confirmed_at": store.utcnow()}
        s["category"] = category.strip()
        track = s["settings"].get("research_track")
        if track and not collection_plan:
            raise ValueError("请先生成并确认采集关键词及样本范围")
        wave = 2 if track == "product" else 1
        selected = s["category"] if track == "product" else None
        _persist_collection_plan(s, wave, collection_plan, s["category"], s["category_scope"], selected)
        if selected:
            s["selected"] = selected
            s["selection_decision"] = {"selected": selected, "actor": actor, "method": "confirmed_product_scope",
                                       "confirmed_at": s["category_scope"]["confirmed_at"]}
        s["status"] = "created"
        s.pop("waiting_reason", None)
        stage = next(t for t in s["stages"] if t["key"] == "scope")
        stage.update(status="completed", message=f"已确认：{category.strip()}；{geography.strip()}", finished_at=store.utcnow())
        store.event(s, f"用户确认研究品类：{category.strip()}；地域：{geography.strip()}", actor=actor)
    state = store.mutate(run_id, choose)
    store.write_json(store.run_dir(run_id) / "confirmed_scope.json", state["category_scope"])
    _report(run_id, "scope", "品类与范围确认原始记录", {"confirmed_scope": state["category_scope"]})
    if state["settings"].get("research_track") == "product":
        if state["settings"].get("survey_enabled_wave2") is True:
            from .survey_workflow import schedule_generation
            schedule_generation(run_id, wave=2)
    elif state["settings"].get("survey_enabled") is True:
        from .survey_workflow import has_adopted_answers, schedule_generation
        if not has_adopted_answers(state):
            schedule_generation(run_id)
    return state


def confirm(run_id: str, selected: str, actor: str = "user", *, auto_start: bool = True,
            retry_saved: bool = False, collection_plan: dict | None = None) -> dict:
    from .analysis_gateway import selectable_candidate
    fresh_choice = {"value": True}
    def choose(s):
        fresh_choice["value"] = True
        decision = s.get("decision") or {}
        selection = next((t for t in s["stages"] if t["key"] == "selection"), None)
        saved_choice = (retry_saved and s["status"] == "created" and s.get("selected") == selected
                        and decision.get("selected") == selected and decision.get("actor") == actor
                        and selection is not None and selection.get("status") == "completed"
                        and "wave2" not in s["results"])
        if s["status"] != "waiting_product_confirmation" and not saved_choice:
            raise ValueError("任务状态已变化，不能确认选品")
        dispatch = s.get("agent_dispatch") or {}
        if dispatch.get("status") in {"queued", "running", "unknown"} or dispatch.get("requires_reconciliation"):
            raise ValueError("请等待内部调度结束或核对执行结果；选品尚未提交")
        # Validate the current ranking inside the same atomic mutation as the
        # human decision: a stale read must not admit an invalidated candidate.
        wave1 = s["results"].get("wave1", {})
        candidates = {str(r.get("category", r.get("name", ""))) for r in wave1.get("ranking", [])
                      if selectable_candidate(wave1, r)}
        if selected not in candidates:
            raise ValueError("请选择第一波排名中已有的产品，避免确认无证据候选")
        if saved_choice:
            fresh_choice["value"] = False
            return  # Retry admission only; never rewrite the saved human choice.
        _persist_collection_plan(s, 2, collection_plan, s["category"], s.get("category_scope", {}), selected)
        s["selected"] = selected
        s["status"] = "created"
        s.pop("waiting_reason", None)
        s["decision"] = {"selected": selected, "actor": actor, "time": store.utcnow()}
        stage = next(t for t in s["stages"] if t["key"] == "selection")
        stage.update(status="completed", message=f"已确认：{selected}", finished_at=store.utcnow())
        store.event(s, f"选品确认：{selected}", actor=actor)
    chosen = store.mutate(run_id, choose)
    if fresh_choice["value"]:
        _report(run_id, "selection", "选品确认原始记录", chosen.get("selection_decision", chosen.get("decision")))
        from .survey_workflow import schedule_generation
        schedule_generation(run_id, wave=2)
    # The public workbench records the human decision before handing the next
    # wave to the embedded Agent. Direct callers retain the original behavior.
    return start(run_id) if auto_start else chosen


def cancel(run_id: str) -> dict:
    def stop(s):
        if s["status"] in ("completed", "completed_with_gaps"):
            raise ValueError("已完成任务无需取消")
        s["status"] = "cancelled"
        for stage in s["stages"]:
            if stage["status"] == "running":
                stage["status"] = "skipped"
                stage["message"] = "用户取消；当前外部调用结束后停止"
        store.event(s, "用户取消任务", "warning")
    return store.mutate(run_id, stop)


def prepare_caption_resume(run_id: str, allow_partial_sources: bool | None = None) -> dict:
    """Explicitly migrate a live native-summary wait without recollecting commerce."""
    state = store.get(run_id)
    wave = 2 if state.get("selected") else 1
    platforms = [p for p in state["settings"].get("platforms", [])
                 if p in {"douyin", "bilibili", "xiaohongshu"}]
    return prepare_source_retry(run_id, wave, platforms, caption_resume=True,
                                allow_partial_sources=allow_partial_sources)


def prepare_sampling_append(run_id: str, wave: int, platforms: list[str],
                            comments_per_item: int, keywords: list[str] | None = None,
                            items_per_keyword: int | None = None) -> dict:
    """Schedule a separate append operation; never reuse destructive retry semantics."""
    import hashlib
    from .sampling_append import validate_request
    with _guard:
        future = _running.get(run_id)
        if future and not future.done():
            raise ValueError("当前任务工作线程仍在执行，不能并发追加采样")
        def prepare(s):
            checked = validate_request(s, wave, platforms, comments_per_item, keywords, items_per_keyword)
            if (s.get("execution_owner") or {}).get("state") == "running":
                raise ValueError("仍有执行器持有任务，不能并发追加采样")
            if wave == 1 and (store.run_dir(run_id) / "bundle_w2.json").exists():
                raise ValueError("第二波原始证据已存在，不能隐式重算第一波选品")
            raw = store.run_dir(run_id) / f"bundle_w{wave}.json"
            if not raw.is_file():
                raise ValueError("该波原始采集尚未保存，无法追加采样")
            original_bytes = raw.read_bytes()
            original = json.loads(original_bytes.decode("utf-8"))
            if original.get("synthetic") or any(r.get("synthetic") for kind in ("products", "comments", "videos") for r in original.get(kind, [])):
                raise ValueError("真实追加采样拒绝混入模拟证据")
            request_id = uuid.uuid4().hex
            snapshot = store.run_dir(run_id) / "history" / f"before_sampling_append_w{wave}_{request_id}.json"
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            with snapshot.open("xb") as stream:
                stream.write(original_bytes)
            store.write_json(snapshot.with_name(snapshot.stem + "_state.json"),
                {k: copy.deepcopy(s.get(k)) for k in ("results", "artifacts", "settings", "selected", "status")})
            s["sampling_append_request"] = {**checked, "id": request_id, "requested_at": store.utcnow(),
                "status": "pending", "snapshot_path": str(snapshot),
                "snapshot_sha256": hashlib.sha256(original_bytes).hexdigest(),
                "settings_snapshot": copy.deepcopy(s["settings"]), "previous_status": s["status"]}
            keys = {f"collection_wave{wave}", f"videos_wave{wave}", f"products_cleaning_wave{wave}",
                    f"expectations_wave{wave}", f"evidence_wave{wave}", f"sampling_wave{wave}",
                    f"industrial_wave{wave}", f"scoring_wave{wave}", f"wave{wave}", "acceptance",
                    "cleaning_wave1" if wave == 1 else "cleaning"}
            keys.update(f"content_review_w{wave}_{p}" for p in checked["platforms"])
            keys.update({"taxonomy_wave1", "product_form_discovery", "selection"} if wave == 1 else {"planning"})
            for key in keys:
                s["results"].pop(key, None)
            s["artifacts"] = [a for a in s["artifacts"] if a.get("stage") not in keys]
            for stage in s["stages"]:
                if stage["key"] in keys:
                    stage.update(status="pending", message="追加采样后重算本波证据", started_at=None, finished_at=None)
            for progress_key in ("cleaning_progress", "expectation_progress"):
                s.get(progress_key, {}).pop(f"wave{wave}", None)
            s["status"] = "interrupted"
            s.pop("error", None)
            s.pop("waiting_reason", None)
            store.event(s, f"第{wave}波追加采样已排队；原证据保留快照，检查点不代表总上限")
        return store.mutate(run_id, prepare)


def prepare_source_retry(run_id: str, wave: int, platforms: list[str], *,
                         caption_resume: bool = False, allow_partial_sources: bool | None = None) -> dict:
    """Invalidate only one wave after scheduling an immutable live source retry."""
    import hashlib
    from .collectors import _SOURCE_RETRY_PLATFORMS
    if type(wave) is not int or wave not in {1, 2}:
        raise ValueError("来源重试波次只能是1或2")
    if not platforms or any(p not in _SOURCE_RETRY_PLATFORMS for p in platforms):
        raise ValueError("请明确选择支持的来源平台")
    requested = sorted(set(platforms))
    with _guard:
        future = _running.get(run_id)
        if future and not future.done():
            raise ValueError("当前任务工作线程仍在执行，不能并发重试来源")
        def prepare(s):
            dispatch = s.get("agent_dispatch") or {}
            if (s["status"] == "running" or dispatch.get("status") in {"pending", "queued", "running", "unknown"}
                    or dispatch.get("requires_reconciliation")):
                raise ValueError("请等待当前执行结束或核对调度状态，再重试来源节点")
            if s["status"] in {"completed", "completed_with_gaps", "cancelled"}:
                raise ValueError("已结束任务不可重试来源，请创建新任务")
            if caption_resume and (s["status"] != "waiting_video_fallback"
                    or s["settings"].get("video_fallback", "native_only") != "native_only"
                    or wave != (2 if s.get("selected") else 1)
                    or set(requested) - {"douyin", "bilibili", "xiaohongshu"}):
                raise ValueError("任务已变化；仅支持明确恢复原生总结等待任务并改用发布文案")
            if s.get("source_retry_request") or s.get("comment_retry_request") or s.get("sampling_append_request"):
                raise ValueError("已有未完成重试请求，请先恢复或完成该请求")
            if s["mode"] != "live" or s.get("synthetic") or s.get("category_scope", {}).get("status") != "confirmed":
                raise ValueError("真实研究范围须先确认，来源重试不能用于模拟任务")
            if set(requested) - set(s["settings"].get("platforms", [])):
                raise ValueError("不能重试未在本任务启用的平台")
            if wave == 1 and (s.get("selected") or "wave2" in s["results"] or (store.run_dir(run_id) / "bundle_w2.json").exists()):
                raise ValueError("已进入第二波的任务不能隐式重算第一波选品")
            if wave == 2 and not s.get("selected"):
                raise ValueError("第二波来源重试需要已选定具体产品")
            raw = store.run_dir(run_id) / f"bundle_w{wave}.json"
            if not raw.is_file():
                raise ValueError("该波原始采集尚未保存，无法重试来源")
            original_bytes = raw.read_bytes()
            original = json.loads(original_bytes.decode("utf-8"))
            if original.get("synthetic") or any(r.get("synthetic") for k in ("products", "comments", "videos") for r in original.get(k, [])):
                raise ValueError("真实来源重试拒绝含合成数据的原始采集")
            request_id = uuid.uuid4().hex
            snapshot = store.run_dir(run_id) / "history" / f"before_source_retry_w{wave}_{request_id}.json"
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            with snapshot.open("xb") as stream:
                stream.write(original_bytes)
            s["source_retry_request"] = {"id": request_id, "wave": wave, "platforms": requested,
                "requested_at": store.utcnow(), "status": "pending", "snapshot_path": str(snapshot),
                "snapshot_sha256": hashlib.sha256(original_bytes).hexdigest(), "previous_status": s["status"],
                "policy": "search_then_content_review_then_task_enabled_comments",
                "collect_ecommerce_reviews": bool(s["settings"].get("collect_ecommerce_reviews") and
                                                   set(requested) & {"jd", "taobao", "tmall"})}
            if caption_resume:
                s["settings"]["video_fallback"] = "caption"
                s["source_retry_request"]["policy_change"] = {"from": "native_only", "to": "caption"}
                store.event(s, "用户指定改用发布标题或文案；旧社媒证据保留快照，重新审核后才采评论")
                if allow_partial_sources is not None:
                    s["settings"]["allow_partial_sources"] = allow_partial_sources
                    store.event(s, f"用户指定缺渠道继续：{allow_partial_sources}")
            previous_progress = {}
            for progress_key in ("cleaning_progress", "expectation_progress"):
                progress_by_wave = s.get(progress_key)
                if isinstance(progress_by_wave, dict) and f"wave{wave}" in progress_by_wave:
                    previous_progress[progress_key] = progress_by_wave.pop(f"wave{wave}")
            if previous_progress:
                s["source_retry_request"]["previous_progress"] = previous_progress
            keys = {f"collection_wave{wave}", f"videos_wave{wave}", f"products_cleaning_wave{wave}",
                    f"expectations_wave{wave}", f"evidence_wave{wave}", f"sampling_wave{wave}", f"industrial_wave{wave}", f"scoring_wave{wave}", f"wave{wave}", "acceptance"}
            keys.update(f"content_review_w{wave}_{p}" for p in requested)
            keys.add("cleaning_wave1" if wave == 1 else "cleaning")
            keys.update({"taxonomy_wave1", "product_form_discovery", "selection"} if wave == 1 else {"planning"})
            for key in keys:
                s["results"].pop(key, None)
            s["artifacts"] = [a for a in s["artifacts"] if a.get("stage") not in keys]
            for stage in s["stages"]:
                if stage["key"] in keys:
                    stage.update(status="pending", message="指定来源重试后重算本波下游", started_at=None, finished_at=None)
            progress = s.setdefault("collection_progress", {}).setdefault(f"wave{wave}", {})
            for platform in requested:
                progress[platform] = {"platform": platform, "phase": "retry_pending", "source_retry_id": request_id,
                                      "message": "等待指定来源重试；旧证据已保存为不可变快照"}
            s["status"] = "interrupted"
            s.pop("error", None)
            s.pop("waiting_reason", None)
            store.event(s, f"第{wave}波仅重试来源：" + "、".join(requested) + "；不重复导入历史数据，保留问卷与其他波次")
        return store.mutate(run_id, prepare)


def prepare_comment_retry(run_id: str, platforms: list[str]) -> dict:
    """Schedule a durable first-wave node retry without selecting a product."""
    from .comment_recovery import PLATFORMS
    if not platforms or any(p not in PLATFORMS for p in platforms):
        raise ValueError("请明确选择支持的评论平台")
    with _guard:
        def prepare(s):
            if s.get("sampling_append_request"):
                raise ValueError("已有追加采样请求，请先完成或恢复该请求")
            dispatch = s.get("agent_dispatch") or {}
            if (s["status"] == "running" or dispatch.get("status") in {"queued", "running", "unknown"}
                    or dispatch.get("requires_reconciliation")):
                raise ValueError("请等待当前执行结束或核对调度状态，再重试评论节点")
            if s["status"] in {"completed", "completed_with_gaps", "cancelled"} or s.get("selected"):
                raise ValueError("仅支持尚未选定具体产品的第一波任务")
            if s["mode"] != "live" or s.get("category_scope", {}).get("status") == "pending":
                raise ValueError("真实研究范围须先确认")
            if set(platforms) - set(s["settings"].get("platforms", [])):
                raise ValueError("不能重试未在本任务启用的平台")
            if not s["settings"].get("collect_ecommerce_reviews", False) and set(platforms) & {"jd", "taobao", "tmall"}:
                raise ValueError("用户已停用电商评价，只能重试社交媒体评论")
            raw = store.run_dir(run_id) / "bundle_w1.json"
            if not raw.is_file():
                raise ValueError("原始采集尚未保存，无法只重试评论")
            request_id = uuid.uuid4().hex
            store.write_json(store.run_dir(run_id) / "history" / f"before_comment_retry_{request_id}.json",
                             json.loads(raw.read_text(encoding="utf-8")))
            s["comment_retry_request"] = {"id": request_id, "platforms": sorted(set(platforms)), "requested_at": store.utcnow()}
            keys = {"taxonomy_wave1", "products_cleaning_wave1", "cleaning_wave1", "wave1", "acceptance",
                    "evidence_wave1", "sampling_wave1", "industrial_wave1", "scoring_wave1"}
            for key in keys:
                s["results"].pop(key, None)
            s["artifacts"] = [a for a in s["artifacts"] if a.get("stage") not in keys]
            for stage in s["stages"]:
                if stage["key"] in keys or stage["key"] == "selection":
                    stage.update(status="pending", message="评论节点重试后重新分析", started_at=None, finished_at=None)
            s["status"] = "interrupted"
            s.pop("error", None)
            s.pop("waiting_reason", None)
            store.event(s, "仅重试平台评论：" + "、".join(sorted(set(platforms))) + "；复用已确认范围、内容审核与问卷")
        return store.mutate(run_id, prepare)


def update_collection_routes(run_id: str, collection_routes: dict) -> dict:
    """Save future acquisition choices without scheduling or rewriting evidence."""
    from .collectors import validate_collection_routes
    routes = validate_collection_routes(collection_routes)
    with _guard:
        future = _running.get(run_id)
        if future and not future.done():
            raise ValueError("当前任务工作线程仍在执行，不能并发切换采集方式")

        def change(s):
            dispatch = s.get("agent_dispatch") or {}
            if (s.get("status") in {"running", "queued", "active", "starting", "cancelling"}
                    or dispatch.get("status") in {"pending", "queued", "running", "active", "dispatching", "unknown"}
                    or dispatch.get("requires_reconciliation")):
                raise ValueError("请等待执行结束并核对调度状态，再切换采集方式")
            if (s.get("execution_owner") or {}).get("state") == "running":
                raise ValueError("仍有执行器持有任务，不能切换采集方式")
            if s.get("mode") != "live" or s.get("synthetic"):
                raise ValueError("采集方式仅用于真实采集任务")
            if any(s.get(key) for key in ("sampling_append_request", "source_retry_request", "comment_retry_request")):
                raise ValueError("已有未完成采集请求，请先完成或处理该请求后切换采集方式")
            before = copy.deepcopy(s["settings"].get("collection_routes", {}))
            after = {**before, **routes}
            if before == after:
                return
            s["settings"]["collection_routes"] = after
            s.setdefault("collection_route_history", []).append({"before": before, "after": copy.deepcopy(after),
                "changed_routes": dict(routes), "confirmed_at": store.utcnow(), "actor": "user"})
            store.event(s, "已保存平台采集方式；后续采集按新设置执行", collection_routes=routes)

        return store.mutate(run_id, change)


def update_feedback_policy(run_id: str, collect_ecommerce_reviews: bool, analyze_expectations: bool) -> dict:
    def change(s):
        future = _running.get(run_id)
        if future and not future.done():
            raise ValueError("当前任务工作线程仍在执行，不能并发更新反馈口径")
        dispatch = s.get("agent_dispatch") or {}
        if s["status"] == "running" or dispatch.get("status") in {"queued", "running", "unknown"} or dispatch.get("requires_reconciliation"):
            raise ValueError("请等待当前执行结束再更新反馈口径")
        if s["status"] in {"completed", "completed_with_gaps", "cancelled"} or s.get("selected"):
            raise ValueError("本接口用于第一波选品前调整研究口径")
        s["settings"].update(collect_ecommerce_reviews=collect_ecommerce_reviews, analyze_expectations=analyze_expectations)
        keys = {"cleaning_wave1", "wave1", "expectations_wave1", "acceptance",
                "evidence_wave1", "sampling_wave1", "industrial_wave1", "scoring_wave1"}
        for key in keys:
            s["results"].pop(key, None)
        s["artifacts"] = [a for a in s["artifacts"] if a.get("stage") not in keys]
        for stage in s["stages"]:
            if stage["key"] in keys or stage["key"] == "selection":
                stage.update(status="pending", message="按新反馈口径重算", started_at=None, finished_at=None)
        s["status"] = "interrupted"
        s.pop("error", None)
        s.pop("waiting_reason", None)
        s.setdefault("policy_history", []).append({"collect_ecommerce_reviews": collect_ecommerce_reviews,
                "analyze_expectations": analyze_expectations, "retain_product_prices": True, "confirmed_at": store.utcnow(), "actor": "user"})
        store.event(s, "研究口径更新：电商品类、价格和销量保留；电商评价" + ("启用" if collect_ecommerce_reviews else "停用") +
                    "；消费者期望分析" + ("启用" if analyze_expectations else "停用"))
    return store.mutate(run_id, change)


def prepare_expectation_refresh(run_id: str) -> dict:
    """Refresh corrected semantic analysis without recollecting or choosing a product."""
    def change(s):
        future = _running.get(run_id)
        if future and not future.done():
            raise ValueError("当前任务工作线程仍在执行，不能并发复核分析")
        dispatch = s.get('agent_dispatch') or {}
        if s['status'] == 'running' or dispatch.get('status') in {'queued', 'running', 'unknown'} or dispatch.get('requires_reconciliation'):
            raise ValueError('请等待当前执行结束再复核分析')
        if s.get('selected') or s['status'] in {'completed', 'completed_with_gaps', 'cancelled'}:
            raise ValueError('只支持尚未选品的第一波语义复核')
        keys = {'expectations_wave1', 'wave1', 'acceptance', 'evidence_wave1', 'sampling_wave1', 'industrial_wave1', 'scoring_wave1'}
        for key in keys:
            s['results'].pop(key, None)
        s['artifacts'] = [a for a in s['artifacts'] if a.get('stage') not in keys]
        for stage in s['stages']:
            if stage['key'] in keys or stage['key'] == 'selection':
                stage.update(status='pending', message='语义复核后重新生成融合分析', started_at=None, finished_at=None)
        s['status'] = 'interrupted'
        s.pop('error', None)
        s.pop('waiting_reason', None)
        store.event(s, '软件修复后复核消费者期望；复用采集、问卷和评论清洗，不代替用户选品', actor='system')
    return store.mutate(run_id, change)


def invalidate_for_input(run_id: str, kind: str, input_item: dict | None = None, *,
                         survey_enabled: bool | None = None,
                         survey_enabled_wave2: bool | None = None) -> dict:
    def invalidate(s):
        dispatch = s.get("agent_dispatch") or {}
        if dispatch.get("status") in ("queued", "running", "unknown") or dispatch.get("requires_reconciliation"):
            raise ValueError("内部 Agent 调度尚未结束或需要核对，不能替换输入")
        if s["status"] == "running":
            raise ValueError("运行期间不能替换输入；请等待任务暂停")
        if s["status"] in ("completed", "completed_with_gaps", "cancelled"):
            raise ValueError("已结束任务不可替换输入，请创建新任务")
        track = s["settings"].get("research_track")
        if (track == "product" and kind == "survey") or (track == "category" and kind == "survey_wave2"):
            raise ValueError("请选择当前研究的问卷入口")
        if s.get("selected"):
            keys = {"collection_wave2", "videos_wave2", "products_cleaning_wave2", "cleaning", "wave2", "planning"}
        else:
            keys = {"collection_wave1", "videos_wave1", "products_cleaning_wave1", "cleaning_wave1", "wave1"}
        if kind == "survey":
            if survey_enabled is not None:
                if type(survey_enabled) is not bool:
                    raise ValueError("问卷开关须为布尔值")
                s["settings"]["survey_enabled"] = survey_enabled
            if s["settings"].get("survey_enabled", True) is False:
                if input_item is not None:
                    raise ValueError("本次未启用问卷，请先开启消费者问卷再选择结果表")
            incoming_source = (input_item or {}).get("survey_source") or {}
            if incoming_source:
                from .questionnaire import scope_hash
                current_questionnaire = s.get("questionnaire") or {}
                if (incoming_source.get("run_id") != run_id
                        or incoming_source.get("project_id") != s["project_id"]):
                    raise ValueError("问卷结果表不属于当前研究")
                if current_questionnaire and any(
                        incoming_source.get(source_key) != current_questionnaire.get(question_key)
                        for source_key, question_key in (("questionnaire_id", "id"),
                                                         ("questionnaire_version", "version"),
                                                         ("scope_hash", "scope_hash"))):
                    raise ValueError("问卷版本已改变，请重新选择结果表并核对题目列")
                if (incoming_source.get("scope_hash") and
                        incoming_source["scope_hash"] != scope_hash(s)):
                    raise ValueError("研究范围已改变，请重新选择结果表并核对题目列")
            # Questionnaire interest affects the ranking and human choice.
            keys = {"survey", "wave1", "selection", "collection_wave2", "videos_wave2", "products_cleaning_wave2",
                    "cleaning", "wave2", "planning"}
        elif kind == "survey_wave2":
            if survey_enabled_wave2 is not None:
                if type(survey_enabled_wave2) is not bool:
                    raise ValueError("第二波问卷开关须为布尔值")
                s["settings"]["survey_enabled_wave2"] = survey_enabled_wave2
            if s["settings"].get("survey_enabled_wave2", True) is False and input_item is not None:
                raise ValueError("本次未启用第二波问卷，请先开启消费者问卷再选择结果表")
            if not s.get("selected"):
                raise ValueError("请先确认具体产品，再导入第二波问卷答卷")
            incoming_source = ((input_item or {}).get("survey_source_wave2")
                               or (input_item or {}).get("survey_source") or {})
            if incoming_source:
                from .questionnaire import scope_hash
                current_questionnaire = s.get("questionnaire_wave2") or {}
                if (incoming_source.get("run_id") not in (None, run_id)
                        or incoming_source.get("project_id") not in (None, s["project_id"])):
                    raise ValueError("第二波问卷结果表不属于当前研究")
                for source_key, question_key in (("questionnaire_id", "id"),
                                                 ("questionnaire_version", "version"),
                                                 ("scope_hash", "scope_hash")):
                    if current_questionnaire and incoming_source.get(source_key) != current_questionnaire.get(question_key):
                        raise ValueError("第二波问卷版本已改变，请重新选择结果表并核对题目列")
                if (incoming_source.get("scope_hash")
                        and incoming_source["scope_hash"] != scope_hash(s, 2)):
                    raise ValueError("已选产品或研究范围已改变，请重新选择第二波问卷结果表")
            keys = {"survey_wave2", "expectations_wave2", "evidence_wave2", "sampling_wave2", "industrial_wave2",
                    "scoring_wave2", "wave2", "planning"}
        for wave in (1, 2):
            if f"wave{wave}" in keys:
                keys.update({f"evidence_wave{wave}", f"sampling_wave{wave}", f"industrial_wave{wave}", f"scoring_wave{wave}"})
        for stage in s["stages"]:
            if stage["key"] in keys:
                stage.update(status="pending", message="输入已更新，恢复时重新处理")
                stage.update(started_at=None, finished_at=None)
        for key in keys:
            s["results"].pop(key, None)
        s["artifacts"] = [a for a in s["artifacts"] if a.get("stage") not in keys]
        if kind == "survey" and survey_enabled is False:
            stage = next((item for item in s["stages"] if item["key"] == "survey"), None)
            if stage:
                stage.update(status="skipped", message="本次未启用消费者问卷", finished_at=store.utcnow())
            s["results"]["survey"] = {"status": "disabled", "rows": [], "sample_size": 0,
                                      "category": s["category"], "reason": "user_disabled", "limitations": []}
        if kind == "survey_wave2" and survey_enabled_wave2 is False:
            stage = next((item for item in s["stages"] if item["key"] == "survey_wave2"), None)
            result = {"status": "disabled", "rows": [], "sample_size": 0,
                      "category": s.get("selected"), "selected_product": s.get("selected"),
                      "wave": 2, "reason": "user_disabled", "limitations": [],
                      "prediction_status": "not_collected_by_choice",
                      "note": "本次未启用第二波消费者问卷。"}
            if stage:
                stage.update(status="skipped", message="本次未启用第二波消费者问卷", finished_at=store.utcnow())
            s["results"]["survey_wave2"] = result
            job = s.get("questionnaire_job_wave2")
            if isinstance(job, dict) and job.get("status") in {"queued", "running"}:
                job.update(status="disabled", message="本次未启用第二波消费者问卷", updated_at=store.utcnow())
        if kind == "survey":
            s.pop("waiting_reason", None)
        if kind == "survey" and s.get("selected"):
            s.setdefault("decision_history", []).append({**s.pop("decision", {}),
                "invalidated_at": store.utcnow(), "reason": "问卷更新，需要重新选品确认"})
            s["selected"] = None
            s.pop("selection_decision", None)
        if kind == "survey_wave2":
            s.pop("waiting_reason", None)
            if s["status"] == "waiting_survey":
                s["status"] = "created"
        if (s["status"] == "waiting_product_confirmation" or kind == "survey") and s.get("category_scope", {}).get("status") != "pending":
            s["status"] = "created"
        if input_item is not None:
            if kind == "survey":
                if s.get("survey_source"):
                    s.setdefault("survey_source_history", []).append(copy.deepcopy(s["survey_source"]))
                if input_item.get("survey_source"):
                    s["survey_source"] = copy.deepcopy(input_item["survey_source"])
                else:
                    s.pop("survey_source", None)
                s["survey_path"] = input_item["path"]
                if input_item.get("survey_codebook"):
                    s["settings"]["survey_codebook"] = copy.deepcopy(input_item["survey_codebook"])
            elif kind == "survey_wave2":
                if s.get("survey_source_wave2"):
                    s.setdefault("survey_source_wave2_history", []).append(copy.deepcopy(s["survey_source_wave2"]))
                source = (input_item.get("survey_source_wave2") or input_item.get("survey_source") or {})
                if source:
                    s["survey_source_wave2"] = copy.deepcopy(source)
                else:
                    s.pop("survey_source_wave2", None)
                s["survey_path_wave2"] = input_item["path"]
                codebook = input_item.get("survey_codebook_wave2") or input_item.get("survey_codebook")
                if codebook:
                    s["settings"]["survey_codebook_wave2"] = copy.deepcopy(codebook)
            s["inputs"].append(input_item)
            store.event(s, f"上传{kind}输入：{input_item['name']}")
        store.event(s, "输入更新；相关节点等待重新计算")
    return store.mutate(run_id, invalidate)
