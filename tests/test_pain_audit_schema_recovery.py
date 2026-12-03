"""Per-claim schema recovery preserves the semantic contract and call bounds."""
import copy
import json

import pytest

from mvp.pipeline import analysis
from mvp.services import llm_client


def source():
    row = {"id": "one", "evidence_id": "c:one", "text": "实物凤冠看到了，好粗糙啊木头的"}
    decisions = {"one": {"pain_points": ["做工粗糙", "木质材质"], "keep": True}}
    return decisions, {"one": row}


def audit_row(claim):
    return {"id": claim["id"], "evidence_id": claim["evidence_id"],
        "decision": "not_supported" if claim["proposed_pain"] == "木质材质" else "supported",
        "statement_type": "uncertain" if claim["proposed_pain"] == "木质材质" else "observed_problem",
        "target": "product", "evidence_quote": claim["original_text"], "reason": "逐属性核对原文"}


def test_two_claim_schema_failure_splits_until_valid_single_claims(monkeypatch):
    calls = []
    def model(_system, prompt, **_kwargs):
        claims = json.loads(prompt)["inputs"]
        calls.append([c["id"] for c in claims])
        return {"rows": [] if len(claims) > 1 else [audit_row(claims[0])]}
    monkeypatch.setattr(llm_client, "chat_json", model)
    decisions, expected = source()
    reviewed, audit = analysis._review_pain_points(decisions, expected)
    assert [len(c) for c in calls] == [2, 1, 1]
    assert len(audit["rows"]) == 2
    assert reviewed["one"]["pain_points_proposed"] == ["做工粗糙", "木质材质"]
    assert audit["rows"][1]["decision"] == "not_supported"
    assert all(r["evidence_quote"] == expected["one"]["text"] for r in audit["rows"])


def test_valid_claim_is_retained_while_only_malformed_claim_retries(monkeypatch):
    calls = []
    def model(_system, prompt, **_kwargs):
        claims = json.loads(prompt)["inputs"]
        calls.append([c["proposed_pain"] for c in claims])
        rows = [audit_row(claim) for claim in claims]
        if len(claims) > 1:
            rows[1]["evidence_quote"] = ""
        return {"rows": rows}
    monkeypatch.setattr(llm_client, "chat_json", model)
    decisions, expected = source()
    _, audit = analysis._review_pain_points(decisions, expected)
    assert calls == [["做工粗糙", "木质材质"], ["木质材质"]]
    assert len(audit["rows"]) == 2


def test_single_claim_failure_is_retried_only_once_and_never_published(monkeypatch):
    calls = []
    def model(_system, prompt, **_kwargs):
        calls.append(prompt)
        claims = json.loads(prompt)["inputs"]
        row = audit_row(claims[0])
        row["evidence_quote"] = "不属于该评论的引文"
        return {"rows": [row]}
    monkeypatch.setattr(llm_client, "chat_json", model)
    decisions, expected = source()
    decisions["one"]["pain_points"] = ["做工粗糙"]
    with pytest.raises(ValueError, match="source quote mismatch") as error:
        analysis._review_pain_points(decisions, expected)
    assert len(calls) == 2
    assert analysis._validation_code(error.value) == "pain_audit_source_quote_invalid"


def test_transport_failure_is_not_split_or_retried(monkeypatch):
    calls = []
    def model(*_args, **_kwargs):
        calls.append(1)
        raise RuntimeError("provider failed")
    monkeypatch.setattr(llm_client, "chat_json", model)
    decisions, expected = source()
    with pytest.raises(RuntimeError):
        analysis._review_pain_points(decisions, expected)
    assert len(calls) == 1


def test_source_bound_cached_audit_is_revalidated_without_model_call(monkeypatch):
    decisions, expected = source()
    def model(_system, prompt, **_kwargs):
        return {"rows": [audit_row(claim) for claim in json.loads(prompt)["inputs"]]}
    monkeypatch.setattr(llm_client, "chat_json", model)
    reviewed, audit = analysis._review_pain_points(decisions, expected)
    before = copy.deepcopy(audit)
    monkeypatch.setattr(llm_client, "chat_json", lambda *_a, **_kw: pytest.fail("cached audit must not call model"))
    cached, restored = analysis._review_pain_points(decisions, expected, cached_audit=audit)
    assert cached == reviewed and restored == audit and audit == before


@pytest.mark.parametrize("message,code", [
    ("Semantic audit omitted inputs", "pain_audit_rows_missing"),
    ("Semantic audit invalid decision or classification", "pain_audit_classification_invalid"),
    ("Semantic audit requires bounded reason", "pain_audit_reason_invalid"),
    ("unrecognized provider content with secrets", "schema_or_transport_error"),
])
def test_semantic_diagnostics_expose_only_allowlisted_codes(message, code):
    assert analysis._validation_code(ValueError(message)) == code
