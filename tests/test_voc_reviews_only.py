"""AI-VOC 独立盲测回归测试：消费者洞察必须支持「仅消费者评价数据」独立分析。

覆盖用户 2026-09-27 盲测要求：
- 创建新项目 → 只上传消费者评价 Excel（不传销售/成本/库存）→ 清洗/启用
  → 调用消费者洞察（AI-VOC）→ AI 语义分析成功 → 返回洞察结果及原始证据链；
- 缺少销售/成本/库存不应导致消费者洞察失败（缺经营数据只影响经营维度）；
- 上传→清洗→项目绑定→VOC 读取数据链完整；
- get_latest_voc 只读已保存分析记录重建洞察，不重跑 LLM（修复 530 根因）。

纪律：不写死盲测 30 条测试数据，不针对关键词添加规则。
测试构造独立数据；LLM 调用通过 monkeypatch chat_json 模拟（单元测试不依赖网络/积分），
真实豆包 SDK 调用由服务级实测覆盖。

运行：cd src && python -m pytest ../tests/test_voc_reviews_only.py -q
"""

import io
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from mvp import db
from mvp.services import cleaning, consumer_analysis, project, upload, voc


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
    # 模拟 Coze SDK 未注入凭据（保持确定性）；LLM 成功路径单独 monkeypatch chat_json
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


def _only_reviews_xlsx() -> bytes:
    """独立构造的评价数据（与盲测 30 条无关），模拟企业真实表结构。"""
    fields = ["评价编号", "评价日期", "商品编号", "评分", "评价内容"]
    rows = [
        ("R001", "2026-09-01", "P01", 4, "衣服面料很舒服，日常通勤穿正好，希望多出几个颜色。"),
        ("R002", "2026-09-01", "P01", 3, "尺码偏小，按平时尺码买有点紧，建议增加宽松版。"),
        ("R003", "2026-09-02", "P02", 5, "设计很有文化感，送朋友很有面子，包装也很用心。"),
        ("R004", "2026-09-02", "P01", 2, "洗了一次领口就变形了，做工需要加强。"),
        ("R005", "2026-09-03", "P02", 4, "图案好看但不耐脏，浅色容易沾灰。"),
        ("R006", "2026-09-03", "P01", 5, "面料透气，夏天穿不闷热，会回购。"),
        ("R007", "2026-09-04", "P02", 3, "价格有点高，如果能参加活动会更愿意买。"),
        ("R008", "2026-09-04", "P01", 4, "版型正，适合学生党，上课穿很合适。"),
    ]
    return _xlsx_bytes(fields, rows)


def _new_project_only_reviews() -> tuple:
    """创建新项目并只上传评价 Excel → 清洗/启用。返回 (project_id, dataset_id)。"""
    pid = project.create_project("盲测项目-仅评价", "reviews-only-test")["id"]
    assert pid > 0
    # 将新项目设为当前激活项目（模拟真实 Web 端新建/切换项目后的数据空间）
    project.set_active_project(pid)
    ds = upload.upload_dataset("盲测评价数据.xlsx", _only_reviews_xlsx(), "reviews",
                               source="测试上传", collect_time="2026-09-05", project_id=pid)
    assert ds["status"] == "uploaded" or ds["status"] == "cleaned" or ds["status"] == "active"
    did = ds["id"]
    # 清洗
    rep = cleaning.clean_and_validate(did)
    assert rep is not None
    # 启用（激活为使用中）
    db.set_dataset_active(did, True)
    return pid, did


def test_flow_new_project_reviews_only_llm_success(monkeypatch):
    """新项目 → 仅上传评价 → 清洗/启用 → AI-VOC LLM 语义分析成功 → 证据链完整。"""
    import mvp.services.llm_client as llm_client

    # 模拟 LLM 已配置（平台注入凭据等价），chat_json 返回稳定的 LLM 分类（含原文证据）
    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)

    def _fake_chat_json(system_prompt, user_prompt, **kw):
        if "proposed_pain" in user_prompt:
            return {"rows": [{"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
                "statement_type": "observed_problem", "target": "product", "evidence_quote": c["original_text"],
                "reason": "测试复核：完整原文直接陈述对应问题"} for c in json.loads(user_prompt)["inputs"]]}
        return {
            "requirement_categories": [
                {"category": "尺码版型需求", "evidence": ["尺码偏小，按平时尺码买有点紧，建议增加宽松版。"], "importance": "high"},
                {"category": "面料与做工需求", "evidence": ["衣服面料很舒服，日常通勤穿正好", "洗了一次领口就变形了，做工需要加强。"], "importance": "high"},
            ],
            "pain_points": [
                {"pain": "尺码不准", "evidence": ["尺码偏小，按平时尺码买有点紧，建议增加宽松版。"]},
                {"pain": "领口变形", "evidence": ["洗了一次领口就变形了，做工需要加强。"]},
            ],
            "scenarios": [
                {"scenario": "日常通勤穿着", "evidence": ["衣服面料很舒服，日常通勤穿正好"]},
            ],
        }

    monkeypatch.setattr(llm_client, "chat_json", _fake_chat_json)
    monkeypatch.setattr(llm_client, "get_llm_config",
                        lambda: {"model": "doubao-seed-2-0-pro-260215", "configured": True, "provider": "coze-sdk"})

    pid, did = _new_project_only_reviews()

    # 数据链检查：数据集已启用且绑定当前项目
    ds = db.get_dataset(did)
    assert ds.is_active == 1
    assert ds.project_id == pid

    # 调用消费者洞察（AI-VOC）
    v = voc.build_voc(dataset_id=did, project_id=pid)
    assert v["semantic_method"].startswith("llm"), v["semantic_method"]
    assert v["llm_configured"] is True
    assert v["review_count"] == 8  # 独立构造的 8 条，全部进入分析
    assert len(v["core_requirements"]) >= 2
    assert len(v["core_pain_points"]) >= 2
    # 证据链：每条结论必须带原文证据
    for item in v["core_requirements"]:
        assert item["evidence"], "需求分类缺少原文证据"
    for item in v["core_pain_points"]:
        assert item["evidence"], "痛点缺少原文证据"
    # 确定性统计增强存在
    assert v["sentiment"]["positive"] > 0 or v["sentiment"]["negative"] > 0
    assert v["top_keywords"]
    assert v["typical_quotes"]
    # 证据链完整
    ec = v["evidence_chain"]
    assert ec["file_name"] == "盲测评价数据.xlsx"
    assert ec["record_count"] == 8
    assert ec["method"].startswith("llm")

    # 分析记录已持久化（供 get_latest_voc 只读重建）
    analysis = db.get_latest_consumer_analysis(project_id=pid)
    assert analysis is not None
    assert analysis.review_count == 8
    assert analysis.model_used == "doubao-seed-2-0-pro-260215"


def test_latest_voc_does_not_rerun_llm(monkeypatch):
    """get_latest_voc 只读已保存分析记录重建，不重跑 LLM（修复 530 长请求根因）。"""
    import mvp.services.llm_client as llm_client

    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    calls = {"n": 0}

    def _fake_chat_json(system_prompt, user_prompt, **kw):
        calls["n"] += 1
        if "proposed_pain" in user_prompt:
            return {"rows": [{"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
                "statement_type": "observed_problem", "target": "product", "evidence_quote": c["original_text"],
                "reason": "测试复核：完整原文直接陈述对应问题"} for c in json.loads(user_prompt)["inputs"]]}
        return {
            "requirement_categories": [
                {"category": "尺码版型需求", "evidence": ["尺码偏小，按平时尺码买有点紧，建议增加宽松版。"], "importance": "high"},
            ],
            "pain_points": [{"pain": "尺码不准", "evidence": ["尺码偏小，按平时尺码买有点紧，建议增加宽松版。"]}],
            "scenarios": [{"scenario": "日常通勤穿着", "evidence": ["衣服面料很舒服，日常通勤穿正好"]}],
        }

    monkeypatch.setattr(llm_client, "chat_json", _fake_chat_json)

    pid, did = _new_project_only_reviews()

    # 第一次：构建提取 + 独立步骤的语义复核（各调用 1 次）
    v = voc.build_voc(dataset_id=did, project_id=pid)
    assert v["semantic_method"].startswith("llm")
    assert calls["n"] == 2

    # 之后多次读取最近洞察：不得再调用 LLM，且内容完整
    for _ in range(3):
        got = voc.get_latest_voc(project_id=pid)
        assert got.get("voc") is not None
        assert got["voc"]["semantic_method"].startswith("llm")
        assert got["voc"]["review_count"] == 8
        assert len(got["voc"]["core_requirements"]) >= 1
    assert calls["n"] == 2, "get_latest_voc 不应重跑 LLM"


def test_flow_only_reviews_rule_baseline(monkeypatch):
    """仅评价数据、LLM 未配置：AI-VOC 降级规则基线仍成功，不缺经营数据而失败。"""
    pid, did = _new_project_only_reviews()
    v = voc.build_voc(dataset_id=did, project_id=pid)
    assert v["semantic_method"].startswith("rule_based_fallback")
    assert v["review_count"] == 8
    assert len(v["core_requirements"]) > 0
    # 确定性增强不缺
    assert v["top_keywords"]
    assert v["typical_quotes"]
    # 证据链：规则模式同样保留原文证据
    for item in v["core_requirements"]:
        assert item["evidence"], "规则基线需求分类也应带原文证据"
    ec = v["evidence_chain"]
    assert ec["record_count"] == 8


def test_latest_voc_empty_project_returns_none():
    """无分析记录的项目：get_latest_voc 返回 voc=None（不报错、不重跑）。"""
    pid = project.create_project("空项目", "empty-test")["id"]
    got = voc.get_latest_voc(project_id=pid)
    assert got == {"voc": None}
