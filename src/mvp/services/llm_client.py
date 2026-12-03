"""Explicit DeepSeek/OpenAI-compatible JSON client, with legacy Coze compatibility.

Credentials are read from environment or the untracked .local/deepseek.json file.
An explicitly configured provider takes precedence over ambient Coze tokens.
Local secrets are disabled during pytest unless explicitly opted in.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from mvp.paths import resource_root

LLM_CONFIG_PATH = "config/agent_llm_config.json"
COZE_WORKLOAD_TOKEN_ENV = "COZE_API_TOKEN"
_SDK_PROJECT_ROOT = str(resource_root())
if (Path(_SDK_PROJECT_ROOT) / ".coze").is_file():
    os.environ.setdefault("PROJECT_PATH", _SDK_PROJECT_ROOT)


class LLMNotConfiguredError(RuntimeError):
    pass


def _find_config_file() -> Optional[str]:
    if getattr(__import__("sys"), "frozen", False):
        candidates = (Path(_SDK_PROJECT_ROOT) / LLM_CONFIG_PATH,)
    else:
        candidates = (Path(LLM_CONFIG_PATH), Path(_SDK_PROJECT_ROOT) / LLM_CONFIG_PATH)
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def sdk_available() -> bool:
    if not os.environ.get(COZE_WORKLOAD_TOKEN_ENV):
        return False
    try:
        from coze_coding_dev_sdk import LLMClient  # noqa: F401
        return True
    except Exception:
        return False


def _private_config() -> dict:
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("MVP_LLM_ALLOW_LOCAL_TEST_CONFIG") != "1" and os.environ.get("PIPELINE_ALLOW_LOCAL_CONFIG") != "1":
        return {}
    from .model_settings import settings_path
    from .provider_store import read_private_json

    try:
        return read_private_json(settings_path())
    except (RuntimeError, ValueError):
        return {}


def provider_for_url(base_url: object) -> str:
    try:
        if isinstance(base_url, str) and urlsplit(base_url).hostname == "api.deepseek.com":
            return "deepseek"
    except ValueError:
        pass
    return "openai-compatible"


def get_llm_config() -> dict:
    """Return private settings; callers must never serialize api_key."""
    if os.environ.get("MVP_PREVIEW_MODE") == "1":
        token = os.environ.get("MVP_PREVIEW_PROXY_TOKEN", "")
        base_url = os.environ.get("MVP_PREVIEW_PROXY_URL", "")
        model = os.environ.get("MVP_PREVIEW_PROXY_MODEL", "")
        return {"model": model, "api_key": token, "base_url": base_url,
                "temperature": 0.2, "thinking": "disabled", "provider": "preview-proxy",
                "configured": bool(model and token and base_url), "timeout": 90.0, "max_retries": 2}
    local = _private_config()
    env_key = os.environ.get("MVP_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    env_base = os.environ.get("MVP_LLM_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL")
    env_model = os.environ.get("MVP_LLM_MODEL") or os.environ.get("DEEPSEEK_MODEL")
    temperature, thinking, legacy_model = 0.2, "disabled", ""
    path = _find_config_file()
    if path:
        try:
            c = json.loads(Path(path).read_text(encoding="utf-8-sig")).get("config", {})
            temperature = float(c.get("temperature", 0.2))
            thinking, legacy_model = c.get("thinking", "disabled"), c.get("model", "")
        except (OSError, ValueError, TypeError):
            pass
    if env_key:
        # Credentials supplied by an operator must stay on the operator's endpoint.
        base_url = env_base or "https://api.deepseek.com"
        provider = provider_for_url(base_url)
        model = env_model or ("deepseek-chat" if provider == "deepseek" else legacy_model)
        api_key = env_key
    elif local:
        base_url = local.get("base_url") or "https://api.deepseek.com"
        provider = local.get("provider") or provider_for_url(base_url)
        model = local.get("model") or ("deepseek-chat" if provider == "deepseek" else legacy_model)
        api_key = local.get("api_key", "")
    elif sdk_available():
        provider, api_key, base_url = "coze-sdk", "(coze-sdk-workload-identity)", "(coze-integration)"
        model = env_model or legacy_model or "doubao-seed-2-0-pro-260215"
    else:
        api_key = os.environ.get("COZE_WORKLOAD_IDENTITY_API_KEY", "")
        base_url = env_base or os.environ.get("COZE_INTEGRATION_MODEL_BASE_URL", "") or "https://api.deepseek.com"
        provider = provider_for_url(base_url)
        model = env_model or (legacy_model if api_key else "") or ("deepseek-chat" if provider == "deepseek" else "")
    return {"model": model, "api_key": api_key, "base_url": base_url,
            "temperature": temperature, "thinking": thinking, "provider": provider,
            "configured": bool(model and api_key and base_url), "timeout": 90.0, "max_retries": 2}


def check_configured() -> bool:
    return get_llm_config()["configured"]


def _chat_json_via_sdk(system_prompt: str, user_prompt: str, max_tokens: int, temperature: float) -> Any:
    from coze_coding_dev_sdk import LLMClient
    from coze_coding_utils.runtime_ctx.context import new_context
    from langchain_core.messages import HumanMessage, SystemMessage
    cfg = get_llm_config()
    result = LLMClient(ctx=new_context(method="invoke")).invoke(
        messages=[SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)],
        model=cfg["model"], temperature=temperature, max_completion_tokens=max_tokens,
        thinking=cfg.get("thinking", "disabled"))
    value = result.content if hasattr(result, "content") else str(result)
    if isinstance(value, list):
        value = value[0] if isinstance(value[0], str) else value[0].get("text", "")
    return _parse_json_or_raise(value)


def chat_json(system_prompt: str, user_prompt: str, max_tokens: int = 4096,
              temperature: Optional[float] = None) -> Any:
    """Bounded retries; failures never echo prompts, credentials or raw responses."""
    cfg = get_llm_config()
    if not cfg["configured"]:
        raise LLMNotConfiguredError("请在工作台配置模型接口或设置 MVP_LLM_* 环境变量。")
    temp = temperature if temperature is not None else cfg["temperature"]
    if cfg["provider"] == "coze-sdk":
        return _chat_json_via_sdk(system_prompt, user_prompt, max_tokens, temp)
    import httpx
    from .model_settings import _base_url, _compatible_base_url, _preview_proxy_base_url
    from .provider_store import validate_secret

    try:
        api_key = validate_secret(cfg["api_key"])
        if cfg["provider"] == "preview-proxy":
            base = _preview_proxy_base_url(cfg["base_url"])
        elif cfg["provider"] == "deepseek":
            base = _base_url(cfg["base_url"])
        elif cfg["provider"] == "openai-compatible":
            base = _compatible_base_url(cfg["base_url"], api_key)
        else:
            raise ValueError
    except ValueError:
        raise LLMNotConfiguredError("模型地址或密钥无效。") from None
    endpoint = base + ("" if base.endswith("/chat/completions") else "/chat/completions")
    body = {"model": cfg["model"], "messages": [
        {"role": "system", "content": system_prompt + "\nRespond only with valid JSON."},
        {"role": "user", "content": user_prompt}],
        "temperature": temp, "max_tokens": min(max(int(max_tokens), 128), 8192),
        "response_format": {"type": "json_object"}}
    for attempt in range(cfg.get("max_retries", 2) + 1):
        try:
            response = httpx.post(endpoint, headers={"Authorization": "Bearer " + api_key},
                                  json=body, timeout=httpx.Timeout(cfg.get("timeout", 90), connect=15))
            if response.status_code in (408, 429) or response.status_code >= 500:
                if attempt < cfg.get("max_retries", 2):
                    time.sleep(2 ** attempt)
                    continue
            if response.status_code >= 400:
                raise RuntimeError(f"LLM service HTTP {response.status_code}")
            payload = response.json()
            choice = payload["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("LLM JSON output truncated; reduce batch size")
            return _parse_json_or_raise(choice["message"]["content"] or "")
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt >= cfg.get("max_retries", 2):
                raise RuntimeError("LLM service network/timeout failure") from None
            time.sleep(2 ** attempt)
        except (KeyError, IndexError, TypeError):
            raise ValueError("LLM service returned an invalid response envelope") from None
    raise RuntimeError("LLM service retry limit reached")


def _parse_json_or_raise(text: str) -> Any:
    value = text.strip()
    if value.startswith("```"):
        lines = value.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines.pop()
        value = "\n".join(lines).strip()
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        raise ValueError("LLM returned invalid JSON (response omitted)") from None
