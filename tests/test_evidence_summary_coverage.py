import csv
import json
from pathlib import Path

from openpyxl import load_workbook

from mvp.pipeline.evidence_summary import summarize
from mvp.pipeline.reports import generate_report


def test_comment_coverage_shows_content_denominator_and_parent_concentration():
    bundle = {
        "products": [],
        "videos": [
            {"platform": "bilibili", "id": "v1", "relevance": "relevant", "summary": "相关文案"},
            {"platform": "bilibili", "id": "v2", "relevance": "relevant", "summary": "相关文案"},
            {"platform": "bilibili", "id": "v3", "relevance": "irrelevant", "summary": "无关文案"},
        ],
        "comments": [
            {"platform": "bilibili", "id": f"c{index}", "raw": {"bvid": "v1"}}
            for index in range(3)
        ],
        "sources": [{"platform": "bilibili", "kind": "comment", "channel": "social_video",
                     "status": "success", "record_count": 3, "requested_comment_target": 3,
                     "target_enforced": True, "oversampled_comments_discarded": 97}],
        "limitations": [],
    }

    coverage = summarize(bundle)["comment_coverage_by_platform"][0]

    assert coverage["reviewed_parent_content_count"] == 2
    assert coverage["parents_with_comments_count"] == 1
    assert coverage["comment_count"] == 3
    assert coverage["comments_per_parent_median"] == 3
    assert coverage["requested_comment_target"] == 3
    assert coverage["target_enforced"] is True
    assert coverage["oversampled_comments_discarded"] == 97


def test_comment_coverage_keeps_unbound_rows_visible():
    bundle = {"products": [], "videos": [],
              "comments": [{"platform": "xiaohongshu", "id": "c1"}],
              "sources": [], "limitations": []}

    coverage = summarize(bundle)["comment_coverage_by_platform"][0]

    assert coverage["comment_count"] == 1
    assert coverage["parents_with_comments_count"] == 0
    assert coverage["unbound_comment_count"] == 1


def test_coverage_table_exports_human_readable_parent_denominators(tmp_path):
    coverage = summarize({
        "products": [], "videos": [{"platform": "bilibili", "id": "v1", "relevance": "relevant", "summary": "文案"}],
        "comments": [{"platform": "bilibili", "id": "c1", "sampling_parent_id": "v1"}],
        "sources": [], "limitations": [],
    })["comment_coverage_by_platform"]
    artifacts = generate_report(tmp_path, "comment_coverage", "评论采样覆盖", {
        "comment_coverage_by_platform": coverage,
        "limitations": ["评论样本不是独立消费者人数。"],
    }, rows=coverage)

    by_type = {item["media_type"]: item for item in artifacts}
    snapshot = json.loads(Path(by_type["application/json"]["path"]).read_text(encoding="utf-8"))
    assert snapshot["rows"][0]["parents_with_comments_count"] == 1
    with Path(by_type["text/csv"]["path"]).open(encoding="utf-8-sig", newline="") as stream:
        headers = next(csv.reader(stream))
    assert "reviewed_parent_content_count" in headers
    assert "parents_with_comments_count" in headers
    sheet = load_workbook(by_type["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"]["path"],
                          read_only=True).active
    xlsx_headers = next(sheet.iter_rows(values_only=True))
    assert "reviewed_parent_content_count" in xlsx_headers
    assert "parents_with_comments_count" in xlsx_headers
    human_report = Path(by_type["text/html"]["path"]).read_text(encoding="utf-8")
    assert "审核通过父内容数" in human_report
    assert "实际有评论父内容数" in human_report
    assert "评论样本不是独立消费者人数" in human_report
