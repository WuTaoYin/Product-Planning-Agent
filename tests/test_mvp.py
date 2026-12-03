"""MVP 冒烟测试：核心服务层（不依赖网络/LLM）。

运行：cd src && python -m pytest ../tests -q
"""

import io
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from _retail_fixture import retail_csv

from mvp import db
from mvp.services import cleaning, consumer_analysis, opportunity, profile, upload
from workflow.registry import implemented_node_ids



@pytest.fixture(autouse=True)
def clean_db(tmp_path, monkeypatch):
    """每个测试使用独立 SQLite 文件，避免污染 data/mvp.db。"""
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    # 重置模块级 engine/session
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    # 规则基线测试：模拟 Coze SDK 未注入凭据（保持确定性、不依赖网络/积分）
    _disable_llm_env(monkeypatch)
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _disable_llm_env(monkeypatch):
    """模拟 LLM 完全未配置：清除平台凭据与 MVP_LLM_*，并强制 SDK 不可用。"""
    import mvp.services.llm_client as llm_client
    for var in ("COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                "MVP_LLM_API_KEY", "MVP_LLM_BASE_URL", "MVP_LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)


def _read(name):
    return retail_csv(name)


def test_upload_sales():
    r = upload.upload_dataset("sales.csv", _read("sales.csv"), "sales", source="电商后台导出", collect_time="2026-07-01")
    assert r["dataset_type"] == "sales"
    assert r["record_count"] == 72
    assert r["trusted_level"] == "A"
    assert r["status"] == "uploaded"


def test_upload_type_inferred_from_name():
    r = upload.upload_dataset("inventory.csv", _read("inventory.csv"))
    assert r["dataset_type"] == "inventory"


def test_upload_rejects_unknown_type():
    with pytest.raises(upload.UploadError):
        upload.upload_dataset("x.csv", b"a,b\n1,2\n", "unknown")


def _upload_all():
    ids = {}
    for t in ("sales", "cost", "inventory", "reviews"):
        r = upload.upload_dataset(f"{t}.csv", _read(f"{t}.csv"), t, source="样例", collect_time="2026-07-01")
        ids[t] = r["id"]
    return ids


def test_clean_sales_detects_duplicates_and_anomalies():
    ids = _upload_all()
    r = cleaning.clean_and_validate(ids["sales"])
    assert r["original_count"] == 72
    assert r["quality_score"] >= 0
    assert r["trusted_level"] in ("A", "B", "C")
    assert "issues" in r
    # 清洗状态已持久化
    ds = db.get_dataset(ids["sales"])
    assert ds.status == "cleaned"
    assert ds.cleaning_summary != "{}"


def test_clean_reviews_ok():
    ids = _upload_all()
    r = cleaning.clean_and_validate(ids["reviews"])
    assert r["original_count"] == 32
    assert r["trusted_level"] in ("A", "B", "C")


def test_consumer_analysis_rule_based():
    ids = _upload_all()
    # 不传 force_llm，无 LLM 配置时自动降级（不抛错）
    out = consumer_analysis.analyze_consumer(ids["reviews"])
    assert out["method"].startswith("rule_based_fallback")
    assert out["review_count"] == 32
    assert isinstance(out["requirement_categories"], list)
    assert isinstance(out["pain_points"], list)
    assert isinstance(out["scenarios"], list)
    # 每条结论应尽量有证据
    for cat in out["requirement_categories"]:
        assert cat.get("category")


def test_consumer_analysis_rejects_non_reviews():
    ids = _upload_all()
    with pytest.raises(ValueError):
        consumer_analysis.analyze_consumer(ids["sales"])


def test_opportunity_generation_rule_based():
    ids = _upload_all()
    profile.save_company_profile(
        {"company_name": "河南XX农业科技有限公司", "industry": "特色农产品加工",
         "main_products": "铁棍山药礼盒、山药粉、山药脆片", "target_market": "全国线上电商",
         "target_consumers": "25-45岁注重健康人群", "budget": "30万元", "supply_chain": "自有基地300亩"}
    )
    consumer_analysis.analyze_consumer(ids["reviews"])
    r = opportunity.generate_opportunities()
    assert r["method"].startswith("rule_based_fallback")
    assert len(r["opportunities"]) >= 1
    first = r["opportunities"][0]
    assert first["title"]
    assert first["status"] == "open"
    # 机会池可查询
    pool = opportunity.get_opportunity_pool()
    assert len(pool["opportunities"]) == len(r["opportunities"])


def test_opportunity_requires_data():
    with pytest.raises(ValueError):
        opportunity.generate_opportunities()


def test_profile_info_gaps():
    r = profile.save_company_profile({"company_name": "测试企业"})
    assert any("未填写" in g for g in r["info_gaps"])
    got = profile.get_company_profile()
    assert got["profile"]["company_name"] == "测试企业"


def test_workflow_registry_pending_nodes_explicit():
    impl = implemented_node_ids()
    assert {"N1", "N2", "N4", "N6", "N8", "N9"} <= impl
    assert "N3" not in impl
    assert "N10" not in impl
    # 未实现节点必须有明确的 pending 状态说明（不伪装完成）
    from workflow.registry import get_node, NodeStatus
    n3 = get_node("N3")
    assert n3 is not None
    assert n3.status == NodeStatus.PENDING


def test_execution_logs_recorded():
    ids = _upload_all()
    cleaning.clean_and_validate(ids["sales"])
    logs = db.list_execution_logs()
    nodes = {l["node_id"] for l in logs}
    assert "N2" in nodes
    assert "N4" in nodes
    assert all(l["status"] in ("success", "error") for l in logs)
