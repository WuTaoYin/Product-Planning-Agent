import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("collect_douyin_parent_comments", Path(__file__).resolve().parents[1] / "scripts/collect_douyin_parent_comments.py")
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
VIDEO_ID = "1234567890123456789"


def parent_file(tmp_path, **updates):
    row = {"id": VIDEO_ID, "platform": "douyin", "title": "故宫博物院文创",
           "summary": "故宫博物院文创冰箱贴使用体验", "summary_origin": "video_caption",
           "content_basis": "video_caption_text_only", "is_video": True,
           "source_url": "https://www.douyin.com/video/" + VIDEO_ID,
           "relevance": "relevant", "relevance_model": "offline_test_model",
           "requires_heritage_evidence": True, "scope_evidence": "故宫博物院",
           "scope_evidence_valid": True, "evidence_id": "parent-test"}
    row.update(updates)
    file = tmp_path / "parent.json"
    file.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    return file


def read_rows(directory):
    return [json.loads(line) for line in (Path(directory) / "review_records.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("updates", [
    {"relevance": "pending_ai_screening"},
    {"scope_evidence_valid": False},
    {"scope_evidence": "不存在的引文"},
    {"source_url": "https://www.douyin.com/video/2234567890123456789"},
    {"source_url": "https://example.org/video/" + VIDEO_ID},
    {"source_url": "https://www.douyin.com/note/" + VIDEO_ID},
    {"summary": ""},
])
def test_reject_parent_before_worker(tmp_path, updates):
    file = parent_file(tmp_path, **updates)
    with pytest.raises(ValueError):
        m.collect(file, tmp_path / "out", worker=lambda *args: pytest.fail("worker must not be called"))
    assert not (tmp_path / "out").exists()


def test_plan_has_no_output_or_worker(tmp_path):
    file = parent_file(tmp_path)
    summary, code = m.collect(file, tmp_path / "out", plan=True,
                              worker=lambda *args: pytest.fail("plan must not collect"))
    assert code == 0 and summary["network_requests"] == 0
    assert not (tmp_path / "out").exists()


def test_original_text_evidence_and_redaction(tmp_path):
    file = parent_file(tmp_path)
    text = "@朋友 想要[陶瓷]款😍\n第二行 https://example.org/?a=1"
    def worker(request, timeout):
        assert request["parent"]["id"] == VIDEO_ID and timeout == 30
        assert request["platform"] == "douyin"
        assert request["preserve_verification_page"] is True
        return {"status": "success", "cookie": "do-not-export",
                "comments": [{"text": text, "product_id": VIDEO_ID, "published_at": "昨天",
                              "native_comment_id": None, "user": {"nickname": "private"}}]}
    summary, code = m.collect(file, tmp_path / "out", worker=worker)
    assert code == 0 and summary["status"] == "collected"
    assert summary["collection_complete"] is False
    rows = read_rows(summary["output_dir"])
    assert len(rows) == 1 and rows[0]["original_text"] == text
    assert rows[0]["usable_as_research_finding"] is False
    assert rows[0]["comment_semantic_status"] == "not_reviewed"
    assert rows[0]["identity_basis"] == "parent_and_normalized_text_conservative"
    raw = json.loads((Path(summary["output_dir"]) / "raw_response.json").read_text(encoding="utf-8"))
    assert "cookie" not in raw and "user" not in raw["comments"][0]
    assert raw["comments"][0]["text"] == text


@pytest.mark.parametrize("response, expected", [
    ({"status": "action_required", "comments": []}, "action_required"),
    ({"status": "partial", "stop_reason": "action_required", "comments": [{"text": "已经读到"}]}, "action_required"),
    ({"status": "failed", "comments": [{"text": "局部"}]}, "failed"),
    ({"status": "success", "comments": []}, "unknown"),
    ({"status": "no_visible_comments", "comments": []}, "unknown"),
    ({"status": "blocked", "comments": []}, "blocked"),
    ({"status": "success", "comments": [{"text": "异作", "product_id": "other"}]}, "unknown"),
])
def test_not_complete_on_block_or_failure_and_keep_partial(tmp_path, response, expected):
    file = parent_file(tmp_path)
    calls = []
    def worker(*args):
        calls.append(1)
        return response
    summary, code = m.collect(file, tmp_path / "out", worker=worker)
    assert code == 2 and summary["status"] == expected and len(calls) == 1
    assert summary["collection_complete"] is False
    assert (Path(summary["output_dir"]) / "raw_response.json").is_file()
    if response.get("comments") and response["comments"][0].get("product_id") != "other":
        assert len(read_rows(summary["output_dir"])) == 1


def test_dedup_and_native_conflict(tmp_path):
    file = parent_file(tmp_path)
    response = {"status": "success", "comments": [
        {"text": "相同", "native_comment_id": "111"},
        {"text": "相同", "native_comment_id": "111"},
        {"text": "不同", "native_comment_id": "111"},
        {"text": "相同", "native_comment_id": "222"},
        {"text": "无编号"}, {"text": "无编号"}]}
    summary, code = m.collect(file, tmp_path / "out", worker=lambda *a: response)
    assert code == 2 and summary["status"] == "partial"
    assert summary["unique_review_records"] == 3 and summary["duplicate_records"] == 3


def test_two_concurrent_runs_keep_separate_outputs(tmp_path):
    file = parent_file(tmp_path)
    def collect_one(index):
        return m.collect(file, tmp_path / "out", worker=lambda *a: {"status": "success",
            "comments": [{"text": str(index)}]})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(collect_one, range(2)))
    assert all(code == 0 for _, code in results)
    paths = [s["output_dir"] for s, _ in results]
    assert len(set(paths)) == 2
    assert {read_rows(path)[0]["text"] for path in paths} == {"0", "1"}


def test_write_failure_does_not_touch_existing_output(tmp_path, monkeypatch):
    file = parent_file(tmp_path)
    out = tmp_path / "out"
    old = out / "existing"
    old.mkdir(parents=True)
    (old / "keep").write_text("original", encoding="utf-8")
    def fail(*args):
        raise OSError("disk failed")
    monkeypatch.setattr(m, "write_jsonl", fail)
    with pytest.raises(OSError):
        m.collect(file, out, worker=lambda *a: {"status": "success", "comments": [{"text": "a"}]})
    assert (old / "keep").read_text(encoding="utf-8") == "original"
    assert list(out.iterdir()) == [old]
