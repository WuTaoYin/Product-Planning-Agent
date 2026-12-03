"""Isolated research chat tools: no network, credentials, collectors or writes to live runs."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.pipeline import store
from mvp.services import research_chat_tools as tools, research_chat_store as chat_store


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'tools.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    old_engine, old_session = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    first = store.create(db.get_active_project_id(), "文创", "live", {"platforms": ["douyin"]}, None)
    second = store.create(db.get_active_project_id(), "文具", "live", {"platforms": ["jd"]}, None)
    def fixture_bundle(run, wave, bundle):
        store.write_json(store.run_dir(run) / f"bundle_w{wave}.json", bundle)
    yield first["id"], second["id"], tmp_path, fixture_bundle
    db.get_engine().dispose()
    db._engine, db._SessionLocal = old_engine, old_session


def row(platform, pid, price, score=None):
    return {"id": pid, "platform": platform, "price": price, "rating": score,
            "category": "文创", "synthetic": False, "text": "图案喜欢，边角容易磨损。",
            "original_text": "图案喜欢，边角容易磨损。", "raw": {"seller": "店铺"}}


def save_bundle(env):
    rid, _, _, fixture = env
    fixture(rid, 1, {"synthetic": False, "products": [{"id": "p1", "platform": "taobao", "price": 10},
        {"id": "p2", "platform": "taobao", "price": 20}, {"id": "p3", "platform": "taobao", "price": None}],
        "comments": [row("douyin", "c1", None), row("douyin", "c2", None)], "videos": [], "sources": []})
    return rid


def test_query_evidence_filters_pagination_fields_original_and_provenance(env):
    rid = save_bundle(env)
    one = tools.query_evidence(rid, "comments", wave=1, filters={"platform": "douyin", "id": {"in": ["c1", "c2"]}},
                               fields=["id", "original_text", "raw.seller"], offset=0, limit=1)
    assert one["rows"] == [{"id": "c1", "original_text": "图案喜欢，边角容易磨损。", "raw.seller": "店铺"}]
    assert one["next_cursor"] == "1" and one["total"] == 2 and one["basis"]["synthetic"] is False
    second = tools.query_evidence(rid, "comments", wave=1, fields=["id"], cursor=one["next_cursor"])
    assert second["rows"] == [{"id": "c2"}]


def test_deterministic_group_aggregate_and_histogram_keep_missing_explicit(env):
    rid = save_bundle(env)
    result = tools.aggregate_evidence(rid, "products", wave=1, group_by="platform",
        metrics=[{"op": "mean", "field": "price", "as": "average_price"}])
    assert result["rows"] == [{"platform": "taobao", "average_price": 15, "average_price_known_count": 2,
                               "average_price_missing_count": 1}]
    assert [block["type"] for block in result["blocks"]] == ["chart", "table"]
    option = result["blocks"][0]["option"]
    assert option["series"][0]["data"] == [15]
    histogram = tools.aggregate_evidence(rid, "products", wave=1, field="price", bins=5)
    assert sum(row["count"] for row in histogram["rows"]) == 2
    assert histogram["missing_records"] == 1
    assert "unknown" not in json.dumps(histogram)


def test_stage_result_verifies_registered_history_and_artifact_hash(env):
    rid, _, _, _ = env
    root = store.run_dir(rid)
    sid = "a" * 32
    history = root / "history" / f"wave1_{sid}.json"
    history.parent.mkdir(exist_ok=True)
    payload = {"title": "已有结果", "evidence": 2}
    rows = [{"name": "文创书签"}]
    envelope = {"payload": payload, "rows": rows}
    structured = root / "artifacts" / "wave1.json"
    structured.parent.mkdir(exist_ok=True)
    structured.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    store.write_json(history, {"snapshot_id": sid, "stage": "wave1", **envelope})
    def register(state):
        state["artifacts"] = [{"id": "artifact", "stage": "wave1", "snapshot_id": sid,
            "media_type": "application/json", "path": str(structured), "sha256": hashlib.sha256(structured.read_bytes()).hexdigest()}]
    store.mutate(rid, register)
    assert tools.stage_result(rid, "wave1")["rows"] == rows
    with pytest.raises(chat_store.ChatError, match="版本"):
        tools.stage_result(rid, "wave1", "b" * 32)
    structured.write_text("tampered", encoding="utf-8")
    with pytest.raises(chat_store.ChatError, match="哈希"):
        tools.stage_result(rid, "wave1")


def test_oversized_stage_result_is_rejected_before_json_parse(env):
    rid, _, _, _ = env
    root = store.run_dir(rid)
    sid = "c" * 32
    history = root / "history" / f"large_{sid}.json"
    history.parent.mkdir(exist_ok=True)
    history.write_bytes(b"{" + b" " * tools.MAX_STAGE_RESULT_BYTES)
    structured = root / "artifacts" / "large.json"
    structured.parent.mkdir(exist_ok=True)
    structured.write_bytes(b"{" + b" " * tools.MAX_STAGE_RESULT_BYTES)
    store.mutate(rid, lambda state: state.update(artifacts=[{"id": "large", "stage": "large",
        "snapshot_id": sid, "media_type": "application/json", "path": str(structured)}]))
    with pytest.raises(chat_store.ChatError) as error:
        tools.stage_result(rid, "large")
    assert error.value.code == "CHAT_STAGE_RESULT_TOO_LARGE"
    assert "query_evidence" in str(error.value)


def test_chat_tool_run_binding_and_cancellation_guard(env):
    rid, other, _, _ = env
    handler = tools.ToolHandler(rid)
    with pytest.raises(chat_store.ChatError, match="当前研究任务"):
        handler("research_context", {"run_id": other})
    import threading
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(chat_store.ChatError, match="停止"):
        tools.ToolHandler(rid, cancel_event=cancelled)("research_context", {})


def test_analysis_permission_blocks_actions_before_side_effects_or_saved_result(env, monkeypatch):
    rid = save_bundle(env)
    calls = []
    monkeypatch.setattr(tools, "research_action", lambda *args, **kwargs: calls.append(args) or {"ok": True})
    args = {"action": "cancel"}
    key = hashlib.sha256(json.dumps({"name": "research_action", "args": args}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    handler = tools.ToolHandler(rid, permission_mode="read_only", memo={key: {"ok": True}})
    context = handler("research_context", {})
    assert context["permission_mode"] == "read_only" and context["supported_actions"] == {}
    assert handler("query_evidence", {"wave": 1})["total"] == 2
    assert handler("publish_block", {"type": "markdown", "content": "独立分析内容"})["block"]["type"] == "markdown"
    for action in ("cancel", "fork", "reconcile_action"):
        with pytest.raises(chat_store.ChatError) as denied:
            handler("research_action", {"action": action})
        assert denied.value.status == 403 and denied.value.code == "CHAT_PERMISSION_DENIED"
    assert calls == [] and handler.memo == {key: {"ok": True}}
    with pytest.raises(chat_store.ChatError):
        tools.ToolHandler(rid, permission_mode="unexpected")


def test_publish_validates_chart_spec_and_sandboxes_html_as_attachment(env):
    rid, _, _, _ = env
    with pytest.raises(chat_store.ChatError, match="可执行"):
        tools.publish_block(rid, "chart", spec={"tooltip": {"formatter": "function (){}"}})
    block = tools.publish_block(rid, "html", title="分析补充", content="<script>alert(1)</script>")["block"]
    preview = tools.get_attachment(rid, block["attachment"]["id"], preview=True)
    assert preview["sandbox_required"] is True
    assert Path(preview["path"]).read_text(encoding="utf-8") == "<script>alert(1)</script>"
    assert Path(preview["path"]).is_relative_to(store.run_dir(rid))


def test_attachment_extracts_xlsx_docx_pdf_text_without_executing_macros(env):
    rid, _, _, _ = env
    workbook_bytes = None
    from io import BytesIO
    from openpyxl import Workbook
    workbook = Workbook()
    workbook.active.title = "报价"
    workbook.active.append(["品类", "价格"])
    workbook.active.append(["书签", 29.5])
    target = BytesIO()
    workbook.save(target)
    workbook.close()
    workbook_bytes = target.getvalue()
    xlsx = tools.upload_attachment(rid, "报价.xlsx", workbook_bytes)["attachment"]
    assert xlsx["extraction"]["status"] == "extracted"
    assert "书签" in xlsx["extraction"]["text"]
    docx_bytes = BytesIO()
    from docx import Document
    doc = Document()
    doc.add_paragraph("人工报价说明")
    doc.save(docx_bytes)
    docx = tools.upload_attachment(rid, "说明.docx", docx_bytes.getvalue())["attachment"]
    assert "人工报价说明" in docx["extraction"]["text"]
    pdf = tools.upload_attachment(rid, "报告.pdf", b"%PDF-1.7 not a real PDF")["attachment"]
    assert pdf["extraction"]["status"] == "extraction_failed"


def test_research_context_never_reports_fake_collection_and_uses_current_run(env):
    rid = save_bundle(env)
    context = tools.research_context(rid)
    assert context["id"] == rid
    assert context["evidence"][0]["counts"]["comments"] == 2
    assert context["evidence"][0]["synthetic"] is False
    assert context["ui_href"].endswith(rid)


def test_research_context_reports_independent_questionnaire_wave_settings(env):
    rid, _, _, _ = env
    def configure(state):
        state["settings"].update(survey_enabled=False, survey_enabled_wave2=True)
        state["selected"] = "冰箱贴"
        state["questionnaire"] = {"status": "ready", "version": 1}
        state["questionnaire_wave2"] = {"status": "ready", "version": 2}
        state["results"].update(survey={"status": "disabled"}, survey_wave2={"status": "ready"})
        state["survey_source"] = {"original_filename": "wave1.xlsx", "sheet_name": "第一波", "answer_version": 1}
        state["survey_source_wave2"] = {"original_filename": "wave2.xlsx", "sheet_name": "第二波", "answer_version": 3}
    store.mutate(rid, configure)

    context = tools.research_context(rid)["questionnaire"]

    assert context["settings_are_independent"] is True
    assert context["wave1"]["enabled"] is False
    assert context["wave1"]["answer_status"] == "disabled"
    assert context["wave1"]["source"]["original_filename"] == "wave1.xlsx"
    assert context["wave2"]["enabled"] is True
    assert context["wave2"]["answer_status"] == "ready"
    assert context["wave2"]["source"]["original_filename"] == "wave2.xlsx"
    assert "do not wait" in context["disabled_behavior"]


def test_public_search_returns_explicit_failure_without_fabricating_results(monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError("no network")
    monkeypatch.setattr(tools, "urlopen", fail)
    result = tools.web_search("测试市场")
    assert result["status"] == "failed" and result["results"] == []
    assert "不能据此编造" in result["note"]


def test_public_search_uses_rss_when_html_search_is_challenged(monkeypatch):
    class Response:
        def __init__(self, status, body):
            self.status, self.body = status, body
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, _limit):
            return self.body
    def search(request, timeout):
        if "duckduckgo" in request.full_url:
            return Response(202, b"challenge")
        return Response(200, b'<rss><channel><item><title>Official guide</title><link>https://example.org/guide</link></item></channel></rss>')
    monkeypatch.setattr(tools, "urlopen", search)
    result = tools.web_search("guide", 3)
    assert result["status"] == "success"
    assert result["source"] == "bing_public_rss"
    assert result["results"] == [{"title": "Official guide", "url": "https://example.org/guide"}]
    assert result["research_evidence"] is False


def test_aggregate_multilabel_pains_counts_each_evidence_once_per_label(env):
    rid, _, _, fixture = env
    fixture(rid, 1, {"products": [], "videos": [], "comments": [
        {"id": "c1", "pain_points": ["磨损", "磨损", "包装"]},
        {"id": "c2", "pain_points": ["磨损"]}]})
    result = tools.aggregate_evidence(rid, "comments", wave=1, group_by=["pain_points"], metrics=["count"])
    assert {row["pain_points"]: row["count"] for row in result["rows"]} == {"磨损": 2, "包装": 1}
    assert result["denominator"] == 2


def test_aggregate_rejects_mixed_sales_windows_and_units(env):
    rid, _, _, fixture = env
    fixture(rid, 1, {"products": [{"id": "p1", "sales": 20, "sales_metric": "purchasers_display", "sales_window": "unspecified"},
        {"id": "p2", "sales": 30, "sales_metric": "units_sold_display", "sales_window": "30d"}], "comments": [], "videos": []})
    with pytest.raises(chat_store.ChatError, match="口径或时间窗"):
        tools.aggregate_evidence(rid, "products", wave=1, metrics=[{"op": "sum", "field": "sales"}])
    separated = tools.aggregate_evidence(rid, "products", wave=1, group_by=["sales_metric", "sales_window"], metrics=[{"op": "sum", "field": "sales"}])
    assert sorted(row["sum_sales"] for row in separated["rows"]) == [20, 30]


def test_real_source_retry_engine_preserves_original_snapshot_then_dispatches(env, monkeypatch):
    from mvp.services import dsh_dispatch
    rid = save_bundle(env)
    def ready(state):
        state.update(status="waiting_sources", category_scope={"status": "confirmed"})
        state["results"].update(wave1={"old": True}, survey={"status": "ready"})
    store.mutate(rid, ready)
    before = (store.run_dir(rid) / "bundle_w1.json").read_bytes()
    calls = []
    monkeypatch.setattr(dsh_dispatch, "submit", lambda target, operation: calls.append((target, operation)) or {"accepted": True})
    result = tools.research_action(rid, "retry_sources", {"wave": 1, "platforms": ["douyin"]})
    current = store.get(rid)
    assert result["forked"] is False and calls == [(rid, "resume")]
    assert current["source_retry_request"]["platforms"] == ["douyin"]
    assert Path(current["source_retry_request"]["snapshot_path"]).read_bytes() == before
    assert current["results"]["survey"] == {"status": "ready"} and "wave1" not in current["results"]


def test_terminal_supplement_forks_without_touching_original_business_state(env, monkeypatch):
    from mvp.services import dsh_dispatch
    rid = save_bundle(env)
    def completed(state):
        state.update(status="completed", category_scope={"status": "confirmed", "category": "文创"}, selected="书签")
        state["results"]["wave1"] = {"kept": True}
    store.mutate(rid, completed)
    original = store.get(rid)
    monkeypatch.setattr(dsh_dispatch, "submit", lambda target, operation: {"accepted": True, "run_id": target, "operation": operation})
    result = tools.research_action(rid, "retry_sources", {"wave": 2, "platforms": ["douyin"], "reason": "补充实际评论"})
    assert result["forked"] is True and result["run_id"] != rid
    assert result["parent_run_id"] == rid and result["ui_href"].endswith(result["run_id"])
    assert store.get(rid) == original
    child = store.get(result["run_id"])
    assert child["project_id"] == original["project_id"] and child["results"] == {}
    assert child["fork_origin"]["run_id"] == rid
    assert tools.research_context(rid)["forked_runs"][0]["run_id"] == child["id"]


def test_import_attachment_uses_existing_invalidation_and_preserves_binary(env):
    rid, _, _, _ = env
    attachment = tools.upload_attachment(rid, "人工评论.csv", "id,text\nc1,原始评价".encode())["attachment"]
    before = Path(tools.get_attachment(rid, attachment["id"])["path"]).read_bytes()
    result = tools.research_action(rid, "import_attachment", {"attachment_id": attachment["id"], "kind": "comment", "platform": "用户导入"})
    current = store.get(rid)
    assert len(current["inputs"]) == 1
    assert Path(current["inputs"][0]["path"]).read_bytes() == before
    assert current["inputs"][0]["chat_attachment_id"] == attachment["id"]
    assert result["result"]["input"]["kind"] == "comment"


def test_side_effect_tool_call_is_idempotent_even_when_runtime_repeats(env, monkeypatch):
    rid, _, _, _ = env
    calls = []
    monkeypatch.setattr(tools, "research_action", lambda *a, **k: calls.append((a, k)) or {"action": "cancel", "run_id": rid})
    handler = tools.ToolHandler(rid)
    one = handler("research_action", {"action": "cancel", "parameters": {}})
    two = handler("research_action", {"action": "cancel", "parameters": {}})
    assert len(calls) == 1 and two["replayed_saved_result"] is True
    assert one["run_id"] == rid


def test_file_publication_generates_real_docx_xlsx_and_text_cells_are_not_formulas(env):
    rid, _, _, _ = env
    word = tools.publish_block(rid, "file", filename="追问说明.docx", title="研究说明", content="# 证据解释\n这段说明基于已保存证据。")
    path = Path(tools.get_attachment(rid, word["block"]["attachment"]["id"])["path"])
    from docx import Document
    assert any(p.text == "证据解释" for p in Document(path).paragraphs)
    spreadsheet = tools.publish_block(rid, "file", filename="补充表.xlsx", data={"columns": ["原文"], "rows": [{"原文": "=NOT_EXECUTED()"}]})
    path = Path(tools.get_attachment(rid, spreadsheet["block"]["attachment"]["id"])["path"])
    from openpyxl import load_workbook
    book = load_workbook(path, data_only=False)
    try:
        assert book.active["A2"].value == "=NOT_EXECUTED()"
        assert book.active["A2"].data_type == "s"
    finally:
        book.close()


def test_invalid_filter_and_numeric_unknowns_fail_explicitly(env):
    rid = save_bundle(env)
    with pytest.raises(chat_store.ChatError, match="须为列表"):
        tools.query_evidence(rid, "comments", wave=1, filters={"id": {"in": 1}})
    result = tools.aggregate_evidence(rid, "comments", wave=1, metrics=[{"op": "mean", "field": "rating"}])
    assert result["rows"][0]["mean_rating"] is None


def test_aggregate_does_not_publish_duplicate_visuals_before_explicit_publication(env):
    rid = save_bundle(env)
    emitted = []
    handler = tools.ToolHandler(rid, emit=lambda kind, data: emitted.append((kind, data)))
    result = handler("aggregate_evidence", {"kind": "products", "wave": 1, "group_by": ["platform"]})
    assert emitted == []
    option = result["blocks"][0]["option"]
    handler("publish_block", {"type": "chart", "title": "各平台观测数", "spec": option})
    assert [data["type"] for kind, data in emitted if kind == "block"] == ["chart"]
