"""Isolated HTTP/job tests. No browser, cookies, platform API or signature code."""
from concurrent.futures import Future
import json
from pathlib import Path
import sys
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import douyin_comments_api as api
from mvp.services import douyin_comment_jobs as service

PREFIX = "/api/v1/douyin-comments"
VIDEO_ID = "1234567890123456789"


class DeferredExecutor:
    def __init__(self):
        self.calls = []

    def submit(self, fn, *args):
        future = Future()
        self.calls.append((fn, args, future))
        return future

    def run_next(self):
        fn, args, future = self.calls.pop(0)
        future.set_result(fn(*args))


def parent(**extra):
    return {"id": VIDEO_ID, "platform": "douyin", "title": "故宫博物院文创",
        "summary": "故宫博物院文创冰箱贴使用体验", "summary_origin": "video_caption",
        "content_basis": "video_caption_text_only", "is_video": True,
        "source_url": "https://www.douyin.com/video/" + VIDEO_ID, "relevance": "relevant",
        "relevance_model": "offline_test_model", "requires_heritage_evidence": True,
        "scope_evidence": "故宫博物院", "scope_evidence_valid": True, **extra}


def upstream(**extra):
    return json.dumps({"video_info": {"video_id": VIDEO_ID},
        "comments": [{"cid": "111", "text": "想要[陶瓷]款😍\n@朋友",
                      "_replies": [{"cid": "222", "text": "回复", "_reply_to": "111"}]}], **extra}, ensure_ascii=False).encode()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "formal_collection_busy", lambda: False)
    executor = DeferredExecutor()
    manager = service.JobManager(tmp_path / "jobs", executor=executor, platform_lock_path=tmp_path / "platform.json")
    manager.parent_preparer = lambda *args: {"status": "ready", "parent": parent(), "evidence": {"summary": "故宫博物院文创"}}
    monkeypatch.setattr(service, "get_manager", lambda: manager)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client, manager, executor, tmp_path


def upload(client, payload=None, name="comments.json"):
    return client.post(PREFIX + "/jobs/import", files=[("files", (name, payload or upstream(), "application/json"))])


def test_capabilities_status_and_empty_jobs(env):
    client, manager, executor, _ = env
    cap = client.get(PREFIX + "/capabilities").json()
    assert cap["software_integrated"] is True
    assert cap["json_import"]["primary_and_nested_replies"] is True
    assert cap["live_collection"]["reply_pagination"] is False
    assert client.get(PREFIX + "/status").json()["formal_sample_updated"] is False
    assert client.get(PREFIX + "/jobs").json()["jobs"] == []


def test_import_is_queued_then_durable_review_records_and_safe_download(env):
    client, manager, executor, tmp_path = env
    response = upload(client, name="../../escape.json")
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    assert job["status"] == "queued" and job["record_count"] == 0
    assert len(executor.calls) == 1
    assert not (tmp_path / "escape.json").exists()
    assert list((manager.root / job["id"] / "inputs").iterdir())[0].name == "000.json"
    executor.run_next()
    state = client.get(PREFIX + "/jobs/" + job["id"]).json()["job"]
    assert state["status"] == "succeeded" and state["record_count"] == 2
    assert state["formal_sample_updated"] is False and state["usable_as_research_finding"] is False
    assert "artifact_paths" not in state and "owner" not in state
    records = client.get(PREFIX + f"/jobs/{job['id']}/records").json()
    assert records["records"][0]["original_text"] == "想要[陶瓷]款😍\n@朋友"
    assert records["records"][1]["parent_comment_id"] == "111"
    assert all(row["usable_as_research_finding"] is False for row in records["records"])
    assert all("source_file" not in row for row in records["records"])
    item = next(a for a in state["artifacts"] if a["name"] == "review_records.jsonl")
    download = client.get(item["download_url"])
    assert download.status_code == 200 and "陶瓷" in download.text
    assert client.get(PREFIX + f"/jobs/{job['id']}/artifacts/not-known").status_code == 404
    assert client.get(PREFIX + "/jobs/not-valid").status_code == 404


def test_multi_json_import_deduplicates_without_trusting_freshness(env):
    client, manager, executor, _ = env
    response = client.post(PREFIX + "/jobs/import", files=[
        ("files", ("a.json", upstream(), "application/json")),
        ("files", ("b.json", upstream(), "application/json"))])
    assert response.status_code == 202
    executor.run_next()
    job = manager.get(response.json()["job"]["id"])
    assert job["record_count"] == 2 and job["counts"]["duplicate_records"] == 2
    assert manager.records(job["id"])["records"][0]["provenance"] == "imported_unverified"


def test_import_rejections_and_empty_input_are_not_full_success(env):
    client, manager, executor, _ = env
    response = upload(client, upstream(comments=[{"cid": "111", "text": "有效"}, {"text": "缺少编号"}]))
    executor.run_next()
    job = manager.get(response.json()["job"]["id"])
    assert job["status"] == "partial" and job["record_count"] == 1
    empty = upload(client, upstream(comments=[]))
    executor.run_next()
    assert manager.get(empty.json()["job"]["id"])["status"] == "failed"


def test_artifact_record_cannot_escape_job_directory(env):
    client, manager, executor, tmp_path = env
    response = upload(client)
    executor.run_next()
    job_id = response.json()["job"]["id"]
    raw = manager._read(job_id)
    secret = tmp_path / "private.json"
    secret.write_text("do-not-expose", encoding="utf-8")
    raw["artifact_paths"]["tampered"] = {"name": "private.json", "relative": "../../private.json"}
    manager._save(raw)
    download = client.get(PREFIX + f"/jobs/{job_id}/artifacts/tampered")
    assert download.status_code == 404 and "do-not-expose" not in download.text


def test_invalid_or_oversized_uploads_never_start_jobs(env, monkeypatch):
    client, manager, executor, _ = env
    assert upload(client, b"invalid").status_code == 400
    assert upload(client, b'{"comments": [], "comments": []}').status_code == 400
    monkeypatch.setattr(service, "MAX_FILE_BYTES", 128)
    assert upload(client, b"x" * 129).status_code == 413
    assert not executor.calls and manager.list() == []


def test_invalid_parent_and_mismatched_url_are_rejected(env):
    client, manager, executor, _ = env
    for data in ({"parent": parent(relevance="pending_ai_screening")},
                 {"parent": parent(scope_evidence="不存在的引文")},
                 {"parent": parent(), "url": "https://www.douyin.com/video/2234567890123456789"},
                 {"url": "https://example.org/x"}, {"parent": parent(), "limit": 0}):
        assert client.post(PREFIX + "/jobs/collect", json=data).status_code in {400, 409, 422}
    assert not executor.calls


def fake_collector(status="collected", reader_status="success", text="已收到😍"):
    def collect(path, output, limit, timeout):
        directory = Path(output) / "collect_mock"
        directory.mkdir(parents=True)
        row = {"original_text": text, "usable_as_research_finding": False,
               "comment_semantic_status": "not_reviewed"}
        (directory / "review_records.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
        (directory / "raw_response.json").write_text(json.dumps({"status": reader_status}), encoding="utf-8")
        (directory / "manifest.json").write_text("{}", encoding="utf-8")
        return {"output_dir": str(directory), "status": status, "reader_status": reader_status,
                "unique_review_records": 1, "stop_reason": "verification_required" if status == "action_required" else None}, 0 if status == "collected" else 2
    return collect


@pytest.mark.parametrize("state, expected", [("collected", "succeeded"), ("action_required", "needs_human"),
    ("partial", "partial"), ("blocked", "blocked"), ("unknown", "unknown"), ("failed", "failed")])
def test_collect_async_states_and_partial_evidence(env, state, expected):
    client, manager, executor, _ = env
    manager.collector = fake_collector(state, state)
    response = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"], "limit": 5})
    assert response.status_code == 202
    job_id = response.json()["job"]["id"]
    executor.run_next()
    job = manager.get(job_id)
    assert job["status"] == expected and job["record_count"] == 1
    assert job["artifacts"] and manager.records(job_id)["returned"] == 1
    assert not manager._parent_lock(VIDEO_ID).exists()


def test_same_parent_concurrency_rejected_and_released(env):
    client, manager, executor, _ = env
    manager.collector = fake_collector()
    first = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    assert first.status_code == 202
    second = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    assert second.status_code == 409 and second.json()["error_code"] in {"PARENT_BUSY", "PLATFORM_BUSY"}
    executor.run_next()
    assert client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]}).status_code == 202


def test_worker_failure_reports_failed_not_complete(env):
    client, manager, executor, _ = env
    def fail(*args):
        raise RuntimeError("private exception contents should not appear in API")
    manager.collector = fail
    response = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    executor.run_next()
    job = manager.get(response.json()["job"]["id"])
    assert job["status"] == "failed" and job["error_code"] == "JOB_EXECUTION_FAILED"
    assert "private exception" not in json.dumps(job)
    assert not manager._parent_lock(VIDEO_ID).exists()


def test_restart_marks_dead_running_unknown_without_auto_retry(env, monkeypatch):
    client, manager, executor, _ = env
    response = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    job_id = response.json()["job"]["id"]
    raw = manager._read(job_id)
    raw["status"] = "running"
    manager._save(raw)
    monkeypatch.setattr(service, "_alive", lambda owner: False)
    recovered_executor = DeferredExecutor()
    recovered = service.JobManager(manager.root, executor=recovered_executor, platform_lock_path=manager.platform_lock_path)
    job = recovered.get(job_id)
    assert job["status"] == "unknown" and job["error_code"] == "EXECUTION_INTERRUPTED"
    assert not recovered_executor.calls


def test_resolve_url_with_existing_research_review_and_start(env, monkeypatch):
    client, manager, executor, tmp_path = env
    run_id = "11111111-1111-4111-8111-111111111111"
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    scope = service.script("prepare_douyin_parent").default_scope()
    (run_dir / "confirmed_scope.json").write_text(json.dumps(scope), encoding="utf-8")
    (run_dir / "bundle_w1.json").write_text(json.dumps({"videos": [parent()], "research_scope": scope}), encoding="utf-8")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    payload = {"url": parent()["source_url"], "run_id": run_id}
    resolved = client.post(PREFIX + "/parents/resolve", json=payload)
    assert resolved.status_code == 200 and resolved.json()["status"] == "ready"
    assert client.post(PREFIX + "/jobs/collect", json=payload).status_code == 202
    assert client.post(PREFIX + "/parents/resolve", json={"url": "https://www.douyin.com/video/2234567890123456789"}).json()["status"] == "parent_review_required"


def test_real_thread_job_does_not_block_request(tmp_path):
    entered, release = threading.Event(), threading.Event()
    def slow_import(inputs, output):
        entered.set()
        assert release.wait(5)
        return service.script("import_douyin_comments").import_files(inputs, output)
    manager = service.JobManager(tmp_path / "jobs", importer=slow_import, platform_lock_path=tmp_path / "platform.json")
    try:
        started = time.monotonic()
        job = manager.create_import([upstream()])
        assert time.monotonic() - started < 2
        assert entered.wait(2) and manager.get(job["id"])["status"] == "running"
        release.set()
        manager.futures[job["id"]].result(5)
        assert manager.get(job["id"])["status"] == "succeeded"
    finally:
        release.set()
        manager.executor.shutdown(wait=True)
        manager.collection_executor.shutdown(wait=True)


def test_new_url_prepares_parent_in_background_before_comments(env):
    client, manager, executor, _ = env
    calls = []
    def prepare(url, scope, timeout, audit_path):
        calls.append("prepare")
        assert scope["profile"] == "custom"
        return {"status": "ready", "parent": parent(), "evidence": {"caption": {"text": "故宫博物院文创"}}}
    def collect(*args):
        calls.append("collect")
        return fake_collector()(*args)
    manager.parent_preparer = prepare
    manager.collector = collect
    result = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    assert result.status_code == 202 and calls == []
    assert result.json()["job"]["requires_parent_preparation"] is True
    executor.run_next()
    job = manager.get(result.json()["job"]["id"])
    assert calls == ["prepare", "collect"] and job["status"] == "succeeded"
    assert any(item["name"] == "parent_preparation.json" for item in job["artifacts"])


@pytest.mark.parametrize("prep_state, expected", [("action_required", "needs_human"), ("irrelevant", "blocked"),
    ("missing_content", "failed"), ("review_failed", "failed")])
def test_new_url_failed_source_or_review_preserves_evidence_without_comments(env, prep_state, expected):
    client, manager, executor, _ = env
    manager.parent_preparer = lambda *args: {"status": prep_state, "reason": "test_reason",
        "parent": None, "evidence": {"source_url": parent()["source_url"], "summary": "原始内容"}}
    manager.collector = lambda *args: pytest.fail("unapproved parent must not collect comments")
    result = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    executor.run_next()
    job = manager.get(result.json()["job"]["id"])
    assert job["status"] == expected and job["record_count"] == 0
    assert job["parent_preparation_status"] == prep_state and job["artifacts"]


def test_active_formal_collection_blocks_start_and_worker_race(env, monkeypatch):
    client, manager, executor, _ = env
    monkeypatch.setattr(service, "formal_collection_busy", lambda: True)
    result = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    assert result.status_code == 409 and result.json()["error_code"] == "PLATFORM_BUSY"
    assert not executor.calls
    monkeypatch.setattr(service, "formal_collection_busy", lambda: False)
    result = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]})
    manager.collector = lambda *a: pytest.fail("formal browser lock became active")
    monkeypatch.setattr(service, "formal_collection_busy", lambda: True)
    executor.run_next()
    assert manager.get(result.json()["job"]["id"])["error_code"] == "PLATFORM_BUSY"


def test_different_parents_cannot_share_platform_but_import_can_run(env):
    client, manager, executor, _ = env
    assert client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]}).status_code == 202
    other = parent(id="2234567890123456789", source_url="https://www.douyin.com/video/2234567890123456789")
    result = client.post(PREFIX + "/jobs/collect", json={"url": other["source_url"]})
    assert result.status_code == 409 and result.json()["error_code"] == "PLATFORM_BUSY"
    assert upload(client).status_code == 202


def test_local_cross_origin_and_remote_mutations_rejected(env):
    client, manager, executor, _ = env
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"},
                    {"Referer": "https://evil.example/path"}, {"Origin": "null"}):
        result = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]}, headers=headers)
        assert result.status_code == 403
    assert not executor.calls
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.10", 50000)) as remote:
        assert remote.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]}).status_code == 403
    result = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"]}, headers={"Origin": "http://127.0.0.1"})
    assert result.status_code == 202


def test_api_compatibility_aliases(env):
    client, manager, executor, _ = env
    assert client.get(PREFIX + "/status").status_code == 200
    assert client.post(PREFIX + "/imports", files=[("files", ("a.json", upstream(), "application/json"))]).status_code == 202
    assert client.post(PREFIX + "/collections", json={"url": parent()["source_url"]}).status_code == 202


def test_http_cannot_submit_forged_parent_review(env):
    client, manager, executor, _ = env
    forged = client.post(PREFIX + "/jobs/collect", json={"url": parent()["source_url"], "parent": parent()})
    assert forged.status_code == 422 and not executor.calls


def test_two_data_roots_share_one_platform_lock_and_keep_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "formal_collection_busy", lambda: False)
    lock = tmp_path / "workspace_locks/douyin.json"
    first = service.JobManager(tmp_path / "data8766/jobs", executor=DeferredExecutor(), platform_lock_path=lock)
    second = service.JobManager(tmp_path / "data8768/jobs", executor=DeferredExecutor(), platform_lock_path=lock)
    first_job = first.create_collect(parent=parent())
    stored = json.loads(lock.read_text(encoding="utf-8"))
    assert stored["data_root"] == str(first.root) and stored["job_id"] == first_job["id"]
    with pytest.raises(service.JobError) as error:
        second.create_collect(parent=parent())
    assert error.value.code == "PLATFORM_BUSY"
    monkeypatch.setattr(service, "_alive", lambda owner: False)
    with pytest.raises(service.JobError) as unknown:
        second.create_collect(parent=parent())
    assert unknown.value.code == "PLATFORM_BUSY" and lock.exists()


def test_run_scope_prevents_sample_or_other_run_parent_reuse(env, monkeypatch):
    client, manager, executor, tmp_path = env
    run_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    scope = service.script("prepare_douyin_parent").default_scope()
    different = {**scope, "description": "仅研究另一个不同商品范围"}
    (run_dir / "confirmed_scope.json").write_text(json.dumps(different), encoding="utf-8")
    (run_dir / "bundle_w1.json").write_text(json.dumps({"videos": [parent()], "research_scope": scope}), encoding="utf-8")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    resolved = manager.resolve_parent(parent()["source_url"], run_id)
    assert resolved["status"] == "parent_review_required"
    job = manager.create_collect(url=parent()["source_url"], run_id=run_id)
    assert job["requires_parent_preparation"] is True
    assert manager._read(job["id"])["research_scope"]["description"] == different["description"]
