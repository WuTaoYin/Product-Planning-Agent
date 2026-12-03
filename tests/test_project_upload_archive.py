"""Project uploads keep immutable source files and bind the PID before async reads."""
import asyncio
import hashlib
import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvp import db
from mvp.pipeline import archive
from mvp.services import market, upload


@pytest.fixture(autouse=True)
def isolated_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PROJECT_ARCHIVE_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'uploads.db'}")
    monkeypatch.setenv("PIPELINE_ALLOW_LOCAL_CONFIG", "0")
    monkeypatch.setenv("MVP_LLM_ALLOW_LOCAL_TEST_CONFIG", "0")
    if db._engine is not None:
        db._engine.dispose()
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    first = db.add_project("上传项目甲")
    second = db.add_project("上传项目乙")
    db.set_active_project_id(first.id)
    yield first.id, second.id, tmp_path
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def csv_bytes(value):
    return f"SKU,商品名称,销量,售价,销售额\nSKU-{value},测试商品{value},{value},10,{value * 10}\n".encode("utf-8-sig")


def upload_file(kind, payload, pid=None):
    if kind == "enterprise":
        result = upload.upload_dataset("同名.csv", payload, "sales", project_id=pid)
        return result, Path(result["raw_path"]), Path(db.get_dataset(result["id"]).file_path)
    result = market.parse_market_file("同名.csv", payload, project_id=pid)
    return result, Path(result["source_file"]), Path(result["source_file"]).with_name("automatic_mapping_preview.csv")


@pytest.mark.parametrize("kind", ["enterprise", "market"])
def test_same_named_uploads_are_independent_across_and_within_projects(isolated_uploads, kind):
    first, second, _ = isolated_uploads
    # Omitted PID remains compatible with existing service callers.
    one, raw_one, standard_one = upload_file(kind, csv_bytes(1))
    original_standard = standard_one.read_bytes()
    two, raw_two, _ = upload_file(kind, csv_bytes(2), second)
    three, raw_three, _ = upload_file(kind, csv_bytes(3), first)
    assert len({raw_one.parent, raw_two.parent, raw_three.parent}) == 3
    assert raw_one.is_relative_to(archive.project_dir(first) / "uploads")
    assert raw_two.is_relative_to(archive.project_dir(second) / "uploads")
    assert raw_one.read_bytes() == csv_bytes(1)
    assert raw_two.read_bytes() == csv_bytes(2)
    assert raw_three.read_bytes() == csv_bytes(3)
    assert standard_one.read_bytes() == original_standard
    for result, raw, pid in ((one, raw_one, first), (two, raw_two, second), (three, raw_three, first)):
        provenance = json.loads(Path(result["source_metadata_path"]).read_text("utf-8"))
        assert provenance["project_id"] == pid
        assert provenance["original_filename"] == "同名.csv"
        assert provenance["raw_path"] == str(raw)
        assert provenance["raw_sha256"] == hashlib.sha256(raw.read_bytes()).hexdigest()
        assert len(provenance["upload_id"]) == 32


@pytest.mark.parametrize("kind", ["enterprise", "market"])
def test_failed_parse_removes_unregistered_upload_files(isolated_uploads, kind):
    first, _, _ = isolated_uploads
    expected_error = upload.UploadError if kind == "enterprise" else market.MarketUploadError
    with pytest.raises(expected_error):
        upload_file(kind, b"SKU,product_name\n", first)
    root = archive.project_dir(first) / "uploads"
    assert not list(root.rglob("source.json"))
    assert not list(root.rglob("original_*"))
    assert all(not path.is_dir() or path.name in {"sales", "market"} for path in root.iterdir())


@pytest.mark.parametrize("kind", ["enterprise", "market"])
@pytest.mark.parametrize("explicit_pid", [False, True])
def test_handler_keeps_project_chosen_before_file_read(isolated_uploads, kind, explicit_pid):
    first, second, _ = isolated_uploads
    application = importlib.import_module("mvp.app")
    db.set_active_project_id(second if explicit_pid else first)

    class SwitchingFile:
        filename = "读取期间切换.csv"

        async def read(self):
            db.set_active_project_id(second)
            return csv_bytes(7)

    requested_pid = first if explicit_pid else None
    if kind == "enterprise":
        result = asyncio.run(application.upload_dataset(
            SwitchingFile(), dataset_type="sales", source="测试", collect_time="", project_id=requested_pid))
        raw = Path(result["dataset"]["raw_path"])
    else:
        result = asyncio.run(application.upload_market_file(
            SwitchingFile(), data_source="测试", data_granularity="商品市场数据", dataset_name="", project_id=requested_pid))
        raw = Path(db.get_market_dataset(result["dataset"]["id"]).source_file)
    assert db.get_active_project_id() == second
    assert result["dataset"]["project_id"] == first
    assert raw.is_relative_to(archive.project_dir(first) / "uploads")
    assert json.loads(raw.with_name("source.json").read_text("utf-8"))["project_id"] == first


@pytest.mark.parametrize("kind", ["enterprise", "market"])
def test_upload_http_form_accepts_explicit_project(isolated_uploads, kind):
    first, second, _ = isolated_uploads
    application = importlib.import_module("mvp.app")
    db.set_active_project_id(second)
    client = TestClient(application.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    endpoint = "/api/v1/datasets/upload" if kind == "enterprise" else "/api/v1/market/upload"
    fields = {"project_id": str(first)}
    if kind == "enterprise":
        fields["dataset_type"] = "sales"
    response = client.post(endpoint, data=fields, files={"file": ("项目表.csv", csv_bytes(8), "text/csv")})
    assert response.status_code == 200, response.text
    assert response.json()["dataset"]["project_id"] == first
    assert db.get_active_project_id() == second


def test_confirmed_market_import_keeps_each_standardized_version(isolated_uploads):
    first, _, _ = isolated_uploads
    result, raw, _ = upload_file("market", csv_bytes(4), first)
    dataset = db.add_market_dataset(project_id=first, dataset_name="版本测试", source_file=str(raw),
                                    file_name="同名.csv", data_source="测试", import_status="processing", status="processing")
    market.import_market_dataset(dataset.id, result["mapping"], project_id=first)
    source = json.loads(raw.with_name("source.json").read_text("utf-8"))
    first_standard = Path(source["standard_path"])
    first_content = first_standard.read_bytes()
    market.import_market_dataset(dataset.id, result["mapping"], project_id=first)
    source = json.loads(raw.with_name("source.json").read_text("utf-8"))
    assert source["standardization"] == "confirmed_mapping"
    assert source["status"] == "imported"
    assert len(source["import_versions"]) == 2
    assert source["standard_path"] != str(first_standard)
    assert first_standard.read_bytes() == first_content
    assert raw.read_bytes() == csv_bytes(4)
    assert "product_name" in first_content.decode("utf-8-sig")
    assert db.get_market_dataset(dataset.id).source_file == str(raw)


def test_legacy_market_file_remains_importable_without_relocation(isolated_uploads):
    first, _, root = isolated_uploads
    legacy = root / "old_uploads" / "market.csv"
    legacy.parent.mkdir()
    legacy.write_bytes(csv_bytes(6))
    dataset = db.add_market_dataset(project_id=first, dataset_name="旧数据", source_file=str(legacy),
                                    file_name="旧数据.csv", data_source="测试", import_status="processing", status="processing")
    result = market.import_market_dataset(dataset.id, {"SKU": "sku", "商品名称": "product_name", "销量": "sales_volume", "售价": "price"}, project_id=first)
    assert result["product_count"] == 1
    assert db.get_market_dataset(dataset.id).source_file == str(legacy)
    assert legacy.read_bytes() == csv_bytes(6)
    assert not legacy.with_name("source.json").exists()
