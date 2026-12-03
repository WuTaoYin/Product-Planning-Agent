"""Independent optional questionnaire generation for each research wave."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import store

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="questionnaire")
_lock = threading.RLock()
_jobs = {}
_job_ids = {}
_ACTIVE = {"queued", "running"}


def _validate_wave(wave):
    if type(wave) is not int or wave not in (1, 2):
        raise ValueError("问卷波次只能是1或2")


def _key(run_id, wave):
    return run_id if wave == 1 else f"{run_id}:wave2"


def _job_field(wave):
    return "questionnaire_job" if wave == 1 else "questionnaire_job_wave2"


def _local_active(run_id, job, wave=1):
    key = _key(run_id, wave)
    future = _jobs.get(key)
    return bool(future and not future.done() and _job_ids.get(key) == job.get("id"))


def recover_interrupted(run_id: str, wave: int = 1) -> dict:
    """Offer a retry only when the persisted worker is confirmed to have died."""
    _validate_wave(wave)
    from . import questionnaire
    field = _job_field(wave)
    with _lock:
        state = store.get(run_id)
        observed = state.get(field) or {}
        if (observed.get("status") not in _ACTIVE or _local_active(run_id, observed, wave)
                or store.execution_owner_status(observed.get("owner")) != "dead"):
            return state

        def recover(current):
            job = current.get(field) or {}
            if (job.get("id") != observed.get("id") or job.get("owner") != observed.get("owner")
                    or job.get("status") not in _ACTIVE or _local_active(run_id, job, wave)
                    or store.execution_owner_status(job.get("owner")) != "dead"):
                return
            now = store.utcnow()
            job.update(status="interrupted", updated_at=now, interrupted_at=now,
                       message="问卷生成进程已退出，本次生成已中断；可点击生成问卷重新尝试。")
        return store.mutate(run_id, recover)


def has_adopted_answers(state: dict, wave: int = 1) -> bool:
    """A new question version must not silently reinterpret adopted answers."""
    _validate_wave(wave)
    if wave == 1:
        return bool(state.get("survey_source") or state.get("survey_path")
                    or any(item.get("kind") == "survey" for item in state.get("inputs", []))
                    or state.get("results", {}).get("survey", {}).get("status") == "ready")
    return bool(state.get("survey_source_wave2") or state.get("survey_path_wave2")
                or any(item.get("kind") == "survey_wave2" for item in state.get("inputs", []))
                or state.get("results", {}).get("survey_wave2", {}).get("status") == "ready")


def _transition(run_id, job_id, scope_identity, status, message=None, wave=1):
    """Only the current generation job for this wave may publish its state."""
    from . import questionnaire
    field = _job_field(wave)
    accepted = [False]
    def update(current):
        job = current.get(field) or {}
        if job.get("id") != job_id:
            return
        if not questionnaire.is_enabled(current, wave):
            job.update(status="disabled", updated_at=store.utcnow())
            return
        if questionnaire.scope_hash(current, wave) != scope_identity:
            job.update(status="cancelled", message="研究范围或已选产品已改变，请生成当前范围的问卷", updated_at=store.utcnow())
            return
        job.update(status=status, updated_at=store.utcnow())
        if message:
            job["message"] = message
        else:
            job.pop("message", None)
        accepted[0] = True
    store.mutate(run_id, update)
    return accepted[0]


def schedule_generation(run_id: str, *, refresh: bool = False, wave: int = 1):
    from . import questionnaire
    _validate_wave(wave)
    field, key = _job_field(wave), _key(run_id, wave)
    with _lock:
        state = recover_interrupted(run_id, wave)
        if not questionnaire.is_enabled(state, wave):
            return None
        if wave == 2 and not state.get("selected"):
            raise ValueError("请先确认具体产品，再生成第二波问卷")
        if state.get("category_scope", {}).get("status") == "pending":
            return None
        if state["status"] in {"completed", "completed_with_gaps", "cancelled"} and not questionnaire.allows_supplement(state, wave):
            return None
        saved = questionnaire.status(run_id, wave)
        if not refresh and saved.get("txt_path") and saved.get("scope_current", True):
            return None
        if has_adopted_answers(state, wave):
            raise ValueError("已采用问卷结果表，不能更换题目版本；请新建研究版本后重新生成问卷")
        existing = _jobs.get(key)
        current_job = state.get(field) or {}
        if current_job.get("status") in _ACTIVE and _local_active(run_id, current_job, wave):
            return existing
        if current_job.get("status") in _ACTIVE:
            return None
        job_id, identity = uuid.uuid4().hex, questionnaire.scope_hash(state, wave)
        queued = [False]
        def queue(current):
            queued[0] = False
            if not questionnaire.is_enabled(current, wave) or questionnaire.scope_hash(current, wave) != identity:
                raise ValueError("研究范围或问卷设置已改变，请刷新后重试")
            if wave == 2 and not current.get("selected"):
                raise ValueError("请先确认具体产品，再生成第二波问卷")
            if current.get("category_scope", {}).get("status") == "pending":
                raise ValueError("请先确认研究品类与范围")
            if current["status"] in {"completed", "completed_with_gaps", "cancelled"} and not questionnaire.allows_supplement(current, wave):
                raise ValueError("已结束研究请创建新研究版本")
            if has_adopted_answers(current, wave):
                raise ValueError("已采用问卷结果表，不能更换题目版本")
            if (current.get(field) or {}).get("status") in _ACTIVE:
                return
            current[field] = {"id": job_id, "status": "queued", "scope_hash": identity,
                              "wave": wave, "owner": store._current_execution_owner(), "updated_at": store.utcnow()}
            queued[0] = True
        store.mutate(run_id, queue)
        if not queued[0]:
            return None
        _job_ids[key] = job_id

        def generate():
            try:
                if not _transition(run_id, job_id, identity, "running", wave=wave):
                    return
                questionnaire.generate(run_id, refresh=refresh, wave=wave)
                _transition(run_id, job_id, identity, "completed", wave=wave)
            except Exception as error:
                _transition(run_id, job_id, identity, "failed", store.redact(str(error))[:500], wave=wave)

        future = _pool.submit(generate)
        _jobs[key] = future
        return future


def set_enabled(run_id: str, enabled: bool, wave: int = 1) -> dict:
    from . import engine, questionnaire
    _validate_wave(wave)
    if type(enabled) is not bool:
        raise ValueError("问卷开关须为布尔值")
    with _lock:
        state = store.get(run_id)
        setting = "survey_enabled" if wave == 1 else "survey_enabled_wave2"
        if state["settings"].get(setting, True) == enabled:
            return state
        if questionnaire.allows_supplement(state, wave):
            def set_supplement(current):
                if not questionnaire.allows_supplement(current, wave):
                    raise ValueError("当前研究状态已改变，请刷新后重试")
                current["settings"][setting] = enabled
                job = current.get(_job_field(wave)) or {}
                if not enabled and job.get("status") in _ACTIVE:
                    job.update(status="disabled", updated_at=store.utcnow())
                store.event(current, "已启用单品消费者问卷" if enabled else "已关闭单品消费者问卷", stage="survey_wave2")
            state = store.mutate(run_id, set_supplement)
            if enabled and not has_adopted_answers(state, wave):
                schedule_generation(run_id, wave=wave)
                state = store.get(run_id)
            return state
        second_wave_waiting = False
        if wave == 2 and not enabled and state.get("selected"):
            survey_stage = next((stage for stage in state.get("stages", [])
                                 if stage.get("key") == "survey_wave2"), {})
            survey_result = state.get("results", {}).get("survey_wave2", {})
            second_wave_waiting = (
                state.get("status") == "waiting_survey"
                or (state.get("status") == "interrupted"
                    and survey_stage.get("status") == "waiting"
                    and survey_result.get("status") in {"awaiting_answers", "awaiting_responses"})
            )
        invalidation = ({"survey_enabled": enabled} if wave == 1 else {"survey_enabled_wave2": enabled})
        state = engine.invalidate_for_input(run_id, "survey" if wave == 1 else "survey_wave2", **invalidation)
        job_field = _job_field(wave)
        if not enabled:
            state = store.mutate(run_id, lambda current: current.update({job_field: {
                "id": uuid.uuid4().hex, "status": "disabled", "wave": wave, "updated_at": store.utcnow()}}))
            if second_wave_waiting:
                return engine.start(run_id)
        else:
            if not has_adopted_answers(state, wave):
                schedule_generation(run_id, wave=wave)
            state = store.get(run_id)
        return state
