"""Channel research jobs keep collection and completion independent, without live requests."""
from __future__ import annotations

from copy import deepcopy
from threading import Barrier

import pytest

from test_pipeline_api import PREFIX, api_env, detail
from mvp.pipeline import api, collectors, engine, store


@pytest.mark.parametrize("channel,platforms", [
    ("social", ["douyin", "weibo"]), ("commerce", ["taobao", "jd"]),
])
def test_channel_settings_are_explicit_and_isolated(channel, platforms):
    settings = api._check_settings({"collection_channel": channel, "platforms": platforms,
                                    "research_track": "category"})
    assert settings["platforms"] == platforms
    assert settings["collect_ecommerce_reviews"] is False
    assert settings["include_existing"] is False
    assert settings["survey_enabled"] is False
    assert settings["survey_enabled_wave2"] is False
    defaults = api._check_settings({"collection_channel": channel})
    assert set(defaults["platforms"]) == store.COLLECTION_CHANNEL_PLATFORMS[channel]


@pytest.mark.parametrize("settings", [
    {"collection_channel": "other"}, {"collection_channel": []},
    {"collection_channel": "social", "platforms": ["jd"]},
    {"collection_channel": "commerce", "platforms": ["douyin"]},
    {"collection_channel": "social", "platforms": []},
    {"collection_channel": "social", "collect_ecommerce_reviews": True},
    {"collection_channel": "commerce", "include_existing": True},
    {"collection_channel": "social", "survey_enabled": True},
    {"collection_channel": "commerce", "collect_ecommerce_reviews": "false"},
])
def test_channel_settings_reject_cross_channel_or_mixed_history(settings):
    with pytest.raises(ValueError):
        api._check_settings(settings)


def _create_confirmed_channel(client, project_id, channel, track):
    target = "文创挂件" if track == "product" else "文创"
    platforms = ["douyin"] if channel == "social" else ["jd"]
    response = client.post(PREFIX + "/runs", json={"project_id": project_id, "category": target,
        "mode": "backtest", "settings": {"research_track": track, "collection_channel": channel,
        "platforms": platforms, "use_llm": False, "analyze_expectations": False}})
    assert response.status_code == 201, response.text
    run = response.json()["run"]
    url = f"{PREFIX}/runs/{run['id']}"
    scope = {"category": target, "description": target + "相关实物商品", "geography": "全国", "exclusions": []}
    assert client.post(url + "/scope", json=scope).status_code == 400
    draft = client.post(url + "/collection-keywords", json={"wave": 1, **scope})
    assert draft.status_code == 200, draft.text
    plan = {"draft_id": draft.json()["draft_id"], "keywords": [target + " 购买体验"],
            "target_comments_per_platform": 12, "items_per_keyword": 3, "comments_per_item": 4}
    confirmation = client.post(url + "/scope", json={**scope, "collection_plan": plan})
    assert confirmation.status_code == 200, confirmation.text
    return confirmation.json()["run"]


@pytest.mark.parametrize("track", ["category", "product"])
@pytest.mark.parametrize("channel", ["social", "commerce"])
def test_channel_pipeline_finishes_without_other_channel(api_env, monkeypatch, track, channel):
    client, project_id, _ = api_env
    run = _create_confirmed_channel(client, project_id, channel, track)
    wave = 2 if track == "product" else 1
    collect = collectors.collect_bundle
    captured = []

    def collect_one(*args, **kwargs):
        assert kwargs["mode"] == "backtest"
        captured.append(deepcopy(kwargs["settings"]))
        bundle = collect(*args, **kwargs)
        if channel == "social":
            bundle["products"] = []
        else:
            bundle["comments"] = []
            bundle["videos"] = []
        return bundle

    monkeypatch.setattr(collectors, "collect_bundle", collect_one)
    engine.start(run["id"])
    engine._running[run["id"]].result(timeout=45)
    result = detail(client, run["id"])
    assert result["status"] in {"completed", "completed_with_gaps"}, result.get("error") or result.get("waiting_reason")
    assert result["results"][f"wave{wave}"]["collection_channel"] == channel
    assert len(captured) == 1
    assert captured[0]["platforms"] == run["settings"]["platforms"]
    assert f"wave{3-wave}" not in result["results"]
    snapshot = store.run_dir(run["id"]) / f"analysis_input_w{wave}.json"
    import json
    analytical = json.loads(snapshot.read_text(encoding="utf-8"))["bundle"]
    assert not analytical["products" if channel == "social" else "comments"]
    if channel == "social":
        response = client.get(f"{PREFIX}/runs/{run['id']}/voc?wave={wave}")
        assert response.status_code == 200, response.text
        assert response.json()["voc"] is not None
    listing = client.get(PREFIX + "/runs", params={"project_id": project_id}).json()["runs"]
    entry = next(row for row in listing if row["id"] == run["id"])
    assert entry["collection_channel"] == channel
    assert entry["collection_platforms"] == run["settings"]["platforms"]


def test_two_channel_run_workers_overlap_without_sharing_bundles(api_env, monkeypatch):
    client, project_id, _ = api_env
    social = _create_confirmed_channel(client, project_id, "social", "category")
    commerce = _create_confirmed_channel(client, project_id, "commerce", "category")
    rendezvous = Barrier(2)
    collect = collectors.collect_bundle

    def collect_together(*args, **kwargs):
        rendezvous.wait(timeout=15)
        bundle = collect(*args, **kwargs)
        if kwargs["settings"]["collection_channel"] == "social":
            bundle["products"] = []
        else:
            bundle["comments"] = []
            bundle["videos"] = []
        return bundle

    monkeypatch.setattr(collectors, "collect_bundle", collect_together)
    engine.start(social["id"])
    engine.start(commerce["id"])
    for run in (social, commerce):
        engine._running[run["id"]].result(timeout=45)
        saved = store.get(run["id"])
        assert saved["status"] in {"completed", "completed_with_gaps"}, saved.get("error") or saved.get("waiting_reason")
        assert saved["results"]["wave1"]["collection_channel"] == run["settings"]["collection_channel"]
    assert store.run_dir(social["id"]) != store.run_dir(commerce["id"])


def test_legacy_channel_inference_does_not_relabel_mixed_research():
    assert store.collection_channel({"settings": {"platforms": ["douyin", "weibo"]}}) == "social"
    assert store.collection_channel({"settings": {"platforms": ["jd"]}}) == "commerce"
    assert store.collection_channel({"settings": {"platforms": ["jd", "douyin"]}}) is None
    assert store.collection_channel({"settings": {}}) is None

