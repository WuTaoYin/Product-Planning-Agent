"""Frozen real-sample structural import; no live or model calls."""
import copy
import json

import pytest

from mvp.pipeline import collectors as c
from mvp.pipeline.museum_sample_import import normalize_sample_rows


SOURCE = {"source_id": "frozen-upload", "platform": "import", "historical": True, "synthetic": False}
BRIEF = {"categories": ["书签", "冰箱贴"]}


def normalize(rows, kind):
    return normalize_sample_rows(rows, kind, "全国博物馆及文物衍生品", BRIEF, SOURCE, c._normalize)


def parent(identifier="p1", evidence="v-old", **extra):
    return {"id": identifier, "evidence_id": evidence, "platform": "douyin", "synthetic": False,
            "title": "博物馆书签", "is_video": True, "summary": "旧AI总结不能当文案",
            "relevance": "relevant", "relevance_model": "old-model",
            "raw": {"desc": "博物馆文物书签原始发布文案", "aweme_id": identifier}, **extra}


def comment(parent_evidence="v-old"):
    return {"id": "visible-text-1", "evidence_id": "c-old", "platform": "douyin", "synthetic": False,
            "text": "贵", "original_text": "贵", "product_id": "p1", "parent_id": "p1",
            "parent_evidence_id": parent_evidence, "dedup_key": "parent-text:1",
            "identity_basis": "parent_and_normalized_text_conservative", "published_at": None,
            "raw": {"text": "贵"}, "comment_semantic_status": "not_reviewed"}


def test_product_measurements_and_original_record_preserved():
    row = {"id": "123", "evidence_id": "product-original", "platform": "taobao", "synthetic": False,
           "name": "河南博物院书签", "price": 20.5, "price_raw": "券后¥20.5", "price_currency": "CNY",
           "price_conditions": ["领券"], "price_is_conditional": True, "price_checkout_verified": False,
           "sales": 100, "sales_raw": "100+人付款", "sales_metric": "purchasers_display",
           "sales_unit": "people", "sales_window": "unspecified", "sales_is_lower_bound": True,
           "canonical_product_key": "alibaba:123", "association_status": "seller_claim",
           "source_url": "https://item.taobao.com/item.htm?id=123"}
    before = copy.deepcopy(row)
    result = normalize([row], "product")[0]
    assert row == before and result["raw"] == before
    assert result["evidence_id"] == row["evidence_id"]
    for key in ("price_raw", "price_conditions", "price_checkout_verified", "sales_raw", "sales_metric",
                "sales_unit", "sales_window", "sales_is_lower_bound", "canonical_product_key", "association_status"):
        assert result[key] == row[key]
    assert result["currency"] == "CNY" and result["content_relevance"] == "pending_ai_screening"


def test_comment_identity_and_parent_links_preserved_without_approval():
    row = comment()
    result = normalize([row], "comment")[0]
    for key in ("evidence_id", "parent_id", "parent_evidence_id", "dedup_key", "identity_basis", "text", "original_text"):
        assert result[key] == row[key]
    assert result["raw"] == row
    assert result["usable_as_research_finding"] is False
    assert result["comment_semantic_status"] == "not_reviewed"


def test_video_only_uses_upstream_published_copy_and_resets_gate():
    row = parent()
    result = normalize([row], "video")[0]
    assert result["summary"] == row["raw"]["desc"]
    assert result["summary_origin"] == "video_caption"
    assert result["relevance"] == "pending_ai_screening" and result["relevance_model"] is None
    assert result["raw"] == row and result["import_observations"] == [row]
    missing = parent(title="", raw={})
    empty = normalize([missing], "video")[0]
    assert empty["summary"] == "" and empty["relevance"] == "pending_content"
    assert "desc" not in empty["original_publication_fields"]


def test_text_post_uses_source_body_not_model_summary():
    row = parent(platform="xiaohongshu", is_video=False, raw={"desc": "原始图文正文", "is_video": False})
    result = normalize([row], "video")[0]
    assert result["summary"] == "原始图文正文"
    assert result["summary_origin"] == "source_text_not_video_summary"
    assert result["content_basis"] == "platform_text_post"
    assert result["relevance"] == "pending_ai_screening"


def test_weibo_post_defaults_to_text_and_keeps_comment_parent_binding():
    original = parent(platform="weibo", raw={"text": "博物馆文物书签原始微博正文"})
    original.pop("is_video")
    source_comment = {**comment(), "platform": "weibo", "comment_semantic_status": "completed",
                      "usable_as_research_finding": True}
    bundle = {"products": [], "videos": normalize([original], "video"),
              "comments": normalize([source_comment], "comment")}
    c._deduplicate(bundle)
    post, reply = bundle["videos"][0], bundle["comments"][0]
    assert post["is_video"] is False
    assert post["summary"] == original["raw"]["text"]
    assert post["summary_origin"] == "source_text_not_video_summary"
    assert post["content_basis"] == "platform_text_post"
    assert post["relevance"] == "pending_ai_screening" and post["relevance_model"] is None
    assert reply["original_text"] == "贵" and reply["raw"] == source_comment
    assert reply["parent_evidence_id"] == post["evidence_id"]
    assert reply["comment_semantic_status"] == "not_reviewed"
    assert reply["usable_as_research_finding"] is False


def test_historical_comment_reply_provenance_survives_standard_import():
    row = {**comment(), "native_comment_id": "native-reply", "canonical_comment_id": "canonical-reply",
           "comment_level": 2, "parent_comment_id": "native-parent-comment", "historical": True,
           "collected_at": "2026-11-10T12:00:00Z", "observation_count": 2,
           "observations": [{"source": "first"}, {"source": "second"}]}
    result = normalize([row], "comment")[0]
    for key in ("native_comment_id", "canonical_comment_id", "comment_level", "parent_comment_id",
                "historical", "collected_at", "observation_count", "observations"):
        assert result[key] == row[key]
    assert result["raw"] == row
    assert result["parent_evidence_id"] == row["parent_evidence_id"]
    assert result["comment_semantic_status"] == "not_reviewed"
    assert result["usable_as_research_finding"] is False


@pytest.mark.parametrize("change", [{"synthetic": True}, {"synthetic": None}, {"evidence_id": ""},
                                    {"evidence_id": "bad id"}, {"platform": "unknown"}, {"id": ""}])
def test_invalid_canonical_source_is_not_silently_accepted(change):
    with pytest.raises(ValueError):
        normalize([parent(**change)], "video")


def test_duplicate_evidence_is_rejected_before_normalization():
    with pytest.raises(ValueError, match="Duplicate"):
        normalize([parent(), parent()], "video")


def test_duplicate_parent_observations_keep_aliases_and_resolve_comment():
    first, second = parent(evidence="v-first"), parent(evidence="v-second", collected_at="2026-11-10T00:00:00Z")
    bundle = {"products": [], "videos": normalize([first, second], "video"),
              "comments": normalize([comment("v-second")], "comment")}
    c._deduplicate(bundle)
    assert len(bundle["videos"]) == 1
    canonical = bundle["videos"][0]
    assert canonical["import_observations"] == [first, second]
    assert canonical["evidence_refs"] == ["v-first", "v-second"]
    assert bundle["comments"][0]["parent_evidence_id"] == canonical["evidence_id"]
    assert bundle["comments"][0]["original_parent_evidence_id"] == "v-second"
    assert bundle["comments"][0]["raw"]["parent_evidence_id"] == "v-second"


def test_unresolved_canonical_parent_is_an_explicit_error():
    bundle = {"products": [], "videos": normalize([parent()], "video"),
              "comments": normalize([comment("unknown-parent-evidence")], "comment")}
    with pytest.raises(ValueError, match="parent"):
        c._deduplicate(bundle)


def test_explicit_adapter_keeps_short_comments_and_rechecks_publication(tmp_path, monkeypatch):
    paths = []
    for kind, rows in [("video", [parent()]), ("comment", [comment()])]:
        path = tmp_path / (kind + ".json")
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        paths.append({"path": str(path), "kind": kind, "adapter": "museum_sample_v1"})
    monkeypatch.setattr(c, "_collect_existing", lambda *a: None)
    monkeypatch.setattr(c, "_local_export_inputs", lambda *a: [])
    seen = []
    def screen(videos, *args, **kwargs):
        seen.extend(copy.deepcopy(videos))
    monkeypatch.setattr(c, "_screen_videos", screen)
    bundle = c.collect_bundle("全国博物馆及文物衍生品", BRIEF, 1, tmp_path / "out",
                              settings={"input_paths": paths, "video_fallback": "caption"})
    assert len(bundle["comments"]) == 1 and bundle["comments"][0]["text"] == "贵"
    assert len(seen) == 1 and seen[0]["summary"] == "博物馆文物书签原始发布文案"
    assert seen[0]["relevance"] == "pending_ai_screening" and seen[0]["relevance_model"] is None
    assert bundle["videos"][0]["raw"] == parent()
    # The ordinary adapter continues its existing keyword scope behavior.
    ordinary = {"products": [], "videos": [], "comments": [], "sources": []}
    c._import_inputs(ordinary, [{**paths[1], "adapter": "standard_import"}], "全国博物馆及文物衍生品", BRIEF, "existing")
    assert ordinary["comments"] == []
