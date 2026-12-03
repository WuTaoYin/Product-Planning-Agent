"""Cross-module contracts for explicitly marked simulation comments."""
from mvp.pipeline.evidence_analysis import analyze_wave1
from mvp.pipeline.expectations import summarize
from mvp.pipeline.industrial import build_industrial_analysis


def _comment(**changes):
    return {
        "id": "SYN-C-1",
        "evidence_id": "comment:SYN-C-1",
        "platform": "synthetic_fixture",
        "source_url": "synthetic://taogou-yarn-keychain/comments/1",
        "synthetic": True,
        "category": "yarn",
        "keep": True,
        "text": "wish: stronger clip",
        "original_text": "wish: stronger clip",
        "context_relevance": "direct",
        "analysis_method": "llm_semantic_cleaning",
        "product_id": "SYN-P-1",
        "consumer_expectations": [{"dimension": "质量耐用", "kind": "explicit",
                                   "evidence_quote": "stronger clip", "desired_outcome": "stronger clip"}],
        **changes,
    }


def test_synthetic_feedback_passes_expectation_gate_only_when_cleaned_and_marked():
    row = _comment()
    result = summarize([row, _comment(analysis_method="rule_based_backtest"),
                        _comment(source_url="https://example.test/comment/1"), _comment(synthetic=False)])
    assert result["summary"]["retained_social_comment_count"] == 1
    assert result["rows"][0]["synthetic"] is True
    assert result["rows"][0]["source_url"] == row["source_url"]


def test_industrial_quotes_keep_synthetic_provenance_and_selected_scope():
    row = _comment()
    not_selected = _comment(category="other", evidence_id="other")
    wrong_source = _comment(source_url="https://example.test/comment/1", evidence_id="unmarked")
    cleaning = {"rows": [row, not_selected, wrong_source]}
    result = build_industrial_analysis({}, {"comments": cleaning["rows"]}, cleaning,
                                       selected=row["category"], use_llm=False)
    assert result["summary"]["eligible_social_comment_count"] == 1
    assert result["rows"][0]["evidence_quotes"] == [{
        "evidence_id": row["evidence_id"], "quote": "stronger clip", "source_url": row["source_url"],
        "platform": row["platform"], "synthetic": True,
    }]
    assert result["rows"][0]["verification_status"] == "not_tested"


def test_wave_one_counts_simulated_feedback_without_treating_it_as_real():
    row = _comment()
    result = analyze_wave1({"comments": [row]}, {"category": "creative", "categories": [row["category"]]})
    candidate = result["ranking"][0]
    assert candidate["social_evidence"]["reviewed_comment_count"] == 1
    assert candidate["social_evidence"]["status"] == "synthetic_backtest_feedback_not_market_evidence"
    assert candidate["source_status"]["social"] == "synthetic_backtest"
    assert candidate["hot_score"] is None
    assert result["usable_as_real_finding"] is False
