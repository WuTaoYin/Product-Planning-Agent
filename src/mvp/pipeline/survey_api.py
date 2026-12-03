"""Local questionnaire, native answer-file selection and traceable imports."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from mvp.research_chat_api import require_local
from . import store
from .api import _handle

router = APIRouter(prefix="/api/v1/research/runs/{run_id}/questionnaire", tags=["消费者问卷"],
                   dependencies=[Depends(require_local)])


class Toggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class ImportSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection_id: str = Field(min_length=1, max_length=100)
    sheet_name: str | None = Field(default=None, max_length=200)
    mapping: dict | None = None
    track_source_changes: StrictBool = True


def _wave(wave):
    if type(wave) is not int or wave not in (1, 2):
        raise HTTPException(400, "问卷波次只能是1或2")
    return wave


@router.get("")
def status(run_id: str, wave: int = 1):
    from . import questionnaire, survey_sources
    from .survey_workflow import recover_interrupted
    wave = _wave(wave)
    state = _handle(recover_interrupted, run_id, wave)
    job_field = "questionnaire_job" if wave == 1 else "questionnaire_job_wave2"
    return {"questionnaire": _handle(questionnaire.status, run_id, wave),
            "job": state.get(job_field),
            **_handle(survey_sources.status, run_id, check=False, wave=wave)}


@router.patch("/enabled")
def toggle(run_id: str, payload: Toggle, wave: int = 1):
    from .survey_workflow import set_enabled
    wave = _wave(wave)
    return {"run": _handle(set_enabled, run_id, payload.enabled, wave=wave)}


@router.post("/generate", status_code=202)
def generate(run_id: str, refresh: bool = False, wave: int = 1):
    from .survey_workflow import schedule_generation
    wave = _wave(wave)
    state = _handle(store.get, run_id)
    from . import questionnaire
    if not questionnaire.is_enabled(state, wave):
        raise HTTPException(400, f"请先开启第{wave}波消费者问卷")
    if wave == 1:
        if state.get("category_scope", {}).get("status") == "pending":
            raise HTTPException(409, "请先确认研究品类与范围")
    elif not state.get("selected"):
        raise HTTPException(409, "请先确认具体产品，再生成第二波问卷")
    if state["status"] in {"completed", "completed_with_gaps", "cancelled"} and not questionnaire.allows_supplement(state, wave):
        raise HTTPException(409, "已结束研究请创建新研究版本")
    _handle(schedule_generation, run_id, refresh=refresh, wave=wave)
    job_field = "questionnaire_job" if wave == 1 else "questionnaire_job_wave2"
    return {"job": store.get(run_id).get(job_field)}


@router.get("/download")
def download(run_id: str, wave: int = 1):
    from . import questionnaire
    wave = _wave(wave)
    info = _handle(questionnaire.status, run_id, wave)
    path = Path(info.get("txt_path") or "")
    if not info.get("txt_path") or not path.is_file() or not path.resolve().is_relative_to(store.run_dir(run_id).resolve()):
        raise HTTPException(404, "问卷 TXT 尚未生成")
    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=path.name,
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.post("/select-file")
def select_file(run_id: str, wave: int = 1):
    from . import survey_sources
    wave = _wave(wave)
    return _handle(survey_sources.choose_file, run_id, wave=wave)


@router.get("/selections/{selection_id}")
def preview(run_id: str, selection_id: str, sheet_name: str | None = None, wave: int = 1):
    from . import survey_sources
    wave = _wave(wave)
    return _handle(survey_sources.preview_selection, run_id, selection_id, sheet_name=sheet_name, wave=wave)


@router.post("/import")
def import_selection(run_id: str, payload: ImportSelection, wave: int = 1):
    from . import survey_sources
    wave = _wave(wave)
    return _handle(survey_sources.import_selection, run_id, **payload.model_dump(), wave=wave)


@router.get("/source")
def source(run_id: str, check: bool = False, wave: int = 1):
    from . import survey_sources
    wave = _wave(wave)
    return _handle(survey_sources.status, run_id, check=check, wave=wave)


@router.post("/source/reimport")
def reimport(run_id: str, wave: int = 1):
    from . import survey_sources
    wave = _wave(wave)
    return _handle(survey_sources.reimport, run_id, wave=wave)


@router.patch("/source/tracking")
def tracking(run_id: str, payload: Toggle, wave: int = 1):
    from . import survey_sources
    wave = _wave(wave)
    return _handle(survey_sources.set_tracking, run_id, payload.enabled, wave=wave)
