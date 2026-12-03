"""Stable, versioned contracts for downstream vertical agents."""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from fastapi import Path as PathParameter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mvp.pipeline import analysis_gateway, design_handoff, store


router = APIRouter()
Wave = Annotated[int, PathParameter(ge=1, le=2)]


class ScoringResult(BaseModel):
    input_snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    provider_version: str = Field(min_length=1, max_length=100)
    status: Literal["completed"] = "completed"
    result_payload: dict
    evidence_refs: list[str] = Field(default_factory=list)


def _brief(run_id: str) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", run_id):
        raise HTTPException(404, "研究不存在")
    try:
        result = design_handoff.get_design_brief(run_id)
    except (ValueError, KeyError, FileNotFoundError) as error:
        raise HTTPException(404, "研究或设计简报不可用") from error
    footprints = [{field: item[field] for field in ("id", "kind", "name", "created_at") if field in item}
                  for item in result.get("input_footprints", [])]
    if "input_footprints" in result:
        result = {**result, "input_footprints": footprints}
    return result


@router.get("/api/v1/integrations", tags=["Enterprise integration"])
def integration_contract():
    return {
        "version": 1,
        "service": "product-planning-agent",
        "schema": "/openapi.json",
        "research": {"runs": "/api/v1/research/runs",
                     "inputs": "/api/v1/research/runs/{run_id}/inputs",
                     "outputs": "/api/v1/research/runs/{run_id}/artifacts/{artifact_id}"},
        "scoring": {"input": "/api/v1/integrations/research/{run_id}/scoring/{wave}/input",
                    "result": "/api/v1/integrations/research/{run_id}/scoring/{wave}/result"},
        "exports": {"design_brief": "/api/v1/integrations/design-briefs/{run_id}"},
    }


def _scoring_snapshot(state: dict, wave: int):
    if state.get("settings", {}).get("analysis_provider") != "external":
        raise HTTPException(409, "研究未选用外部评分")
    try:
        path = store.run_dir(state["id"])
        snapshot = json.loads((path / f"analysis_input_w{wave}.json").read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise HTTPException(404, "该波次的评分输入尚未生成") from error
    return path, snapshot


@router.get("/api/v1/integrations/research/{run_id}/scoring/{wave}/input", tags=["Enterprise integration"])
def external_scoring_input(run_id: str, wave: Wave):
    try:
        state = store.get(run_id)
    except (KeyError, ValueError) as error:
        raise HTTPException(404, "研究不存在") from error
    _, snapshot = _scoring_snapshot(state, wave)
    return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


@router.put("/api/v1/integrations/research/{run_id}/scoring/{wave}/result", tags=["Enterprise integration"])
def submit_external_scoring_result(run_id: str, wave: Wave, payload: ScoringResult):
    def stage_result(state):
        stage = next((item for item in state.get("stages", []) if item["key"] == f"scoring_wave{wave}"), {})
        if state.get("status") != "waiting_scoring" or stage.get("status") != "waiting":
            raise HTTPException(409, "研究当前未等待该波次的评分")
        path, snapshot = _scoring_snapshot(state, wave)
        data = payload.model_dump()
        try:
            analysis_gateway.validate_external_result(snapshot, data)
            store.write_json(path / f"external_result_w{wave}.json", data)
        except (ValueError, TypeError, analysis_gateway.ProviderNotReady) as error:
            raise HTTPException(422, "评分结果未通过输入快照、候选或证据校验") from error

    try:
        store.mutate(run_id, stage_result)
    except (KeyError, ValueError) as error:
        raise HTTPException(404, "研究不存在") from error
    return {"run_id": run_id, "wave": wave, "input_snapshot_id": payload.input_snapshot_id, "status": "ready_to_resume"}


@router.get("/api/v1/integrations/design-briefs/{run_id}", tags=["Enterprise integration"])
def download_brief(run_id: str):
    return JSONResponse({"design_brief": _brief(run_id)}, headers={
        "Content-Disposition": 'attachment; filename="design-brief.json"',
        "Cache-Control": "no-store",
    })


