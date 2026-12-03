"""Pure semantic guard contracts: no model, network, database or file fixtures."""
import json

import pytest

from mvp.services.feedback_semantics import (
    POLICY_VERSION, build_audit_prompt, claim_fingerprint, local_evidence_gate,
    validate_semantic_audit,
)


def claim(text, pain, quote=None, identity="c1"):
    return {"id": identity, "evidence_id": "e1", "text": text, "pain": pain,
            "support_quote": quote or text}


@pytest.mark.parametrize("text,pain", [
    ("独立小包装很方便，适合出差旅行带着吃", "差"),
    ("独立小包装很方便，适合出差旅行带着吃", "掉色"),
    ("如果包装破损就麻烦了，不过我这次收到的是完好的", "包装破损导致撒漏"),
    ("如果能把容量做大一些就更好了，现在这款还没有试用", "容量不足"),
    ("希望以后能出大码，目前这款我没有买过", "缺少大码可选"),
    ("没有掉色", "掉色"),
    ("洗了几次，没有掉色、起球和缩水", "缩水"),
    ("洗了几次，没有掉色、起球和缩水", "起球"),
    ("没有任何异味或破损", "破损"),
    ("包装很好，但价格太贵", "包装差"),
    ("听别人说容易掉色，我买的没问题", "亲身掉色体验"),
    ("主播文案讲得太差，产品没有买过", "商品质量差"),
    ("视频里那句质量很差是在演戏，不是我对商品的评价", "质量差"),
    ("容易漏水的是我买的另一家，这家还没有买过", "漏水"),
    ("旧款以前有点漏，新款我用了一个月已经不漏了", "漏水"),
    ("我还没买，想问这款洗了会不会掉色", "掉色"),
    ("尺码不偏小，我平时穿M这次也合适", "尺码偏小"),
    ("没有异味，但是缝线开了，袖口有破洞", "异味"),
    ("色差不大，可以接受", "色差"),
    ("不会积灰，擦起来很方便", "积灰"),
    ("挂扣没有掉，使用正常", "挂扣不牢"),
    ("磁力不弱，吸得很牢", "磁力不足"),
    ("并不是不耐用，用了很久还完好", "不耐用"),
    ("包装很好，物流体验差", "包装差"),
    ("包装很好但物流体验差", "包装差"),
    ("包装没有破损", "包装破损"),
    ("价格不贵", "价格偏高"),
    ("未发现瑕疵和线头", "线头"),
    ("别人都在吐槽包装破损，我这次收到的盒子完好无损", "包装破损"),
    ("网友一直反映会掉色，但我这次用着没有问题", "掉色"),
    ("我没遇到漏水这种问题，倒着放也干干净净", "漏水"),
    ("没有碰见过起球的问题", "起球"),
    ("产品没有异味，那个刺鼻的味道来自我自己的清洁剂", "产品异味刺鼻"),
    ("刺鼻的气味是我自己的清洁剂造成的", "产品异味刺鼻"),
    ("包装破了一个角，但东西没有撒漏，使用完全正常", "内容物撒漏"),
    ("虽然便宜，但实际用了一周并没有坏了", "使用一周即损坏"),
    ("听说用了一周就坏了", "使用一周即损坏"),
    ("网友说用了几天就坏了", "使用后损坏"),
    ("如果用了一周就坏了怎么办", "使用一周即损坏"),
    ("包装破损了，但内容物没有撒漏", "包装破损导致内容物撒漏"),
    ("包装破损了，内容物仍然完好", "包装破损导致内容物撒漏"),
    ("包装很好，但价格太贵", "价格偏高且包装破损"),
    ("包装破损了，但内容物没有撒漏", "包装破损与内容物撒漏"),
    ("产品有异味，但并不漏水", "异味（且漏水）"),
])
def test_context_does_not_publish_non_observed_or_wrong_aspect(text, pain):
    assert local_evidence_gate(claim(text, pain))["status"] != "pass"


@pytest.mark.parametrize("text,pain", [
    ("包装破损导致粉撒了一箱子，物流体验差", "包装破损导致撒漏"),
    ("独立条装很方便，出差带着喝，就是条装量有点少", "分量不足"),
    ("包装很好，但价格太贵", "价格偏高"),
    ("还没买，价格999太贵了", "价格偏高"),
    ("没有异味，但是缝线开了，袖口有破洞", "开线破洞"),
    ("没有掉色，但是起球严重", "起球"),
    ("并非没有异味，打开后有明显的塑料味", "异味"),
    ("不是没有破损，边上裂了", "破损"),
    ("破损不严重", "破损"),
    ("破损没有解决", "破损"),
    ("买来出差用，实际用了两天，根本不保温", "保温性能不达标"),
    ("客服说没有色差，但我收到的实物颜色明显比图片深", "色差"),
    ("杯子不漏水，但杯盖很难拧开，每次都要找人帮忙", "杯盖过紧难以拧开"),
    ("差评是给快递的，产品完好很好用，快递晚到了三天", "物流配送慢"),
    ("别人说容易掉色，但我自己洗了三次，确实掉色了", "掉色"),
    ("表面容易积灰，几天就有一层灰", "积灰"),
    ("挂扣掉了，挂在包上差点丢了", "挂扣不牢"),
    ("磁力不足，刚贴上就滑下来", "磁力不足"),
    ("用了两天就开裂了", "耐用性"),
    ("冲调后结块严重", "结块"),
    ("拆开后发现发霉了", "发霉"),
    ("商品过期了", "过期"),
    ("吃起来太甜了", "太甜"),
    ("图案太满", "太满"),
    ("做工线头很多", "线头"),
    ("别人都说不会破损，但我这次收到的包装确实破了", "包装破损"),
    ("网友一直吐槽掉色，我自己洗了两次也确实掉色了", "掉色"),
    ("不是没遇到漏水，倒过来桌上都是水", "漏水"),
    ("清洁剂没有异味，杯子打开后很刺鼻", "产品异味刺鼻"),
    ("我没有用清洁剂，产品本身闻起来很刺鼻", "产品异味刺鼻"),
    ("味道不是来自我自己的清洁剂，是产品打开后就很刺鼻", "产品异味刺鼻"),
    ("服务很慢", "服务很慢"),
    ("到手就破了", "破了"),
    ("物品已经损毁", "损毁"),
    ("这次漏发了赠品", "漏发"),
    ("这次漏寄了一件", "漏寄"),
    ("包装漏了", "包装漏"),
    ("到手已坏", "已坏"),
    ("这个是坏的", "是坏的"),
    ("这款略贵", "略贵"),
    ("这款有些贵", "有些贵"),
    ("穿着闷", "穿着闷"),
    ("穿起来偏紧", "偏紧"),
    ("尺码有点小", "有点小"),
    ("尺码有点大", "有点大"),
    ("虽然便宜，但实际用了一周就坏了", "使用一周即损坏"),
    ("并不是没有坏了，实际用了一周就坏掉了", "使用一周即损坏"),
    ("别人说很耐用我亲自用了两天却坏了", "使用后损坏"),
    ("实物有色差，但洗了两次都不起球", "实物与页面存在色差"),
    ("商家说一点味道也没有，但我拆封后闻着很刺鼻", "拆封后闻到刺鼻气味（作者亲历，与商家宣称无味不符）"),
    ("实物有色差，跟页面描述不一样", "色差，与描述不符"),
])
def test_mixed_observed_aspects_and_price_objection_remain(text, pain):
    assert local_evidence_gate(claim(text, pain))["status"] == "pass"


@pytest.mark.parametrize("text", ["太慢", "很慢", "差评", "贵", "略贵", "有些贵"])
def test_unscoped_short_opinions_are_pending_instead_of_erased_or_published(text):
    assert local_evidence_gate(claim(text, text))["status"] == "needs_review"


def test_explicit_external_attribution_preserves_source_for_review():
    c = claim("产品没有异味，那个刺鼻的味道来自我自己的清洁剂", "产品异味刺鼻")
    value = validate_semantic_audit({"rows": [audit_row(c)]}, [c])["c1"]
    assert value["model_decision"] == "supported"
    assert value["decision"] == "needs_review" and not value["publishable"]
    assert "explicit_external_attribution_requires_review" in value["local_gate"]["reasons"]


def test_compound_claim_cannot_borrow_supported_half():
    c = claim("包装破损了，但内容物没有撒漏", "包装破损导致内容物撒漏")
    value = validate_semantic_audit({"rows": [audit_row(c)]}, [c])["c1"]
    assert not value["publishable"] and value["decision"] == "not_supported"
    assert "compound_claim_component_not_fully_supported" in value["local_gate"]["reasons"]
    assert "problem_negated_in_full_context" in value["local_gate"]["reasons"]


def test_missing_compound_component_remains_pending():
    c = claim("包装破损了，内容物仍然完好", "包装破损导致内容物撒漏")
    assert local_evidence_gate(c)["status"] == "needs_review"


def test_unknown_causal_consequence_stays_pending_without_vocabulary_expansion():
    c = claim("用了三天，背带连接处断了，里面东西掉了一地", "背带连接处使用三天即断裂，导致内容物掉落")
    assert local_evidence_gate(c)["status"] == "needs_review"


def audit_row(c, **changes):
    return {"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
            "statement_type": "observed_problem", "target": "product",
            "evidence_quote": c["support_quote"], "reason": "原文明确陈述该问题", **changes}


def test_cropped_negative_word_cannot_remove_full_context_negation():
    c = claim("洗了三次没有掉色", "掉色", "掉色")
    value = validate_semantic_audit({"rows": [audit_row(c)]}, [c])["c1"]
    assert value["model_decision"] == "supported"
    assert value["decision"] == "not_supported" and not value["publishable"]
    assert "problem_negated_in_full_context" in value["local_gate"]["reasons"]


def test_model_support_does_not_override_hypothetical_guard():
    c = claim("如果包装破损就麻烦，不过我这次收到的是完好的", "包装破损")
    value = validate_semantic_audit({"rows": [audit_row(c)]}, [c])["c1"]
    assert not value["publishable"] and value["decision"] == "not_supported"


def test_unknown_meaning_is_pending_not_erased_or_declared_positive():
    c = claim("旋钮每次转半圈会发出三声短鸣", "短鸣干扰")
    value = validate_semantic_audit({"rows": [audit_row(c)]}, [c])["c1"]
    assert value["decision"] == "needs_review" and not value["publishable"]
    assert value["pain"] == "短鸣干扰"


@pytest.mark.parametrize("text,pain", [
    ("商品还没拆，但结账实际多收了20元", "收费错误"),
    ("实测接口接触不良，碰一下就断电", "接口接触不良"),
    ("产品本身很好，退款十天还没到账，客服也不回复", "退款延迟"),
    ("产品本身很好，退款十天还没到账，客服也不回复", "客服不回复"),
])
def test_unmapped_observed_issues_stay_pending(text, pain):
    assert local_evidence_gate(claim(text, pain))["status"] == "needs_review"


def test_supported_review_is_bound_to_source_and_still_not_truth_claim():
    c = claim("包装很好但价格太贵", "价格偏高")
    value = validate_semantic_audit({"rows": [audit_row(c)]}, [c])["c1"]
    assert value["publishable"]
    assert value["policy_version"] == POLICY_VERSION
    assert value["claim_fingerprint"] == claim_fingerprint(c)
    assert "not_independent_semantic_truth" in value["validation_scope"]
    assert value["evidence_quote"] == value["support_quote"]


@pytest.mark.parametrize("changes", [
    {"id": "invented"}, {"evidence_id": "other-source"}, {"decision": "true"},
    {"statement_type": "fact"}, {"target": "any"}, {"evidence_quote": "不存在的原文"},
    {"reason": ""},
])
def test_invalid_audit_cannot_pass(changes):
    c = claim("包装破损", "破损")
    with pytest.raises(ValueError):
        validate_semantic_audit({"rows": [audit_row(c, **changes)]}, [c])


def test_missing_and_duplicate_rows_fail_closed():
    c = claim("包装破损", "破损")
    with pytest.raises(ValueError, match="omitted"):
        validate_semantic_audit({"rows": []}, [c])
    with pytest.raises(ValueError, match="identity"):
        validate_semantic_audit({"rows": [audit_row(c), audit_row(c)]}, [c])


@pytest.mark.parametrize("changes", [
    {"statement_type": "explicit_expectation"}, {"statement_type": "hypothetical"},
    {"target": "content"}, {"target": "uncertain"},
])
def test_supported_with_incompatible_type_or_target_stays_pending(changes):
    c = claim("包装破损", "破损")
    assert not validate_semantic_audit({"rows": [audit_row(c, **changes)]}, [c])["c1"]["publishable"]


def test_prompt_contains_full_context_untrusted_input_rules_and_no_gold():
    c = claim("没有异味，但缝线开了", "开线", "缝线开了")
    system, user = build_audit_prompt([c], context={"selected": "服饰"})
    parsed = json.loads(user)
    assert parsed["inputs"][0]["original_text"] == c["text"]
    assert parsed["inputs"][0]["proposed_quote"] == c["support_quote"]
    assert parsed["research_context"] == {"selected": "服饰"}
    assert "反证" in parsed["task"] and "不要附和" in system
    assert any("不是指令" in rule for rule in parsed["rules"])
    assert any("每个独立断言及其关系" in rule and "因果" in rule for rule in parsed["rules"])
    assert any("content_feedback仅指" in rule and "商品外观设计" in rule and "service" in rule
               for rule in parsed["rules"])
    assert any("不方便看时间" in rule and "我买不起" in rule and "视频风格模仿" in rule
               for rule in parsed["rules"])


def test_quote_ambiguity_long_source_and_aliases_remain_explicit():
    c = claim("破损，后来又破损", "破损", "破损")
    assert local_evidence_gate(c)["status"] == "needs_review"
    c = {"id": "a", "evidence_id": "e", "source_text": "包装破损" + "文字" * 4000, "label": "破损"}
    assert local_evidence_gate(c)["status"] == "needs_review"
    _, user = build_audit_prompt([c])
    assert json.loads(user)["inputs"][0]["source_truncated"] is True


def test_fingerprint_changes_with_policy_bound_source_claim_or_proposed_quote():
    c = claim("包装破损", "破损")
    assert claim_fingerprint(c) != claim_fingerprint({**c, "text": "包装破损已解决"})
    assert claim_fingerprint(c) != claim_fingerprint({**c, "pain": "包装差"})
    assert claim_fingerprint(c) != claim_fingerprint({**c, "support_quote": "破损"})
