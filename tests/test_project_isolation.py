"""企划项目/数据空间机制测试：项目隔离、数据来源、数据集管理。

运行：cd src && python -m pytest ../tests -q
"""

import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from _retail_fixture import retail_csv

from mvp import db
from mvp.services import cleaning, consumer_analysis, opportunity, project, upload



@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    """每个测试使用独立 SQLite + 独立上传目录。"""
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    monkeypatch.setenv("MVP_DATA_DIR", str(tmp_path))
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _read(name):
    return retail_csv(name)


def _projects():
    ps = {p["name"]: p for p in db.list_projects()}
    return ps


def test_projects_seeded():
    ps = _projects()
    assert "系统演示项目" in ps and ps["系统演示项目"]["is_demo"] is True
    assert "企业选品工作区" in ps and ps["企业选品工作区"]["is_demo"] is False
    # 默认激活文创项目
    assert db.get_active_project_id() == ps["企业选品工作区"]["id"]


def test_create_project_activates_new_workspace():
    from fastapi.testclient import TestClient
    from mvp.app import app

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        response = client.post("/api/v1/projects", json={"name": "全新隔离项目"})
        assert response.status_code == 200
        project_id = response.json()["project"]["id"]
        assert db.get_active_project_id() == project_id
        assert client.get("/api/v1/projects/active").json()["project"]["id"] == project_id


def test_legacy_migration_isolation():
    # 构造旧版（无 project_id）数据：样例 / 文创组 / 测试遗留
    db.add_dataset(dataset_type="sales", file_name="sales.csv", source="样例数据", record_count=72, status="cleaned", file_path="x")
    db.add_dataset(dataset_type="sales", file_name="文创销售.xlsx", source="企业上传（销售数据）", record_count=48, status="cleaned", file_path="x")
    db.add_dataset(dataset_type="sales", file_name="test.csv", source="企业上传（销售数据）", record_count=3, status="uploaded", file_path="x")
    db._migrate_legacy_datasets()
    demo = [p for p in db.list_projects() if p["is_demo"]][0]
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    ds = db.list_datasets()
    by_rows = {d["record_count"]: d for d in ds}
    assert by_rows[72]["project_id"] == demo["id"] and by_rows[72]["is_active"] is False
    assert by_rows[48]["project_id"] == demo["id"] and by_rows[48]["is_active"] is False
    assert by_rows[3]["project_id"] == demo["id"] and by_rows[3]["is_active"] is False


def test_data_source_summary():
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    for t, rows, src in (("sales", 48, "企业上传"), ("cost", 8, "企业上传"), ("inventory", 8, "企业上传"), ("reviews", 128, "企业上传")):
        db.add_dataset(dataset_type=t, file_name=f"{t}.xlsx", source=src, record_count=rows, status="cleaned", file_path="x", project_id=merch["id"])
    s = project.data_source_summary(merch["id"])
    assert s["project"]["id"] == merch["id"]
    assert s["datasets"]["sales"]["rows"] == 48
    assert s["datasets"]["cost"]["rows"] == 8
    assert s["datasets"]["inventory"]["rows"] == 8
    assert s["datasets"]["reviews"]["rows"] == 128
    assert s["total_rows"] == 192


def test_resolve_dataset_cross_project_rejected():
    demo = [p for p in db.list_projects() if p["is_demo"]][0]
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    ds = db.add_dataset(dataset_type="sales", file_name="demo.csv", source="样例数据", record_count=10, status="cleaned", file_path="x", project_id=demo["id"])
    with pytest.raises(project.ProjectError, match="不属于当前项目"):
        project.resolve_dataset(ds.id, merch["id"])


def test_upload_binds_active_project_and_delete():
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    r = upload.upload_dataset("sales.csv", _read("sales.csv"), "sales", source="样例", collect_time="2026-07-01")
    assert r["project_id"] == merch["id"]
    # 删除数据集
    assert db.delete_dataset(r["id"]) is True
    assert db.get_dataset(r["id"]) is None


def test_cleaned_reclean_interaction():
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    r = upload.upload_dataset("sales.csv", _read("sales.csv"), "sales", source="样例", collect_time="2026-07-01")
    first = cleaning.clean_and_validate(r["id"])
    assert first.get("quality_score") is not None
    again = cleaning.clean_and_validate(r["id"])
    assert again.get("already_cleaned") is True
    force = cleaning.clean_and_validate(r["id"], force=True)
    assert force.get("already_cleaned") is None
    assert force.get("quality_score") is not None
    assert isinstance(force.get("fields_mapping"), list)


def test_consumer_analysis_default_current_project():
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    rv = upload.upload_dataset("reviews.csv", _read("reviews.csv"), "reviews", source="样例", collect_time="2026-07-01")
    cleaning.clean_and_validate(rv["id"])
    out = consumer_analysis.analyze_consumer()
    assert out["dataset_id"] == rv["id"]
    assert out["project_id"] == merch["id"]
    assert out["review_count"] == 32


def test_deactivate_excludes_from_analysis():
    rv = upload.upload_dataset("reviews.csv", _read("reviews.csv"), "reviews", source="样例", collect_time="2026-07-01")
    cleaning.clean_and_validate(rv["id"])
    db.set_dataset_active(rv["id"], False)
    with pytest.raises(ValueError, match="没有可用的消费者评价数据"):
        consumer_analysis.analyze_consumer()


def test_opportunity_generate_only_current_project():
    merch = [p for p in db.list_projects() if not p["is_demo"]][0]
    demo = [p for p in db.list_projects() if p["is_demo"]][0]
    for t in ("sales", "cost", "inventory", "reviews"):
        r = upload.upload_dataset(f"{t}.csv", _read(f"{t}.csv"), t, source="样例", collect_time="2026-07-01")
        cleaning.clean_and_validate(r["id"])
    consumer_analysis.analyze_consumer()
    res = opportunity.generate_opportunities(project_id=merch["id"])
    assert len(res["opportunities"]) > 0
    # 全部机会属于文创项目
    assert db.list_opportunities(project_id=merch["id"])
    assert db.list_opportunities(project_id=demo["id"]) == []
    # 卡片视图也按项目隔离
    cards = opportunity.get_opportunity_cards(merch["id"])
    assert len(cards["opportunities"]) == len(res["opportunities"])
