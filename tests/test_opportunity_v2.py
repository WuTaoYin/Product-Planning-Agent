"""商品机会推理引擎 V2 测试：仅上传消费者评价 → AI-VOC → 可解释机会推理 → 机会池。

覆盖：
- 仅评价数据（无销售/成本/库存）时引擎必须能工作，且不报错、不虚构经营数据；
- LLM 模式：mock chat_json 返回 V2 结构化机会（含三层信息、evidence 引用评价编号）；
- 每个机会都能反查原始评价（evidence.review_id 存在于数据集）；
- 规则 fallback：保留且输出 V2 字段，price_hypothesis 无证据时为「待验证」；
- 六维评分保持「待计算」。

运行：cd src && python -m pytest ../tests/test_opportunity_v2.py -q
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from mvp import db
from mvp.services import cleaning, consumer_analysis, opportunity, upload, voc

REVIEWS_CSV = "盲测评价30条.csv"


@pytest.fixture(autouse=True)
def clean_db(tmp_path, monkeypatch):
    tmp_db = tmp_path / "test.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_db}")
    monkeypatch.setattr(upload, "UPLOAD_ROOT", str(tmp_path / "uploads"))
    import mvp.db as dbmod
    dbmod._engine = None
    dbmod._SessionLocal = None
    db.init_db()
    import mvp.services.llm_client as llm_client
    for var in ("COZE_API_TOKEN", "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
                "MVP_LLM_API_KEY", "MVP_LLM_BASE_URL", "MVP_LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    yield
    dbmod._engine = None
    dbmod._SessionLocal = None


def _make_reviews_csv(tmp_path, n=30, source_overrides=None):
    """构造独立测试评价数据（不写死盲测数据）：n 条含评价编号/内容/情感列。"""
    import random
    random.seed(42)
    attrs = ["版型", "面料", "透气性", "文化设计", "做工"]
    pains = ["尺码偏小", "不透气", "掉色", "线头多", "包装简陋"]
    pos = ["很喜欢", "满意", "推荐", "不错"]
    neg = ["失望", "不满意", "太差", "有问题"]
    rows = ["评价编号,评价内容,情感倾向"]
    for i in range(1, n + 1):
        a = attrs[i % len(attrs)]
        if i % 3 == 0:
            text = f"{a}不错，{random.choice(pos)}，整体值得购买"
            sent = "positive"
        elif i % 3 == 1:
            text = f"{a}一般，{random.choice(pains)}，{random.choice(neg)}"
            sent = "negative"
        else:
            text = f"{a}还行，价格适中，{random.choice(pains)}但能接受"
            sent = "neutral"
        if source_overrides and i in source_overrides:
            text = source_overrides[i]
        rows.append(f"R{i:03d},{text},{sent}")
    p = tmp_path / REVIEWS_CSV
    p.write_text("\n".join(rows), encoding="utf-8")
    return p


def _upload_reviews_only(tmp_path, n=30, source_overrides=None):
    p = _make_reviews_csv(tmp_path, n, source_overrides)
    r = upload.upload_dataset(REVIEWS_CSV, p.read_bytes(), "reviews", source="测试上传", collect_time="2026-09-27")
    cleaning.clean_and_validate(r["id"])
    return r["id"]


def _enable_llm_mode(monkeypatch, result_json):
    """模拟 Coze SDK 已配置 + chat_json 返回固定 V2 推理结果。"""
    import mvp.services.llm_client as llm_client
    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "doubao-seed-2-0-pro-260215"})
    calls = {}

    def fake_chat_json(system_prompt="", user_prompt="", **kw):
        calls["n"] = calls.get("n", 0) + 1
        if "proposed_pain" in user_prompt:
            return {"rows": [{"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
                "statement_type": "observed_problem", "target": "product", "evidence_quote": c["original_text"],
                "reason": "测试语义复核：原文明确陈述对应问题"} for c in json.loads(user_prompt)["inputs"]]}
        return json.loads(result_json)

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)
    return calls


def test_opportunity_cannot_bypass_legacy_pain_review(tmp_path, monkeypatch):
    """A genuine quote in an old cache cannot become a confirmed opportunity fact."""
    from mvp.services import llm_client
    did = _upload_reviews_only(tmp_path, 1, {
        1: "如果包装破损就麻烦了，不过我这次收到的是完好的",
    })
    pid = db.get_dataset(did).project_id
    assert pid is not None
    raw_pain = [{"pain": "包装破损", "evidence": [
        "[R001] 如果包装破损就麻烦了，不过我这次收到的是完好的"]}]
    saved = db.add_consumer_analysis(dataset_id=did, project_id=pid, review_count=1,
        requirement_categories="[]", pain_points=json.dumps(raw_pain, ensure_ascii=False),
        scenarios="[]", attribute_sentiments="[]", model_used="legacy-model", status="done")
    original_pain_json = saved.pain_points
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: pytest.fail("Read projection must not invoke a model"))
    observed = {}
    def capture(sales, costs, inventory, analysis, profile, market):
        observed.update(analysis)
        return []
    monkeypatch.setattr(opportunity, "_rule_based_opportunities", capture)
    with pytest.raises(ValueError, match="数据不足"):
        opportunity.generate_opportunities(project_id=pid)
    assert observed["pain_points"] == []
    assert observed["pending_pain_points"][0]["pain"] == "包装破损"
    assert observed["semantic_review"]["pending_claim_count"] == 1
    assert db.get_latest_consumer_analysis(project_id=pid).pain_points == original_pain_json
    assert db.list_opportunities(project_id=pid) == []


def test_opportunity_v2_reviews_only_llm_mode(tmp_path, monkeypatch):
    """仅评价数据 → AI-VOC → 机会推理（LLM mock）→ 机会池，每机会可反查原始评价。"""
    # Every mocked quote is a contiguous excerpt from its actual source row.
    did = _upload_reviews_only(tmp_path, 30, {
        1: "版型不错，很喜欢，整体值得购买，日常通勤穿着合适",
        2: "透气性不行，不透气，不满意",
        4: "尺码偏小，有问题",
        7: "尺码偏小但能接受",
    })
    # AI-VOC：LLM mock 返回需求/痛点/场景 + 属性级情感，evidence 带评价编号
    voc_json = json.dumps({
        "requirement_categories": [
            {"category": "尺码版型", "evidence": ["[R001] 版型不错，很喜欢，整体值得购买", "[R004] 尺码偏小，有问题"], "importance": "high"},
            {"category": "透气性", "evidence": ["[R002] 透气性不行，不透气，不满意"], "importance": "medium"},
        ],
        "pain_points": [
            {"pain": "尺码偏小", "evidence": ["[R004] 尺码偏小，有问题", "[R007] 尺码偏小但能接受"]},
            {"pain": "不透气", "evidence": ["[R002] 透气性不行，不透气，不满意"]},
        ],
        "scenarios": [
            {"scenario": "日常通勤穿着", "evidence": ["[R001] 版型不错，很喜欢"]},
        ],
        "attribute_sentiments": [
            {"attribute": "版型", "sentiment": "negative", "evidence": ["[R004] 尺码偏小，有问题"]},
            {"attribute": "文化设计", "sentiment": "positive", "evidence": ["[R001] 版型不错，很喜欢"]},
        ],
    })
    _enable_llm_mode(monkeypatch, voc_json)
    analysis = consumer_analysis.analyze_consumer(did)
    assert analysis["method"] == "llm"
    assert len(analysis.get("attribute_sentiments", [])) == 2
    # VOC 组装：attribute_sentiments 透传 + 每个需求带 evidence
    v = voc.build_voc(did)
    assert v["review_count"] == 30
    assert v["semantic_method"] == "llm"
    assert len(v["attribute_sentiments"]) >= 1
    assert v["attribute_sentiments"][0]["attribute"]
    assert any("版型" in a["attribute"] for a in v["attribute_sentiments"])

    # 机会推理：LLM mock 返回 V2 结构化机会（evidence 引用真实评价编号）
    opp_json = json.dumps({
        "opportunities": [
            {
                "title": "合体版型改进款（针对尺码偏小）",
                "opportunity_type": "改款",
                "consumer_problem": "消费者反馈尺码偏小，日常穿着不合身",
                "unmet_need": "现有版型未覆盖偏胖/大码消费者",
                "target_consumer": "25-40岁注重版型的城市消费者",
                "use_scenario": "日常通勤与办公穿着",
                "product_concept": "在现有品类基础上推出加大一码的合体版型改进款",
                "design_direction": "版型：微宽松直筒；面料：保留现有主料；功能：增加弹力腰头",
                "price_hypothesis": "待验证",
                "evidence": [
                    {"review_id": "R004", "text": "尺码偏小，有问题"},
                    {"review_id": "R007", "text": "尺码偏小但能接受"},
                ],
                "evidence_count": 2,
                "confidence": 0.78,
                "confidence_basis": "2条真实评价原文直接支持尺码痛点（FACT），改进方向为推理（INFERENCE）",
                "assumptions": ["大码需求未被现有产品覆盖", "改进版型不会显著增加成本"],
                "validation_needed": "需要销售数据验证大码销量占比、竞品版型差异",
                "source_dimensions": ["消费者评价", "痛点分析"],
                "info_layers": {
                    "facts": ["R004 与 R007 原文直接反馈尺码偏小"],
                    "inferences": ["尺码偏小导致部分消费者不选择该商品"],
                    "hypotheses": ["加大码改进款能提升转化率"],
                },
            },
            {
                "title": "透气面料升级方向",
                "opportunity_type": "新品",
                "consumer_problem": "消费者反馈夏季穿着闷热不透气",
                "unmet_need": "现有面料透气性不足",
                "target_consumer": "户外与夏季通勤消费者",
                "use_scenario": "夏季户外与通勤",
                "product_concept": "推出透气速干面料的夏季款",
                "design_direction": "面料：速干网眼布；功能：增加透气孔位设计",
                "price_hypothesis": "待验证",
                "evidence": [{"review_id": "R002", "text": "透气性不行，不透气，不满意"}],
                "evidence_count": 1,
                "confidence": 0.62,
                "confidence_basis": "1条真实评价原文支持透气痛点（FACT），需求规模为推理",
                "assumptions": ["透气需求代表一定规模人群"],
                "validation_needed": "需要竞品透气面料方案与成本数据",
                "source_dimensions": ["消费者评价", "属性情感"],
                "info_layers": {
                    "facts": ["R002 原文反馈透气性不行"],
                    "inferences": ["透气性是影响购买决策的属性之一"],
                    "hypotheses": ["透气升级款具备市场空间"],
                },
            },
        ]
    })
    _enable_llm_mode(monkeypatch, opp_json)
    res = opportunity.generate_opportunities()
    assert res["method"] == "llm"
    assert len(res["opportunities"]) == 2
    for opp in res["opportunities"]:
        assert opp["opportunity_type"] in ("新品", "改款", "延伸", "服务")
        assert opp["structured"]["consumer_problem"]
        assert opp["structured"]["unmet_need"]
        assert opp["structured"]["target_consumer"]
        assert opp["structured"]["use_scenario"]
        assert opp["structured"]["product_concept"]
        assert opp["structured"]["design_direction"]
        assert opp["structured"]["price_hypothesis"] == "待验证"  # 无价格/成本证据
        assert opp["status"] == "pending_review"
        assert opp["structured"]["confidence"] is None
        assert opp["structured"]["interpretation_audit"]["raw_proposal"]["confidence"] in (0.78, 0.62)
        assert opp["structured"]["assumptions"]
        assert opp["structured"]["validation_needed"]
        layers = opp["structured"]["info_layers"]
        assert layers["facts"] and layers["inferences"] and layers["hypotheses"], "三层信息必须齐全"
        # evidence 反查：每条 review_id 都存在于数据集真实编号集合
        ev_list = json.loads(opp["evidence"]) if isinstance(opp["evidence"], str) else opp["evidence"]
        for ev in ev_list:
            rid = ev.get("review_id", "")
            assert rid, "evidence 必须携带 review_id"
            assert rid in [f"R{i:03d}" for i in range(1, 31)], f"review_id {rid} 必须在原始评价中存在"
    # 机会池卡片：V2 字段 + 六维待计算
    cards = opportunity.get_opportunity_cards()
    assert cards["opportunities"]
    for c in cards["opportunities"]:
        assert c["structured"]["price_hypothesis"] == "待验证"
        assert c["structured"]["info_layers"]["facts"]
        assert c["structured"]["info_layers"]["inferences"]
        assert c["structured"]["info_layers"]["hypotheses"]
        # 新结构：无市场/企业数据时显示待计算或待企业数据验证
        assert c["six_dim_scores"]["需求潜力"].get("score") is None
        assert c["six_dim_scores"]["竞争空间"].get("score") is None


def test_opportunity_v2_reviews_only_rule_fallback(tmp_path, monkeypatch):
    """仅评价数据 + LLM 未配置：规则 fallback 生成 V2 机会，缺经营数据不报错、不编造。"""
    did = _upload_reviews_only(tmp_path, 30)
    # LLM 未配置（fixture 默认）：规则分析
    a = consumer_analysis.analyze_consumer(did)
    assert "rule_based_fallback" in a["method"]
    v = voc.build_voc(did)
    assert "rule_based_fallback" in v["semantic_method"]
    assert v["attribute_sentiments"], "规则基线也要输出属性级情感"
    # 机会引擎在仅评价数据下正常工作
    res = opportunity.generate_opportunities()
    assert res["opportunities"], "仅评价数据也必须生成机会"
    for opp in res["opportunities"]:
        assert opp["opportunity_type"], "V2 规则机会必须带机会类型"
        assert opp["structured"]["price_hypothesis"] in ("待验证",) or "¥" in opp["structured"]["price_hypothesis"]
        assert opp["status"] == "open" and opp["classification"] == "HYPOTHESIS"
        assert opp["structured"]["confidence"] is None
        assert opp["structured"]["validation_needed"]
        assert opp["structured"]["info_layers"]["facts"], "规则机会必须有 FACT 层"
    cards = opportunity.get_opportunity_cards()
    assert cards["opportunities"]
    for c in cards["opportunities"]:
        assert c["six_dim_scores"]["毛利潜力"].get("score") is None
        assert c["six_dim_scores"]["供应链可行性"].get("score") is None


def test_opportunity_v2_no_fabrication_without_operational_data(tmp_path, monkeypatch):
    """缺少销售/成本/库存数据时，LLM prompt 含输出纪律；规则 fallback 不虚构经营指标。"""
    did = _upload_reviews_only(tmp_path, 15)
    consumer_analysis.analyze_consumer(did)  # 先完成 AI-VOC
    # 规则 fallback：不生成销售延伸/成本机会（无这些数据），只生成消费者痛点机会
    res = opportunity.generate_opportunities()
    for opp in res["opportunities"]:
        title = opp["title"]
        # 无经营数据时不得出现热销品/成本价格带机会
        assert "热销品" not in title and "成本" not in title, f"无经营数据却生成经营类机会: {title}"
        assert opp["structured"]["price_hypothesis"] == "待验证"
    # LLM 模式：验证 prompt 中包含纪律（不虚构/三层/price 待验证）
    import mvp.services.llm_client as llm_client
    captured = {}

    def fake_chat_json(system_prompt="", user_prompt="", **kw):
        captured["prompt"] = user_prompt
        return {"opportunities": []}

    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)
    with pytest.raises(ValueError):
        opportunity.generate_opportunities()  # candidates 为空 → 抛错
    p = captured["prompt"]
    for must in ("price_hypothesis", "待验证", "FACT", "INFERENCE", "HYPOTHESIS", "evidence", "review_id",
                 "禁止编造", "虚构市场规模"):
        assert must in p, f"LLM prompt 必须包含纪律约束: {must}"


def test_opportunity_v2_evidence_traceable_to_reviews(tmp_path, monkeypatch):
    """每个机会的 evidence 都能反查到原始评价（LLM 模式 + 规则模式双验证）。"""
    did = _upload_reviews_only(tmp_path, 30)
    consumer_analysis.analyze_consumer(did)  # 先完成 AI-VOC
    import pandas as pd
    from mvp.services.cleaning import load_dataset_frame
    df = load_dataset_frame(did, normalize=True)
    rid_col = "评价编号" if "评价编号" in df.columns else "review_id"
    real_ids = set(str(v).strip() for v in df[rid_col].dropna())
    assert real_ids

    # 规则模式
    res = opportunity.generate_opportunities()
    for opp in res["opportunities"]:
        ev_list = json.loads(opp["evidence"]) if isinstance(opp["evidence"], str) else opp["evidence"]
        for ev in ev_list:
            rid = str(ev.get("review_id", "")).strip()
            if rid:
                assert rid in real_ids, f"规则机会 evidence review_id {rid} 必须能反查原始评价"
                text = ev.get("text", "")
                assert text, "evidence 必须带原文"

    # LLM 模式：mock 返回的 evidence 编号必须是数据集真实编号
    opp_json = json.dumps({
        "opportunities": [{
            "title": "版型改进款",
            "opportunity_type": "改款",
            "consumer_problem": "版型不合身",
            "unmet_need": "大码需求未满足",
            "target_consumer": "城市白领",
            "use_scenario": "通勤",
            "product_concept": "改进版型",
            "design_direction": "版型微调",
            "price_hypothesis": "待验证",
            "evidence": [{"review_id": "R005", "text": "版型一般，尺码偏小，失望"}],
            "evidence_count": 1,
            "confidence": 0.6,
            "confidence_basis": "1条原文",
            "assumptions": ["需求存在"],
            "validation_needed": "需销售验证",
            "source_dimensions": ["消费者评价"],
            "info_layers": {"facts": ["R005 原文"], "inferences": ["版型影响购买"], "hypotheses": ["改进提升转化"]},
        }]
    })
    import mvp.services.llm_client as llm_client
    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "doubao-seed-2-0-pro-260215"})
    monkeypatch.setattr(llm_client, "chat_json", lambda system_prompt="", user_prompt="", **kw: json.loads(opp_json))
    res2 = opportunity.generate_opportunities()
    for opp in res2["opportunities"]:
        ev_list = json.loads(opp["evidence"]) if isinstance(opp["evidence"], str) else opp["evidence"]
        for ev in ev_list:
            assert str(ev.get("review_id", "")) in real_ids
