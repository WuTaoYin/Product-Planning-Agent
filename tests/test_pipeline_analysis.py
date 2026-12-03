"""Data-integrity and evidence-contract checks; these tests never use live APIs."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis, survey
from mvp.services import llm_client
from _feedback_audit_fixture import audit_response


def product(key, category, price=None, sales=None, platform="jd", **extra):
    return {"id": key, "evidence_id": "p:" + key, "name": category + key, "category": category,
            "price": price, "sales": sales, "platform": platform, **extra}


def comment(key, text, category="帆布包", **extra):
    return {"id": key, "evidence_id": "c:" + key, "text": text, "category": category,
            "product_id": "one", "platform": "jd", **extra}


def test_actual_survey_407_uses_known_age_not_guessed_occupation():
    path = Path(__file__).resolve().parents[1] / "调研资料" / "407份.xlsx"
    if not path.exists():
        pytest.skip("User questionnaire is not distributed with source")
    result = survey.load_survey(path, "文创")
    assert result["sample_size"] == 407
    ages = {row["code"]: row for row in result["age_distribution"]}
    assert ages["2"]["count"] == 226
    assert ages["2"]["label"] == "19–25岁"
    assert ages["1"]["count"] == 123
    assert all(not row["mapped"] for row in result["occupation_distribution"])
    assert all(row["occupation"] is None for row in result["rows"])
    assert {row["code"]: row["count"] for row in result["premium_distribution"]} == {"1": 118, "2": 144, "3": 43, "4": 8, "5": 5, "6": 2, "7": 87}
    assert all("IP" not in row and "F" not in row for row in result["rows"])
    assert survey.load_survey(path, "文具")["status"] == "not_applicable"


def test_synthetic_questionnaire_reproducible_and_protected(tmp_path):
    first = survey.generate_synthetic_survey("文具", 120)
    assert first == survey.generate_synthetic_survey("文具", 120)
    assert first["sample_size"] == 120 and first["synthetic"] is True
    assert all(row["synthetic"] for row in first["rows"])
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="合成"):
        survey.load_survey(path, "文具")
    assert survey.load_survey(path, "文具", synthetic=True)["synthetic"]


def test_cleaning_preserves_short_pain_original_and_duplicate_audit():
    result = analysis.clean_comments([comment("1", "掉色"), comment("1", "掉色！"), comment("3", "..."),
                                      comment("4", "掉色", product_id="different")], use_llm=False)
    rows = result["rows"]
    assert rows[0]["keep"] and rows[0]["pain_points"] == ["掉色"]
    assert rows[0]["original_text"] == "掉色"
    assert not rows[1]["keep"] and rows[1]["duplicate_of"] == "1"
    assert rows[3]["keep"]
    assert result["summary"]["retained_count"] == 2
    assert result["summary"]["semantic_status"] == "not_requested_backtest"


def test_independent_identical_short_complaints_are_not_deleted():
    result = analysis.clean_comments([comment("1", "掉色"), comment("2", "掉色")], use_llm=False)
    assert all(row["keep"] for row in result["rows"])
    assert result["rows"][1]["text_repetition_flag"]
    assert result["rows"][1]["duplicate_of"] is None


def test_missing_semantic_ai_is_pending(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    result = analysis.clean_comments([comment("1", "掉色")])
    assert result["rows"][0]["analysis_method"] == "pending"
    assert result["rows"][0]["pain_points"] == []
    assert result["summary"]["semantic_pending_count"] == 1


def test_product_semantics_preserves_measurements_and_unapplied_category(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    reply = {"rows": [{"id": "p1", "evidence_id": "p:p1", "relevant": True, "reason": "相关产品",
                       "suggested_category": "帆布包", "attribute_consistency": "insufficient_evidence",
                       "attribute_notes": "缺少尺寸与材质", "confidence": .9, "price": 9999, "sales": 99999}]}
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: reply)
    original = product("p1", "包袋类", 29.9, None, source_url="https://example.test/product/1", sales_raw="unknown")
    result = analysis.clean_products([original], {"category": "文创", "categories": ["帆布包", "书签"]})
    row = result["rows"][0]
    assert result["semantic_status"] == "completed" and row["keep"]
    assert row["price"] == 29.9 and row["sales"] is None and row["sales_raw"] == "unknown"
    assert row["category"] == "包袋类" and row["category_corrected"] == "帆布包"
    assert row["original_category"] == "包袋类" and not row["category_correction_applied"]
    assert row["source_url"] == original["source_url"]


def test_product_semantics_rejects_invented_evidence_and_scope(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    reply = {"rows": [{"id": "p1", "evidence_id": "invented", "relevant": False, "reason": "排除",
                       "suggested_category": "书签", "attribute_consistency": "consistent", "attribute_notes": "无", "confidence": .8}]}
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: reply)
    brief = {"category": "文创", "categories": ["帆布包", "书签"], "selected": "帆布包"}
    first = analysis.clean_products([product("p1", "帆布包", 20, 3)], brief)
    assert first["semantic_status"] == "failed" and first["rows"][0]["keep"]
    reply["rows"][0]["evidence_id"] = "p:p1"
    second = analysis.clean_products([product("p1", "帆布包", 20, 3)], brief)
    assert second["semantic_status"] == "failed"  # cannot reclassify beyond confirmed selection
    reply["rows"][0]["suggested_category"] = None
    third = analysis.clean_products([product("p1", "帆布包", 20, 3)], brief)
    assert third["semantic_status"] == "completed" and not third["rows"][0]["keep"]


def test_product_semantics_missing_ai_is_pending_and_backtest_explicit(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: False)
    rows = [product("1", "帆布包", 20, 10)]
    pending = analysis.clean_products(rows, {"categories": ["帆布包"]})
    assert pending["semantic_status"] == "pending" and pending["summary"]["semantic_pending_count"] == 1
    baseline = analysis.clean_products(rows, {"categories": ["帆布包"]}, use_llm=False)
    assert baseline["semantic_status"] == "not_requested_backtest"
    assert baseline["rows"][0]["analysis_method"] == "rule_based_backtest"


def test_semantic_evidence_must_match_and_ai_cannot_overwrite_original(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    response = {"rows": [{"id": "1", "evidence_id": "invented", "keep": True, "reason": "真实投诉",
                          "themes": ["印花"], "pain_points": ["掉色"], "sentiment": "negative", "severity": 3, "confidence": .9}]}
    monkeypatch.setattr(llm_client, "chat_json", lambda system, prompt, **kwargs: audit_response(prompt) or response)
    invalid = analysis.clean_comments([comment("1", "掉色")])
    assert invalid["summary"]["semantic_pending_count"] == 1
    response["rows"][0].update(evidence_id="c:1", text="伪造改写")
    valid = analysis.clean_comments([comment("1", "掉色")])
    assert valid["summary"]["semantic_status"] == "completed"
    assert valid["rows"][0]["text"] == "掉色"
    assert valid["rows"][0]["pain_points"] == ["掉色"]


def test_wave1_platform_normalization_missingness_and_contributions():
    bundle = {"products": [product("1", "A", 10, 100, "jd", sales_window="30d"),
                            product("2", "B", 20, 10, "jd", sales_window="30d"),
                            product("3", "A", 11, 1000000, "taobao", sales_window="30d"),
                            product("4", "B", 21, 100000, "taobao", sales_window="30d")],
              "videos": [], "comments": [], "survey": {}}
    result = analysis.analyze_wave1(bundle, {"categories": ["A", "B", "C"]}, use_llm=False)
    assert result["signal_validation"]["predictive_backtest_completed"] is False
    assert result["signal_validation"]["empirical_weights"] is None
    rows = {row["category"]: row for row in result["ranking"]}
    assert rows["A"]["metrics"]["sales_signal"] == 100
    assert rows["B"]["metrics"]["sales_signal"] == 0
    assert rows["C"]["potential_score"] is None
    assert rows["C"]["metrics"]["sales_signal"] is None
    assert rows["A"]["hot_score"] is None  # .45 coverage: insufficient
    assert rows["A"]["potential_coverage"] == .5
    contributions = rows["A"]["contributions"]["potential"]
    assert sum(item["effective_weight"] for item in contributions.values()) == pytest.approx(1)
    assert sum(item["contribution"] or 0 for item in contributions.values()) == pytest.approx(rows["A"]["potential_score"])
    assert result["recommendation"]["category"] == "A"
    assert result["sensitivity"]["rank_ranges"]["A"]["best"] == 1


def test_distinct_sales_windows_are_separate_strata():
    bundle = {"products": [product("1", "A", 10, 100, "jd", sales_window="30d"),
                            product("2", "B", 20, 100000, "jd", sales_window="unspecified")]}
    result = analysis.analyze_wave1(bundle, {"categories": ["A", "B"]}, use_llm=False)
    assert all(row["metrics"]["sales_signal"] == 50 for row in result["ranking"])
    assert "jd|window=30d" in next(row for row in result["ranking"] if row["category"] == "A")["raw_metrics"]["sales_by_platform"]


def test_ai_cannot_choose_nonexistent_product(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    monkeypatch.setattr(llm_client, "chat_json", lambda *args, **kwargs: {"category": "invented", "rationale": "test", "evidence_ids": ["p:1"]})
    bundle = {"products": [product("1", "A", 10, 100), product("2", "B", 20, 10)]}
    result = analysis.analyze_wave1(bundle, {"categories": ["A", "B"]})
    assert result["recommendation"]["category"] == "A"
    assert result["recommendation"]["llm_status"] == "failed:ValueError"


def _candidate_bundle():
    return {"products": [product("1", "A", 10, 100), product("2", "B", 20, 10)]}


def _band_bundle():
    return {"products": [product(str(index), "帆布包", price, 100 - index * 10)
                         for index, price in enumerate([10, 20, 30, 40, 50, 60, 70, 80])]}


def _model_band_response(payload, band_id, rationale=None, comparison="equal"):
    score = payload["numeric_reference"][band_id]["metrics"]["score"]
    return {"band_id": band_id, "rationale": rationale or "综合得分不是最高，优先做容量痛点的低成本概念验证；回报待测。",
            "evidence_ids": payload["price_bands"][0]["evidence_ids"][:1],
            "numeric_claims": [{"object_id": band_id, "metric": "score", "value": round(score, 2), "comparison": comparison}],
            "concept": {"name": "容量优化帆布包", "value_proposition": "针对容量体验提出待验证方案", "features": ["容量结构调整"], "validation_plan": ["概念访谈"]}}


@pytest.mark.parametrize("comparison,value", [("equal", 66.67), ("highest", 66.6667), ("lowest", 66.6667), ("rank", 1)])
def test_numeric_gate_rejects_value_extreme_and_rank_contradictions(comparison, value):
    reference = {"price-1": {"group": "bands", "metrics": {"score": 66.6667}},
                 "price-2": {"group": "bands", "metrics": {"score": 73.3333}},
                 "price-3": {"group": "bands", "metrics": {"score": 20}}}
    claim = {"object_id": "price-1", "metric": "score", "value": value, "comparison": comparison}
    if comparison == "equal":
        # Faithful rounding passes; a different measured value must fail.
        assert analysis._validate_numeric_claims({"numeric_claims": [claim]}, reference, "price-1", "score")
        claim["value"] = 73.33
    with pytest.raises(analysis.NumericConsistencyError):
        analysis._validate_numeric_claims({"numeric_claims": [claim]}, reference, "price-1", "score")


def test_numeric_gate_ties_have_equal_extreme_and_competition_rank():
    reference = {"A": {"group": "candidates", "metrics": {"potential_score": 80}},
                 "B": {"group": "candidates", "metrics": {"potential_score": 80}},
                 "C": {"group": "candidates", "metrics": {"potential_score": 30}}}
    checked = analysis._validate_numeric_claims({"numeric_claims": [
        {"object_id": "B", "metric": "potential_score", "value": 80, "comparison": "highest"},
        {"object_id": "B", "metric": "potential_score", "value": 1, "comparison": "rank"},
        {"object_id": "C", "metric": "potential_score", "value": 3, "comparison": "rank"}]}, reference, "B", "potential_score")
    assert checked["numeric_validation"]["status"] == "passed"


def test_existing_rank_is_not_ranked_again_and_score_is_not_a_rank():
    reference = {"A": {"group": "candidates", "metrics": {"potential_score": 80, "hot_score": 79.5918, "rank": 1}},
                 "B": {"group": "candidates", "metrics": {"potential_score": 70, "hot_score": 90, "rank": 2}}}
    valid = {"numeric_claims": [{"object_id": "A", "metric": "potential_score", "value": 80, "comparison": "equal"},
                               {"object_id": "A", "metric": "rank", "value": 1, "comparison": "rank"}]}
    assert analysis._validate_numeric_claims(valid, reference, "A", "potential_score")["numeric_validation"]["status"] == "passed"
    valid["numeric_claims"][1] = {"object_id": "A", "metric": "hot_score", "value": 79.5918, "comparison": "rank"}
    with pytest.raises(analysis.NumericConsistencyError, match="actual rank 2") as failure:
        analysis._validate_numeric_claims(valid, reference, "A", "potential_score")
    assert '"comparison": "equal"' in str(failure.value) and '"value": 2' in str(failure.value)


def test_reference_publishes_exact_valid_claims_and_tied_ranking_matches_display():
    bundle = {"products": [product("1", "A", 10, 100), product("2", "B", 20, 100)]}
    result = analysis.analyze_wave1(bundle, {"categories": ["A", "B"]}, use_llm=False)
    assert [row["rank"] for row in result["ranking"]] == [1, 1]
    reference = analysis._numeric_reference(result["ranking"], "category", "candidates")
    options = analysis._annotate_numeric_reference(reference, "potential_score")
    assert len(options) == 2 and all(claim["comparison"] == "equal" for claim in options)
    assert all(row["expected_ranks"]["potential_score"] == 1 for row in reference.values())
    for object_id, item in reference.items():
        primary = next(claim for claim in options if claim["object_id"] == object_id)
        for claim in item["valid_claim_examples"]:
            assert analysis._validate_numeric_claims({"numeric_claims": [primary, claim]}, reference, object_id, "potential_score")
    assert all(ranges["best"] == ranges["worst"] == 1 for ranges in result["sensitivity"]["rank_ranges"].values())


def test_missing_score_cannot_be_fabricated_in_free_prose():
    reference = {"price-1": {"group": "bands", "metrics": {"product_count": 3}}}
    with pytest.raises(analysis.NumericConsistencyError, match="Unavailable metric"):
        analysis._validate_numeric_claims({"rationale": "price-1综合得分最高66.67。", "numeric_claims": []}, reference, "price-1", "score")


def test_wave1_false_first_place_rationale_rejected_even_with_correct_structured_value(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    calls = []
    def response(system, user, **kwargs):
        payload = json.loads(user)
        calls.append(payload)
        score = payload["numeric_reference"]["B"]["metrics"]["potential_score"]
        return {"category": "B", "rationale": "B潜力排名第一，适合优先开发。", "evidence_ids": ["p:2"],
                "numeric_claims": [{"object_id": "B", "metric": "potential_score", "value": score, "comparison": "equal"}]}
    monkeypatch.setattr(llm_client, "chat_json", response)
    result = analysis.analyze_wave1(_candidate_bundle(), {"categories": ["A", "B"]})
    assert result["recommendation"]["llm_status"] == "failed:NumericConsistencyError"
    assert len(calls) == 2 and "correction_required" in calls[1]
    audit = result["recommendation"]["llm_validation_audit"]
    assert all(item["status"] == "rejected" for item in audit)
    assert "actual rank 2" in audit[0]["reason"]
    assert result["recommendation"]["method"] == "weighted_screening"  # rejected prose never accepted


def test_wave1_nonhighest_choice_with_actual_coverage_logic_passes(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    def response(system, user, **kwargs):
        payload = json.loads(user)
        score = payload["numeric_reference"]["B"]["metrics"]["potential_score"]
        return {"category": "B", "rationale": f"B潜力得分为{score}，并非潜力排名第一；作为差异化假设先做访谈验证。",
                "evidence_ids": ["p:2"], "numeric_claims": [{"object_id": "B", "metric": "potential_score", "value": score, "comparison": "equal"}]}
    monkeypatch.setattr(llm_client, "chat_json", response)
    result = analysis.analyze_wave1(_candidate_bundle(), {"categories": ["A", "B"]})
    assert result["recommendation"]["category"] == "B"
    assert result["recommendation"]["llm_status"] == "completed"
    assert result["recommendation"]["numeric_validation"]["prose_assertions_checked"]


def test_wave2_false_highest_rationale_blocked_and_original_scores_preserved(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    baseline = analysis.analyze_wave2(_band_bundle(), {}, "帆布包", use_llm=False)
    attempts = []
    def response(system, user, **kwargs):
        payload = json.loads(user)
        band_id = min(payload["price_bands"], key=lambda row: row["score"])["id"]
        attempts.append(payload)
        return _model_band_response(payload, band_id, f"{band_id}综合得分最高，优先开发。")
    monkeypatch.setattr(llm_client, "chat_json", response)
    result = analysis.analyze_wave2(_band_bundle(), {}, "帆布包")
    assert result["concept"]["llm_status"] == "failed:NumericConsistencyError"
    assert len(attempts) == 2
    assert "highest mismatch" in attempts[1]["correction_required"]["validation_error"]
    assert result["price_bands"] == baseline["price_bands"]
    assert result["recommended_band"]["method"] == "sample_price_screening"
    assert result["recommended_band"]["llm_status"].startswith("failed")


def test_wave2_one_repair_can_select_nonhighest_with_honest_rationale(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    calls = []
    def response(system, user, **kwargs):
        payload = json.loads(user)
        band_id = min(payload["price_bands"], key=lambda row: row["score"])["id"]
        calls.append(payload)
        rationale = f"{band_id}综合得分最高。" if len(calls) == 1 else "综合得分不是最高，作为容量痛点的概念验证假设；价格与回报仍需验证。"
        return _model_band_response(payload, band_id, rationale)
    monkeypatch.setattr(llm_client, "chat_json", response)
    result = analysis.analyze_wave2(_band_bundle(), {}, "帆布包")
    assert len(calls) == 2 and result["concept"]["llm_status"] == "completed"
    assert result["recommended_band"]["score"] < max(row["score"] for row in result["price_bands"])
    assert [attempt["status"] for attempt in result["concept"]["llm_validation_audit"]] == ["rejected", "accepted"]
    assert result["recommended_band"]["numeric_validation"]["status"] == "passed"


def test_wave2_correct_claims_cannot_hide_wrong_free_prose_score(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    def response(system, user, **kwargs):
        payload = json.loads(user)
        band_id = payload["price_bands"][0]["id"]
        return _model_band_response(payload, band_id, f"{band_id}综合得分为999.99，因此先验证。")
    monkeypatch.setattr(llm_client, "chat_json", response)
    result = analysis.analyze_wave2(_band_bundle(), {}, "帆布包")
    assert result["concept"]["llm_status"] == "failed:NumericConsistencyError"
    assert "Value mismatch" in result["concept"]["llm_validation_audit"][0]["reason"]


def test_prose_comparison_object_after_metric_is_not_its_subject():
    reference = {"price-1": {"group": "price_bands", "metrics": {"sales_signal": 100, "score": 80}},
                 "price-2": {"group": "price_bands", "metrics": {"sales_signal": 66.6667, "score": 60}}}
    checked = analysis._check_numeric_prose("该区间销量信号66.6667低于price-1的100.0", reference, "price-2", "score")
    assert checked == [{"object_id": "price-2", "metric": "sales_signal", "value": 66.6667, "comparison": "equal", "source": "rationale"}]
    specific = analysis._check_numeric_prose("该区间销量信号得分66.6667", reference, "price-2", "score")
    assert [item["metric"] for item in specific] == ["sales_signal"]
    # An explicit, wrong score-superlative for another band is still blocked.
    with pytest.raises(analysis.NumericConsistencyError, match="highest mismatch"):
        analysis._check_numeric_prose("price-2综合得分最高", reference, "price-1", "score")


def test_pain_display_alias_never_inherits_selected_band_score():
    reference = {"price-3": {"group": "price_bands", "metrics": {"score": 73.3333}},
                 "pain:耐用性": {"group": "pains", "metrics": {"score": 50.625}},
                 "pain:掉色": {"group": "pains", "metrics": {"score": 50.625}}}
    checked = analysis._check_numeric_prose("评论痛点中耐用性与掉色并列最高，掉色score50.625", reference, "price-3", "score")
    assert checked[-1]["object_id"] == "pain:掉色" and checked[-1]["value"] == 50.625
    ambiguous = analysis._check_numeric_prose("评论痛点中另一种未映射问题score50.625", reference, "price-3", "score")
    assert ambiguous == []  # don't manufacture a subject for ambiguous prose
    fragmented = analysis._check_numeric_prose("评论痛点中，耐用性与掉色并列第1（各5条，占16条评论的31.25%，得分50.625）。", reference, "price-3", "score")
    assert fragmented[-1]["object_id"] == "pain:掉色" and fragmented[-1]["value"] == 50.625


def test_observed_pains_do_not_receive_unvalidated_composite_ranks():
    rows = analysis.clean_comments([comment("1", "掉色", synthetic=True), comment("2", "开裂", synthetic=True)], use_llm=False)["rows"]
    for row in rows:
        row["context_relevance"] = "direct"
    result = analysis.analyze_wave2({"products": [product("1", "帆布包", 10, 30)], "comments": rows}, {}, "帆布包", use_llm=False)
    assert len(result["pain_ranking"]) == 2
    assert all(pain["rank"] is None and pain["score"] is None for pain in result["pain_ranking"])
    assert result["pain_scoring_status"] == "not_scored_unvalidated_weights"


@pytest.mark.parametrize("cleaner,batch_size", [("products", 16), ("comments", 24)])
def test_cleaner_checkpoint_interrupts_before_next_model_batch(monkeypatch, cleaner, batch_size):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    calls, checkpoints = [], []
    class StopRequested(Exception):
        pass
    def checkpoint():
        checkpoints.append(True)
        if len(checkpoints) > 1:
            raise StopRequested("cancelled")
    def response(system, user, **kwargs):
        payload = json.loads(user)
        calls.append(payload)
        if cleaner == "products":
            return {"rows": [{"id": row["id"], "evidence_id": row["evidence_id"], "relevant": True, "reason": "相关",
                "suggested_category": "帆布包", "attribute_consistency": "insufficient_evidence", "attribute_notes": "缺规格", "confidence": .9} for row in payload["inputs"]]}
        return {"rows": [{"id": row["id"], "evidence_id": row["evidence_id"], "keep": True, "reason": "反馈", "themes": [],
                          "pain_points": [], "sentiment": "neutral", "confidence": .9, "severity": 1} for row in payload["inputs"]]}
    monkeypatch.setattr(llm_client, "chat_json", response)
    with pytest.raises(StopRequested):
        if cleaner == "products":
            analysis.clean_products([product(str(i), "帆布包", 20, 10) for i in range(batch_size + 1)],
                                    {"categories": ["帆布包"]}, checkpoint=checkpoint)
        else:
            analysis.clean_comments([comment(str(i), f"独立反馈{i}") for i in range(batch_size + 1)], checkpoint=checkpoint)
    assert len(calls) == 1 and len(checkpoints) == 2


def test_wave2_price_is_observed_group_level_and_preserves_evidence():
    cleaned = analysis.clean_comments([comment("1", "掉色", synthetic=True), comment("2", "容量太小", synthetic=True)], use_llm=False)
    for row in cleaned["rows"]:
        row["context_relevance"] = "direct"
    bundle = {"products": [product(str(i), "帆布包", price, 100 - i) for i, price in enumerate([10, 10, 20, 30, 50])],
              "comments": cleaned["rows"], "survey": survey.generate_synthetic_survey("文创", 12)}
    result = analysis.analyze_wave2(bundle, {"category": "文创"}, "帆布包", use_llm=False)
    assert result["pain_ranking"][0]["evidence_ids"]
    assert sum(band["product_count"] for band in result["price_bands"]) == 5
    assert result["price_statistics"]["median"] == 20
    assert result["concept"]["roi"] is None
    assert result["target_audience"]["primary_observed_age"]["label"] in survey.AGE_CODES.values()
    assert "age_price_transactions" not in result
    assert result["synthetic"] and result["mixed_synthetic_inputs"]
    assert not result["usable_as_real_finding"]


def test_equal_observed_prices_form_one_band():
    bundle = {"products": [product("1", "帆布包", 10, 20), product("2", "帆布包", 10, None)]}
    result = analysis.analyze_wave2(bundle, {}, "帆布包", use_llm=False)
    assert len(result["price_bands"]) == 1
    assert result["price_bands"][0]["product_count"] == 2


def test_price_equal_width_retains_skew_and_outlier_without_equalizing_counts():
    prices = [1] * 20 + list(range(10, 30)) + [1000]
    products = [product(str(i), "帆布包", price, 10) for i, price in enumerate(prices)]
    bands, stats = analysis._price_bands(products, analysis._config()["price"])
    metadata = stats["binning"]
    assert metadata["method"] == "freedman_diaconis_equal_width" and metadata["all_prices_retained"]
    assert len(bands) <= metadata["max_bins"] == 12
    assert max(row["product_count"] for row in bands) == 40  # actual skew remains visible
    assert bands[-1]["product_count"] == 1
    assert sum(row["product_count"] for row in bands) == len(prices)
    assert {evidence for row in bands for evidence in row["evidence_ids"]} == {row["evidence_id"] for row in products}
    assert stats["min"] == 1 and stats["max"] == 1000
    assert all(row["boundary_high_raw"] - row["boundary_low_raw"] == pytest.approx(metadata["effective_width"]) for row in bands)
    assert all(row["sample_density_per_yuan"] == pytest.approx(row["product_count"] / row["width"]) for row in bands)


@pytest.mark.parametrize("prices,reason", [([10, 10, 20, 30, 50], "small_sample"), ([10] * 49 + [1000], "zero_iqr")])
def test_price_binning_sturges_fallback_is_explicit(prices, reason):
    bands, stats = analysis._price_bands([product(str(i), "A", price, 1) for i, price in enumerate(prices)], {"sales_signal": 1})
    assert stats["binning"]["method"] == "sturges_equal_width" and stats["binning"]["reason"] == reason
    assert sum(row["product_count"] for row in bands) == len(prices)
    assert all(row["width"] == stats["binning"]["effective_width"] for row in bands)


def test_price_boundary_assignment_uses_currency_decimals_once():
    prices = [.10, .125, .15]
    products = [product(str(i), "A", price, 10) for i, price in enumerate(prices)]
    bands, stats = analysis._price_bands(products, {"sales_signal": 1})
    assert sum(row["product_count"] for row in bands) == 3
    assert len([evidence for row in bands for evidence in row["evidence_ids"]]) == 3
    for observed in products:
        owners = [row for row in bands if observed["evidence_id"] in row["evidence_ids"]]
        assert len(owners) == 1
        owner = owners[0]
        assert owner["boundary_low_raw"] <= observed["price"] <= owner["boundary_high_raw"]
    assert stats["max"] == .15 and bands[-1]["upper_inclusive"]


def test_price_density_never_rewards_fewer_samples_and_missing_sales_remains_null():
    products = [product(str(i), "A", 10, 7) for i in range(10)] + [product("last", "A", 100, 7)]
    bands, stats = analysis._price_bands(products, analysis._config()["price"])
    observed = [row for row in bands if row["product_count"]]
    assert len({row["product_count"] for row in observed}) > 1
    assert len({row["score"] for row in observed}) == 1  # equal sales signal regardless of density
    assert all(set(row["metrics"]) == {"sales_signal"} and set(row["contributions"]) == {"sales_signal"} for row in bands)
    no_sales = [{**row, "sales": None} for row in products]
    missing, _ = analysis._price_bands(no_sales, analysis._config()["price"])
    assert all(row["score"] is None and row["metrics"]["sales_signal"] is None for row in missing)
    assert all(not row["eligible_for_recommendation"] for row in missing if not row["product_count"])


def test_price_binning_excludes_only_missing_nonpositive_without_mutating_inputs():
    products = [product("a", "A", 10, None), product("b", "A", 0, None), product("c", "A", None, None), product("d", "A", -1, None)]
    original = json.dumps(products, sort_keys=True)
    bands, stats = analysis._price_bands(products, analysis._config()["price"])
    assert stats["n"] == 1 and stats["excluded_nonpositive_or_missing_count"] == 3
    assert sum(row["product_count"] for row in bands) == 1 and stats["binning"]["method"] == "constant_price_single_bin"
    assert json.dumps(products, sort_keys=True) == original


def test_model_cannot_recommend_unobserved_equal_width_empty_bin(monkeypatch):
    monkeypatch.setattr(llm_client, "check_configured", lambda: True)
    bundle = {"products": [product(f"a{i}", "帆布包", 1, 10) for i in range(10)] + [product("b", "帆布包", 100, 20)]}
    def response(system, user, **kwargs):
        payload = json.loads(user)
        empty = next(row for row in payload["price_bands"] if not row["product_count"])
        return {"band_id": empty["id"], "rationale": "待验证价格假设", "evidence_ids": ["p:a0"], "numeric_claims": [],
                "concept": {"name": "产品", "value_proposition": "待测", "features": [], "validation_plan": []}}
    monkeypatch.setattr(llm_client, "chat_json", response)
    result = analysis.analyze_wave2(bundle, {}, "帆布包")
    assert result["concept"]["llm_status"] == "failed:ValueError"
    assert result["recommended_band"]["product_count"] > 0


def test_explicit_deepseek_overrides_sdk_and_legacy_model(monkeypatch):
    monkeypatch.setattr(llm_client, "sdk_available", lambda: True)
    monkeypatch.setenv("MVP_LLM_API_KEY", "test-private-key")
    monkeypatch.setenv("MVP_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.delenv("MVP_LLM_MODEL", raising=False)
    config = llm_client.get_llm_config()
    assert config["provider"] == "deepseek"
    assert config["model"] == "deepseek-chat"


def test_pytest_does_not_read_live_local_secret(tmp_path, monkeypatch):
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local" / "deepseek.json").write_text('{"api_key":"must-not-be-used"}', encoding="utf-8")
    monkeypatch.setattr(llm_client, "_SDK_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("MVP_LLM_ALLOW_LOCAL_TEST_CONFIG", raising=False)
    monkeypatch.delenv("PIPELINE_ALLOW_LOCAL_CONFIG", raising=False)
    assert llm_client._private_config() == {}


def test_http_client_uses_json_and_hides_provider_response(monkeypatch):
    import httpx
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": True, "provider": "deepseek", "model": "deepseek-chat",
                       "api_key": "private", "base_url": "https://api.deepseek.com", "temperature": .1, "timeout": 1, "max_retries": 0})
    def successful(url, **kwargs):
        assert url == "https://api.deepseek.com/chat/completions"
        assert kwargs["json"]["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]})
    monkeypatch.setattr(httpx, "post", successful)
    assert llm_client.chat_json("system", "input") == {"ok": True}
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: httpx.Response(401, text="private-key-in-provider-body"))
    with pytest.raises(RuntimeError, match="HTTP 401") as error:
        llm_client.chat_json("system", "input")
    assert "private" not in str(error.value)
