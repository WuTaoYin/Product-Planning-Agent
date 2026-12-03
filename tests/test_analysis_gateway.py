"""Analysis-provider contracts without changing or exercising scoring rules."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp.pipeline import analysis_gateway as gateway


def test_snapshot_is_deterministic_and_changes_with_evidence():
    bundle = {"products": [{"evidence_id": "p:1", "sales": None}]}
    first = gateway.input_snapshot(bundle, {"categories": ["书签"]}, 1)
    assert first == gateway.input_snapshot(copy.deepcopy(bundle), {"categories": ["书签"]}, 1)
    bundle["products"][0]["sales"] = 10
    assert first["input_snapshot_id"] != gateway.input_snapshot(bundle, {"categories": ["书签"]}, 1)["input_snapshot_id"]


@pytest.mark.parametrize("corrupt", ["snapshot", "candidate", "evidence", "type"])
def test_external_results_reject_wrong_snapshot_or_fabricated_reference(tmp_path, corrupt):
    snapshot = gateway.input_snapshot({"products": [{"evidence_id": "p:1"}]}, {"categories": ["书签"]}, 1)
    value = {"status": "completed", "provider_version": "test", "input_snapshot_id": snapshot["input_snapshot_id"],
             "evidence_refs": ["p:1"], "result_payload": {"ranking": [{"category": "书签", "potential_score": 10}]}}
    if corrupt == "snapshot": value["input_snapshot_id"] = "old"
    if corrupt == "candidate": value["result_payload"]["ranking"][0]["category"] = "不存在"
    if corrupt == "evidence": value["evidence_refs"] = ["fabricated"]
    if corrupt == "type": value["result_payload"]["ranking"][0]["potential_score"] = True
    path = tmp_path / "result.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError): gateway.analyze("external", snapshot, external_path=path)


def test_absent_external_provider_is_not_a_source_failure():
    with pytest.raises(gateway.ProviderNotReady):
        gateway.analyze("external", gateway.input_snapshot({}, {}, 1))
