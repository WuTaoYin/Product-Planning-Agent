"""Edit the private settings consumed by the live provider adapters."""
from __future__ import annotations

import math
import os
import threading

import httpx

from mvp.pipeline import tikhub_comments, zen_ecommerce
from . import model_settings
from .provider_store import read_private_json, validate_secret, write_private_json


_LOCK = threading.RLock()
_MODEL_ENV_KEYS = ("MVP_LLM_API_KEY", "DEEPSEEK_API_KEY", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_API_TOKEN")
_ACCOUNT_ENDPOINTS = {
    "tikhub": "https://api.tikhub.io/api/v1/tikhub/user/get_user_info",
    "apify": "https://api.apify.com/v2/users/me",
}


def _collection_settings(provider: str):
    if provider == "tikhub":
        return tikhub_comments.settings_path(), "TIKHUB_API_KEY", "api_key"
    return zen_ecommerce.settings_path(), "APIFY_TOKEN", "api_token"


def _collection_secret(provider: str) -> str:
    if provider == "tikhub":
        return tikhub_comments._api_key() or ""
    return zen_ecommerce._api_token()


def _source(environment: bool, configured: bool) -> str:
    if environment:
        return "environment"
    return "file" if configured else "none"


def status(provider: str) -> dict:
    with _LOCK:
        if provider == "llm":
            settings = model_settings.get_public_settings()
            env_key = any(os.environ.get(name) for name in _MODEL_ENV_KEYS)
            preview = os.environ.get("MVP_PREVIEW_MODE") == "1"
            return {
                "id": provider,
                **settings,
                "credential_source": _source(env_key or preview, settings["api_key_configured"]),
                "editable": not preview,
                "testable": settings["provider"] != "coze-sdk",
            }
        _, env_key, _ = _collection_settings(provider)
        configured = bool(_collection_secret(provider))
        settings = {
            "id": provider,
            "configured": configured,
            "api_key_configured": configured,
            "credential_source": _source(bool(os.environ.get(env_key)), configured),
            "editable": True,
            "testable": True,
        }
        if provider == "apify":
            settings["max_total_charge_usd"] = zen_ecommerce._max_charge(zen_ecommerce._settings())
        return settings


def update(provider: str, payload: dict, *, clear_key: bool = False) -> dict:
    if provider == "llm":
        model_settings.save_settings(payload, clear_key=clear_key)
        return status(provider)
    path, _, field = _collection_settings(provider)
    supported = {field, "max_total_charge_usd"} if provider == "apify" else {field}
    if set(payload) - supported or (not payload and not clear_key):
        raise ValueError("配置字段无效。")
    changes = {}
    if field in payload:
        changes[field] = validate_secret(payload[field])
    if "max_total_charge_usd" in payload:
        charge = payload["max_total_charge_usd"]
        if (type(charge) not in {int, float} or not 0 < charge <= 5 or not math.isfinite(charge)):
            raise ValueError("Apify 单次任务费用上限必须大于 0 且不超过 5 美元。")
        changes["max_total_charge_usd"] = charge
    with _LOCK:
        stored = read_private_json(path)
        if clear_key:
            if field not in stored:
                return status(provider)
            stored.pop(field)
        stored.update(changes)
        write_private_json(path, stored)
        return status(provider)


def check_connection(provider: str) -> dict:
    if provider == "llm":
        return model_settings.test_connection()
    secret = _collection_secret(provider)
    if not secret:
        return {"ok": False, "message": "请先配置 API 密钥。"}
    try:
        response = httpx.get(
            _ACCOUNT_ENDPOINTS[provider],
            headers={"Authorization": "Bearer " + secret},
            timeout=httpx.Timeout(8, connect=4),
            follow_redirects=False,
        )
        if not response.is_success:
            return {"ok": False, "message": f"账户查询失败（HTTP {response.status_code}）。"}
        account = response.json()
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "message": "连接失败，请检查账户权限及网络。"}
    data = account.get("data") if isinstance(account, dict) else None
    code = account.get("code") if isinstance(account, dict) else None
    if not isinstance(data, dict) or (provider == "tikhub" and str(code) != "200"):
        return {"ok": False, "message": "供应商未返回有效的账户状态。"}
    return {"ok": True, "message": "已验证账户凭据。"}
