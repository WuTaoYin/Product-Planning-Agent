"""Settings writes use isolated files; every model call is mocked offline."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading

import pytest

from mvp.services import llm_client, model_settings as settings


SECRET = "TEST_ONLY_CREDENTIAL_001_0000"
BASE = "https://api.deepseek.com"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    path = tmp_path / ".local" / "deepseek.json"
    monkeypatch.setattr(settings, "SETTINGS_PATH", path)

    def config():
        local = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return {"provider": "deepseek", "configured": bool(local.get("api_key")),
                "base_url": local.get("base_url", BASE), "model": local.get("model", "deepseek-chat"),
                "api_key": local.get("api_key", "")}

    monkeypatch.setattr(llm_client, "get_llm_config", config)
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: pytest.fail("network/model call not authorized by this test"))
    return path


def private(path, **values):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"api_key": SECRET, "base_url": BASE, "model": "deepseek-chat", **values}), encoding="utf-8")


def test_status_contains_only_effective_safe_fields(isolated):
    private(isolated)
    result = settings.get_public_settings()
    assert result == {"configured": True, "provider": "deepseek", "model": "deepseek-chat",
                      "base_url": BASE, "api_key_configured": True}
    assert SECRET not in json.dumps(result)
    assert set(result) == {"configured", "provider", "model", "base_url", "api_key_configured"}


def test_key_omission_preserves_stored_key_and_untouched_model(isolated):
    private(isolated)
    result = settings.save_settings({"base_url": BASE+"/v1/"})
    assert json.loads(isolated.read_text()) == {"base_url": BASE+"/v1", "model": "deepseek-chat", "api_key": SECRET}
    assert result["configured"] and result["base_url"] == BASE+"/v1"
    assert SECRET not in str(result)


def test_new_key_and_current_model_can_be_saved_without_other_fields(isolated):
    result = settings.save_settings({"api_key": SECRET})
    assert result["configured"] and result["model"] == "deepseek-chat"
    stored = json.loads(isolated.read_text())
    assert stored["api_key"] == SECRET and stored["base_url"] == BASE


def test_omission_does_not_copy_environment_key_into_new_file(isolated, monkeypatch):
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {
        "provider": "deepseek", "configured": True, "api_key": SECRET, "model": "deepseek-reasoner", "base_url": BASE})
    result = settings.save_settings({"base_url": BASE+"/v1"})
    stored = json.loads(isolated.read_text())
    assert "api_key" not in stored and stored["model"] == "deepseek-reasoner"
    assert result["model"] == "deepseek-reasoner" and result["base_url"] == BASE


@pytest.mark.parametrize("base,expected", [(BASE, BASE), (BASE+"/", BASE), (BASE+"/v1", BASE+"/v1"),
                                          (BASE+"/v1/", BASE+"/v1"), ("https://API.DEEPSEEK.COM/v1", BASE+"/v1")])
def test_only_official_api_roots_are_canonicalized(isolated, base, expected):
    settings.save_settings({"api_key": SECRET, "base_url": base})
    assert json.loads(isolated.read_text())["base_url"] == expected


@pytest.mark.parametrize("base", [
    "http://api.deepseek.com", "https://example.test", "https://api.deepseek.com.evil.test",
    "https://api.deepseek.com@evil.test", "https://"+SECRET+"@api.deepseek.com",
    "https://api.deepseek.com:8443", "https://api.deepseek.com:443", BASE+"/v1/chat/completions",
    BASE+"?key="+SECRET, BASE+"#"+SECRET, BASE+"?", BASE+"#", BASE+"/other",
    " "+BASE, BASE+"\n", "https://api.deepseek.com\\@evil.test", "//api.deepseek.com",
    None, 123, "https://[broken", BASE+"/%76%31", BASE+"/v1/..",
])
def test_invalid_url_is_rejected_before_writing_or_creating_directory(isolated, base):
    with pytest.raises(ValueError) as error:
        settings.save_settings({"base_url": base, "api_key": SECRET})
    assert not isolated.parent.exists()
    assert SECRET not in str(error.value) and "evil.test" not in str(error.value)


@pytest.mark.parametrize("payload", [{}, [], None, {"other_secret": SECRET}, {"api_key": ""},
                                       {"api_key": None}, {"api_key": "   "}, {"api_key": "key\nvalue"},
                                       {"api_key": "key value"}, {"model": ""}, {"model": None},
                                       {"model": "x"*101}, {"model": "name\n"}, {"model": SECRET},
                                       {"model": "Bearer arbitrary-secret"}])
def test_invalid_payload_does_not_modify_previous_key_or_file(isolated, payload):
    private(isolated)
    previous = isolated.read_bytes()
    with pytest.raises(ValueError) as error:
        settings.save_settings(payload)
    assert isolated.read_bytes() == previous and SECRET not in str(error.value)


def test_effective_config_does_not_leak_key_in_url_or_model(isolated, monkeypatch):
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {
        "configured": True, "api_key": SECRET, "model": SECRET,
        "base_url": BASE+"?key="+SECRET, "provider": "deepseek"})
    result = settings.get_public_settings()
    assert not result["configured"] and result["api_key_configured"]
    assert result["model"] == result["base_url"] == "" and SECRET not in str(result)


def test_untrusted_provider_and_config_error_are_not_echoed(isolated, monkeypatch):
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"provider": SECRET})
    assert SECRET not in str(settings.get_public_settings())

    def fail():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(llm_client, "get_llm_config", fail)
    result = settings.get_public_settings()
    assert not result["configured"] and SECRET not in str(result)


def test_malformed_provider_and_key_are_safe_unconfigured_values(isolated, monkeypatch):
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {
        "configured": True, "provider": {"secret": SECRET}, "model": "deepseek-chat",
        "base_url": BASE, "api_key": "not a valid header value"})
    result = settings.get_public_settings()
    assert result["provider"] == "" and not result["configured"] and not result["api_key_configured"]
    assert SECRET not in str(result)


def test_rotating_key_cannot_put_old_effective_key_in_model(isolated, monkeypatch):
    old_key = "old-private-value-without-prefix"
    private(isolated, api_key=old_key)
    original = isolated.read_bytes()
    with pytest.raises(ValueError) as error:
        settings.save_settings({"api_key": SECRET, "model": old_key})
    assert isolated.read_bytes() == original
    assert old_key not in str(error.value) and SECRET not in str(error.value)


def test_atomic_replace_observes_complete_temp_while_original_still_exists(isolated, monkeypatch):
    private(isolated)
    original = isolated.read_bytes()
    replace = settings.os.replace
    replaced = []

    def observed_replace(source, destination):
        source = Path(source)
        assert source.parent == isolated.parent and source != isolated
        assert isolated.read_bytes() == original
        written = json.loads(source.read_text(encoding="utf-8"))
        assert written["model"] == "deepseek-reasoner" and written["api_key"] == SECRET
        replaced.append(source)
        replace(source, destination)

    monkeypatch.setattr(settings.os, "replace", observed_replace)
    result = settings.save_settings({"model": "deepseek-reasoner"})
    assert result["model"] == "deepseek-reasoner" and len(replaced) == 1
    assert all(not path.exists() for path in replaced)
    assert list(isolated.parent.iterdir()) == [isolated]


def test_failed_replace_preserves_original_and_cleans_temporary_file(isolated, monkeypatch):
    private(isolated)
    original = isolated.read_bytes()

    def fail(*args):
        raise OSError(SECRET)

    monkeypatch.setattr(settings.os, "replace", fail)
    with pytest.raises(RuntimeError) as error:
        settings.save_settings({"model": "deepseek-reasoner"})
    assert isolated.read_bytes() == original and list(isolated.parent.iterdir()) == [isolated]
    assert SECRET not in str(error.value)


@pytest.mark.parametrize("content", ["bad JSON "+SECRET, "[]", '"'+SECRET+'"'])
def test_malformed_existing_private_file_is_not_silently_overwritten(isolated, content):
    isolated.parent.mkdir(parents=True)
    isolated.write_text(content, encoding="utf-8")
    previous = isolated.read_bytes()
    with pytest.raises(ValueError) as error:
        settings.save_settings({"model": "deepseek-reasoner"})
    assert isolated.read_bytes() == previous and SECRET not in str(error.value)


def test_rlock_serializes_reads_and_updates_without_losing_key(isolated):
    private(isolated)
    start = threading.Barrier(3)

    def update(values):
        start.wait(timeout=3)
        return settings.save_settings(values)

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(update, {"model": "deepseek-reasoner"})
        two = pool.submit(update, {"base_url": BASE+"/v1"})
        start.wait(timeout=3)
        assert one.result(timeout=5)["api_key_configured"]
        assert two.result(timeout=5)["api_key_configured"]
    assert json.loads(isolated.read_text()) == {"base_url": BASE+"/v1", "model": "deepseek-reasoner", "api_key": SECRET}


def test_connection_sends_only_fixed_small_check_and_returns_safe_identity(isolated, monkeypatch):
    private(isolated)
    calls = []

    def response(system_prompt, user_prompt, **kwargs):
        calls.append((system_prompt, user_prompt, kwargs))
        assert SECRET not in system_prompt+user_prompt
        return {"ok": True, "untrusted_extra": SECRET}

    monkeypatch.setattr(llm_client, "chat_json", response)
    result = settings.test_connection()
    assert result["ok"] and result["model"] == "deepseek-chat" and result["provider"] == "deepseek"
    assert set(result) == {"ok", "message", "model", "provider"} and SECRET not in str(result)
    assert len(calls) == 1 and calls[0][2] == {"max_tokens": 128, "temperature": 0}


@pytest.mark.parametrize("response", [{"ok": False, "raw": SECRET}, {"ok": 1}, [SECRET], SECRET, None])
def test_connection_does_not_publish_unexpected_provider_responses(isolated, monkeypatch, response):
    private(isolated)
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: response)
    result = settings.test_connection()
    assert not result["ok"] and SECRET not in str(result)


def test_connection_never_echoes_exception_details(isolated, monkeypatch):
    private(isolated)

    def fail(*args, **kwargs):
        raise RuntimeError("provider response " + SECRET)

    monkeypatch.setattr(llm_client, "chat_json", fail)
    result = settings.test_connection()
    assert not result["ok"] and SECRET not in str(result) and "provider response" not in str(result)


@pytest.mark.parametrize("overrides", [{"configured": False}, {"base_url": "https://evil.test"},
                                       {"base_url": BASE+"?key="+SECRET}, {"provider": "coze-sdk"},
                                       {"api_key": ""}, {"model": ""}])
def test_connection_does_not_call_client_without_valid_official_effective_config(isolated, monkeypatch, overrides):
    config = {"configured": True, "provider": "deepseek", "model": "deepseek-chat", "base_url": BASE, "api_key": SECRET}
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {**config, **overrides})
    result = settings.test_connection()
    assert not result["ok"] and SECRET not in str(result)
