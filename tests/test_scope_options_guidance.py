"""AI category drafts survive refresh without confirming or executing a run."""
from __future__ import annotations

import copy

import pytest

from test_pipeline_api import PREFIX, api_env, create, detail
from mvp.pipeline import scope, store
from mvp.services import llm_client


def options(suffix=""):
    return {
        "category": [{"value": f"文创方向{i}{suffix}", "reason": "待用户选择的研究方向",
                      "recommended_scope": {"description": f"方向{i}的文物衍生实物商品",
                                            "geography": "全国", "exclusions": ["数字藏品"]}}
                     for i in range(3)],
        "description": [{"value": f"商品边界{i}", "reason": "明确范围"} for i in range(3)],
        "geography": [{"value": f"地域范围{i}", "reason": "供选择"} for i in range(3)],
        "exclusions": [{"value": "数字藏品", "reason": "可选排除项"}],
        "note": "选择后仍须用户确认，此处不代表选品结论。",
    }


def configure(monkeypatch, value=None):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {
        "configured": True, "provider": "deepseek", "model": "fixture-model", "api_key": "do-not-serialize"})
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: copy.deepcopy(value or options()))


def test_scope_draft_is_cached_and_recovered_without_model_or_confirmation(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    configure(monkeypatch)
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope-options", json={})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["options"] == options()
    assert data["generation"]["cached"] is False
    assert data["generation"]["requires_user_confirmation"] is True
    assert "do-not-serialize" not in response.text
    cached = detail(client, run["id"])
    assert cached["category_scope"]["ai_options"] == options()
    assert cached["category_scope"]["ai_options_generation"]["original_request"] == "文创"
    assert cached["status"] == "waiting_category_confirmation"
    assert cached["selected"] is None and cached["results"] == {} and cached["artifacts"] == []
    assert cached["stages"] == run["stages"]

    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: pytest.fail("Cached choices must not call AI"))
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope-options", json={})
    assert response.status_code == 200, response.text
    assert response.json()["generation"]["cached"] is True
    assert response.json()["options"] == options()


def test_explicit_refresh_replaces_only_cached_draft_and_failure_can_recover(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    configure(monkeypatch)
    endpoint = f"{PREFIX}/runs/{run['id']}/scope-options"
    assert client.post(endpoint, json={}).status_code == 200
    initial = detail(client, run["id"])["category_scope"]["ai_options"]

    def fail(*a, **kw):
        raise RuntimeError("AI temporarily unavailable")

    monkeypatch.setattr(llm_client, "chat_json", fail)
    response = client.post(endpoint + "?refresh=true", json={})
    assert response.status_code == 503
    assert detail(client, run["id"])["category_scope"]["ai_options"] == initial

    configure(monkeypatch, options("重新生成"))
    response = client.post(endpoint + "?refresh=true", json={})
    assert response.status_code == 200, response.text
    assert response.json()["generation"]["cached"] is False
    assert response.json()["options"] == options("重新生成")
    assert detail(client, run["id"])["status"] == "waiting_category_confirmation"


def test_first_model_failure_can_retry_without_manual_scope_entry(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    configure(monkeypatch)
    calls = []

    def once(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("fixture temporary failure")
        return options()

    monkeypatch.setattr(llm_client, "chat_json", once)
    endpoint = f"{PREFIX}/runs/{run['id']}/scope-options"
    assert client.post(endpoint, json={}).status_code == 503
    assert "ai_options" not in detail(client, run["id"])["category_scope"]
    assert client.post(endpoint, json={}).status_code == 200
    assert len(calls) == 2


@pytest.mark.parametrize("cache", [None, {"category": "invalid"}])
def test_invalid_cached_options_do_not_block_regeneration(api_env, monkeypatch, cache):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    configure(monkeypatch)
    store.mutate(run["id"], lambda current: current["category_scope"].update(
        ai_options=cache, ai_options_generation={"original_request": "文创"}))
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope-options", json={})
    assert response.status_code == 200, response.text
    assert response.json()["options"] == options()
    assert response.json()["generation"]["cached"] is False


@pytest.mark.parametrize("change", ["confirmed", "request"])
def test_slow_scope_suggestion_cannot_overwrite_changed_boundary(api_env, monkeypatch, change):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    configure(monkeypatch)

    def delayed(*a, **kw):
        def update(current):
            if change == "confirmed":
                current["status"] = "created"
                current["category_scope"]["status"] = "confirmed"
            else:
                current["category_scope"]["original_request"] = "文具"
        store.mutate(run["id"], update)
        return options()

    monkeypatch.setattr(llm_client, "chat_json", delayed)
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope-options", json={})
    assert response.status_code == 409, response.text
    assert "ai_options" not in detail(client, run["id"])["category_scope"]


@pytest.mark.parametrize("bad", [None, [], {"description": [], "geography": "全国"},
                                  {"description": "文物衍生品", "geography": None},
                                  {"description": "文物衍生品", "geography": "全国", "exclusions": "品牌"},
                                  {"description": "文物衍生品", "geography": "全国", "exclusions": [None]}])
def test_malformed_recommended_scope_is_rejected_as_validation_error(bad):
    raw = options()
    raw["category"][0]["recommended_scope"] = bad
    with pytest.raises(ValueError):
        scope.normalize_options(raw)


def test_legacy_option_shape_remains_valid_and_model_preset_is_never_confirmed():
    raw = options()
    for item in raw["category"]:
        item.pop("recommended_scope")
    assert scope.normalize_options(raw) == raw
    normalized = scope.normalize_options(options())
    assert "status" not in normalized["category"][0]["recommended_scope"]
    assert "confirmed_by" not in normalized["category"][0]["recommended_scope"]
