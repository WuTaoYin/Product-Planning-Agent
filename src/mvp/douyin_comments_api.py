"""Software-facing endpoints for isolated Douyin comment jobs."""
from __future__ import annotations

import ipaddress
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mvp.services import douyin_comment_jobs as service

def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def require_local(request: Request):
    if not request.client or not _loopback(request.client.host) or not _loopback(request.url.hostname):
        raise HTTPException(403, detail=json.dumps({"error_code": "LOCAL_ACCESS_REQUIRED", "message": "评论任务仅允许本机访问。"}, ensure_ascii=False))
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        source = origin or referer
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        if fetch_site == "cross-site":
            raise HTTPException(403, detail=json.dumps({"error_code": "CROSS_SITE_REQUEST_REJECTED", "message": "请从本软件页面发起操作。"}, ensure_ascii=False))
        if source:
            try:
                parsed = urlsplit(source)
                source_port = parsed.port or (443 if parsed.scheme == "https" else 80)
                request_port = request.url.port or (443 if request.url.scheme == "https" else 80)
                accepted = parsed.scheme == request.url.scheme and parsed.hostname == request.url.hostname and source_port == request_port
            except ValueError:
                accepted = False
            if not accepted:
                raise HTTPException(403, detail=json.dumps({"error_code": "CROSS_SITE_REQUEST_REJECTED", "message": "请从本软件页面发起操作。"}, ensure_ascii=False))


router = APIRouter(prefix="/api/v1/douyin-comments", tags=["抖音评论采集"], dependencies=[Depends(require_local)])


class ParentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    run_id: str | None = None


class CollectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    run_id: str | None = None
    limit: int = Field(default=5, ge=1, le=100, strict=True)
    timeout_seconds: int = Field(default=30, ge=1, le=90, strict=True)


def error(exc):
    return JSONResponse(status_code=exc.status, content={"error_code": exc.code,
        "message": exc.message, "details": exc.details})


@router.get("/capabilities")
def capabilities():
    return service.capabilities()


@router.get("/status")
def status():
    return service.get_manager().status()


@router.get("/jobs")
def jobs(limit: int = Query(default=100, ge=1, le=1000)):
    rows = service.get_manager().list(limit)
    return {"jobs": rows, "count": len(rows)}


@router.get("/jobs/{job_id}")
def job_detail(job_id: str):
    try:
        return {"job": service.get_manager().get(job_id)}
    except service.JobError as exc:
        return error(exc)


@router.post("/parents/resolve")
def resolve_parent(payload: ParentRequest):
    try:
        return service.get_manager().resolve_parent(payload.url, payload.run_id)
    except service.JobError as exc:
        return error(exc)


@router.post("/jobs/import", status_code=202)
@router.post("/imports", status_code=202)
async def import_json(files: list[UploadFile] = File(...)):
    if not 1 <= len(files) <= service.MAX_FILES:
        for upload in files:
            await upload.close()
        return error(service.JobError("UPLOAD_COUNT_EXCEEDED", "每次可上传 1–10 个 JSON 文件。"))
    contents, total = [], 0
    try:
        for upload in files:
            # Read only bounded chunks, and never use supplied filenames as disk paths.
            chunks, size = [], 0
            while True:
                chunk = await upload.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                total += len(chunk)
                if size > service.MAX_FILE_BYTES or total > service.MAX_TOTAL_BYTES:
                    raise service.JobError("UPLOAD_TOO_LARGE", "单文件不得超过 10 MiB，总计不得超过 40 MiB。", 413)
                chunks.append(chunk)
            contents.append(b"".join(chunks))
        return {"job": service.get_manager().create_import(contents)}
    except service.JobError as exc:
        return error(exc)
    finally:
        for upload in files:
            await upload.close()


@router.post("/jobs/collect", status_code=202)
@router.post("/collections", status_code=202)
def collect(payload: CollectRequest):
    try:
        return {"job": service.get_manager().create_collect(**payload.model_dump())}
    except service.JobError as exc:
        return error(exc)


@router.get("/jobs/{job_id}/records")
def records(job_id: str, limit: int = Query(default=100, ge=1, le=1000)):
    try:
        return service.get_manager().records(job_id, limit)
    except service.JobError as exc:
        return error(exc)


@router.get("/jobs/{job_id}/artifacts/{artifact_id}")
def artifact(job_id: str, artifact_id: str):
    try:
        path, name = service.get_manager().artifact(job_id, artifact_id)
        return FileResponse(path, filename=name, media_type="application/octet-stream")
    except service.JobError as exc:
        return error(exc)
