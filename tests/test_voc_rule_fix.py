"""阶段7 修复测试：评价中文字段映射、规则模式基础统计、企业档案项目化。

覆盖用户报告的两个问题：
- 问题1：AI-VOC 分析失效（评价编号抢占 review_text、情绪全中性、需求/痛点/场景为空）
- 问题2：商品机会池旧业务逻辑残留（25-45岁注重健康人群来自旧农业全局档案）

运行：cd src && python -m pytest ../tests/test_voc_rule_fix.py -q
"""

import io
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from _retail_fixture import retail_csv

from mvp import db
from mvp.services import cleaning, consumer_analysis, opportunity, upload, voc


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    """每个测试使用独立 SQLite + 独立上传目录。"""
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    monkeypatch.setenv("MVP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload, "UPLOAD_ROOT", str(tmp_path / "uploads"))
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


def _xlsx_bytes(fields: list, rows: list) -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(fields)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _reviews_xlsx(n=20) -> bytes:
    """文创服饰评价 xlsx：与用户真实文件同结构（评价编号+评价内容+企业标注列）。"""
    fields = ["评价编号", "评价日期", "商品编号", "商品名称", "评分", "情感倾向", "需求或痛点标签", "使用场景", "评价内容", "数据来源"]
    samples = [
        (2, "负向", "尺码版型", "校园穿搭", "尺码偏小，按平时尺码买有点紧，希望尺码表更准确并增加宽松版。"),
        (4, "中性需求", "图案表达", "旅行打卡", "图案有点太满了，喜欢河南文化但希望更低调、更适合通勤日常穿。"),
        (2, "中性需求", "图案表达", "日常通勤", "图案元素很满，希望更克制一点，日常通勤也能穿。"),
        (5, "正向", "正向认可", "情侣", "文化元素很有辨识度，朋友一眼就看出是河南主题。"),
        (4, "正向", "正向认可", "朋友同款", "图案细节很耐看，不是普通旅游纪念品的感觉。"),
        (5, "正向", "包装保护", "送礼", "包装适合送人，收到时整体质感不错。"),
        (3, "负向", "价格敏感", "日常通勤", "价格略贵，同价位能买到面料更好的。"),
        (4, "正向", "颜色选择", "旅行打卡", "颜色很好看，印花配色很协调。"),
        (3, "中性需求", "面料体感", "校园穿搭", "面料偏厚，夏天穿有点闷，希望出轻薄款。"),
        (4, "正向", "正向认可", "朋友同款", "宽松版型很舒服，图案也很有文化感。"),
        (2, "负向", "尺码版型", "校园穿搭", "版型偏大，袖子太长，希望有更多尺码可选。"),
        (5, "正向", "口袋功能", "日常通勤", "口袋设计实用，通勤放手机很方便。"),
        (3, "中性需求", "图案表达", "旅行打卡", "图案有点太满了，喜欢河南文化但希望更低调、更适合通勤日常穿。"),
        (4, "正向", "正向认可", "情侣", "情侣款设计很喜欢，文化元素有辨识度。"),
        (2, "负向", "面料体感", "日常通勤", "面料有点闷，夏天穿不舒服。"),
        (5, "正向", "包装保护", "送礼", "礼盒包装很精致，送人很有面子。"),
        (4, "中性需求", "尺码版型", "校园穿搭", "希望出更轻薄的夏季版本，图案更克制。"),
        (4, "正向", "正向认可", "旅行打卡", "穿着去河南旅行打卡，朋友都问在哪买的。"),
        (3, "负向", "价格敏感", "日常通勤", "价格有点贵，希望有优惠活动。"),
        (5, "正向", "正向认可", "送礼", "质量很好，文化元素丰富，值得推荐。"),
    ]
    rows = []
    for i, (rating, label, need, scene, text) in enumerate(samples[:n], 1):
        rows.append([f"评价-{i:04d}", f"2026-0{(i % 6) + 1:02d}-15", "WC-T01", "甲骨文宽松短袖T恤", rating, label, need, scene, text, "电商平台已购用户"])
    return _xlsx_bytes(fields, rows)


def _merch_id():
    return [p for p in db.list_projects() if not p["is_demo"]][0]["id"]


def test_review_meta_column_does_not_take_text_slot():
    """评价编号不得抢占 review_text；评价内容正确映射为文本。"""
    r = upload.upload_dataset("消费者评价.xlsx", _reviews_xlsx(), "reviews", source="企业上传（消费者评价数据）")
    res = cleaning.clean_and_validate(r["id"])
    mapping = " ".join(res.get("fields_mapping") or [])
    assert "review_text" in mapping and "评价内容" in mapping
    df = cleaning.load_dataset_frame(r["id"], normalize=True)
    cols = [str(c) for c in df.columns]
    assert "review_text" in cols
    first = str(df["review_text"].iloc[0])
    assert not re.fullmatch(r"评价-?\d+", first.strip()), f"review_text 仍是编号: {first}"
    assert "尺码" in first or "图案" in first or "文化" in first


def test_voc_rule_stats_nonempty_with_real_labels():
    """规则模式 VOC：需求/痛点/场景/情绪/关键词均基于真实文本非空；情绪不全中性。"""
    r = upload.upload_dataset("消费者评价.xlsx", _reviews_xlsx(), "reviews", source="企业上传（消费者评价数据）")
    cleaning.clean_and_validate(r["id"])
    out = voc.build_voc(project_id=_merch_id())
    assert out["review_count"] == 20
    assert out["core_requirements"], "核心需求为空"
    assert out["core_pain_points"], "核心痛点为空"
    assert out["scenarios"], "消费场景为空"
    assert out["top_keywords"], "高频关键词为空"
    # 情绪：存在企业标注列（负向/中性需求/正向），不得全中性
    assert out["sentiment"]["counts"]["neutral"] < 20
    assert out["sentiment"]["method"].startswith("企业标注情感倾向列")
    # 原文证据非编号
    for it in out["core_requirements"]:
        for e in it.get("evidence", []):
            assert not re.fullmatch(r"评价-?\d+", e.strip()), f"需求证据是编号: {e}"
    # 需求类别包含真实标签或词典类别
    cats = [it["category"] for it in out["core_requirements"]]
    assert any(c in cats for c in ("尺码版型", "图案表达", "图案设计", "正向认可"))


def test_analyze_consumer_uses_real_label_columns():
    """消费者分析：规则基线使用企业真实标注列（需求或痛点标签/使用场景）。"""
    r = upload.upload_dataset("消费者评价.xlsx", _reviews_xlsx(), "reviews", source="企业上传（消费者评价数据）")
    cleaning.clean_and_validate(r["id"])
    out = consumer_analysis.analyze_consumer(project_id=_merch_id())
    cats = [c["category"] for c in out["requirement_categories"]]
    assert "尺码版型" in cats or "图案表达" in cats
    scenes = [s["scenario"] for s in out["scenarios"]]
    assert any(s in scenes for s in ("校园穿搭", "日常通勤", "旅行打卡"))
    assert out["score_distribution"].get("1-2", 0) > 0


def test_profile_project_isolation_and_opportunity_consumers():
    """隔离未归属的旧档案，并采用当前项目显式登记的用户群。"""
    demo = [p for p in db.list_projects() if p["is_demo"]][0]
    merch = _merch_id()
    # 构造旧全局档案（project_id 为空，模拟迁移前残留）并执行迁移
    from mvp.db import CompanyProfile
    sess = db.get_session()
    try:
        sess.add(CompanyProfile(
            company_name="合成旧企业", industry="办公用品",
            main_products="演示装订夹", target_market="线上零售",
            target_consumers="25-45岁注重健康人群", budget="30万元",
            supply_chain="自有基地300亩", channels="抖音/天猫", info_gaps="[]", project_id=None))
        sess.commit()
    finally:
        sess.close()
    db._migrate_legacy_profiles()
    # 旧农业档案归属演示项目
    demo_prof = db.get_profile(project_id=demo["id"])
    assert demo_prof is not None and demo_prof.company_name == "合成旧企业"
    assert "25-45" in (demo_prof.target_consumers or "")
    # 文创项目干净档案
    merch_prof = db.get_profile(project_id=merch)
    assert merch_prof is not None
    assert merch_prof.target_consumers == "" and merch_prof.main_products == ""
    db.save_profile({"target_consumers": "便携文具用户"}, project_id=merch)
    # 机会池 target_consumers 来自当前项目档案
    for t in ("sales", "cost", "inventory", "reviews"):
        r = upload.upload_dataset(f"{t}.csv", _read_sample(t), t, source="样例", collect_time="2026-07-01")
        cleaning.clean_and_validate(r["id"])
    consumer_analysis.analyze_consumer(project_id=merch)
    res = opportunity.generate_opportunities(project_id=merch)
    assert len(res["opportunities"]) > 0
    for o in res["opportunities"]:
        assert o.get("target_consumers") == "便携文具用户"


def _read_sample(t):
    return retail_csv(f"{t}.csv")
