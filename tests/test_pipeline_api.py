"""Research HTTP integration: isolated DB/files, no browser or external API calls."""
import json
import sys
import uuid
from concurrent.futures import Future
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.app import app
from mvp.pipeline import api, engine, store

PREFIX = "/api/v1/research"


def test_comment_sentiment_is_enabled_by_default_and_can_be_explicitly_disabled():
    assert api._check_settings({})["comment_sentiment_enabled"] is True
    assert api._check_settings({"comment_sentiment_enabled": False})["comment_sentiment_enabled"] is False
    with pytest.raises(ValueError, match="comment_sentiment_enabled"):
        api._check_settings({"comment_sentiment_enabled": "false"})


def test_delegation_settings_need_explicit_authorization():
    with pytest.raises(ValueError, match="授权"):
        api._check_settings({"selection_mode": "delegated"})
    with pytest.raises(ValueError):
        api._check_settings({"selection_authorization": "   ", "selection_mode": "delegated"})
    defaults = api._check_settings({})
    assert defaults["selection_mode"] == "manual" and defaults["analysis_provider"] == "evidence_v2"
    assert api._check_settings({"analysis_provider": "legacy"})["analysis_provider"] == "legacy"
    checked = api._check_settings({"selection_mode": "delegated", "selection_authorization": "本次直接选品跑两波"})
    assert checked["selection_authorization"] == "本次直接选品跑两波"


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    for variable in ("MVP_LLM_API_KEY", "MVP_LLM_MODEL", "MVP_LLM_BASE_URL", "DEEPSEEK_API_KEY",
                     "COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                     "PIPELINE_ALLOW_LOCAL_CONFIG", "MVP_LLM_ALLOW_LOCAL_TEST_CONFIG"):
        monkeypatch.delenv(variable, raising=False)
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client, db.get_active_project_id(), tmp_path
    engine._running.clear()
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def create(client, project_id, **extra):
    confirm_category = extra.pop("confirm_category", True)
    payload = {"project_id": project_id, "category": "文创", "mode": "existing", "settings": {"use_llm": False}}
    payload.update(extra)
    response = client.post(PREFIX + "/runs", json=payload)
    assert response.status_code == 201, response.text
    run = response.json()["run"]
    if confirm_category:
        response = client.post(f"{PREFIX}/runs/{run['id']}/scope", json={
            "category": run["category"], "description": run["category"] + "相关实物商品，用于测试", "geography": "全国", "exclusions": []})
        assert response.status_code == 200, response.text
        run = response.json()["run"]
    return run


def test_collection_view_and_excel_use_the_same_run_wave_and_category(api_env):
    from io import BytesIO

    from openpyxl import load_workbook

    client, pid, _ = api_env
    run = create(client, pid)
    root = store.run_dir(run["id"])
    link = "https://shop.example/item?id=42&access_token=hidden"
    store.write_json(root / "bundle_w1.json", {
        "sources": [{"source_id": "ecom", "platform": "taobao", "channel": "ecommerce", "status": "success"}],
        "products": [
            {"name": "=1+2", "price": 25, "sales_raw": "10+人付款", "sales": 10, "category": "玩偶",
             "sales_metric": "purchasers_display", "source_url": link, "platform": "taobao", "collected_at": "2026-11-20"},
            {"name": "其他类目", "price": 10, "category": "杯子", "platform": "jd"},
        ],
        "videos": [{"id": "v1", "title": "原始视频", "platform": "bilibili"}],
        "comments": [
            {"id": "c1", "platform": "bilibili", "product_id": "v1", "original_text_raw": "样本原文",
             "published_at": "2026-11-20", "comment_level": 2, "parent_comment_id": "c0", "evidence_id": "ev1"},
            {"id": "r1", "platform": "taobao", "source_id": "ecom", "text": "电商评价"},
        ],
    })
    store.write_json(root / "bundle_w2.json", {"products": [{"name": "第二波数据", "category": "玩偶"}]})
    store.write_json(root / "cleaning_w1.json", {"rows": [{"evidence_id": "ev1", "keep": True}]})
    url = f"{PREFIX}/runs/{run['id']}/collection"

    response = client.get(url, params={"wave": 1, "category": "玩偶", "limit": 1})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ecommerce"]["total"] == data["social"]["total"] == 1
    assert data["ecommerce"]["all_total"] == 2
    assert data["ecommerce"]["rows"][0]["url"] == "https://shop.example/item?id=42"
    assert data["social"]["rows"][0]["parent_title"] == "原始视频"
    assert client.get(url, params={"wave": 2}).json()["ecommerce"]["rows"][0]["name"] == "第二波数据"

    product_response = client.get(data["downloads"]["products"])
    assert product_response.status_code == 200, product_response.text
    product_sheet = load_workbook(BytesIO(product_response.content)).active
    assert product_sheet.max_row == 2
    assert product_sheet["A2"].data_type != "f"
    assert product_sheet["B2"].value == 25
    assert product_sheet["C2"].value == "10+人付款"
    assert product_sheet["E2"].hyperlink.target == "https://shop.example/item?id=42"

    comment_response = client.get(data["downloads"]["comments"])
    assert comment_response.status_code == 200, comment_response.text
    comment_sheet = load_workbook(BytesIO(comment_response.content)).active
    assert list(comment_sheet.values)[1][4:7] == ("样本原文", 2, "c0")
    assert comment_sheet["K2"].value == "保留"


def test_collection_charts_use_full_filtered_sample_and_keep_sales_scopes_separate(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    units = {"platform": "taobao", "category": "玩偶", "sales_metric": "units_sold_display",
             "sales_window": "30d", "currency": "CNY"}
    historic = {"platform": "taobao", "category": "玩偶", "sales_metric": "unspecified_sales_metric",
                "sales_source_field": "销量/付款人数", "source_id": "import-1", "currency": "CNY"}
    rows = [
        {**units, "price": 5, "sales": 2}, {**units, "price": 10, "sales": 3},
        {**units, "price": 30, "price_is_conditional": True, "sales": 1},
        {**units, "price": 20, "sales": 100, "sales_raw": "100+件"},
        {**units, "price": 100, "sales": 10, "sales_window": "7d"},
        {**units, "price": 0, "sales": 0, "platform": "jd"},
        {**units, "price": 50, "sales": 100, "sales_metric": "purchasers_display"},
        {**units, "price": 50, "sales": 100, "sales_metric": "views"},
        {**units, "price": 50, "sales": 100, "sales_raw": "约100件"},
        {**units, "price": 18, "price_raw": "18–30元", "sales": 1},
        {**units, "price": 11, "currency": "USD", "sales": 1},
        {**historic, "price": 2, "sales": 7}, {**historic, "price": 8, "sales": 3},
        {**historic, "price": 8, "sales": 87, "source_id": "import-2"},
        {**units, "category": "杯子", "price": 30, "sales": 50},
    ]
    store.write_json(store.run_dir(run["id"]) / "bundle_w1.json", {"products": rows})

    response = client.get(f"{PREFIX}/runs/{run['id']}/collection", params={"category": "玩偶", "limit": 1})
    assert response.status_code == 200, response.text
    commerce = response.json()["ecommerce"]
    assert len(commerce["rows"]) == 1 and len(commerce["price_bands"]) == 5
    charts = commerce["charts"]
    assert [band["product_count"] for band in charts["price_bands"]] == [2, 3, 1, 1, 1, 3, 1]
    assert charts["sales_coverage"] == {"priced_product_count": 12, "exact_product_count": 6,
                                        "displayed_product_count": 3, "lower_bound_product_count": 1,
                                        "excluded_product_count": 2}
    groups = charts["sales_groups"]
    assert len(groups) == len({group["id"] for group in groups}) == 7
    units_30d = groups[0]
    assert units_30d["sales_total"] == 6 and units_30d["estimated_revenue_total"] == 40
    assert units_30d["revenue_product_count"] == 2
    assert units_30d["bands"][1]["sales_share"] == pytest.approx(1 / 3)
    assert units_30d["bands"][2]["revenue_share"] == pytest.approx(.75)
    assert units_30d["bands"][2]["revenue_product_count"] == 1
    assert units_30d["bands"][4]["revenue_product_count"] == 0
    assert all(group["estimated_revenue_total"] is None for group in groups
               if group["mode"] != "exact" or group["sales_metric"] == "purchasers_display")
    assert sorted(group["sales_total"] for group in groups if group["mode"] == "displayed") == [10, 87]
    zero = next(group for group in groups if group["platform"] == "jd")
    assert zero["bands"][0]["sales_share"] is None and zero["bands"][0]["revenue_share"] is None


def test_category_price_matrix_matches_filtered_pages_and_excel(api_env):
    from io import BytesIO

    from openpyxl import load_workbook

    client, pid, _ = api_env
    run = create(client, pid)
    products = [{"name": f"玩偶{price}", "category": "玩偶", "price": price}
                for price in (4.99, 5, 9.99, 10, 20, 30, 50, 100)]
    products.extend([
        {"name": "无价格", "category": "玩偶"},
        {"name": "区间报价", "category": "玩偶", "price": 8, "price_raw": "8–12元"},
        {"name": "美元报价", "category": "玩偶", "price": 8, "currency": "USD"},
        {"name": "杯子", "category": "杯子", "price": 7},
        {"name": "无品类", "price": 4},
    ])
    store.write_json(store.run_dir(run["id"]) / "bundle_w1.json", {
        "products": products, "comments": [{"id": "c1", "platform": "douyin", "text": "样本原文"}],
    })
    url = f"{PREFIX}/runs/{run['id']}/collection"

    unfiltered = client.get(url, params={"limit": 1}).json()
    commerce = unfiltered["ecommerce"]
    assert len(commerce["rows"]) == 1 and commerce["total"] == len(products)
    charts = commerce["charts"]
    matrix = charts["category_price_bands"]
    assert [row["category"] for row in matrix] == ["玩偶", "杯子", "未分类"]
    toys = matrix[0]
    assert toys["total"] == 11 and toys["priced_count"] == 8
    assert [band["id"] for band in toys["bands"]] == list(range(7))
    assert [band["count"] for band in toys["bands"]] == [1, 2, 1, 1, 1, 1, 1]
    assert [band["label"] for band in toys["bands"]] == [band["label"] for band in charts["price_bands"]]
    assert [sum(row["bands"][i]["count"] for row in matrix) for i in range(7)] == [
        band["product_count"] for band in charts["price_bands"]
    ]

    params = {"category": "玩偶", "price_band": 1, "limit": 1}
    matching = client.get(url, params=params).json()
    assert matching["ecommerce"]["price_band"] == 1
    assert matching["ecommerce"]["total"] == 2 and matching["ecommerce"]["all_total"] == len(products)
    assert [row["name"] for row in matching["ecommerce"]["rows"]] == ["玩偶5"]
    assert matching["social"] == unfiltered["social"]
    next_page = client.get(url, params={**params, "offset": 1}).json()
    assert [row["name"] for row in next_page["ecommerce"]["rows"]] == ["玩偶9.99"]
    assert next_page["downloads"] == matching["downloads"]
    download = client.get(matching["downloads"]["products"])
    assert download.status_code == 200, download.text
    assert [row[0] for row in load_workbook(BytesIO(download.content)).active.values][1:] == ["玩偶5", "玩偶9.99"]

    first_band = client.get(url, params={"price_band": 0}).json()
    assert first_band["ecommerce"]["total"] == 2 and first_band["downloads"]["products"].endswith("price_band=0")
    for endpoint in (url, f"{url}/products.xlsx"):
        assert client.get(endpoint, params={"price_band": 7}).status_code == 422


def test_new_run_asks_scope_before_any_collection_or_model_dispatch(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    assert run["status"] == "waiting_category_confirmation"
    assert run["category_scope"]["status"] == "pending"
    assert "文物文创" in run["category_scope"]["suggested_categories"]
    assert len(run["category_scope"]["questions"]) == 4
    monkeypatch.setattr(engine._pool, "submit", lambda *a, **kw: pytest.fail("Unconfirmed scope was executed"))
    for action in ("start", "resume"):
        response = client.post(f"{PREFIX}/runs/{run['id']}/{action}")
        assert response.status_code == 400 and "确认" in response.json()["message"]
    engine.execute(run["id"])
    state = detail(client, run["id"])
    assert state["status"] == "waiting_category_confirmation" and state["results"] == {}
    assert state["artifacts"] == [] and not state.get("agent_dispatch")


def test_ai_scope_options_use_original_request_without_confirming_or_starting(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False, category="衣服")
    from mvp.services import llm_client
    expected = {
        "category": [{"value": f"服装方向{i}", "reason": "用于区分研究子类"} for i in range(3)],
        "description": [{"value": f"纳入服装产品边界{i}", "reason": "明确产品范围"} for i in range(3)],
        "geography": [{"value": f"地域范围{i}", "reason": "控制覆盖范围"} for i in range(3)],
        "exclusions": [{"value": f"排除项{i}", "reason": "避免边界扩张"} for i in range(3)],
        "note": "选定后仍可修改。",
    }
    calls = []
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)

    def fake_chat(system, prompt, **kwargs):
        calls.append((system, json.loads(prompt), kwargs))
        return expected

    monkeypatch.setattr(llm_client, "chat_json", fake_chat)
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope-options", json={})
    assert response.status_code == 200, response.text
    assert response.json()["options"] == expected
    assert calls[0][1] == {"original_request": "衣服"}
    assert calls[0][2]["max_tokens"] == 3200
    state = detail(client, run["id"])
    assert state["status"] == "waiting_category_confirmation"
    assert state["category_scope"]["status"] == "pending"
    assert state["results"] == {} and state["artifacts"] == []
    assert not state.get("agent_dispatch")


def test_ai_scope_options_fail_closed_when_unconfigured_or_outside_confirmation(api_env, monkeypatch):
    client, pid, _ = api_env
    pending = create(client, pid, confirm_category=False)
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: pytest.fail("Unconfigured model must not be called"))
    response = client.post(f"{PREFIX}/runs/{pending['id']}/scope-options", json={})
    assert response.status_code == 503
    assert "手动填写" in response.json()["message"]

    confirmed = create(client, pid)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    response = client.post(f"{PREFIX}/runs/{confirmed['id']}/scope-options", json={})
    assert response.status_code == 409


def test_ai_scope_options_reject_invalid_model_choices(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: {"category": "not-a-list"})
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope-options", json={})
    assert response.status_code == 502
    state = detail(client, run["id"])
    assert state["status"] == "waiting_category_confirmation"
    assert state["category_scope"]["status"] == "pending"


def test_category_confirmation_is_persisted_without_auto_research(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    monkeypatch.setattr(engine._pool, "submit", lambda *a, **kw: pytest.fail("Scope confirmation must not self-dispatch"))
    payload = {"category": "文物文创", "description": "博物馆及文物衍生品", "geography": "全国", "exclusions": ["普通手账"]}
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope", json=payload)
    assert response.status_code == 200, response.text
    state = response.json()["run"]
    assert state["status"] == "created" and state["selected"] is None
    assert state["category"] == "文物文创" and state["category_scope"]["original_request"] == "文创"
    assert state["category_scope"]["profile"] == "museum_heritage"
    assert state["category_scope"]["confirmed_by"] == "user"
    assert (store.run_dir(run["id"]) / "confirmed_scope.json").is_file()
    assert state["results"] == {}
    assert client.post(f"{PREFIX}/runs/{run['id']}/scope", json=payload).status_code == 400


@pytest.mark.parametrize("field,value", [("category", "  "), ("description", "  "), ("geography", "  "), ("exclusions", ["  "])])
def test_category_confirmation_rejects_incomplete_answers(api_env, field, value):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    payload = {"category": "文物文创", "description": "博物馆衍生品", "geography": "全国", "exclusions": []}
    payload[field] = value
    response = client.post(f"{PREFIX}/runs/{run['id']}/scope", json=payload)
    assert response.status_code == 400, response.text
    assert detail(client, run["id"])["status"] == "waiting_category_confirmation"


def detail(client, run_id):
    response = client.get(f"{PREFIX}/runs/{run_id}")
    assert response.status_code == 200, response.text
    return response.json()["run"]


def artifacts(run, entries):
    store.mutate(run["id"], lambda state: state.update(artifacts=entries))


def mark_completed(state, key, result=None):
    stage = next(stage for stage in state["stages"] if stage["key"] == key)
    stage.update(status="completed", finished_at=store.utcnow())
    state["results"][key] = result or {"preserved": key}


def test_create_and_filter_run_keep_explicit_project_scope(api_env):
    client, pid, _ = api_env
    run = create(client, pid, category="  文创  ")
    assert run["category"] == "文创" and run["status"] == "created"
    assert run["selected"] is None and not run["synthetic"]
    assert run["settings"]["video_fallback"] == "caption"
    assert set(run["settings"]["platforms"]) == {"jd", "taobao", "tmall", "douyin", "bilibili", "xiaohongshu", "weibo"}
    other = db.add_project("独立API项目")
    second = create(client, other.id, category="文具", mode="backtest")
    assert second["synthetic"]
    listing = client.get(PREFIX + "/runs", params={"project_id": pid}).json()["runs"]
    assert [row["id"] for row in listing] == [run["id"]]
    assert detail(client, run["id"])["project_id"] == pid
    assert client.get(f"{PREFIX}/runs/{uuid.uuid4()}").status_code == 404
    assert client.post(PREFIX + "/runs", json={"project_id": 9999999, "category": "文创"}).status_code == 400


@pytest.mark.parametrize("payload,status", [
    ({"category": "   "}, 400),
    ({"category": ""}, 422),
    ({"category": "x" * 101}, 422),
    ({"mode": "fabricate"}, 422),
    ({"project_id": 0}, 422),
    ({"auto_confirm": True}, 422),
    ({"settings": {"auto_confirm": True}}, 400),
    ({"settings": {"api_key": "must-not-be-accepted"}}, 400),
    ({"settings": {"use_llm": "false"}}, 400),
    ({"settings": {"video_fallback": "paid_unapproved"}}, 400),
    ({"settings": {"limit": True}}, 400),
    ({"settings": {"max_keywords": 0}}, 400),
    ({"settings": {"max_keywords": 101}}, 400),
    ({"settings": {"analysis_provider": "legacy", "max_keywords": 7}}, 400),
    ({"settings": {"max_keywords": True}}, 400),
    ({"settings": {"items_per_keyword": 0}}, 400),
    ({"settings": {"items_per_keyword": 41}}, 400),
    ({"settings": {"analysis_provider": "legacy", "items_per_keyword": 21}}, 400),
    ({"settings": {"items_per_keyword": 1.5}}, 400),
    ({"settings": {"comments_per_item": 0}}, 400),
    ({"settings": {"comments_per_item": 5001}}, 400),
    ({"settings": {"comments_per_item": "10"}}, 400),
    ({"settings": {"timeout_seconds": 4}}, 400),
    ({"settings": {"timeout_seconds": 241}}, 400),
    ({"settings": {"timeout_seconds": True}}, 400),
    ({"settings": {"platforms": "bilibili"}}, 400),
    ({"settings": {"platforms": []}}, 400),
    ({"settings": {"platforms": ["untrusted-platform"]}}, 400),
    ({"settings": {"market_dataset_ids": [0]}}, 400),
    ({"settings": {"market_dataset_ids": [True]}}, 400),
    ({"settings": {"market_dataset_ids": "1"}}, 400),
    ({"settings": {"survey_codebook": []}}, 400),
])
def test_invalid_run_request_rejected_without_creating_run(api_env, payload, status):
    client, pid, _ = api_env
    response = client.post(PREFIX + "/runs", json={"project_id": pid, "category": "文创", **payload})
    assert response.status_code == status, response.text
    assert client.get(PREFIX + "/runs").json()["runs"] == []


@pytest.mark.parametrize("settings", [
    {"max_keywords": 1, "items_per_keyword": 1, "comments_per_item": 1, "timeout_seconds": 5},
    {"max_keywords": 6, "items_per_keyword": 20, "comments_per_item": 5000, "timeout_seconds": 240},
])
def test_collector_setting_boundaries_are_accepted(api_env, settings):
    client, pid, _ = api_env
    run = create(client, pid, settings=settings)
    assert all(run["settings"][key] == value for key, value in settings.items())


def test_survey_path_stays_inside_project_or_requires_upload(api_env, monkeypatch):
    client, pid, tmp_path = api_env
    project_root = tmp_path / "workspace"
    project_root.mkdir()
    monkeypatch.setattr(api, "ROOT", project_root.resolve())
    inside = project_root / "survey.json"
    inside.write_text('{"rows":[]}', encoding="utf-8")
    outside = tmp_path / "private.json"
    outside.write_text("private", encoding="utf-8")
    assert create(client, pid, survey_path=str(inside))["survey_path"] is None
    enabled = create(client, pid, confirm_category=False, survey_path=str(inside),
                     settings={"use_llm": False, "survey_enabled": True})
    snapshot = Path(enabled["survey_path"])
    assert snapshot.is_relative_to(store.run_dir(enabled["id"]))
    assert enabled["survey_path_origin"]["source_path"] == str(inside.resolve())
    inside.write_text("changed", encoding="utf-8")
    assert snapshot.read_text("utf-8") == '{"rows":[]}'
    for path in (str(outside), str(project_root / "../private.json"), str(project_root / "missing.json")):
        response = client.post(PREFIX + "/runs", json={"project_id": pid, "category": "文创", "survey_path": path})
        assert response.status_code == 400


def test_artifacts_are_run_scoped_and_block_outside_files(api_env):
    client, pid, tmp_path = api_env
    first, second = create(client, pid), create(client, pid)
    owned = store.run_dir(first["id"]) / "evidence.csv"
    owned.write_bytes(b"id,value\n1,real\n")
    outside = tmp_path / "private.txt"
    outside.write_bytes(b"must-not-leak")
    artifacts(first, [{"id": "owned", "path": str(owned), "name": "evidence.csv", "media_type": "text/csv"},
                      {"id": "outside", "path": str(outside)},
                      {"id": "traversal", "path": str(store.run_dir(first["id"]) / ".." / second["id"] / "other.txt")},
                      {"id": "missing", "path": str(store.run_dir(first["id"]) / "missing.txt")}])
    (store.run_dir(second["id"]) / "other.txt").write_bytes(b"other-run")
    owned_response = client.get(f"{PREFIX}/runs/{first['id']}/artifacts/owned")
    assert owned_response.status_code == 200 and owned_response.content == owned.read_bytes()
    assert owned_response.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{PREFIX}/runs/{second['id']}/artifacts/owned").status_code == 404
    for key in ("outside", "traversal", "missing", "not-listed"):
        response = client.get(f"{PREFIX}/runs/{first['id']}/artifacts/{key}")
        assert response.status_code == 404
        assert b"must-not-leak" not in response.content


def test_stage_results_and_sandboxed_html_preview_are_bound_to_registered_snapshot(api_env):
    from mvp.pipeline.reports import generate_report

    client, pid, _ = api_env
    run = create(client, pid)
    root = store.run_dir(run["id"])
    snapshot_id = uuid.uuid4().hex
    payload = {"ranking": [{"category": "书签", "hot_score": 55, "potential_score": 61}],
               "weights": {"need": 1.0}}
    history = {"snapshot_id": snapshot_id, "stage": "wave1", "payload": payload, "rows": None}
    (root / "history" / f"wave1_{snapshot_id}.json").write_text(json.dumps(history), encoding="utf-8")
    generated = generate_report(root / "artifacts", "wave1", "第一波完整品类评估", payload)
    for item in generated:
        item["snapshot_id"] = snapshot_id
        item["created_at"] = store.utcnow()
    store.mutate(run["id"], lambda state: state.update(artifacts=generated))

    index = client.get(f"{PREFIX}/runs/{run['id']}/stages")
    assert index.status_code == 200
    wave1 = next(item for item in index.json()["stages"] if item["stage"] == "wave1")
    assert wave1["html_available"] is True and wave1["snapshot_id"] == snapshot_id
    assert wave1["result_available"] is True
    detail = client.get(f"{PREFIX}/runs/{run['id']}/stages/wave1")
    assert detail.status_code == 200
    assert detail.json()["payload"] == payload
    assert detail.json()["result_origin"] == "registered_snapshot"

    preview = client.get(detail.json()["preview_href"])
    assert preview.status_code == 200
    assert preview.headers["content-type"].startswith("text/html")
    assert preview.headers["content-disposition"] == "inline"
    assert "sandbox; default-src 'none'" in preview.headers["content-security-policy"]
    assert "品类潜力程度" in preview.text

    html_artifact = next(item for item in generated if item["media_type"] == "text/html")
    Path(html_artifact["path"]).write_text("tampered", encoding="utf-8")
    assert client.get(detail.json()["preview_href"]).status_code == 409


@pytest.mark.parametrize("status", ["pending", "running", "completed"])
def test_stage_index_does_not_infer_result_availability_from_node_status(api_env, status):
    client, pid, _ = api_env
    run = create(client, pid)
    def prepare(state):
        next(node for node in state["stages"] if node["key"] == "wave2")["status"] = status
        state["results"]["wave2"] = None
    store.mutate(run["id"], prepare)
    endpoint = f"{PREFIX}/runs/{run['id']}/stages"
    wave2 = next(node for node in client.get(endpoint).json()["stages"] if node["stage"] == "wave2")
    assert wave2["status"] == status and wave2["result_available"] is False
    assert wave2["html_available"] is False
    response = client.get(endpoint + "/wave2")
    assert response.status_code == 404 and "尚未生成" in response.json()["message"]


def test_stage_result_availability_changes_when_result_is_saved_and_survives_recovery(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    endpoint = f"{PREFIX}/runs/{run['id']}/stages"
    def indexed():
        return next(node for node in client.get(endpoint).json()["stages"] if node["stage"] == "wave2")
    store.mutate(run["id"], lambda state: next(node for node in state["stages"] if node["key"] == "wave2").update(status="running"))
    assert indexed()["result_available"] is False
    store.mutate(run["id"], lambda state: mark_completed(state, "wave2", {"pain_ranking": []}))
    assert indexed()["result_available"] is True
    response = client.get(endpoint + "/wave2")
    assert response.status_code == 200 and response.json()["result_origin"] == "run_results"
    assert response.json()["payload"] == {"pain_ranking": []}
    # Recovering a node must not hide its previously saved evidence/result.
    store.mutate(run["id"], lambda state: next(node for node in state["stages"] if node["key"] == "wave2").update(status="running"))
    assert indexed()["status"] == "running" and indexed()["result_available"] is True
    assert client.get(endpoint + "/wave2").status_code == 200


def test_stage_index_marks_registered_snapshot_without_html_or_run_result_available(api_env):
    import hashlib
    client, pid, _ = api_env
    run = create(client, pid)
    root = store.run_dir(run["id"])
    snapshot_id = uuid.uuid4().hex
    payload = {"pain_ranking": [], "scope": "saved second-wave result"}
    history = {"snapshot_id": snapshot_id, "stage": "wave2", "payload": payload, "rows": None}
    (root / "history" / f"wave2_{snapshot_id}.json").write_text(json.dumps(history), encoding="utf-8")
    structured = root / "artifacts" / "wave2.json"
    structured.parent.mkdir(exist_ok=True)
    structured.write_text(json.dumps({"payload": payload, "rows": None}), encoding="utf-8")
    item = {"id": "wave2-json", "stage": "wave2", "snapshot_id": snapshot_id,
            "media_type": "application/json", "path": str(structured),
            "sha256": hashlib.sha256(structured.read_bytes()).hexdigest()}
    store.mutate(run["id"], lambda state: state["artifacts"].append(item))
    endpoint = f"{PREFIX}/runs/{run['id']}/stages"
    wave2 = next(node for node in client.get(endpoint).json()["stages"] if node["stage"] == "wave2")
    assert wave2["html_available"] is False and wave2["result_available"] is True
    assert wave2["snapshot_id"] == snapshot_id
    response = client.get(endpoint + "/wave2")
    assert response.status_code == 200 and response.json()["result_origin"] == "registered_snapshot"
    assert response.json()["payload"] == payload


def test_stage_raw_word_alone_is_not_a_generated_analysis_result(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    store.mutate(run["id"], lambda state: state["artifacts"].append({
        "id": "raw-only", "stage": "wave2", "raw_evidence": True, "name": "raw.docx",
        "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}))
    endpoint = f"{PREFIX}/runs/{run['id']}/stages"
    wave2 = next(node for node in client.get(endpoint).json()["stages"] if node["stage"] == "wave2")
    assert len(wave2["raw_words"]) == 1
    assert wave2["result_available"] is False and wave2["snapshot_id"] is None
    assert client.get(endpoint + "/wave2").status_code == 404


def test_product_upload_invalidates_wave1_not_questionnaire(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    def prepared(state):
        state["status"] = "waiting_product_confirmation"
        for key in ("brief", "collection_wave1", "survey", "cleaning_wave1", "wave1"):
            mark_completed(state, key)
        state["artifacts"] = [{"id": key, "stage": key} for key in ("brief", "survey", "collection_wave1", "wave1")]
    store.mutate(run["id"], prepared)
    response = client.post(f"{PREFIX}/runs/{run['id']}/inputs", data={"kind": "product", "platform": "京东"},
                           files={"file": ("../../products.csv", b"name,price\nfixture,10\n", "text/csv")})
    assert response.status_code == 201, response.text
    item = response.json()["input"]
    path = Path(item["path"]).resolve()
    assert path.is_relative_to(store.run_dir(run["id"]) / "inputs")
    assert item["name"] == "products.csv" and path.suffix == ".csv"
    assert path.read_bytes() == b"name,price\nfixture,10\n"
    state = detail(client, run["id"])
    assert state["status"] == "created"
    assert state["results"]["survey"] == {"preserved": "survey"}
    assert state["results"]["brief"] == {"preserved": "brief"}
    for key in ("collection_wave1", "cleaning_wave1", "wave1"):
        assert key not in state["results"]
        assert next(s for s in state["stages"] if s["key"] == key)["status"] == "pending"
    assert {item["stage"] for item in state["artifacts"]} == {"brief", "survey"}


def test_wave2_upload_preserves_wave1_decision_and_invalidates_downstream(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    def prepared(state):
        state.update(status="failed", selected="帆布包", decision={"selected": "帆布包", "actor": "user"})
        for key in ("survey", "wave1", "selection", "collection_wave2", "cleaning", "wave2", "planning"):
            mark_completed(state, key)
        state["artifacts"] = [{"id": key, "stage": key} for key in ("survey", "wave1", "selection", "collection_wave2", "wave2", "planning")]
    store.mutate(run["id"], prepared)
    response = client.post(f"{PREFIX}/runs/{run['id']}/inputs", data={"kind": "comment"},
                           files={"file": ("comments.json", b'[{"text":"needs more room"}]', "application/json")})
    assert response.status_code == 201, response.text
    state = detail(client, run["id"])
    assert state["selected"] == "帆布包" and state["decision"]["actor"] == "user"
    assert "wave1" in state["results"] and "selection" in state["results"]
    for key in ("collection_wave2", "cleaning", "wave2", "planning"):
        assert key not in state["results"]
    assert "survey" in state["results"]
    assert {item["stage"] for item in state["artifacts"]} == {"survey", "wave1", "selection"}


def test_replacement_survey_invalidates_old_ranking_choice_and_keeps_collection(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    def prepared(state):
        state["settings"]["survey_enabled"] = True
        state.update(status="failed", selected="帆布包", decision={"selected": "帆布包", "actor": "user", "time": "original-time"})
        for key in ("brief", "collection_wave1", "survey", "cleaning_wave1", "wave1", "selection", "collection_wave2", "cleaning", "wave2", "planning"):
            mark_completed(state, key)
        state["artifacts"] = [{"id": key, "stage": key} for key in ("collection_wave1", "videos_wave1", "survey", "cleaning_wave1", "wave1", "selection", "collection_wave2", "videos_wave2", "wave2", "planning")]
    store.mutate(run["id"], prepared)
    response = client.post(f"{PREFIX}/runs/{run['id']}/inputs", data={"kind": "survey"},
                           files={"file": ("new_survey.json", b'{"rows":[]}', "application/json")})
    assert response.status_code == 201, response.text
    state = detail(client, run["id"])
    assert state["status"] == "created" and state["selected"] is None and "decision" not in state
    assert state["decision_history"][0]["selected"] == "帆布包"
    assert state["decision_history"][0]["actor"] == "user" and state["decision_history"][0]["invalidated_at"]
    for key in ("brief", "collection_wave1", "cleaning_wave1"):
        assert state["results"][key] == {"preserved": key}
    for key in ("survey", "wave1", "selection", "collection_wave2", "cleaning", "wave2", "planning"):
        assert key not in state["results"]
        stage = next(item for item in state["stages"] if item["key"] == key)
        assert stage["status"] == "pending" and stage["started_at"] is None and stage["finished_at"] is None
    assert {item["stage"] for item in state["artifacts"]} == {"collection_wave1", "videos_wave1", "cleaning_wave1"}


@pytest.mark.parametrize("status", ["running", "completed", "completed_with_gaps", "cancelled"])
def test_upload_is_rejected_while_running_or_finished(api_env, status):
    client, pid, _ = api_env
    run = create(client, pid)
    store.mutate(run["id"], lambda state: state.update(status=status))
    response = client.post(f"{PREFIX}/runs/{run['id']}/inputs", data={"kind": "comment"},
                           files={"file": ("comments.csv", b"text\nexample\n", "text/csv")})
    assert response.status_code == 409
    assert detail(client, run["id"])["inputs"] == []


@pytest.mark.parametrize("filename,data,status", [("bad.exe", b"data", 400), ("empty.csv", b"", 400)])
def test_upload_rejects_bad_inputs_without_invalidating_prior_work(api_env, filename, data, status):
    client, pid, _ = api_env
    run = create(client, pid)
    store.mutate(run["id"], lambda state: mark_completed(state, "wave1"))
    response = client.post(f"{PREFIX}/runs/{run['id']}/inputs", data={"kind": "product"},
                           files={"file": (filename, data, "application/octet-stream")})
    assert response.status_code == status
    assert detail(client, run["id"])["results"]["wave1"] == {"preserved": "wave1"}


class ImmediateExecutor:
    def submit(self, fn, *args):
        future = Future()
        try:
            future.set_result(fn(*args))
        except Exception as error:
            future.set_exception(error)
        return future


def offline_worker(monkeypatch):
    """Exercise the real routes/engine/state with deterministic dependency fixtures."""
    from mvp.pipeline import analysis, collectors, reports, survey
    # These are business-flow integration tests. The embedded runtime boundary
    # has its own transport/tool tests and never makes model calls under pytest.
    from mvp.services import dsh_dispatch
    monkeypatch.setattr(dsh_dispatch, "submit", lambda rid, operation="start": {"run": engine.start(rid)})
    monkeypatch.setattr(engine, "_pool", ImmediateExecutor())
    monkeypatch.setattr(reports, "generate_report", lambda *a, **kw: [])
    monkeypatch.setattr(analysis, "build_brief", lambda *a, **kw: {"categories": ["帆布包", "未知产品"], "keywords": ["帆布包"]})
    monkeypatch.setattr(analysis, "clean_comments", lambda rows, **kw: {"rows": [{**r, "keep": True} for r in rows], "summary": {"semantic_status": "completed"}})
    monkeypatch.setattr(analysis, "clean_products", lambda rows, *a, **kw: {"rows": [{**r, "keep": True} for r in rows], "summary": {"semantic_status": "completed"}})
    monkeypatch.setattr(analysis, "analyze_wave1", lambda *a, **kw: {"ranking": [
        {"category": "帆布包", "potential_score": 60, "eligible_for_selection": True},
        {"category": "未知产品", "potential_score": 80, "eligible_for_selection": False}],
        "recommendation": {"category": "帆布包", "llm_status": "completed"}})
    monkeypatch.setattr(analysis, "analyze_wave2", lambda *a, **kw: {"pain_ranking": [], "concept": {"name": "测试概念", "llm_status": "completed"}})
    monkeypatch.setattr(survey, "load_survey", lambda *a, **kw: {"status": "ready", "rows": [], "sample_size": 10, "synthetic": False})
    monkeypatch.setattr(collectors, "collect_bundle", lambda *a, **kw: {
        "products": [{"id": "p1", "name": "测试用帆布包", "platform": "jd", "category": "帆布包", "price": 20, "evidence_id": "p:1", "synthetic": False}],
        "comments": [{"id": "c1", "text": "容量太小", "category": "帆布包", "evidence_id": "c:1", "synthetic": False}],
        "videos": [{"id": "v1", "summary": "测试视频材料", "relevance": "relevant", "synthetic": False}],
        "sources": [], "limitations": [], "synthetic": False})


def test_real_http_run_requires_explicit_product_confirmation(api_env, monkeypatch):
    client, pid, _ = api_env
    offline_worker(monkeypatch)
    # Keep this product-confirmation test independent of the optional second-
    # wave questionnaire gate; its defaults are tested by the survey tests.
    run = create(client, pid, settings={"use_llm": False, "survey_enabled_wave2": False})
    assert client.post(f"{PREFIX}/runs/{run['id']}/start").status_code == 200
    waiting = detail(client, run["id"])
    assert waiting["status"] == "waiting_product_confirmation" and waiting["selected"] is None
    assert waiting["results"]["wave1"]["logic_version"] == "evidence_v2.0"
    assert waiting["results"]["wave1"]["ranking"][0]["potential_score"] is None
    assert "wave2" not in waiting["results"] and "decision" not in waiting
    assert client.post(f"{PREFIX}/runs/{run['id']}/resume").status_code == 400
    assert client.post(f"{PREFIX}/runs/{run['id']}/confirm", json={"selected": "未知产品"}).status_code == 400
    assert client.post(f"{PREFIX}/runs/{run['id']}/confirm", json={"selected": "帆布包", "actor": "auto_backtest"}).status_code == 422
    assert detail(client, run["id"])["selected"] is None
    response = client.post(f"{PREFIX}/runs/{run['id']}/confirm", json={"selected": "帆布包"})
    assert response.status_code == 200, response.text
    completed = detail(client, run["id"])
    assert completed["decision"]["actor"] == "user"
    assert completed["selected"] == "帆布包" and completed["status"] == "completed"
    assert "wave2" in completed["results"] and "planning" in completed["results"]


def test_server_restart_recovers_then_http_resume_preserves_completed_stage(api_env, monkeypatch):
    client, pid, _ = api_env
    offline_worker(monkeypatch)
    run = create(client, pid)
    def interrupted(state):
        state["status"] = "running"
        state["execution_owner"] = {"pid": 99999999, "instance_id": "dead-test-process", "state": "running"}
        mark_completed(state, "brief", {"categories": ["帆布包"], "keywords": ["保存过的关键词"]})
        next(stage for stage in state["stages"] if stage["key"] == "collection_wave1")["status"] = "running"
    store.mutate(run["id"], interrupted)
    from mvp.pipeline import analysis
    def should_not_repeat(*args, **kwargs):
        raise AssertionError("Completed brief must not be regenerated")
    monkeypatch.setattr(analysis, "build_brief", should_not_repeat)
    monkeypatch.setattr(store, "execution_owner_status", lambda owner: "dead")
    # A second app lifespan represents a process restart using the persisted DB.
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as restarted:
        recovered = detail(restarted, run["id"])
        assert recovered["status"] == "interrupted"
        assert next(stage for stage in recovered["stages"] if stage["key"] == "collection_wave1")["status"] == "pending"
        assert recovered["results"]["brief"]["keywords"] == ["保存过的关键词"]
        response = restarted.post(f"{PREFIX}/runs/{run['id']}/resume", json={"allow_partial_sources": True})
        assert response.status_code == 200, response.text
        state = detail(restarted, run["id"])
        assert state["status"] == "waiting_product_confirmation"
        assert state["settings"]["allow_partial_sources"] is True
        assert state["results"]["brief"]["keywords"] == ["保存过的关键词"]


def test_capabilities_never_expose_credentials(api_env, monkeypatch):
    client, _, _ = api_env
    from mvp.services import llm_client
    secret = "sk-" + "sensitive" * 4
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": True, "provider": "deepseek", "model": "deepseek-chat", "api_key": secret})
    response = client.get(PREFIX + "/capabilities")
    assert response.status_code == 200
    assert response.json()["llm"] == {"configured": True, "provider": "deepseek", "model": "deepseek-chat"}
    assert secret not in response.text and "api_key" not in response.text


def test_report_refresh_route_is_a_presentation_export(api_env, monkeypatch):
    client, pid, _ = api_env
    from mvp.pipeline import report_refresh
    run = create(client, pid)
    calls = []
    def export(run_id, stages):
        calls.append((run_id, stages))
        return {"run": {"id": run_id}, "refresh": {"stages": stages}}
    monkeypatch.setattr(report_refresh, "refresh_reports", export)
    def no_dispatch(*args, **kwargs):
        raise AssertionError("Refreshing presentation must not invoke an Agent")
    monkeypatch.setattr(api.dsh_dispatch, "submit", no_dispatch)
    response = client.post(f"{PREFIX}/runs/{run['id']}/refresh-reports", json={"stages": ["brief", "wave1"]})
    assert response.status_code == 200
    assert calls == [(run["id"], ["brief", "wave1"])]
    assert response.json()["refresh"]["stages"] == ["brief", "wave1"]


def test_report_refresh_route_rejects_active_run_and_unknown_parameters(api_env):
    client, pid, _ = api_env
    run = create(client, pid)
    endpoint = f"{PREFIX}/runs/{run['id']}/refresh-reports"
    assert client.post(endpoint, json={}).status_code == 400
    assert client.post(endpoint, json={"stages": []}).status_code == 422
    assert client.post(endpoint, json={"score": 100}).status_code == 422


def test_wave_one_keyword_draft_is_displayable_and_saved_with_user_edits(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    from mvp.pipeline import analysis
    monkeypatch.setattr(analysis, "suggest_collection_keywords", lambda category, scope, selected, use_llm: {
        "keywords": ["博物馆文创 帆布包"],
        "generation": {"source": "deepseek", "status": "completed", "model": "fixture-ds", "generated_at": None},
    })
    scope = {"category": "文物文创", "description": "全国博物馆及文物衍生品", "geography": "全国",
             "exclusions": ["无文物关联的普通文具"]}
    generated = client.post(f"{PREFIX}/runs/{run['id']}/collection-keywords", json={"wave": 1, **scope})
    assert generated.status_code == 200, generated.text
    draft = generated.json()
    assert draft["keywords"] == ["博物馆文创 帆布包"]
    assert draft["generation"]["source"] == "deepseek"
    assert detail(client, run["id"])["status"] == "waiting_category_confirmation"

    plan = {"draft_id": draft["draft_id"], "keywords": ["博物馆文创 帆布包", "三星堆青铜面具挂件"],
            "target_comments_per_platform": 240, "items_per_keyword": 12, "comments_per_item": 40}
    confirmed = client.post(f"{PREFIX}/runs/{run['id']}/scope", json={**scope, "collection_plan": plan})
    assert confirmed.status_code == 200, confirmed.text
    saved = detail(client, run["id"])["collection_plans"]["1"]
    assert saved["suggested_keywords"] == ["博物馆文创 帆布包"]
    assert saved["keywords"] == plan["keywords"]
    assert saved["keywords_edited"] is True
    assert saved["target_comments_per_platform"] == 240
    assert saved["items_per_keyword"] == 12 and saved["comments_per_item"] == 40


def test_wave_two_keyword_draft_and_user_plan_reach_the_collector_settings(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid)

    def wait_for_selection(state):
        state["status"] = "waiting_product_confirmation"
        state["results"]["wave1"] = {"logic_version": "evidence_v2.0", "ranking": [
            {"category": "冰箱贴", "eligible_for_selection": True, "evidence_ids": ["product-1"]}
        ]}

    store.mutate(run["id"], wait_for_selection)
    from mvp.pipeline import analysis, analysis_gateway
    monkeypatch.setattr(analysis_gateway, "selectable_candidate", lambda wave1, row: row.get("eligible_for_selection") is True)
    monkeypatch.setattr(analysis, "suggest_collection_keywords", lambda category, scope, selected, use_llm: {
        "keywords": ["博物馆文创 冰箱贴"],
        "generation": {"source": "deepseek", "status": "completed", "model": "fixture-ds", "generated_at": None},
    })

    generated = client.post(f"{PREFIX}/runs/{run['id']}/collection-keywords", json={"wave": 2, "selected": "冰箱贴"})
    assert generated.status_code == 200, generated.text
    draft = generated.json()
    assert draft["keywords"] == ["博物馆文创 冰箱贴"]
    assert draft["context"]["selected"] == "冰箱贴"

    plan = {"draft_id": draft["draft_id"], "keywords": ["博物馆文创 冰箱贴", "三星堆冰箱贴挂件"],
            "target_comments_per_platform": 420, "items_per_keyword": 17, "comments_per_item": 63}
    submitted = []

    def accept_dispatch(run_id, operation):
        submitted.append((run_id, operation, detail(client, run_id)))
        return {"run": detail(client, run_id)}

    monkeypatch.setattr(api.dsh_dispatch, "submit", accept_dispatch)
    out_of_scope_plan = {**plan, "keywords": ["博物馆文创 帆布包"]}
    rejected = client.post(f"{PREFIX}/runs/{run['id']}/confirm", json={"selected": "冰箱贴", "collection_plan": out_of_scope_plan})
    assert rejected.status_code == 400 and "冰箱贴" in rejected.json()["message"]
    assert not submitted
    assert detail(client, run["id"])["status"] == "waiting_product_confirmation"

    confirmed = client.post(f"{PREFIX}/runs/{run['id']}/confirm", json={"selected": "冰箱贴", "collection_plan": plan})
    assert confirmed.status_code == 200, confirmed.text
    assert submitted[0][:2] == (run["id"], "start")
    saved = submitted[0][2]["collection_plans"]["2"]
    assert saved["keywords"] == plan["keywords"]
    assert saved["suggested_keywords"] == draft["keywords"]
    assert saved["keywords_edited"] is True
    assert (saved["target_comments_per_platform"], saved["items_per_keyword"], saved["comments_per_item"]) == (420, 17, 63)

    settings = engine._wave_collection_settings(submitted[0][2], 2)
    assert settings["collection_keywords"] == plan["keywords"]
    assert (settings["target_comments_per_platform"], settings["items_per_keyword"], settings["comments_per_item"]) == (420, 17, 63)


def test_late_keyword_suggestion_cannot_replace_a_newer_draft(api_env, monkeypatch):
    client, pid, _ = api_env
    run = create(client, pid, confirm_category=False)
    from mvp.pipeline import analysis
    from threading import Event, Thread
    entered, release = Event(), Event()
    original = analysis.suggest_collection_keywords
    calls = []

    def suggest(category, scope, selected, use_llm):
        if not calls:
            calls.append("slow")
            entered.set()
            assert release.wait(5)
            return {"keywords": ["旧范围关键词"], "generation": {"source": "rules", "status": "fallback"}}
        calls.append("fast")
        return {"keywords": ["最新范围关键词"], "generation": {"source": "rules", "status": "fallback"}}

    monkeypatch.setattr(analysis, "suggest_collection_keywords", suggest)
    old_response = []

    def old_request():
        old_response.append(client.post(f"{PREFIX}/runs/{run['id']}/collection-keywords", json={
            "wave": 1, "category": "文创旧范围", "description": "旧范围", "geography": "全国", "exclusions": []}))

    thread = Thread(target=old_request)
    thread.start()
    assert entered.wait(5)
    latest = client.post(f"{PREFIX}/runs/{run['id']}/collection-keywords", json={
        "wave": 1, "category": "文创新范围", "description": "新范围", "geography": "全国", "exclusions": []})
    assert latest.status_code == 200, latest.text
    release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert old_response and old_response[0].status_code == 400
    assert "更新的关键词建议" in old_response[0].json()["message"]

    state = detail(client, run["id"])
    draft = state["collection_plan_drafts"]["1"]
    assert draft["keywords"] == ["最新范围关键词"]
    assert draft["context"]["category"] == "文创新范围"
