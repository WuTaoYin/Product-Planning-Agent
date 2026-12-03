"""Independent contract regressions, with deliberately agreeing model reviews.

These synthetic cases test deterministic safeguards, not live-model accuracy,
market prevalence, or whether a reviewer actually experienced an event.
"""
import copy
import json

import pytest

from mvp.pipeline import analysis
from mvp.services import feedback_semantics as guard, llm_client
from _feedback_audit_fixture import audit_response, reviewed_row


def audit(text, pain, quote=None):
    claim = {"id": "independent", "evidence_id": "independent:source", "text": text, "pain": pain}
    response = {"rows": [{"id": claim["id"], "evidence_id": claim["evidence_id"],
        "decision": "supported", "statement_type": "observed_problem", "target": "product",
        "evidence_quote": quote or text, "reason": "故意附和初次提议，验证独立本地防线"}]}
    return guard.validate_semantic_audit(response, [claim])[claim["id"]]


@pytest.mark.parametrize("text,pain", [
    ("这件羊毛开衫洗后会缩水吗？", "缩水"),
    ("新到这款香薰盒会有塑料味吗", "塑料异味"),
    ("这条腰带掉色不？", "掉色"),
    ("担心这套积木的卡扣松，刚拆袋还没拼", "卡扣松动"),
    ("快递运输可千万别破损啊，礼物明天才发货", "运输破损"),
    ("可别又给我寄发霉的茶叶，这单我还没收到", "当前茶叶发霉"),
    ("这次衣服的异味一点都没有，摸着倒是很软", "异味"),
    ("买的棉袜缩水这事从来没有发生过", "缩水"),
    ("新杯盖裂开这种情况并未出现", "杯盖破裂"),
    ("新款挂钩脱落？绝无此事，我连续挂了半个月", "挂钩脱落"),
    ("开衫确实有异味，但洗过三次也没缩水", "异味/缩水"),
    ("杯盖有塑料味，杯身一点没掉色", "塑料味、掉色"),
    ("积木确实有塑料味，但挂扣并未脱落", "塑料味，挂扣脱落"),
    ("实物与图片有色差，穿了一周没有起球", "色差伴随起球"),
    ("玻璃罐出现破损，底部没有漏水", "破损（漏水）"),
    ("这盒茶叶发霉，但日期在保质期内，没有过期", "发霉，过期"),
    ("充电座发热严重，收纳盒有异味，二者分开摆放", "发热严重导致异味"),
    ("雨衣发霉并不是异味的原因，异味来自染料", "发霉导致异味"),
    ("茶叶霉变，没有异味", "霉变致异味"),
    ("同事说他的头盔有异味，我买到的没有", "本款头盔异味"),
    ("帖子写着手机壳很刺鼻，这并不是我的使用感受", "手机壳刺鼻"),
    ("上周拿到时有异味，今天确认已经完全闻不到了", "当前仍有异味"),
    ("预计包装会破损，我只是估计，实际快递还没发", "包装破损"),
    ("演示视频故意用破损的盒子，这批商品外箱是完整的", "本批包装破损"),
    ("杯子的包装裂开了，但杯身完好", "杯身破损"),
    ("外套印花褪色，布料颜色没有变化", "布料掉色"),
    ("开衫线头一根都找不到", "线头"),
    ("杯子一点也不漏水", "漏水"),
    ("衣服根本不存在缩水或褪色这种问题", "缩水及褪色"),
    ("衣服有异味一事不成立", "异味"),
    ("拿到后杯盖不难拧开", "杯盖难拧开"),
    ("想出一款不缩水不起球的开衫，现款还没用过", "缩水并且起球"),
    # Fresh root-held probes became correction regressions after first repair.
    ("这双运动袜缩水倒是没有，袜口却太紧", "缩水"),
    ("开线这种事在我这件衣服上一次也没发生", "开线"),
])
def test_unsupported_assertions_cannot_be_published_by_model_agreement(text, pain):
    checked = audit(text, pain)
    assert checked["model_decision"] == "supported"
    assert not checked["publishable"]


@pytest.mark.parametrize("text,pain", [
    ("洗后缩水并且起球严重", "开衫既缩水也起球"),
    ("这件卫衣比其他品牌更容易起球，穿了一下午就有了", "起球"),
    ("这瓶酱油不像别家那样发酸，不过瓶口确实渗漏", "渗漏"),
    ("为什么这次外套洗后缩水了？已经不能穿", "缩水"),
    ("今天新买的保温杯保温很差，旁边别家的杯子还是热的", "保温差"),
    ("看完视频后我实际收到的衣服起球，和画面不一样", "起球"),
    ("用了两天后拉链旁边确实有线头", "线头"),
    ("色差不是没有，只是照片拍不出来", "色差"),
    ("我没下单是因为这顶帽子价格太贵", "价格偏高"),
    ("这双运动袜缩水倒是没有，袜口却太紧", "太紧"),
    ("开线这种事在我这件衣服上一次也没发生，不过线头确实有", "线头"),
    ("包装破损导致粉撒了一箱子，物流体验差", "包装破损导致撒漏"),
    ("收到时发现发霉", "发霉"),
    ("实物有色差，跟页面描述不一样", "色差，与描述不符"),
])
def test_explicit_events_survive_comparison_questions_and_mixed_negation(text, pain):
    assert audit(text, pain)["publishable"]


@pytest.mark.parametrize("text,pain", [
    ("充电座发热严重，受热以后塑料壳产生异味", "发热严重导致异味"),
    ("包装破损了，粉撒了一箱子，物流体验差", "包装破损导致撒漏"),
    ("去年买的杯子漏水，今年没有再使用", "当前持续漏水"),
    ("防水拉链的操作手感很顿挫", "操作顿挫"),
    ("袋子的颜色确实掉了，并非只是照片的问题", "掉色"),
    ("杯子的包装裂开了", "杯身破损"),
    ("外套印花褪色", "布料掉色"),
])
def test_unproved_relations_or_unmapped_meanings_remain_pending(text, pain):
    checked = audit(text, pain)
    assert not checked["publishable"] and checked["decision"] == "needs_review"


@pytest.mark.parametrize("joiner", ["、", "，", ",", "/", "+", "＋", "及", "和", "与", "伴随", "也"])
def test_connector_changes_do_not_let_compound_borrow_supported_half(joiner):
    text = "保鲜罐罐口破裂，但罐底从未漏水"
    assert audit(text, "罐口破裂")["publishable"]
    assert not audit(text, "罐口破裂" + joiner + "罐底漏水")["publishable"]


@pytest.mark.parametrize("pain", ["罐口破裂（罐底漏水）", "罐口破裂(罐底漏水)", "罐口破裂罐底漏水"])
def test_parenthetical_and_unseparated_problem_components_require_all_assertions(pain):
    assert not audit("保鲜罐罐口破裂，但罐底从未漏水", pain)["publishable"]


def test_cropped_quote_does_not_remove_postposed_negation():
    assert not audit("开线这种事在我这件衣服上一次也没发生", "开线", "开线")["publishable"]


@pytest.mark.parametrize("text,pain", [("杯身裂开了", "杯身破损"), ("外套布料褪色", "布料掉色")])
def test_matching_components_are_not_erased_by_subject_binding(text, pain):
    assert audit(text, pain)["publishable"]


def test_old_policy_saved_row_is_rejected_without_mutating_history():
    row = reviewed_row({"id": "one", "evidence_id": "c:one", "text": "洗后缩水", "keep": True,
        "analysis_method": "llm_semantic_cleaning", "pain_points": ["缩水"]})
    assert analysis._reviewed_pains(row) == (["缩水"], None)
    row["pain_semantic_policy"] = "feedback_assertion_guard_v1"
    original = copy.deepcopy(row)
    assert analysis._reviewed_pains(row) == ([], "pain_semantic_review_missing")
    assert row == original


def test_old_policy_cache_cannot_reuse_stale_audit(monkeypatch, tmp_path):
    calls = []
    def model(system, prompt, **kwargs):
        calls.append(prompt)
        response = audit_response(prompt)
        if response is not None:
            return response
        request = json.loads(prompt)
        return {"rows": [{"id": r["id"], "evidence_id": r["evidence_id"], "keep": True,
            "reason": "离线提议", "themes": [], "pain_points": ["缩水"], "sentiment": "negative",
            "confidence": .9, "severity": 2} for r in request["inputs"]]}
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"model": "independent-offline"})
    monkeypatch.setattr(llm_client, "chat_json", model)
    inputs = [{"id": "one", "text": "洗后缩水"}]
    first = analysis.clean_comments(inputs, batch_cache_dir=tmp_path)
    assert first["rows"][0]["pain_points"] == ["缩水"] and len(calls) == 2
    cache = next(tmp_path.glob("*.json"))
    value = json.loads(cache.read_text("utf-8"))
    value["pain_semantic_policy"] = "feedback_assertion_guard_v1"
    cache.write_text(json.dumps(value, ensure_ascii=False), "utf-8")
    second = analysis.clean_comments(inputs, batch_cache_dir=tmp_path)
    assert second["summary"]["cache_reused_count"] == 0 and len(calls) == 4
    assert second["rows"][0]["pain_points"] == ["缩水"]
