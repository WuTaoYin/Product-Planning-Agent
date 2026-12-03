"""Single-tenant access boundary for the workbench and machine clients."""

from __future__ import annotations

import base64
import binascii
import hmac
import os
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _host(authority: str) -> str | None:
    try:
        value = urlsplit("//" + authority)
        if value.username or value.password or value.path or value.query or value.fragment:
            return None
        return value.hostname
    except ValueError:
        return None


def _credential(header: str) -> str:
    mode, _, value = header.partition(" ")
    if mode.lower() == "bearer":
        return value
    if mode.lower() == "basic":
        try:
            username, delimiter, password = base64.b64decode(value, validate=True).decode().partition(":")
        except (ValueError, UnicodeDecodeError, binascii.Error):
            return ""
        if username == "admin" and delimiter:
            return password
    return ""


def _error(status: int, message: str, *, challenge: bool = False):
    headers = {"Cache-Control": "no-store"}
    if challenge:
        headers["WWW-Authenticate"] = 'Basic realm="Product planning", charset="UTF-8"'
    return JSONResponse({"message": message}, status_code=status, headers=headers)


async def enforce_access(request: Request, call_next):
    authority = request.headers.get("host", "")
    hostname = _host(authority)
    token = os.environ.get("MVP_ENTERPRISE_TOKEN", "")
    allowed = set(LOCAL_HOSTS)
    if token:
        allowed.update(item.strip().lower() for item in os.environ.get("MVP_ENTERPRISE_TRUSTED_HOSTS", "").split(",") if item.strip())
    if hostname not in allowed:
        return _error(400, "请求主机未配置")

    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site") == "cross-site":
            return _error(403, "请求来源与工作台不一致")
        if origin and origin.lower() not in {"http://" + authority.lower(), "https://" + authority.lower()}:
            return _error(403, "请求来源与工作台不一致")

    if token:
        if request.url.path != "/api/v1/health":
            supplied = _credential(request.headers.get("authorization", ""))
            if not hmac.compare_digest(supplied.encode(), token.encode()):
                return _error(401, "需要企业访问凭据", challenge=True)
            request.state.enterprise_authenticated = True
    elif request.client is None or request.client.host not in LOCAL_HOSTS:
        return _error(403, "本地模式仅接受环回连接")
    return await call_next(request)
