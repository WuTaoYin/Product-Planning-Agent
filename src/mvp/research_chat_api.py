"""Local research conversations, rich artifacts and resumable model turns."""
from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from mvp.services import research_chat as service


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def require_local(request: Request):
    """The action-capable assistant shares the workbench's local trust boundary."""
    if not request.client or not _loopback(request.client.host) or not _loopback(request.url.hostname):
        raise HTTPException(403, "研究聊天仅允许本机访问。")
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(403, "请从本软件页面发起聊天操作。")
    source = request.headers.get("origin") or request.headers.get("referer")
    if source:
        try:
            origin = urlsplit(source)
            port = origin.port or (443 if origin.scheme == "https" else 80)
            current_port = request.url.port or (443 if request.url.scheme == "https" else 80)
            valid = (origin.scheme == request.url.scheme and origin.hostname == request.url.hostname
                     and port == current_port and not origin.username and not origin.password)
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(403, "请从本软件页面发起聊天操作。")


router = APIRouter(prefix="/api/v1/research/runs/{run_id}/chat", tags=["研究结果问答"],
                   dependencies=[Depends(require_local)])


class ConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=120)
    permission_mode: Literal["read_only", "research_full"] = "research_full"


class PermissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    permission_mode: Literal["read_only", "research_full"]


class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(default="", max_length=32000)
    client_message_id: str = Field(min_length=1, max_length=100)
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, str(exc).strip("'")) from exc
    except ValueError as exc:
        raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(getattr(exc, "status", 409), str(exc)) from exc


@router.get("/capabilities")
def capabilities(run_id: str):
    return _call(service.capabilities, run_id)


@router.get("/conversations")
def conversations(run_id: str):
    return _call(service.list_conversations, run_id)


@router.post("/conversations", status_code=201)
def create_conversation(run_id: str, payload: ConversationRequest):
    return _call(service.create_conversation, run_id, payload.title, payload.permission_mode)


@router.get("/conversations/{conversation_id}")
def conversation(run_id: str, conversation_id: str):
    return _call(service.get_conversation, run_id, conversation_id)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(run_id: str, conversation_id: str):
    return _call(service.delete_conversation, run_id, conversation_id)


@router.delete("/conversations/{conversation_id}/messages")
def clear_conversation(run_id: str, conversation_id: str):
    return _call(service.clear_conversation, run_id, conversation_id)


@router.delete("/conversations/{conversation_id}/turns/{turn_id}")
def delete_turn(run_id: str, conversation_id: str, turn_id: str):
    return _call(service.delete_turn, run_id, conversation_id, turn_id)


@router.patch("/conversations/{conversation_id}/permissions")
def change_permissions(run_id: str, conversation_id: str, payload: PermissionRequest):
    return _call(service.update_permissions, run_id, conversation_id, payload.permission_mode)


@router.post("/conversations/{conversation_id}/messages", status_code=202)
def send_message(run_id: str, conversation_id: str, payload: MessageRequest):
    return _call(service.send_message, run_id, conversation_id, payload.content,
                 payload.client_message_id, payload.attachment_ids)


@router.get("/turns/{turn_id}/events")
def turn_events(run_id: str, turn_id: str, after: int = Query(default=0, ge=0)):
    # Validate before beginning the response; later events are resumable by sequence.
    _call(service.events, run_id, turn_id, after)

    def stream():
        for event in service.stream_events(run_id, turn_id, after):
            if isinstance(event, str):
                yield event if event.endswith("\n") else event + "\n"
            else:
                import json
                yield json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/turns/{turn_id}/stop")
def stop_turn(run_id: str, turn_id: str):
    return _call(service.stop_turn, run_id, turn_id)


@router.post("/attachments", status_code=201)
async def upload_attachment(run_id: str, file: UploadFile = File(...)):
    maximum = getattr(service, "MAX_ATTACHMENT_BYTES", 30 * 1024 * 1024)
    chunks, size = [], 0
    try:
        while chunk := await file.read(65536):
            size += len(chunk)
            if size > maximum:
                raise HTTPException(413, f"附件不得超过 {maximum // (1024 * 1024)} MiB。")
            chunks.append(chunk)
        return _call(service.upload_attachment, run_id, file.filename or "attachment",
                     b"".join(chunks), file.content_type or "application/octet-stream")
    finally:
        await file.close()


def _file_response(run_id, attachment_id, preview):
    item = _call(service.get_attachment, run_id, attachment_id, preview=preview)
    if isinstance(item, tuple):
        path, item = item
    else:
        path = item["path"]
    path = Path(path)
    name = item.get("name", path.name)
    mime = item.get("mime_type", item.get("media_type", "application/octet-stream"))
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    if preview:
        if mime == "text/html":
            headers["Content-Security-Policy"] = (
                "sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                "font-src 'self' data:; media-src 'self' blob:; connect-src 'none'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
            )
        elif not (mime.startswith(("image/", "audio/", "video/")) or mime == "application/pdf"):
            mime = "text/plain; charset=utf-8"
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; frame-ancestors 'self'"
        # SVG can contain scripts; its preview is always sandboxed too.
        if mime == "image/svg+xml":
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"
        headers["Content-Disposition"] = "inline"
        return FileResponse(path, media_type=mime, headers=headers)
    return FileResponse(path, media_type=mime, filename=name, headers=headers)


@router.get("/attachments/{attachment_id}")
def attachment(run_id: str, attachment_id: str):
    return _file_response(run_id, attachment_id, False)


@router.get("/attachments/{attachment_id}/preview")
def preview_attachment(run_id: str, attachment_id: str):
    return _file_response(run_id, attachment_id, True)
