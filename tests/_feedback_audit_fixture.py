"""Synthetic audit fixtures, never evidence of live model or market accuracy."""
import json

from mvp.pipeline.analysis import PAIN_SEMANTIC_POLICY, _pain_claims, _canonical_pain
from mvp.services.feedback_semantics import validate_semantic_audit


def audit_response(prompt):
    request = json.loads(prompt)
    if request.get("policy_version") != PAIN_SEMANTIC_POLICY:
        return None
    return {"rows": [{"id": row["id"], "evidence_id": row["evidence_id"],
        "decision": "supported" if len(row["original_text"]) >= 2 else "not_supported", "statement_type": "observed_problem", "target": "product",
        "evidence_quote": row["original_text"], "reason": "合成测试中声明的观察问题，由本地语境防护继续核验"}
        for row in request["inputs"]]}


def reviewed_row(row):
    """Supply an explicit offline audit contract to a synthetic new analysis input."""
    row = dict(row)
    key = str(row["id"])
    proposed = list(row.get("pain_points", []))
    claims = _pain_claims({key: {"pain_points": proposed}}, {key: row})
    raw = {"rows": [{"id": c["id"], "evidence_id": c["evidence_id"], "decision": "supported",
        "statement_type": "observed_problem", "target": "product", "evidence_quote": c["text"],
        "reason": "合成离线复核fixture，用于验证证据计数而非评估模型"} for c in claims]}
    reviews = list(validate_semantic_audit(raw, claims).values())
    row.update(pain_points_proposed=proposed, pain_points_raw=proposed,
        pain_claim_audit=reviews, pain_semantic_policy=PAIN_SEMANTIC_POLICY,
        pain_points=list(dict.fromkeys(_canonical_pain(r["pain"]) for r in reviews if r["publishable"])),
        pain_semantic_status="needs_review" if any(r["decision"] == "needs_review" for r in reviews) else "completed")
    return row
