import copy
import hashlib
import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mvp.pipeline import api, run_reference_voc


def sha(value):
    return hashlib.sha256(value).hexdigest()


@pytest.fixture
def reference(tmp_path, monkeypatch):
    rid = str(uuid.uuid4())
    root = tmp_path / rid
    (root / "history").mkdir(parents=True)
    (root / "artifacts").mkdir()
    parent = {"id": "p1", "evidence_id": "parent:e1", "platform": "douyin", "title": "文物冰箱贴"}
    comments = [
        {"id": "one", "evidence_id": "e1", "platform": "douyin", "product_id": "p1", "text": "  多少钱？\n在哪里买？  ",
         "original_text": "  多少钱？\n在哪里买？  ", "source_url": "https://example.test/one", "published_at": "昨天"},
        {"id": "two", "evidence_id": "e2", "platform": "douyin", "product_id": "p1", "text": "这个好看，想买", "original_text": "这个好看，想买", "source_url": "https://example.test/two"},
        {"id": "three", "evidence_id": "e3", "platform": "douyin", "product_id": "p1", "text": "嗯嗯", "original_text": "嗯嗯", "source_url": "https://example.test/three"},
        {"id": "jd", "evidence_id": "e4", "platform": "jd", "text": "太贵了", "original_text": "太贵了"},
    ]
    bundle = {"products": [{"id": "product1", "evidence_id": "product:e1"}], "comments": comments, "videos": [parent]}
    bundle_path = root / "bundle_w1.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), "utf-8")
    source = {"path": str(bundle_path), "sha256": sha(bundle_path.read_bytes()), "kind": "bundle"}
    state = {"id": rid, "project_id": 5, "category": "文物文创", "mode": "existing", "synthetic": False,
             "status": "waiting_product_confirmation", "selected": None, "settings": {"selection_mode": "manual"},
             "stages": [{"key": key, "status": "completed"} for key in ("collection_wave1", "cleaning_wave1", "wave1")],
             "agent_dispatch": {"status": "released", "requires_reconciliation": False}, "artifacts": [], "results": {}}

    def publish(stage, payload):
        sid = uuid.uuid4().hex
        snapshot = {"stage": stage, "snapshot_id": sid, "payload": payload, "rows": None}
        (root / "history" / f"{stage}_{sid}.json").write_text(json.dumps(snapshot, ensure_ascii=False), "utf-8")
        path = root / "artifacts" / f"{stage}.json"
        path.write_text(json.dumps({"stage": stage, "payload": payload, "rows": None}, ensure_ascii=False), "utf-8")
        state["artifacts"].append({"stage": stage, "snapshot_id": sid, "id": stage + ":json", "path": str(path),
                                   "sha256": sha(path.read_bytes()), "media_type": "application/json", "raw_evidence_sources": [copy.deepcopy(source)]})

    publish("collection_wave1", {"product_count": 1, "comment_count": 4, "video_count": 1})
    clean = [{**row, "keep": index == 1, "analysis_method": "llm_semantic_cleaning"} for index, row in enumerate(comments)]
    publish("cleaning_wave1", {"rows": clean})

    class Backend:
        reads = 0
        on_read = None
        def get(self, run_id):
            self.reads += 1
            if run_id != rid:
                raise KeyError("调研任务不存在")
            if self.on_read:
                self.on_read(self.reads, state)
            return copy.deepcopy(state)
        def root_dir(self):
            return tmp_path

    backend = Backend()
    monkeypatch.setattr(run_reference_voc, "store", backend)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, state, root, backend


def endpoint(state, **extra):
    args = {"wave": 1, "view": "reference", **extra}
    return f"/api/v1/research/runs/{state['id']}/voc?" + "&".join(f"{key}={value}" for key, value in args.items())


def test_reference_releases_raw_removed_and_unclassified_social_originals_read_only(reference):
    client, state, root, _ = reference
    before = copy.deepcopy(state)
    files = {str(path): sha(path.read_bytes()) for path in root.rglob("*") if path.is_file()}
    response = client.get(endpoint(state))
    assert response.status_code == 200, response.text
    data = response.json()
    voc, source = data["voc"], data["data_source"]
    assert source["run_id"] == state["id"] and source["project"]["id"] == 5 and source["wave"] == 1
    assert source["projection_scope"] == "registered_wave_original_reference" and source["reference_only"]
    assert not source["usable_as_real_finding"]
    assert voc["review_count"] == 3 and source["input_comment_count"] == 4 and source["product_count"] == 1
    rows = voc["cleaned_comments"]
    assert {row["evidence_id"] for row in rows} == {"e1", "e2", "e3"}
    assert rows[0]["text"] == "  多少钱？\n在哪里买？  " and rows[0]["published_at"] == "昨天"
    assert rows[0]["parent_title"] == "文物冰箱贴" and rows[0]["parent_evidence_id"] == "parent:e1"
    assert rows[0]["cleaning_keep"] is False and rows[0]["cleaning_status"] == "removed"
    assert rows[1]["cleaning_keep"] is True and rows[1]["cleaning_status"] == "retained"
    assert voc["unclassified"]["unmatched_reference_count"] == 1
    assert any(topic["count"] == 1 for topic in voc["core_requirements"])
    assert voc["core_pain_points"] == []  # A price question is not a negative price claim.
    assert source["excluded_counts"] == {"non_social_or_ecommerce": 1}
    assert state == before and files == {str(path): sha(path.read_bytes()) for path in root.rglob("*") if path.is_file()}


def test_reference_does_not_mix_another_run_or_wave(reference):
    client, state, _, _ = reference
    wrong = client.get(endpoint({"id": str(uuid.uuid4())}))
    assert wrong.status_code == 404
    assert client.get(endpoint(state, wave=2)).status_code == 400
    assert client.get(endpoint(state, view="arbitrary")).status_code == 422


@pytest.mark.parametrize("target", ["bundle", "json", "history", "missing_binding"])
def test_source_and_report_tampering_fail_closed(reference, target):
    client, state, root, _ = reference
    artifact = state["artifacts"][0]
    if target == "bundle":
        (root / "bundle_w1.json").write_text('{"comments": []}', "utf-8")
    elif target == "json":
        from pathlib import Path
        Path(artifact["path"]).write_text("{}", "utf-8")
    elif target == "history":
        path = root / "history" / f"collection_wave1_{artifact['snapshot_id']}.json"
        snapshot = json.loads(path.read_text("utf-8"))
        snapshot["payload"]["comment_count"] = 500
        path.write_text(json.dumps(snapshot), "utf-8")
    else:
        artifact.pop("raw_evidence_sources")
    assert client.get(endpoint(state)).status_code == 400


@pytest.mark.parametrize("status", ["pending", "running", "failed"])
def test_unfinished_collection_has_no_fake_reference_fallback(reference, status):
    client, state, _, _ = reference
    state["stages"][0]["status"] = status
    response = client.get(endpoint(state)).json()
    assert response["voc"] is None and response["data_source"]["availability"] == "waiting_current_wave_completion"


def test_reference_available_before_cleaning_and_does_not_claim_cleaned(reference):
    client, state, _, _ = reference
    state["stages"][1]["status"] = "running"
    data = client.get(endpoint(state)).json()
    assert data["voc"]["review_count"] == 3
    assert all(row["cleaning_status"] == "not_registered" and row["keep"] is None for row in data["voc"]["cleaned_comments"])


def test_default_and_explicit_analysis_still_use_original_handler(reference, monkeypatch):
    from mvp.pipeline import run_voc
    client, state, _, _ = reference
    sentinel = {"voc": None, "analysis_handler": True}
    monkeypatch.setattr(run_voc, "get_voc", lambda run_id, wave: {**sentinel, "wave": wave})
    base = f"/api/v1/research/runs/{state['id']}/voc"
    assert client.get(base).json() == {**sentinel, "wave": 2}
    assert client.get(base + "?wave=1&view=analysis").json() == {**sentinel, "wave": 1}


def test_publication_race_and_uncertain_dispatch_do_not_expose_stale_data(reference):
    client, state, _, backend = reference
    backend.on_read = lambda reads, current: current.update(project_id=6) if reads == 2 else None
    assert client.get(endpoint(state)).status_code == 400
    backend.on_read = None
    state["agent_dispatch"]["requires_reconciliation"] = True
    payload = client.get(endpoint(state)).json()
    assert payload["voc"] is None and payload["data_source"]["availability"] == "requires_reconciliation"
