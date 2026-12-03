"""Independent research follows its own confirmed scope and collection wave."""
from io import BytesIO

from openpyxl import load_workbook

from test_pipeline_api import PREFIX, api_env, create, detail
from test_scope_options_guidance import configure, options
from mvp.pipeline import collectors, engine, store


def test_independent_scope_collection_analysis_and_exports(api_env, monkeypatch):
    client, _, _ = api_env
    projects = {}
    runs = {}
    for track, wave, target in (("category", 1, "文具"), ("product", 2, "笔记本")):
        response = client.post("/api/v1/projects", json={"name": f"项目{wave} · {target}"})
        assert response.status_code == 200
        project_id = response.json()["project"]["id"]
        projects[track] = project_id
        # Each worker wrapper must be removed before starting the next project.
        with monkeypatch.context() as scoped:
            runs[track] = run_project_backtest(client, scoped, project_id, track, wave, target)

    assert projects["category"] != projects["product"]
    assert runs["category"] != runs["product"]
    for track, project_id in projects.items():
        listing = client.get(f"{PREFIX}/runs", params={"project_id": project_id}).json()["runs"]
        assert [(row["id"], row["research_track"]) for row in listing] == [(runs[track], track)]
        assert detail(client, runs[track])["project_id"] == project_id


def run_project_backtest(client, monkeypatch, project_id, track, wave, target):
    platforms = ["douyin", "jd"]
    run = create(client, project_id, category=target, mode="backtest", confirm_category=False,
                 settings={"research_track": track, "use_llm": False, "platforms": platforms})
    run_id = run["id"]
    url = f"{PREFIX}/runs/{run_id}"
    other_wave = 3 - wave
    assert run["status"] == "waiting_category_confirmation"
    assert run["selected"] is None
    stage_keys = {stage["key"] for stage in run["stages"]}
    assert {f"collection_wave{wave}", f"wave{wave}", "scope"} <= stage_keys
    assert not stage_keys.intersection({f"collection_wave{other_wave}", f"wave{other_wave}", "selection"})
    assert client.post(f"{url}/start").status_code == 400

    suggestions = options()
    for option in suggestions["category"]:
        if track == "product":
            option["value"] = target
            option["recommended_scope"]["description"] += "，限研究该商品"
    configure(monkeypatch, suggestions)
    suggested = client.post(f"{url}/scope-options", json={})
    assert suggested.status_code == 200, suggested.text
    assert len(suggested.json()["options"]["category"]) == 3
    assert client.post(f"{url}/scope-options", json={}).json()["generation"]["cached"]
    scope = {"category": target, "description": target + "相关实物商品", "geography": "全国", "exclusions": []}
    assert client.post(f"{url}/scope", json=scope).status_code == 400
    draft = client.post(f"{url}/collection-keywords", json={"wave": 1, **scope})
    assert draft.status_code == 200, draft.text
    assert draft.json()["wave"] == wave
    plan = {"draft_id": draft.json()["draft_id"], "keywords": [target + " 购买体验", target + " 实物商品"],
            "target_comments_per_platform": 12, "items_per_keyword": 3, "comments_per_item": 4}
    bad_scope = {**scope, "geography": "河南", "collection_plan": plan}
    assert client.post(f"{url}/scope", json=bad_scope).status_code == 400
    valid = client.post(f"{url}/scope", json={**scope, "collection_plan": plan})
    assert valid.status_code == 200, valid.text
    confirmed = valid.json()["run"]
    assert confirmed["collection_plans"][str(wave)]["keywords"] == plan["keywords"]
    assert confirmed["selected"] == (target if track == "product" else None)

    collect = collectors.collect_bundle
    captured = []

    def collect_offline(*args, **kwargs):
        assert kwargs["mode"] == "backtest"
        captured.append(kwargs)
        return collect(*args, **kwargs)

    monkeypatch.setattr(collectors, "collect_bundle", collect_offline)
    response = client.post(f"{url}/start")
    assert response.status_code == 200, response.text
    assert response.json()["executor"] == "builtin"
    engine._running[run_id].result(timeout=45)
    executed = detail(client, run_id)
    assert executed["status"] in ("completed", "completed_with_gaps"), executed.get("error") or executed.get("waiting_reason")
    assert f"wave{wave}" in executed["results"]
    assert f"wave{other_wave}" not in executed["results"]
    assert not (store.run_dir(run_id) / f"bundle_w{other_wave}.json").exists()
    assert len(captured) == 1
    assert captured[0]["settings"]["wave"] == wave
    assert captured[0]["settings"]["platforms"] == platforms
    assert captured[0]["settings"]["collection_keywords"] == plan["keywords"]
    assert captured[0]["settings"]["target_comments_per_platform"] == 12

    collection = client.get(f"{url}/collection?wave={wave}")
    assert collection.status_code == 200 and collection.json()["available"]
    for kind in ("comments", "products"):
        workbook = client.get(f"{url}/collection/{kind}.xlsx?wave={wave}")
        assert workbook.status_code == 200, workbook.text
        with BytesIO(workbook.content) as stream:
            sheet = load_workbook(stream, read_only=True).worksheets[0]
            assert sheet.max_row > 1
    voc = client.get(f"{url}/voc?wave={wave}")
    assert voc.status_code == 200 and voc.json()["voc"], voc.text
    assert voc.json()["data_source"]["selected"] == confirmed["selected"]
    return run_id
