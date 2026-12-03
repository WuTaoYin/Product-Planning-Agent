"""Offline administration regression coverage for the live provider loaders."""
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from mvp.pipeline import tikhub_comments, zen_ecommerce
from mvp.provider_settings_api import router
from mvp.services import llm_client, model_settings


BASE = "/api/v1/providers"
SECRET = "offline-test-only-credential"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for variable in (
        "MVP_PREVIEW_MODE", "MVP_LLM_API_KEY", "MVP_LLM_BASE_URL", "MVP_LLM_MODEL", "MVP_LLM_CONFIG_PATH",
        "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL", "TIKHUB_API_KEY", "APIFY_TOKEN",
        "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_API_TOKEN", "COZE_INTEGRATION_MODEL_BASE_URL",
    ):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("MVP_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MVP_LLM_ALLOW_LOCAL_TEST_CONFIG", "1")
    return tmp_path


@pytest.fixture
def client(isolated):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize(("provider", "field", "resolve"), [
    ("tikhub", "api_key", tikhub_comments._api_key),
    ("apify", "api_token", zen_ecommerce._api_token),
])
def test_collection_credentials_are_write_only_and_used_immediately(client, provider, field, resolve):
    assert not resolve()
    update = client.put(f"{BASE}/{provider}", json={field: SECRET})
    assert update.status_code == 200
    assert update.json()["configured"]
    assert update.headers["cache-control"] == "no-store"
    assert resolve() == SECRET
    listing = client.get(BASE)
    assert listing.status_code == 200
    assert SECRET not in update.text + listing.text
    clear = client.delete(f"{BASE}/{provider}/secret")
    assert clear.status_code == 200
    assert not clear.json()["configured"]
    assert not resolve()


def test_apify_budget_update_preserves_token_and_environment_precedes_file(client, monkeypatch):
    assert client.put(f"{BASE}/apify", json={"api_token": SECRET}).status_code == 200
    monkeypatch.setenv("APIFY_TOKEN", "offline-environment-value")
    result = client.put(f"{BASE}/apify", json={"max_total_charge_usd": 1.25})
    assert result.status_code == 200
    assert result.json()["credential_source"] == "environment"
    assert zen_ecommerce._settings()["api_token"] == SECRET
    assert zen_ecommerce._max_charge(zen_ecommerce._settings()) == 1.25
    assert zen_ecommerce._api_token() == "offline-environment-value"
    assert client.put(f"{BASE}/apify", json={"max_total_charge_usd": 6}).status_code == 400
    assert zen_ecommerce._max_charge(zen_ecommerce._settings()) == 1.25


def test_compatible_model_configuration_reaches_the_analysis_client(client, monkeypatch):
    calls = []

    def post(endpoint, *, headers, json, timeout):
        calls.append((endpoint, headers["Authorization"], json["model"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    monkeypatch.setattr(httpx, "post", post)
    config = {"provider": "openai-compatible", "base_url": "https://models.example.test/gateway/v1", "model": "retail-analyzer", "api_key": SECRET}
    response = client.put(f"{BASE}/llm", json=config)
    assert response.status_code == 200 and response.json()["configured"]
    assert SECRET not in response.text
    probe = client.post(f"{BASE}/llm/test")
    assert probe.status_code == 200 and probe.json()["ok"]
    assert calls == [("https://models.example.test/gateway/v1/chat/completions", f"Bearer {SECRET}", "retail-analyzer")]


def test_saved_key_cannot_be_moved_across_origins_without_explicit_replacement(client, monkeypatch):
    config = {"provider": "openai-compatible", "base_url": "https://models.example.test/v1", "model": "local-model", "api_key": SECRET}
    assert client.put(f"{BASE}/llm", json=config).status_code == 200
    moved = client.put(f"{BASE}/llm", json={"base_url": "https://other.example.test/v1"})
    assert moved.status_code == 400
    assert SECRET not in moved.text
    assert llm_client.get_llm_config()["base_url"] == config["base_url"]
    replaced = client.put(f"{BASE}/llm", json={"base_url": "https://other.example.test/v1", "api_key": "new-local-secret-value"})
    assert replaced.status_code == 200 and replaced.json()["configured"]
    monkeypatch.setenv("MVP_LLM_API_KEY", "injected-environment-key")
    effective = llm_client.get_llm_config()
    assert effective["base_url"] == "https://api.deepseek.com"
    assert effective["api_key"] == "injected-environment-key"
    assert client.delete(f"{BASE}/llm/secret").status_code == 200
    assert "api_key" not in model_settings._read_private()
    assert llm_client.get_llm_config()["api_key"] == "injected-environment-key"


@pytest.mark.parametrize("provider", ["tikhub", "apify"])
def test_provider_check_uses_account_endpoint_and_discards_upstream_body(client, monkeypatch, provider):
    field = "api_key" if provider == "tikhub" else "api_token"
    assert client.put(f"{BASE}/{provider}", json={field: SECRET}).status_code == 200

    def get(endpoint, *, headers, timeout, follow_redirects):
        assert ("get_user_info" if provider == "tikhub" else "users/me") in endpoint
        assert headers["Authorization"] == f"Bearer {SECRET}"
        assert follow_redirects is False
        return httpx.Response(200, json={"code": 200, "data": {"private_account": SECRET}})

    monkeypatch.setattr(httpx, "get", get)
    probe = client.post(f"{BASE}/{provider}/test")
    assert probe.status_code == 200 and probe.json()["ok"]
    assert SECRET not in probe.text


def test_invalid_and_cross_origin_payloads_do_not_echo_secrets_or_write(client, isolated):
    invalid = client.put(f"{BASE}/tikhub", json=[SECRET])
    assert invalid.status_code == 400 and SECRET not in invalid.text
    cross_origin = client.put(f"{BASE}/tikhub", json={"api_key": SECRET}, headers={"Origin": "http://localhost:4555"})
    assert cross_origin.status_code == 403 and SECRET not in cross_origin.text
    assert not (isolated / ".local").exists()


def test_remote_provider_settings_require_enterprise_state_and_same_origin(isolated):
    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.enterprise_authenticated = request.headers.get("Authorization") == "Bearer offline-admin-test"
        return await call_next(request)

    client = TestClient(app, base_url="https://workbench.example.test", client=("192.0.2.51", 4545))
    assert client.get(BASE).status_code == 403
    auth = {"Authorization": "Bearer offline-admin-test"}
    assert client.get(BASE, headers=auth).status_code == 200
    assert client.get(BASE, headers={**auth, "Origin": "https://other.example.test"}).status_code == 403


def test_settings_assets_and_openapi_are_available(client):
    for path in ("/settings/providers", "/settings/providers.js", "/settings/providers.css"):
        assert client.get(path).status_code == 200
    spec = client.get("/openapi.json").json()
    properties = spec["paths"][BASE + "/{provider}"]["put"]["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert properties["api_key"]["writeOnly"]
