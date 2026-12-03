"""Isolated persistence/runtime contract tests; no model or browser calls."""
import json
import gzip
import hashlib
import os
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp import db
from mvp.pipeline import store
from mvp.services import research_chat as chat, research_chat_store as storage


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'chat.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    old_engine, old_session = db._engine, db._SessionLocal
    db._engine = db._SessionLocal = None
    db.init_db()
    store.initialize()
    run = store.create(db.get_active_project_id(), "文创", "live", {"platforms": ["douyin"], "use_llm": False}, None)
    monkeypatch.setattr(chat, "_runtime_turn", lambda **kwargs: {"status": "completed", "session_id": "session-a", "content": "已回答"})
    yield run["id"], tmp_path
    for tid, cancellation in list(chat._cancellations.items()):
        cancellation.set()
    deadline = time.monotonic() + 4
    while any(not f.done() for f in list(chat._futures.values())) and time.monotonic() < deadline:
        time.sleep(.01)
    db.get_engine().dispose()
    db._engine, db._SessionLocal = old_engine, old_session


def complete(rid, tid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = chat.events(rid, tid)
        if result["terminal"]:
            return result
        time.sleep(.01)
    raise AssertionError("test turn failed to finish")


def test_agent_identity_is_software_facing_in_capabilities_and_turn_prompt(env, monkeypatch):
    rid, _ = env
    capabilities = chat.capabilities(rid)
    assert capabilities["runtime"]["name"] == "商品企划智能体"
    assert capabilities["provider"] == "product_research_agent"
    assert capabilities["tools"] == []
    monkeypatch.setenv("MVP_USE_DSH", "1")
    assert {"subagent", "send_message", "interrupt_agent", "list_agents"}.issubset(chat.capabilities(rid)["tools"])
    cid = chat.create_conversation(rid)["conversation"]["id"]
    turn = chat.send_message(rid, cid, "你是什么模型？", "identity")
    complete(rid, turn["turn_id"])
    value = storage.read(rid, cid)
    prompt = chat._prompt(rid, value, turn["turn_id"])
    assert "软件内的商品企划智能体" in prompt
    assert "不要以底层运行器" in prompt
    assert "底层模型型号以软件当前配置为准" in prompt
    assert "use_llm 设置" in prompt


def test_permissions_roundtrip_and_legacy_default_do_not_mutate_research(env):
    rid, _ = env
    before = store.get(rid)
    capabilities = chat.capabilities(rid)
    assert capabilities["default_permission_mode"] == "research_full"
    assert [item["value"] for item in capabilities["permission_modes"]] == ["read_only", "research_full"]
    created = chat.create_conversation(rid, permission_mode="read_only")["conversation"]
    cid = created["id"]
    assert created["permission_mode"] == "read_only"
    assert chat.get_conversation(rid, cid)["conversation"]["permission_mode"] == "read_only"
    assert chat.list_conversations(rid)["conversations"][0]["permission_mode"] == "read_only"
    changed = chat.update_permissions(rid, cid, "research_full")["conversation"]
    assert changed["permission_mode"] == "research_full"
    saved = storage.read(rid, cid)
    assert saved["permission_history"][-1]["from"] == "read_only"
    storage.mutate(rid, cid, lambda value: value.pop("permission_mode"))
    assert chat.get_conversation(rid, cid)["conversation"]["permission_mode"] == "research_full"
    with pytest.raises(chat.ChatError) as invalid:
        chat.update_permissions(rid, cid, "full-access")
    assert invalid.value.code == "CHAT_INVALID_PERMISSION_MODE"
    with pytest.raises(chat.ChatError):
        chat.create_conversation(rid, permission_mode=None)
    assert store.get(rid) == before


def test_permission_is_snapshotted_per_turn_and_enforced_by_worker(env, monkeypatch):
    rid, _ = env
    entered, release = threading.Event(), threading.Event()
    seen, executed = [], []
    monkeypatch.setattr(chat.tools, "research_action", lambda *args, **kw: executed.append((args, kw)) or {"ok": True})
    def runtime(**kwargs):
        context = kwargs["tool_handler"]("research_context", {})
        seen.append(context["permission_mode"])
        if context["permission_mode"] == "read_only":
            entered.set()
            assert release.wait(3)
            assert context["supported_actions"] == {}
            with pytest.raises(chat.ChatError) as denied:
                kwargs["tool_handler"]("research_action", {"action": "cancel"})
            assert denied.value.status == 403 and denied.value.code == "CHAT_PERMISSION_DENIED"
        else:
            assert "cancel" in context["supported_actions"]
            kwargs["tool_handler"]("research_action", {"action": "cancel"})
        return {"status": "completed", "content": "权限核验完成"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid, permission_mode="read_only")["conversation"]["id"]
    first = chat.send_message(rid, cid, "请读取已有结果", "permission-1")
    try:
        assert entered.wait(2)
        with pytest.raises(chat.ChatError) as busy:
            chat.update_permissions(rid, cid, "research_full")
        assert busy.value.status == 409
    finally:
        release.set()
    complete(rid, first["turn_id"])
    assert not executed
    chat.update_permissions(rid, cid, "research_full")
    saved = storage.read(rid, cid)
    assert saved["turns"][first["turn_id"]]["permission_mode"] == "read_only"
    assert '"permission_mode": "read_only"' in chat._prompt(rid, saved, first["turn_id"])
    second = chat.send_message(rid, cid, "执行取消", "permission-2")
    complete(rid, second["turn_id"])
    assert seen == ["read_only", "research_full"] and len(executed) == 1
    assert storage.read(rid, cid)["turns"][second["turn_id"]]["permission_mode"] == "research_full"


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement sharing behavior")
def test_atomic_conversation_write_retries_transient_permission_error(tmp_path, monkeypatch):
    path = tmp_path / "conversation.json"
    path.write_text("{}", encoding="utf-8")
    replace = storage.os.replace
    attempts = []
    def briefly_locked(source, target):
        attempts.append((source, target))
        if len(attempts) == 1:
            error = PermissionError("reader briefly holds target")
            error.winerror = 5
            raise error
        replace(source, target)
    monkeypatch.setattr(storage.os, "replace", briefly_locked)
    storage.atomic_json(path, {"ok": True})
    assert len(attempts) == 2
    assert json.loads(path.read_text(encoding="utf-8")) == {"ok": True}


def test_conversation_read_retries_a_transient_windows_sharing_violation(tmp_path, monkeypatch):
    path = tmp_path / "conversation.json"
    value = {"run_id": "fixture-run", "id": "fixture-conversation"}
    path.write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setattr(storage, "conversation_path", lambda *args: path)
    read_text = Path.read_text
    attempts = []

    def briefly_locked(candidate, *args, **kwargs):
        if candidate == path:
            attempts.append(candidate)
            if len(attempts) == 1:
                error = PermissionError("target is briefly being replaced")
                error.winerror = 32
                raise error
        return read_text(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", briefly_locked)
    assert storage.read(value["run_id"], value["id"]) == value
    assert attempts == [path, path]


def test_roundtrip_persists_outside_research_payload_and_resumes_session(env, monkeypatch):
    rid, _ = env
    before = store.get(rid)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    seen = []
    def runtime(**kwargs):
        seen.append(kwargs["session_id"])
        kwargs["emit"]("session", {"session_id": "session-kept"})
        kwargs["emit"]("text", {"text": "保留原文"})
        kwargs["emit"]("final", {"content": "保留原文"})
        return {"status": "completed", "session_id": "session-kept", "content": "保留原文"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    one = chat.send_message(rid, cid, "解读研究", "m1")
    result = complete(rid, one["turn_id"])
    assert [event["type"] for event in result["events"]].count("done") == 1
    detail = chat.get_conversation(rid, cid)
    assert detail["messages"][1]["content"] == "保留原文"
    assert detail["active_turn"] is None
    two = chat.send_message(rid, cid, "继续", "m2")
    complete(rid, two["turn_id"])
    assert seen == [None, "session-kept"]
    assert store.get(rid) == before
    assert storage.conversation_path(rid, cid).is_file()
    assert len(chat.list_conversations(rid)["conversations"]) == 1


def test_client_message_idempotency_and_conflict(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    first = chat.send_message(rid, cid, "原始问题", "request-1")
    complete(rid, first["turn_id"])
    repeated = chat.send_message(rid, cid, "原始问题", "request-1")
    assert repeated["turn_id"] == first["turn_id"]
    assert len(chat.get_conversation(rid, cid)["messages"]) == 2
    with pytest.raises(chat.ChatError, match="不同消息"):
        chat.send_message(rid, cid, "另一问题", "request-1")


@pytest.mark.parametrize("message", ["请优化当前产品", "分析"])
def test_research_keywords_use_answer_runtime_and_current_wave(env, monkeypatch, message):
    rid, _ = env
    def register_score(state):
        state["results"]["wave2"] = {"pain_ranking": [{"title": "测试样本的笔帽松动", "evidence_ids": ["fixture-review-1"]}]}
        next(row for row in state["stages"] if row["key"] == "wave2")["status"] = "completed"
    store.mutate(rid, register_score)
    calls = []

    def runtime(**kwargs):
        calls.append(json.loads(kwargs["prompt"].split("\n", 1)[1]))
        return {"status": "completed", "content": "使用当前研究的证据"}

    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    turn = chat.send_message(rid, cid, message, "research-question")
    complete(rid, turn["turn_id"])
    saved = chat.get_conversation(rid, cid)["messages"]
    assert saved[-1]["content"] == "使用当前研究的证据"
    assert saved[-1]["blocks"] == []
    assert calls[0]["user_message"] == message
    assert "fixture-review-1" in calls[0]["current_run"]["registered_results"]["wave2"]["pain_ranking"]


def test_delete_conversation_removes_history_and_archived_audit(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    audit = storage.safe_path(rid, "audit", cid, "turn-fixture", "0001-test.json.gz")
    audit.parent.mkdir(parents=True)
    audit.write_bytes(b"archive")
    assert chat.delete_conversation(rid, cid) == {"id": cid, "deleted": True}
    assert not storage.conversation_path(rid, cid).exists()
    assert not audit.parent.parent.exists()
    assert chat.list_conversations(rid)["conversations"] == []
    with pytest.raises(chat.ChatError) as error:
        chat.get_conversation(rid, cid)
    assert error.value.code == "CHAT_CONVERSATION_NOT_FOUND"


def test_delete_active_conversation_is_rejected(env, monkeypatch):
    rid, _ = env
    entered = threading.Event()
    def runtime(**kwargs):
        entered.set()
        kwargs["cancel_event"].wait(3)
        return {"status": "cancelled", "content": "已停止"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    request = chat.send_message(rid, cid, "正在回复", "delete-active")
    assert entered.wait(2)
    with pytest.raises(chat.ChatError) as error:
        chat.delete_conversation(rid, cid)
    assert error.value.status == 409 and error.value.code == "CHAT_CONVERSATION_BUSY"
    with pytest.raises(chat.ChatError) as error:
        chat.clear_conversation(rid, cid)
    assert error.value.code == "CHAT_CONVERSATION_BUSY"
    with pytest.raises(chat.ChatError) as error:
        chat.delete_turn(rid, cid, request["turn_id"])
    assert error.value.code == "CHAT_CONVERSATION_BUSY"
    chat.stop_turn(rid, request["turn_id"])
    complete(rid, request["turn_id"])
    assert chat.delete_conversation(rid, cid)["deleted"] is True


def test_delete_turn_and_clear_history_reset_model_session_context(env, monkeypatch):
    rid, _ = env
    sessions = []
    monkeypatch.setattr(chat, "_runtime_turn", lambda **kwargs: (sessions.append(kwargs["session_id"]) or {
        "status": "completed", "session_id": "provider-session", "content": "已完成"}))
    cid = chat.create_conversation(rid, permission_mode="read_only")["conversation"]["id"]
    first = chat.send_message(rid, cid, "第一条", "clear-1")
    complete(rid, first["turn_id"])
    second = chat.send_message(rid, cid, "第二条", "clear-2")
    complete(rid, second["turn_id"])
    assert sessions == [None, "provider-session"]
    audit = storage.safe_path(rid, "audit", cid, first["turn_id"], "0001-test.json.gz")
    audit.parent.mkdir(parents=True)
    audit.write_bytes(b"archive")
    chat.delete_turn(rid, cid, first["turn_id"])
    value = storage.read(rid, cid)
    assert [message["content"] for message in value["messages"]] == ["第二条", "已完成"]
    assert first["turn_id"] not in value["turns"]
    assert value["session_id"] is None and not audit.parent.exists()
    third = chat.send_message(rid, cid, "第三条", "clear-3")
    complete(rid, third["turn_id"])
    assert sessions[-1] is None
    current = chat.get_conversation(rid, cid)["conversation"]
    assert current["permission_mode"] == "read_only"
    chat.clear_conversation(rid, cid)
    value = storage.read(rid, cid)
    assert value["messages"] == [] and value["turns"] == {} and value["client_messages"] == {}
    assert value["session_id"] is None and value["permission_mode"] == "read_only"
    assert chat.list_conversations(rid)["conversations"][0]["id"] == cid
    assert chat.get_conversation(rid, cid)["messages"] == []


def test_active_conversation_stop_and_no_new_tool_after_stop(env, monkeypatch):
    rid, _ = env
    entered = threading.Event()
    def runtime(**kwargs):
        entered.set()
        assert kwargs["cancel_event"].wait(3)
        with pytest.raises(chat.ChatError, match="停止"):
            kwargs["tool_handler"]("research_context", {})
        return {"status": "cancelled", "content": "已停止"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    first = chat.send_message(rid, cid, "开始", "m1")
    assert entered.wait(2)
    with pytest.raises(chat.ChatError, match="仍在回复"):
        chat.send_message(rid, cid, "并发", "m2")
    assert chat.stop_turn(rid, first["turn_id"])["status"] == "stopping"
    result = complete(rid, first["turn_id"])
    assert result["status"] == "cancelled"
    assert chat.stop_turn(rid, first["turn_id"])["status"] == "cancelled"


def test_events_after_and_ndjson(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    turn = chat.send_message(rid, cid, "你好", "m1")
    result = complete(rid, turn["turn_id"])
    sequences = [e["sequence"] for e in result["events"]]
    assert sequences == list(range(1, len(sequences) + 1))
    remaining = list(chat.stream_events(rid, turn["turn_id"], after=2))
    assert all(json.loads(line)["sequence"] > 2 for line in remaining)
    assert json.loads(remaining[-1])["type"] == "done"


def test_dead_owner_recovery_preserves_partial_and_no_retry(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    tid, aid = "1" * 32, "2" * 32
    def queued(value):
        value["active_turn_id"] = tid
        value["messages"] = [{"id": aid, "role": "assistant", "status": "running", "content": "部分内容", "blocks": [], "attachments": []}]
        value["turns"][tid] = {"id": tid, "status": "running", "owner": {**store._current_execution_owner(), "pid": 999999999},
                                "assistant_message_id": aid, "events": []}
    storage.mutate(rid, cid, queued)
    value = chat.get_conversation(rid, cid)
    assert value["messages"][0]["status"] == "interrupted"
    assert value["messages"][0]["content"] == "部分内容"
    assert value["active_turn"] is None
    assert chat.events(rid, tid)["events"][-1]["type"] == "done"


def test_runtime_error_persists_done_and_does_not_poison_conversation(env, monkeypatch):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    def fail(**kwargs):
        raise RuntimeError("runtime unavailable")
    monkeypatch.setattr(chat, "_runtime_turn", fail)
    first = chat.send_message(rid, cid, "测试", "m1")
    result = complete(rid, first["turn_id"])
    assert result["status"] == "failed"
    assert result["events"][-2]["type"] == "error"
    assert result["events"][-1]["type"] == "done"
    assert chat.get_conversation(rid, cid)["active_turn"] is None


def test_legacy_stream_close_race_is_hidden_only_when_completed_marker_is_persisted(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    request = chat.send_message(rid, cid, "历史收口误报", "legacy-stream-close")
    result = complete(rid, request["turn_id"])
    value = storage.read(rid, cid)
    turn = value["turns"][request["turn_id"]]
    assistant = next(message for message in value["messages"] if message["id"] == turn["assistant_message_id"])
    assistant["content"] = "已经完成的回答"
    assistant["status"] = "failed"
    turn.update(status="failed", runtime_summary={"process_exit_code": 0}, error={
        "code": "STREAM_DID_NOT_CLOSE", "message": "研究助手本轮未完整完成，请查看实际工具结果后继续。"})
    turn["events"].append({"sequence": len(turn["events"]) + 1, "type": "status", "turn_id": turn["id"],
                           "data": {"phase": "turn_end", "reason": {"kind": "completed"}}})
    storage.atomic_json(storage.conversation_path(rid, cid), value)

    shown = chat.get_conversation(rid, cid)
    displayed = next(message for message in shown["messages"] if message["id"] == assistant["id"])
    assert displayed["status"] == "completed"
    assert "error" not in displayed


def test_incomplete_stream_close_error_remains_visible(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    request = chat.send_message(rid, cid, "真实未完成", "incomplete-stream-close")
    complete(rid, request["turn_id"])
    value = storage.read(rid, cid)
    turn = value["turns"][request["turn_id"]]
    assistant = next(message for message in value["messages"] if message["id"] == turn["assistant_message_id"])
    assistant["status"] = "failed"
    turn.update(status="failed", runtime_summary={"process_exit_code": 0}, error={
        "code": "STREAM_DID_NOT_CLOSE", "message": "接收流未完整结束。"})
    storage.atomic_json(storage.conversation_path(rid, cid), value)

    displayed = next(message for message in chat.get_conversation(rid, cid)["messages"]
                     if message.get("turn_id") == request["turn_id"] and message["role"] == "assistant")
    assert displayed["status"] == "failed"
    assert displayed["error"] == {"code": "CHAT_STREAM_INTERRUPTED",
                                   "message": "回答连接中断，已保留已生成内容；请重新发送问题。"}


def test_runtime_timeout_and_provider_error_keep_exact_public_reason(env, monkeypatch):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    def runtime(**kwargs):
        error = {"code": "MODEL_NOT_CONFIGURED", "message": "请先配置DeepSeek接口"}
        kwargs["emit"]("error", error)
        return {"status": "timed_out", "error": error, "content": "部分回答"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    request = chat.send_message(rid, cid, "尝试回复", "m1")
    result = complete(rid, request["turn_id"])
    assert result["status"] == "timeout"
    errors = [event for event in result["events"] if event["type"] == "error"]
    assert len(errors) == 1 and errors[0]["data"]["code"] == "MODEL_NOT_CONFIGURED"
    assert errors[0]["data"]["message"] == "请先配置DeepSeek接口"
    assert result["events"][-1]["data"]["status"] == "timeout"


def test_large_tool_audits_are_archived_and_legacy_turns_compact_on_write(env, monkeypatch):
    rid, _ = env
    payload = {"stage": "large", "rows": [{"text": "evidence" * 300_000}]}
    monkeypatch.setattr(chat.tools, "stage_result", lambda *_args, **_kwargs: payload)
    def runtime(**kwargs):
        kwargs["tool_handler"]("stage_result", {"stage": "large"})
        return {"status": "completed", "content": "已读取阶段结果"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    request = chat.send_message(rid, cid, "读取大型阶段", "large-stage")
    complete(rid, request["turn_id"])
    value = storage.read(rid, cid)
    turn = value["turns"][request["turn_id"]]
    audit = turn["tool_audit"][-1]["data"]
    archive = audit["_audit_archive"]
    archived = storage.safe_path(rid, *Path(archive["path"]).parts).read_bytes()
    raw = gzip.decompress(archived)
    assert hashlib.sha256(raw).hexdigest() == archive["sha256"]
    assert len(json.loads(raw)["rows"]) == 1
    assert len(json.dumps(audit, ensure_ascii=False).encode("utf-8")) < 2_000

    legacy = storage.read(rid, cid)
    legacy["turns"][request["turn_id"]]["tool_audit"].append({
        "phase": "result", "name": "stage_result", "time": store.utcnow(), "data": payload})
    storage.atomic_json(storage.conversation_path(rid, cid), legacy)
    before = storage.conversation_path(rid, cid).stat().st_size
    storage.mutate(rid, cid, lambda current: current.update(title="已压缩"))
    after = storage.conversation_path(rid, cid).stat().st_size
    assert before > 1_000_000 and after < 100_000


def test_default_chat_timeout_is_thirty_minutes_and_environment_override_is_preserved(env, monkeypatch):
    rid, _ = env
    timeouts = []
    monkeypatch.setattr(chat, "_runtime_turn", lambda **kwargs: (timeouts.append(kwargs["timeout"]) or
        {"status": "completed", "content": "完成"}))
    cid = chat.create_conversation(rid)["conversation"]["id"]
    first = chat.send_message(rid, cid, "默认超时", "timeout-default")
    complete(rid, first["turn_id"])
    assert timeouts[-1] == 1800
    monkeypatch.setenv("RESEARCH_CHAT_TIMEOUT_SECONDS", "2400")
    second = chat.send_message(rid, cid, "自定义超时", "timeout-configured")
    complete(rid, second["turn_id"])
    assert timeouts[-1] == 2400


def test_old_event_delivery_failure_gets_actionable_message_on_history_read(env):
    rid, _ = env
    cid = chat.create_conversation(rid)["conversation"]["id"]
    request = chat.send_message(rid, cid, "旧请求", "old-error")
    tid = request["turn_id"]

    def legacy_failure(value):
        turn = value["turns"][tid]
        turn.update(status="failed", finished_at=store.utcnow(), error={
            "code": "EVENT_DELIVERY_FAILED",
            "message": "研究助手本轮未完整完成，请查看实际工具结果后继续。",
        })
        assistant = next(message for message in value["messages"] if message["id"] == turn["assistant_message_id"])
        assistant["status"] = "failed"

    storage.mutate(rid, cid, legacy_failure)

    assistant = chat.get_conversation(rid, cid)["messages"][1]
    assert assistant["error"]["code"] == "EVENT_DELIVERY_FAILED"
    assert "聊天记录保存失败" in assistant["error"]["message"]
    assert "请重试发送" in assistant["error"]["message"]


def test_tools_emit_chart_and_tool_audit_without_overwriting_results(env, monkeypatch):
    rid, _ = env
    def runtime(**kwargs):
        result = kwargs["tool_handler"]("publish_block", {"type": "chart", "title": "观测", "spec": {"series": [{"type": "bar", "data": [1, 2]}]}})
        kwargs["emit"]("tool_call", {"name": "publish_block"})
        kwargs["emit"]("tool_result", {"name": "publish_block", "result": result})
        return {"status": "completed", "content": "已生成"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    turn = chat.send_message(rid, cid, "画图", "m1")
    result = complete(rid, turn["turn_id"])
    assert "block" in [event["type"] for event in result["events"]]
    block = chat.get_conversation(rid, cid)["messages"][1]["blocks"][0]
    assert block["type"] == "chart" and block["option"]["series"][0]["data"] == [1, 2]
    value = storage.read(rid, cid)
    assert [a["phase"] for a in value["turns"][turn["turn_id"]]["tool_audit"]] == ["start", "result"]
    assert store.get(rid)["results"] == {}


def test_attachment_roundtrip_context_and_foreign_run_rejection(env, monkeypatch):
    rid, _ = env
    attachment = chat.upload_attachment(rid, "../原文.txt", "这是附件原文".encode())["attachment"]
    assert attachment["name"] == "原文.txt"
    captured = []
    def runtime(**kwargs):
        captured.append(kwargs["prompt"])
        return {"status": "completed", "content": "已读文本"}
    monkeypatch.setattr(chat, "_runtime_turn", runtime)
    cid = chat.create_conversation(rid)["conversation"]["id"]
    turn = chat.send_message(rid, cid, "看文本", "m1", [attachment["id"]])
    complete(rid, turn["turn_id"])
    assert "这是附件原文" in captured[0]
    assert Path(chat.get_attachment(rid, attachment["id"])["path"]).read_text("utf-8") == "这是附件原文"
    other = store.create(db.get_active_project_id(), "文具", "live", {}, None)
    with pytest.raises(chat.ChatError):
        chat.get_attachment(other["id"], attachment["id"])


@pytest.mark.parametrize("cid", ["../escape", "1" * 31, "../../", "x" * 32])
def test_invalid_identifiers_fail_closed(env, cid):
    with pytest.raises(chat.ChatError):
        chat.get_conversation(env[0], cid)
