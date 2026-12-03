"""Offline contract checks for the unverified douyin-comments import boundary."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/import_douyin_comments.py"
SPEC = importlib.util.spec_from_file_location("import_douyin_comments", SCRIPT)
importer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(importer)


def source(tmp_path, name="input.json", comments=None, video_info=None):
    path = tmp_path / name
    data = {"video_info": {"video_id": "12345", "title": "博物馆文创", **(video_info or {})},
            "scraped_at": "2026-11-10 12:00:00",
            "comments": comments if comments is not None else [{"cid": "101", "text": "喜欢", "create_time": 1700000000}]}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def run(tmp_path, paths, **kwargs):
    result = importer.import_files(paths, tmp_path / "imports", **kwargs)
    folder = Path(result["output_dir"])
    return result, folder, rows(folder / "review_records.jsonl")


def test_original_text_parent_links_and_raw_copy_are_preserved(tmp_path):
    original = "@朋友 想要[陶瓷]款😍\n第二行  "
    path = source(tmp_path, comments=[{"cid": "101", "text": original, "create_time": 1700000000,
         "user": {"nickname": "不进入规范记录", "uid": "private"},
         "_replies": [{"cid": 102, "text": "[赞] 🏺", "create_time": "2026-11-10T12:00:00+08:00", "_reply_to": "101"}]}])
    result, folder, records = run(tmp_path, [path])
    assert records[0]["original_text"] == original
    assert records[1]["original_text"] == "[赞] 🏺"
    assert records[1]["parent_comment_id"] == "101"
    assert records[1]["comment_level"] == 2
    assert records[0]["create_time_raw"] == 1700000000
    assert records[0]["published_at"].endswith("+00:00")
    assert records[1]["published_at"] == "2026-11-10T04:00:00+00:00"
    assert records[0]["source_url_basis"] == "constructed_from_explicit_video_id"
    assert not any(key in records[0] for key in ("user", "nickname", "uid"))
    raw = folder / "raw/source_001.json"
    assert raw.read_bytes() == path.read_bytes()
    assert records[0]["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    for record in records:
        assert record["collected_at"] is None
        assert record["synthetic"] is None and record["historical"] is None
        assert record["provenance"] == "imported_unverified"
        assert record["parent_review_status"] == "pending"
        assert record["usable_as_research_finding"] is False
        assert record["collection_completeness"] == "unknown"
    assert result["fresh_live_records_added"] == 0
    assert not (folder / "final.jsonl").exists()


def test_global_native_dedup_and_conflict_evidence(tmp_path):
    first = source(tmp_path)
    second = source(tmp_path, "second.json", comments=[
        {"cid": "101", "text": "喜欢", "create_time": 1700000000},
        {"cid": "101", "text": "不同的原文", "create_time": 1700000000},
        {"cid": "102", "text": "喜欢", "create_time": 1700000000}])
    result, folder, records = run(tmp_path, [first, second])
    assert len(records) == 2
    assert records[0]["original_text"] == "喜欢"
    duplicates = rows(folder / "duplicates.jsonl")
    assert [row["reason"] for row in duplicates] == ["duplicate_native_id", "native_id_conflict"]
    assert duplicates[1]["conflict_fields"] == ["original_text"]
    assert result["counts"]["duplicate_records"] == 1
    assert result["counts"]["conflicting_records"] == 1


@pytest.mark.parametrize("url", [
    "https://www.douyin.com/video/99999",
    "https://v.douyin.com/example/",
    "https://www.douyin.com.attacker.invalid/video/12345",
    "https://user:secret@www.douyin.com/video/12345",
    "http://www.douyin.com/video/12345",
])
def test_invalid_or_mismatched_source_is_quarantined(tmp_path, url):
    path = source(tmp_path, video_info={"url": url})
    result, folder, records = run(tmp_path, [path])
    assert records == []
    assert result["counts"]["rejected_sources"] == 1
    assert rows(folder / "rejected.jsonl")[0]["scope"] == "source"
    assert (folder / "raw/source_001.json").read_bytes() == path.read_bytes()


def test_official_link_canonicalization_never_carries_tokens(tmp_path):
    path = source(tmp_path, video_info={"url": "https://douyin.com/note/12345?token=secret#fragment"})
    _, _, records = run(tmp_path, [path])
    assert records[0]["source_url"] == "https://www.douyin.com/note/12345"
    assert records[0]["source_url_basis"] == "observed_official_url_canonicalized"


def test_missing_id_parent_conflict_and_invalid_text_are_rejected(tmp_path):
    path = source(tmp_path, comments=[
        {"text": "无id", "_replies": [{"cid": "103", "text": "无有效父评论"}]},
        {"cid": "104", "text": " "},
        {"cid": "105", "text": "一级", "_replies": [
            {"cid": "106", "text": "错误父id", "_reply_to": "999"},
            {"cid": "107", "text": "错误作品", "aweme_id": "999"}]}])
    result, folder, records = run(tmp_path, [path])
    assert [row["native_comment_id"] for row in records] == ["105"]
    reasons = {row["reason"] for row in rows(folder / "rejected.jsonl")}
    assert reasons == {"native_comment_id_missing_or_invalid", "parent_comment_not_accepted",
                       "original_text_missing_or_invalid", "reply_parent_id_conflict", "comment_video_id_conflict"}
    assert result["counts"]["rejected_comment_records"] == 5


def test_unzoned_original_timestamp_stays_unresolved(tmp_path):
    path = source(tmp_path, comments=[{"cid": "101", "text": "原文", "create_time": "2026-11-10 12:00:00"}])
    _, _, records = run(tmp_path, [path])
    assert records[0]["create_time_raw"] == "2026-11-10 12:00:00"
    assert records[0]["published_at"] is None
    assert records[0]["published_at_status"] == "unresolved_timezone"


def test_each_import_is_independent_and_never_overwrites(tmp_path):
    path = source(tmp_path)
    first, folder, _ = run(tmp_path, [path])
    old = (folder / "manifest.json").read_bytes()
    second, folder2, _ = run(tmp_path, [path])
    assert first["output_dir"] != second["output_dir"]
    assert (folder / "manifest.json").read_bytes() == old
    assert folder2.exists()


def test_failed_write_leaves_no_partial_import_and_keeps_previous(tmp_path, monkeypatch):
    path = source(tmp_path)
    _, previous, _ = run(tmp_path, [path])
    before = {str(file.relative_to(previous)): file.read_bytes() for file in previous.rglob("*") if file.is_file()}
    original_write = importer._write_jsonl
    def fail_later(path, values):
        if path.name == "duplicates.jsonl":
            raise OSError("simulated interrupted write")
        return original_write(path, values)
    monkeypatch.setattr(importer, "_write_jsonl", fail_later)
    with pytest.raises(OSError, match="simulated"):
        importer.import_files([path], tmp_path / "imports")
    assert list((tmp_path / "imports").iterdir()) == [previous]
    after = {str(file.relative_to(previous)): file.read_bytes() for file in previous.rglob("*") if file.is_file()}
    assert before == after


def test_failed_commit_leaves_no_partial_import(tmp_path, monkeypatch):
    path = source(tmp_path)
    def fail_commit(*_):
        raise OSError("simulated rename failure")
    monkeypatch.setattr(importer, "_commit_directory", fail_commit)
    with pytest.raises(OSError):
        importer.import_files([path], tmp_path / "imports")
    assert list((tmp_path / "imports").iterdir()) == []


def test_invalid_json_never_creates_output(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('{"comments": [], "comments": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        importer.import_files([path], tmp_path / "imports")
    assert not (tmp_path / "imports").exists()


def test_parent_url_requires_one_input(tmp_path):
    path = source(tmp_path)
    with pytest.raises(ValueError, match="exactly one"):
        importer.import_files([path, path], tmp_path / "imports", "https://www.douyin.com/video/12345")


def test_cli_emits_actual_counts_and_exits_nonzero_on_invalid_input(tmp_path, capsys):
    path = source(tmp_path)
    assert importer.main(["--input", str(path), "--output-dir", str(tmp_path / "imports")]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["review_records"] == 1
    assert payload["fresh_live_records_added"] == 0
    assert importer.main(["--input", str(tmp_path / "missing.json")]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"
