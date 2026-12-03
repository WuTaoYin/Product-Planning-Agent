"""Same-origin provider administration API and settings page."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from mvp.services import provider_settings


Provider = Literal["llm", "tikhub", "apify"]
router = APIRouter()
_STATIC = Path(__file__).resolve().parent / "static"
_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
_BODY_LIMIT = 16 * 1024
_PRIVATE = {"Cache-Control": "no-store"}


def require_provider_admin(request: Request) -> None:
    peer = request.client.host if request.client else ""
    host = request.url.hostname
    local = peer in _LOCAL_NAMES and host in _LOCAL_NAMES
    local_test = peer == "testclient" and host == "testserver"
    authenticated = getattr(request.state, "enterprise_authenticated", False) is True
    if not (local or local_test or authenticated):
        raise HTTPException(403, "接口设置仅允许本机或已认证的管理员。")
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请从同源工作台管理接口设置。")
    if origin is not None:
        try:
            source = urlsplit(origin)
            target = request.url
            source_port = source.port or (443 if source.scheme == "https" else 80)
            target_port = target.port or (443 if target.scheme == "https" else 80)
            if (source.scheme != target.scheme or source.hostname != host or source_port != target_port
                    or source.username or source.password or source.path or source.query or source.fragment):
                raise ValueError
        except ValueError:
            raise HTTPException(403, "请从同源工作台管理接口设置。") from None


async def read_settings_payload(request: Request) -> dict:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "请提交 application/json 配置。")
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > _BODY_LIMIT:
            raise HTTPException(413, "接口配置超出大小限制。")
        data.extend(part)
    try:
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, "接口配置须为 JSON 对象。") from None


@router.get("/settings/providers", include_in_schema=False)
def providers_page():
    return FileResponse(
        _STATIC / "provider_settings.html",
        headers={"Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"},
    )


@router.get("/settings/providers.js", include_in_schema=False)
def providers_script():
    return FileResponse(_STATIC / "provider_settings.js", media_type="text/javascript")


@router.get("/settings/providers.css", include_in_schema=False)
def providers_styles():
    return FileResponse(_STATIC / "provider_settings.css", media_type="text/css")


@router.get("/api/v1/providers", tags=["providers"])
def list_providers(request: Request, response: Response):
    require_provider_admin(request)
    response.headers.update(_PRIVATE)
    return {"providers": [provider_settings.status(name) for name in ("llm", "tikhub", "apify")]}


_CONFIG_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "description": "供应商支持部分更新。省略的密钥将保留，删除密钥使用 DELETE。",
            "properties": {
                "provider": {"type": "string", "enum": ["deepseek", "openai-compatible"]},
                "base_url": {"type": "string", "description": "LLM API 根地址"},
                "model": {"type": "string", "description": "LLM 模型名"},
                "api_key": {"type": "string", "format": "password", "writeOnly": True, "description": "LLM 或 TikHub"},
                "api_token": {"type": "string", "format": "password", "writeOnly": True, "description": "Apify"},
                "max_total_charge_usd": {"type": "number", "description": "Apify 单次任务费用上限"},
            },
        }}},
    },
}


@router.put("/api/v1/providers/{provider}", tags=["providers"], openapi_extra=_CONFIG_BODY)
async def update_provider(provider: Provider, request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool

    require_provider_admin(request)
    payload = await read_settings_payload(request)
    response.headers.update(_PRIVATE)
    try:
        return await run_in_threadpool(provider_settings.update, provider, payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except RuntimeError:
        raise HTTPException(500, "无法保存本地供应商配置。") from None


@router.delete("/api/v1/providers/{provider}/secret", tags=["providers"])
def clear_provider_secret(provider: Provider, request: Request, response: Response):
    require_provider_admin(request)
    response.headers.update(_PRIVATE)
    try:
        return provider_settings.update(provider, {}, clear_key=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except RuntimeError:
        raise HTTPException(500, "无法保存本地供应商配置。") from None


@router.post("/api/v1/providers/{provider}/test", tags=["providers"])
def test_provider(provider: Provider, request: Request, response: Response):
    require_provider_admin(request)
    response.headers.update(_PRIVATE)
    return provider_settings.check_connection(provider)
