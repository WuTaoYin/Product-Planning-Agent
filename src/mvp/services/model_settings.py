"""Local DeepSeek settings without exposing credentials to API consumers.

The existing LLM client remains the source of effective configuration (including
environment precedence). Saving changes only the project's private JSON file;
an omitted key preserves its stored value and never copies an environment key
into that file. Route authorization belongs to the calling local API.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit

from . import llm_client
from .provider_store import read_private_json, validate_secret, write_private_json
from mvp.paths import user_data_root


SETTINGS_PATH: Path | None = None
_LOCK = threading.RLock()
_DEFAULT_BASE_URL = "https://api.deepseek.com"
_DEFAULT_MODEL = "deepseek-chat"
_PROVIDERS = {"deepseek", "openai-compatible", "coze-sdk"}
_SECRET_SHAPE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}|\bBearer\s+\S+", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SYSTEM_PROMPT = 'This is a connection check. Return exactly the JSON object {"ok": true}.'
_USER_PROMPT = 'Return {"ok": true}.'


def settings_path() -> Path:
    return SETTINGS_PATH or Path(os.environ.get("MVP_LLM_CONFIG_PATH") or (user_data_root() / ".local" / "deepseek.json"))


def _base_url(value: object) -> str:
    """Only the two supported official API roots can receive the stored key."""
    if not isinstance(value, str) or not value or _CONTROL.search(value) or value != value.strip():
        raise ValueError("base_url 仅支持 DeepSeek 官方 HTTPS API 地址。")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or parsed.hostname != "api.deepseek.com"
                or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or parsed.query or parsed.fragment
                or "?" in value or "#" in value or parsed.path not in {"", "/", "/v1", "/v1/"}):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("base_url 仅支持 DeepSeek 官方 HTTPS API 地址。") from None
    return _DEFAULT_BASE_URL + ("/v1" if parsed.path.rstrip("/") == "/v1" else "")


def _preview_proxy_base_url(value: object) -> str:
    """Accept only a plain HTTPS root for the issuer-managed preview proxy."""
    if not isinstance(value, str) or not value or len(value) > 512 or _CONTROL.search(value) or value != value.strip():
        raise ValueError("预览代理地址无效。")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or parsed.port not in (None, 443) or parsed.path not in {"", "/", "/v1", "/v1/"}):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("预览代理只支持 HTTPS API 根地址。") from None
    return f"https://{parsed.hostname.lower()}" + ("/v1" if parsed.path.rstrip("/") == "/v1" else "")


def _compatible_base_url(value: object, *secrets: object) -> str:
    message = "OpenAI 兼容接口地址须使用 HTTPS。回环地址可以使用 HTTP。"
    if (not isinstance(value, str) or len(value) > 512 or not value.isascii()
            or any(character.isspace() for character in value) or _CONTROL.search(value)
            or any(character in value for character in "\\@?#%")
            or _SECRET_SHAPE.search(value)
            or any(isinstance(key, str) and key and key in value for key in secrets)):
        raise ValueError(message)
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        if (not host or parsed.scheme not in {"https", "http"}
                or (parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"})
                or not re.fullmatch(r"[A-Za-z0-9.:-]+", host)
                or not re.fullmatch(r"/?[A-Za-z0-9._~/\-]*", parsed.path)
                or any(part in {".", ".."} for part in parsed.path.split("/"))):
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if port is not None:
            authority += f":{port}"
        return f"{parsed.scheme}://{authority}{parsed.path.rstrip('/')}"
    except ValueError:
        raise ValueError(message) from None


def _model(value: object, secret: object = None) -> str:
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 100
            or _CONTROL.search(value) or _SECRET_SHAPE.search(value)
            or isinstance(secret, str) and secret and secret in value):
        raise ValueError("model 须为1到100个字符的模型名称，不能包含密钥。")
    return value.strip()


def _read_private() -> dict:
    return read_private_json(settings_path())


def _effective_config() -> dict:
    try:
        config = llm_client.get_llm_config()
        return config if isinstance(config, dict) else {}
    except Exception:
        # Configuration may be malformed; neither its values nor raw exception
        # text should escape through settings/status or a connection check.
        return {}


def _public(config: dict) -> dict:
    secret = config.get("api_key")
    provider_value = config.get("provider")
    allowed = _PROVIDERS | {"preview-proxy"}
    provider = provider_value if isinstance(provider_value, str) and provider_value in allowed else ""
    try:
        if provider == "preview-proxy":
            base = _preview_proxy_base_url(config.get("base_url"))
        elif provider == "openai-compatible":
            base = _compatible_base_url(config.get("base_url"), secret)
        else:
            base = _base_url(config.get("base_url"))
    except ValueError:
        base = ""
    try:
        model = _model(config.get("model"), secret)
    except ValueError:
        model = ""
    try:
        validate_secret(secret)
        key_configured = True
    except ValueError:
        key_configured = False
    provider_valid = provider in {"deepseek", "openai-compatible", "preview-proxy"}
    return {"configured": bool(config.get("configured") and provider_valid and base and model and key_configured),
            "provider": provider, "model": model, "base_url": base,
            "api_key_configured": key_configured}


def get_public_settings() -> dict:
    """Return exactly the safe effective configuration fields, never api_key."""
    with _LOCK:
        return _public(_effective_config())


def _atomic_write(data: dict) -> None:
    write_private_json(settings_path(), data)


def save_settings(payload: dict, *, clear_key: bool = False) -> dict:
    """Validate fields before an atomic update and allow explicit key removal."""
    if os.environ.get("MVP_PREVIEW_MODE") == "1":
        raise ValueError("预览版模型由发行方代理配置管理。")
    if not isinstance(payload, dict) or (not payload and not clear_key) or set(payload) - {"base_url", "model", "api_key", "provider"}:
        raise ValueError("仅支持 provider、base_url、model、api_key 设置字段。")
    with _LOCK:
        current = _effective_config()
        local = _read_private()
        old_provider = local.get("provider") or llm_client.provider_for_url(local.get("base_url") or _DEFAULT_BASE_URL)
        provider = payload.get("provider", old_provider)
        if provider not in ("deepseek", "openai-compatible"):
            raise ValueError("请选择 DeepSeek 或 OpenAI 兼容接口。")
        submitted_key = validate_secret(payload["api_key"]) if "api_key" in payload else None
        replaces_key = clear_key or "api_key" in payload
        key = submitted_key if replaces_key else local.get("api_key")
        if key is not None:
            key = validate_secret(key)
        known_keys = (submitted_key, current.get("api_key"), key, local.get("api_key"))
        default_base = _DEFAULT_BASE_URL if provider == "deepseek" else "https://api.openai.com/v1"
        inherited_base = local.get("base_url") if provider == old_provider else None
        if inherited_base is None and current.get("provider") == provider:
            inherited_base = current.get("base_url")
        raw_base = payload.get("base_url", inherited_base or default_base)
        base = (_base_url(raw_base) if provider == "deepseek" else _compatible_base_url(raw_base, *known_keys))
        if local.get("api_key") and not replaces_key:
            old_host = urlsplit(local.get("base_url") or _DEFAULT_BASE_URL)
            new_host = urlsplit(base)
            old_origin = (old_host.scheme, old_host.hostname, old_host.port or (443 if old_host.scheme == "https" else 80))
            new_origin = (new_host.scheme, new_host.hostname, new_host.port or (443 if new_host.scheme == "https" else 80))
            if provider != old_provider or old_origin != new_origin:
                raise ValueError("切换供应商或接口主机时，请输入该接口的密钥或清除原密钥。")
        inherited_model = local.get("model") if old_provider == provider else None
        if inherited_model is None and current.get("provider") == provider:
            inherited_model = current.get("model")
        model = payload.get("model", inherited_model or (_DEFAULT_MODEL if provider == "deepseek" else ""))
        for known_key in known_keys:
            model = _model(model, known_key)
        stored = {"base_url": base, "model": model}
        if "provider" in payload or "provider" in local:
            stored["provider"] = provider
        if key is not None:
            stored["api_key"] = key
        _atomic_write(stored)
        return _public(_effective_config())


def test_connection() -> dict:
    """One fixed small JSON check through the existing client, with safe output."""
    with _LOCK:
        current = _effective_config()
        public = _public(current)
        identity = {"model": public["model"], "provider": public["provider"]}
        if not public["configured"]:
            message = "本地演示包尚未配置 AI 预览代理。" if os.environ.get("MVP_PREVIEW_MODE") == "1" else "请先配置有效的模型接口、模型与密钥。"
            return {"ok": False, "message": message, **identity}
        try:
            response = llm_client.chat_json(_SYSTEM_PROMPT, _USER_PROMPT, max_tokens=128, temperature=0)
            if not isinstance(response, dict) or response.get("ok") is not True:
                return {"ok": False, "message": "模型已响应，但连接检查未返回约定结果。", **identity}
            message = "AI 预览代理连接测试通过。" if public["provider"] == "preview-proxy" else "模型连接测试通过。"
            return {"ok": True, "message": message, **identity}
        except Exception:
            return {"ok": False, "message": "模型连接测试失败，请检查密钥、模型及网络设置。", **identity}
