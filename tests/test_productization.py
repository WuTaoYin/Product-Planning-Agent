"""企业级产品化升级测试：经营驾驶舱 / AI-VOC 消费者洞察 / 商品机会卡片。

运行：cd src && python -m pytest ../tests -q
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from _retail_fixture import retail_csv

from mvp import db
from mvp.services import cleaning, consumer_analysis, dashboard, opportunity, upload, voc



@pytest.fixture(autouse=True)
def clean_db(tmp_path, monkeypatch):
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    # 规则基线测试：模拟 Coze SDK 未注入凭据（保持确定性、不依赖网络/积分）
    import mvp.services.llm_client as llm_client
    for var in ("COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                "MVP_LLM_API_KEY", "MVP_LLM_BASE_URL", "MVP_LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _read(name):
    return retail_csv(name)


def _upload_all():
    ids = {}
    for t in ("sales", "cost", "inventory", "reviews"):
        r = upload.upload_dataset(f"{t}.csv", _read(f"{t}.csv"), t, source="样例", collect_time="2026-07-01")
        ids[t] = r["id"]
    return ids


def test_dashboard_summary_real_metrics():
    ids = _upload_all()
    s = dashboard.get_dashboard_summary()
    m = s["metrics"]
    assert m["total_data_rows"] == 72 + 5 + 5 + 32
    assert m["sku_count"] >= 1          # 销售数据去重 SKU
    assert m["review_count"] == 32      # 评价数
    assert m["opportunity_count"] == 0  # 未生成机会时为空
    assert m["avg_quality_score"] is None  # 未清洗时无质量评分
    assert s["sales"]["row_count"] == 72
    assert s["sales"]["trend"]  # 真实销售趋势非空
    assert s["sales"]["trend"][0]["date"] and s["sales"]["trend"][0]["sales_qty"] >= 0
    # 清洗后质量评分出现
    cleaning.clean_and_validate(ids["sales"])
    s2 = dashboard.get_dashboard_summary()
    assert s2["metrics"]["avg_quality_score"] is not None


def test_dashboard_opportunity_count_after_generate():
    _upload_all()
    consumer_analysis.analyze_consumer(4)  # reviews 数据集 id=4（按上传顺序）
    opportunity.generate_opportunities()
    s = dashboard.get_dashboard_summary()
    assert s["metrics"]["opportunity_count"] >= 1
    assert s["opportunity_count_open"] == s["metrics"]["opportunity_count"]


def test_voc_structure_real_evidence():
    ids = _upload_all()
    v = voc.build_voc(ids["reviews"])
    assert v["review_count"] == 32
    assert v["llm_configured"] is False
    assert "rule_based_fallback" in v["semantic_method"]
    assert len(v["core_requirements"]) == 5
    assert len(v["core_pain_points"]) == 5
    for r in v["core_requirements"]:
        assert "category" in r and "count" in r and "ratio" in r
        assert 0 < r["ratio"] <= 1
        assert r["evidence"], "每个需求结论必须保留原文证据"
    for p in v["core_pain_points"]:
        assert p["evidence"], "每个痛点结论必须保留原文证据"
    assert v["sentiment"]["positive"] + v["sentiment"]["neutral"] + v["sentiment"]["negative"] == pytest.approx(1.0, abs=0.01)
    assert v["top_keywords"]
    assert v["typical_quotes"], "必须有典型消费者原声"
    assert v["evidence_chain"]["method"].startswith("rule_based_fallback")
    assert v["evidence_chain"]["record_count"] == 32
    # 原声文本真实存在（来自评价数据）
    assert all(q["quote"] for q in v["typical_quotes"])


def test_voc_requires_reviews_dataset():
    ids = _upload_all()
    with pytest.raises(ValueError):
        voc.build_voc(ids["sales"])


def test_opportunity_cards_six_dim_pending():
    _upload_all()
    consumer_analysis.analyze_consumer(4)
    opportunity.generate_opportunities()
    cards = opportunity.get_opportunity_cards()
    assert cards["six_dimensions"] == ["需求潜力", "竞争空间", "毛利潜力", "企业适配度", "供应链可行性", "内容传播潜力"]
    assert cards["opportunities"]
    for c in cards["opportunities"]:
        assert c["title"]
        assert c["core_need"]
        assert c["evidence_count"] >= 1
        assert c["evidence_chain"], "机会必须带证据链"
        for ev in c["evidence_chain"]:
            assert "source" in ev and "collect_time" in ev and "method" in ev and "trusted_level" in ev
        # 新结构：市场/企业数据缺失的维度必须显示「待计算/待企业数据验证」，禁止伪造分数
        for d in cards["six_dimensions"]:
            sd = c["six_dim_scores"].get(d) or {}
            assert sd.get("score") is None, f"维度 {d} 无数据时不得伪造分数"
            assert sd.get("status") in ("pending", "pending_company_data", "pending_market_data"), f"维度 {d} 状态异常: {sd}"
