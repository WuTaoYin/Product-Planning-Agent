"""Confirmed category stays attached to both waves and to source-content review."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis, collectors, scope
from mvp.services import llm_client


def museum():
    return scope.confirmed("文物文创", "全国博物馆及文物衍生品", "全国", ["无文物关联的普通文具"])


def test_first_wave_queries_start_with_domain_and_never_bare_products(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: {"categories": ["手账本", "冰箱贴"], "keywords": ["普通文具", "故宫书签"]})
    brief = analysis.build_brief("文物文创", scope=museum())
    assert brief["keywords"][:2] == ["博物馆文创", "文物文创"]
    assert all(any(t in q for t in ("博物馆", "文物", "馆藏")) for q in brief["keywords"])
    assert "手账本" not in brief["keywords"]
    assert brief["scope"]["status"] == "confirmed"
    assert brief["review_boundary"]["requires_heritage_evidence"]


def test_second_wave_keeps_museum_context():
    words = scope.search_terms("文物文创", museum(), selected="帆布包")
    assert words and all("帆布包" in q and ("博物馆" in q or "文物" in q) for q in words)
    assert scope.search_terms("学生学习文具", {"category": "学生学习文具"}, selected="笔袋") == ["学生学习文具 笔袋"]


@pytest.mark.parametrize("product", [False, True])
def test_scope_needs_exact_source_evidence_before_comments(monkeypatch, product):
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": True, "provider": "deepseek", "model": "fixture-ds"})
    rows = [{"id": "yes", "evidence_id": "e:yes", "title": "博物馆文创", "name": "博物馆文创", "summary": "三星堆博物馆的青铜面具冰箱贴使用体验", "content_text": "三星堆博物馆的青铜面具冰箱贴使用体验", "content_basis": "video_caption_text_only", "summary_origin": "video_caption", "is_video": True},
            {"id": "no", "evidence_id": "e:no", "title": "普通手账本", "name": "普通手账本", "summary": "普通手账本体验", "content_text": "普通手账本体验", "content_basis": "video_caption_text_only", "summary_origin": "video_caption", "is_video": True}]
    def model(system, prompt, **kwargs):
        payload = json.loads(prompt)
        assert payload["research_boundary"]["requires_heritage_evidence"]
        key = "products" if product else "videos"
        return {key: [{"id": "e:yes", "relevant": True, "reason": "依据发布文案的博物馆衍生品关联", "heritage_relation": True, "scope_evidence": "三星堆博物馆的青铜面具冰箱贴"},
                      {"id": "e:no", "relevant": True, "reason": "故意给出的错误判定", "heritage_relation": True, "scope_evidence": "博物馆衍生品"}]}
    monkeypatch.setattr(llm_client, "chat_json", model)
    if product:
        collectors._screen_product_copy(rows, "文物文创", None, True, research_scope=museum())
        gate = collectors._product_comment_gate
    else:
        collectors._screen_videos(rows, "文物文创", None, True, research_scope=museum())
        gate = lambda r: collectors._content_gate_passed(r, "caption")
    assert gate(rows[0]) and not gate(rows[1])
    assert rows[0]["scope_evidence_valid"] and not rows[1]["scope_evidence_valid"]


def test_out_of_scope_product_cannot_be_readmitted_by_cleaner(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", lambda *a, **kw: pytest.fail("Already excluded source must not become a new AI candidate"))
    result = analysis.clean_products([{"id": "wrong", "name": "普通手账", "requires_heritage_evidence": True, "scope_evidence_valid": False}],
                                     {"category": "文物文创", "categories": ["笔记本"]})
    assert result["summary"]["semantic_status"] == "completed"
    assert result["rows"][0]["keep"] is False
    assert result["rows"][0]["original_name"] == "普通手账"


def test_cultural_attributes_are_separated_from_product_forms_and_comments_inherit_parent():
    from mvp.pipeline.taxonomy import normalize_brief, classify_bundle
    brief = normalize_brief({"category": "文物文创", "categories": ["馆藏纹样冰箱贴", "馆藏名画帆布包", "文物元素金属书签"]})
    assert brief["categories"] == ["冰箱贴", "帆布包", "书签"]
    source = {"products": [{"id": "p1", "platform": "jd", "name": "三星堆博物馆青铜面具冰箱贴", "category": "文物文创"}],
              "videos": [{"id": "v1", "platform": "bilibili", "title": "故宫冰箱贴和书签开箱", "category": "文物文创"}],
              "comments": [{"id": "c1", "platform": "jd", "product_id": "p1", "text": "磁力太小", "category": "文物文创"}]}
    classified = classify_bundle(source, brief)
    assert classified["products"][0]["category"] == "冰箱贴"
    assert classified["comments"][0]["category"] == "冰箱贴"
    assert classified["videos"][0]["category"] is None
    assert source["products"][0]["category"] == "文物文创"
    assert classified["products"][0]["source_category"] == "文物文创"
