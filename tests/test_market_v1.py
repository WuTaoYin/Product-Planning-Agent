"""市场数据模块 V1 测试（TEST 1-14）。

运行：cd src && python -m pytest ../tests/test_market_v1.py -q

覆盖需求文档第 29 节 14 项 TEST：
T1 仅上传市场数据即可分析；T2 仅市场数据可生成机会；T3 缺 GMV/浏览量不报错；
T4 不同字段名自动映射；T5 映射失败可手动映射；T6 重复 SKU 提示；
T7 空文件友好错误；T8 市场+评价组合证据；T9 企业数据全空待计算；
T10 模拟数据标识；T11 市场数据不进入 VOC 评论；T12 project_id 隔离；
T13 重新生成不修改原始数据；T14 评价工作表不自动导入。
"""

import io
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pandas as pd
import pytest

from mvp import db
from mvp.services import consumer_analysis, market, opportunity, project, voc


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    """每个测试独立 SQLite + 独立市场上传目录 + 禁用 LLM。"""
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    import mvp.services.market as mkt
    monkeypatch.setattr(mkt, "UPLOAD_ROOT", str(tmp_path / "uploads" / "market"))
    import mvp.services.llm_client as llm_client
    for var in ("COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                "MVP_LLM_API_KEY", "MVP_LLM_BASE_URL", "MVP_LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _make_project(name="市场测试项目"):
    p = db.add_project(name)
    db.set_active_project_id(p.id)
    return p


def _blind_xlsx_bytes() -> bytes:
    """构造盲测 Excel（主数据 + 30天销售趋势 + 消费者评价）。"""
    main = pd.DataFrame([
        {"SKU": "A001", "商品名称": "故宫文化印花T恤", "商品分类": "服饰", "品牌": "测试牌", "店铺": "旗舰店",
         "售价": 129, "文化主题": "故宫", "版型": "宽松", "面料": "纯棉", "颜色": "白色",
         "近30天销量": 1200, "近30天销售额": 154800, "近30天浏览量": 45000, "转化率": 0.12},
        {"SKU": "A002", "商品名称": "敦煌壁画联名卫衣", "商品分类": "服饰", "品牌": "测试牌", "店铺": "旗舰店",
         "售价": 199, "文化主题": "敦煌", "版型": "标准", "面料": "抓绒", "颜色": "黑色",
         "近30天销量": 900, "近30天销售额": 179100, "近30天浏览量": 38000, "转化率": 0.10},
        {"SKU": "B001", "商品名称": "非遗刺绣帆布包", "商品分类": "箱包", "品牌": "文创牌", "店铺": "专营店",
         "售价": 89, "文化主题": "非遗", "版型": "", "面料": "帆布", "颜色": "米色",
         "近30天销量": 1500, "近30天销售额": 133500, "近30天浏览量": 52000, "转化率": 0.14},
        {"SKU": "B002", "商品名称": "国潮龙纹马克杯", "商品分类": "家居", "品牌": "文创牌", "店铺": "专营店",
         "售价": 59, "文化主题": "国潮", "版型": "", "面料": "陶瓷", "颜色": "红色",
         "近30天销量": 800, "近30天销售额": 47200, "近30天浏览量": 30000, "转化率": 0.11},
    ])
    trend = pd.DataFrame([
        {"日期": "2026-09-01", "SKU": "A001", "销量": 35, "销售额": 4515, "浏览量": 1500, "转化率": 0.12},
        {"日期": "2026-09-02", "SKU": "A001", "销量": 42, "销售额": 5418, "浏览量": 1600, "转化率": 0.13},
        {"日期": "2026-09-03", "SKU": "A001", "销量": 55, "销售额": 7095, "浏览量": 1800, "转化率": 0.14},
        {"日期": "2026-09-01", "SKU": "B001", "销量": 48, "销售额": 4272, "浏览量": 1700, "转化率": 0.13},
        {"日期": "2026-09-02", "SKU": "B001", "销量": 52, "销售额": 4628, "浏览量": 1750, "转化率": 0.14},
        {"日期": "2026-09-03", "SKU": "B001", "销量": 60, "销售额": 5340, "浏览量": 1900, "转化率": 0.15},
    ])
    reviews = pd.DataFrame([{"评价": "质量很好", "评分": 5}, {"评价": "版型不错", "评分": 4}])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        main.to_excel(w, sheet_name="主数据", index=False)
        trend.to_excel(w, sheet_name="30天销售趋势", index=False)
        reviews.to_excel(w, sheet_name="消费者评价", index=False)
    return buf.getvalue()


def _import_blind(is_estimated=True) -> dict:
    """上传并确认导入盲测 Excel，返回 (dataset, result, parsed)。"""
    parsed = market.parse_market_file(
        "市场盲测数据集_V1_文创服饰.xlsx", _blind_xlsx_bytes(),
        data_source="模拟测试数据", data_granularity="商品市场数据")
    ds = db.add_market_dataset(
        project_id=db.get_active_project_id(), dataset_name=parsed["dataset_name"],
        data_source="模拟测试数据", data_scope="external", data_granularity="商品市场数据",
        file_name=parsed["file_name"], source_file=parsed["source_file"],
        record_count=parsed["total_rows"], is_estimated=is_estimated,
        import_status="processing", status="processing")
    result = market.import_market_dataset(ds.id, parsed["mapping"])
    return ds, result, parsed


# ── T1：仅上传市场数据即可分析 ──
def test_market_only_analysis_ok():
    _make_project()
    ds, result, _ = _import_blind()
    assert result["dataset"]["status"] == "ready"
    assert result["product_count"] == 4
    ana = market.analyze_market(dataset_id=ds.id, project_id=ds.project_id)
    assert ana["available"] is True
    assert ana["product_count"] == 4
    assert len(ana["market_facts"]) >= 3
    # 每条 FACT 必须带完整证据链
    for f in ana["market_facts"]:
        assert f["statement"]
        assert f.get("evidence_id")
        assert f.get("source_type") == "market"
        assert f.get("dataset_id")
        assert f.get("sample_size") >= 1
        assert f.get("confidence")
    # 销量排行第一 = 非遗刺绣帆布包（1500）
    top = ana["metrics"]["sales_ranking"][0]
    assert "非遗刺绣帆布包" in top["product_name"]


# ── T2：仅市场数据（无企业数据）可生成机会 ──
def test_market_only_opportunity_generation():
    _make_project()
    _import_blind()
    out = opportunity.generate_opportunities(force_llm=False)
    assert out["method"].startswith("llm") or out["method"].startswith("rule_based_fallback")
    assert len(out["opportunities"]) > 0
    # 机会必须引用市场 FACT 或真实数据证据
    all_evidence = [ev for o in out["opportunities"] for ev in (o.get("evidence") or [])]
    assert any(ev.get("market_fact_id") or ev.get("market_estimated") for ev in all_evidence) or any(o.get("evidence_count", 0) > 0 for o in out["opportunities"])


# ── T3：缺 GMV/浏览量不报错，返回 insufficient_data ──
def test_missing_fields_no_error():
    _make_project()
    df = pd.DataFrame([
        {"商品名称": "商品甲", "售价": 100, "销量": 50},
        {"商品名称": "商品乙", "售价": 200, "销量": 30},
    ])
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    parsed = market.parse_market_file("简表.xlsx", buf.getvalue(), data_source="手工整理", data_granularity="商品市场数据")
    assert parsed["mapping"]["售价"] == "price"
    assert parsed["mapping"]["销量"] == "sales_volume"
    ds = db.add_market_dataset(project_id=db.get_active_project_id(), dataset_name=parsed["dataset_name"],
                               data_source="手工整理", data_scope="external", data_granularity="商品市场数据",
                               file_name=parsed["file_name"], source_file=parsed["source_file"],
                               record_count=parsed["total_rows"], is_estimated=True,
                               import_status="processing", status="processing")
    result = market.import_market_dataset(ds.id, parsed["mapping"])
    assert result["product_count"] == 2
    ana = market.analyze_market(dataset_id=ds.id, project_id=ds.project_id)
    assert ana["available"] is True
    # 缺 GMV：gmv_ranking / gmv 相关指标 insufficient_data，而非报错
    assert ana["metrics"]["gmv_ranking"].get("status") == "insufficient_data"
    assert ana["metrics"]["views_conversion_relation"].get("status") == "insufficient_data"
    assert isinstance(ana["metrics"]["sales_ranking"], list) and len(ana["metrics"]["sales_ranking"]) > 0


# ── T4：不同字段名自动映射（盲测字段） ──
def test_auto_mapping_blind_fields():
    _make_project()
    _, result, parsed = _import_blind()
    m = parsed["mapping"]
    assert m["SKU"] == "sku"
    assert m["商品名称"] == "product_name"
    assert m["商品分类"] == "category"
    assert m["品牌"] == "brand"
    assert m["店铺"] == "shop_name"
    assert m["售价"] == "price"
    assert m["文化主题"] == "culture_theme"
    assert m["版型"] == "fit"
    assert m["面料"] == "material"
    assert m["颜色"] == "color"
    assert m["近30天销量"] == "sales_30d"
    assert m["近30天销售额"] == "gmv_30d"
    assert m["近30天浏览量"] == "views_30d"
    assert m["转化率"] == "conversion_rate"
    assert result["trend_count"] == 6


# ── T5：映射失败可手动映射 ──
def test_manual_mapping_for_unrecognized():
    _make_project()
    df = pd.DataFrame([
        {"AAA": "X1", "BBB": "神秘商品", "CCC": 99, "DDD": 300},
    ])
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    parsed = market.parse_market_file("乱字段.xlsx", buf.getvalue(), data_source="手工整理", data_granularity="商品市场数据")
    # 部分未识别
    assert len(parsed["unrecognized_fields"]) >= 1
    assert "BBB" in parsed["unrecognized_fields"]
    # 手动指定
    mapping = {"AAA": "sku", "BBB": "product_name", "CCC": "price", "DDD": "sales_volume"}
    ds = db.add_market_dataset(project_id=db.get_active_project_id(), dataset_name=parsed["dataset_name"],
                               data_source="手工整理", data_scope="external", data_granularity="商品市场数据",
                               file_name=parsed["file_name"], source_file=parsed["source_file"],
                               record_count=parsed["total_rows"], is_estimated=True,
                               import_status="processing", status="processing")
    result = market.import_market_dataset(ds.id, mapping)
    assert result["product_count"] == 1
    prods = db.list_market_products(ds.id, ds.project_id)
    assert prods[0]["product_name"] == "神秘商品"
    assert prods[0]["price"] == 99


# ── T6：重复 SKU 提示 ──
def test_duplicate_sku_warning():
    _make_project()
    df = pd.DataFrame([
        {"商品名称": "重复商品", "售价": 100, "销量": 10},
        {"商品名称": "重复商品", "售价": 100, "销量": 20},
    ])
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    parsed = market.parse_market_file("重复.xlsx", buf.getvalue(), data_source="手工整理", data_granularity="商品市场数据")
    ds = db.add_market_dataset(project_id=db.get_active_project_id(), dataset_name=parsed["dataset_name"],
                               data_source="手工整理", data_scope="external", data_granularity="商品市场数据",
                               file_name=parsed["file_name"], source_file=parsed["source_file"],
                               record_count=parsed["total_rows"], is_estimated=True,
                               import_status="processing", status="processing")
    result = market.import_market_dataset(ds.id, parsed["mapping"])
    # 质量检查必须提示重复商品率
    assert result["quality"]["checks"]["duplicate_product_rate"] > 0
    assert result["quality"]["issues"] and any("重复" in i for i in result["quality"]["issues"])


# ── T7：空文件友好错误（不抛 500） ──
def test_empty_file_friendly_error():
    _make_project()
    buf = io.BytesIO()
    pd.DataFrame().to_excel(buf, index=False)
    with pytest.raises(market.MarketUploadError) as ei:
        market.parse_market_file("空表.xlsx", buf.getvalue(), data_source="手工整理", data_granularity="商品市场数据")
    assert "空" in str(ei.value) or "无法" in str(ei.value) or "没有" in str(ei.value)


# ── T8：市场+评价组合证据（机会池读取两者） ──
def test_combined_market_and_review_evidence():
    _make_project()
    _import_blind()
    # 构造评价数据集
    rev_csv = "评价内容,评分\n故宫T恤很好看，但版型偏小,4\n"
    from mvp.services import upload as upload_svc
    upload_svc.upload_dataset("评价.csv", rev_csv.encode("utf-8-sig"), "reviews", source="手工整理", collect_time="2026-09-01")
    # 先跑 AI-VOC（rule_based 也会产出 analysis）
    consumer_analysis.analyze_consumer(force_llm=False)
    out = opportunity.generate_opportunities(force_llm=False)
    assert len(out["opportunities"]) > 0
    # 机会池至少一个机会带市场证据
    market_ev = [ev for o in out["opportunities"] for ev in (o.get("evidence") or []) if ev.get("market_fact_id") or ev.get("market_estimated")]
    assert market_ev


# ── T9：企业数据全空 → 待企业数据验证（禁止 0 分） ──
def test_pending_company_data_no_zero():
    _make_project()
    _import_blind()
    out = opportunity.generate_opportunities(force_llm=False)
    cards = opportunity.get_opportunity_cards(project_id=db.get_active_project_id())
    assert len(cards["opportunities"]) > 0
    sd = cards["opportunities"][0]["six_dim_scores"]
    # 需求潜力可计算（市场数据）
    assert sd["需求潜力"]["status"] == "calculated"
    # 企业相关维度待企业数据验证，不允许 0 分
    for dim in ("毛利潜力", "企业适配度", "供应链可行性"):
        assert sd[dim]["status"] == "pending_company_data"
        assert sd[dim].get("score") is None
    # UI 层禁止 0：即若显示分数必须为真实分数；缺失必须待计算
    assert cards["data_sources"]["market"] is True
    assert cards["data_sources"]["company"]["has_sales"] is False


# ── T10：模拟数据标识 ──
def test_simulated_data_flag():
    _make_project()
    ds, result, _ = _import_blind(is_estimated=True)
    assert ds.is_estimated is True
    assert result["dataset"]["is_estimated"] is True
    # 分析结果带估算标识
    ana = market.analyze_market(dataset_id=ds.id, project_id=ds.project_id)
    assert ana["is_estimated"] is True
    # 机会卡片证据带 market_estimated 标记
    opportunity.generate_opportunities(force_llm=False)
    cards = opportunity.get_opportunity_cards(project_id=db.get_active_project_id())
    any_est = any(ev.get("market_estimated") for o in cards["opportunities"] for ev in (o.get("evidence_chain") or []))
    assert any_est


# ── T11：市场商品数据不进入 VOC 评论文本分析 ──
def test_market_data_not_voc_reviews():
    _make_project()
    _import_blind()
    # 仅有市场数据时，消费者洞察不把商品当评论
    latest = voc.get_latest_voc(project_id=db.get_active_project_id())
    assert latest.get("voc") is None or latest.get("voc", {}).get("has_analysis") is False
    # 直接调用 consumer_analysis：无评价数据集时应友好提示，而不是把市场商品当评价
    with pytest.raises(Exception) as ei:
        consumer_analysis.analyze_consumer(force_llm=False)
    assert "评价" in str(ei.value) or "reviews" in str(ei.value).lower() or "数据" in str(ei.value)


# ── T12：project_id 隔离 ──
def test_project_isolation():
    p1 = _make_project("项目A")
    _import_blind()
    p2 = db.add_project("项目B")
    db.set_active_project_id(p2.id)
    # B 项目看不到 A 的市场数据
    dss = db.list_market_datasets(project_id=p2.id)
    assert len(dss) == 0
    ana_b = market.analyze_market(project_id=p2.id)
    assert ana_b["available"] is False
    assert db.latest_active_market_dataset(p2.id) is None


# ── T13：重新生成机会池不修改原始数据 ──
def test_regenerate_does_not_touch_raw():
    _make_project()
    ds, _, _ = _import_blind()
    before = len(db.list_market_products(ds.id, ds.project_id))
    before_trend = len(db.list_market_trends(ds.id, ds.project_id))
    opportunity.generate_opportunities(force_llm=False)
    opportunity.generate_opportunities(force_llm=False)
    after = len(db.list_market_products(ds.id, ds.project_id))
    after_trend = len(db.list_market_trends(ds.id, ds.project_id))
    assert before == after == 4
    assert before_trend == after_trend == 6


# ── T14：消费者评价工作表不自动导入 MarketProduct ──
def test_review_sheet_not_auto_imported():
    _make_project()
    parsed = market.parse_market_file(
        "市场盲测数据集_V1_文创服饰.xlsx", _blind_xlsx_bytes(),
        data_source="模拟测试数据", data_granularity="商品市场数据")
    assert parsed["review_sheets_detected"] is True
    assert parsed["sheets"]["reviews"] == ["消费者评价"]
    ds = db.add_market_dataset(project_id=db.get_active_project_id(), dataset_name=parsed["dataset_name"],
                               data_source="模拟测试数据", data_scope="external", data_granularity="商品市场数据",
                               file_name=parsed["file_name"], source_file=parsed["source_file"],
                               record_count=parsed["total_rows"], is_estimated=True,
                               import_status="processing", status="processing")
    result = market.import_market_dataset(ds.id, parsed["mapping"])
    assert result["review_sheets_detected"] is True
    # 评价 sheet 未成为市场商品
    prods = db.list_market_products(ds.id, ds.project_id)
    assert all(p["product_name"] not in ("质量很好", "版型不错") for p in prods)
