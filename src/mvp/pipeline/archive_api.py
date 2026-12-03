"""Project files, run-owned downloads and browser-export persistence."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from mvp.research_chat_api import require_local
from . import archive, store
from .api import _handle

router = APIRouter(prefix="/api/v1/research", tags=["项目文件"], dependencies=[Depends(require_local)])


@router.get("/projects/{project_id}/files")
def project_files(project_id: int):
    return _handle(archive.project_files, project_id)


@router.get("/runs/{run_id}/files")
def run_files(run_id: str):
    return _handle(archive.run_files, run_id)


@router.get("/projects/{project_id}/files/{file_id}")
def project_download(project_id: int, file_id: str):
    item = _handle(archive.project_file_record, project_id, file_id)
    return FileResponse(item["path"], media_type=item.get("mime_type"), filename=item["name"],
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.get("/runs/{run_id}/files/{file_id}")
def download(run_id: str, file_id: str):
    item = _handle(archive.file_record, run_id, file_id)
    return FileResponse(item["path"], media_type=item.get("mime_type"), filename=item["name"],
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.post("/runs/{run_id}/files/open-folder")
def open_folder(run_id: str):
    return _handle(archive.open_folder, run_id)


@router.post("/runs/{run_id}/exports", status_code=201)
async def export(run_id: str, file: UploadFile = File(...)):
    content = await file.read(30 * 1024 * 1024 + 1)
    await file.close()
    if not content or len(content) > 30 * 1024 * 1024:
        raise HTTPException(413, "导出文件为空或超过30MB")
    return {"file": _handle(archive.save_export, run_id, file.filename or "导出.txt", content,
                           file.content_type or "application/octet-stream")}
