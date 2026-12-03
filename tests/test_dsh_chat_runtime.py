"""Offline contracts for the pinned, multi-turn research chat runtime."""
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from mvp.services import dsh_chat_runtime as chat
from mvp.services import research_chat_tools as research_tools

SID = "session-11111111-2222-4333-8444-555555555555"
KEY = "TEST_ONLY_CREDENTIAL_001_0000"


def test_runtime_instructions_respect_conversation_permission_mode():
    task = chat._task('本轮 permission_mode 为 read_only')
    assert "遵守本轮 permission_mode" in task
    assert "仅分析模式不执行研究变更" in task
    assert "业务权限完整" not in task
    assert "permission mode allows it" in chat._DESCRIPTIONS["research_action"]
    assert "distinct_count" in task and "大型阶段结果" in task
    assert chat.DEFAULT_TIMEOUT == 1800


class Input(io.StringIO):
    value = ""

    def close(self):
        self.value = self.getvalue()
        super().close()


class DelayedCloseInput(Input):
    def __init__(self, release):
        super().__init__()
        self.release = release
        self.close_started = threading.Event()

    def close(self):
        self.value = self.getvalue()
        self.close_started.set()
        self.release.wait(10)
        super().close()


class Process:
    def __init__(self, events, *, code=0, running=False, stderr="", stdout=None, stdin=None):
        self.stdin = stdin or Input()
        self.stdout = stdout or io.StringIO("".join((json.dumps(e, ensure_ascii=False) if isinstance(e, dict) else e) + "\n"
                                                    for e in events))
        self.stderr = io.StringIO(stderr)
        self.returncode = None if running else code
        self.pid = 9876
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed, self.returncode = True, -9


def events(*, identity=SID, reason=None, text="已按本次证据完成回答。"):
    return [{"type": "session", "sessionId": identity},
            {"type": "tool_call", "callId": "skill-1", "tool": "skill",
             "input": {"name": chat.SKILL_NAME}},
            {"type": "tool_result", "callId": "skill-1", "status": "completed", "result": "skill loaded"},
            {"type": "thinking", "text": "private reasoning must not be projected"},
            {"type": "text", "text": "已检查研究证据。"},
            {"type": "final", "sessionId": identity, "reason": reason or {"kind": "completed"}, "text": text}]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    skill = tmp_path / "integrations/dsh/skills" / chat.SKILL_NAME / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: product-research-chat\ndescription: fixture\n---\nFixture", encoding="utf-8")
    helper = SimpleNamespace(
        find_node=lambda: Path("node.exe"),
        check_runtime=lambda workspace, node: {"dsh_version": chat.DSH_VERSION, "dsh_bin": "pinned-dsh/lib/bin.js"},
        child_environment=lambda workspace, node, env: ({"PATH": "fixture", "DEEPSEEK_API_KEY": KEY}, (KEY,)),
        _terminate_tree=lambda process: process.kill(),
    )
    monkeypatch.setattr(chat, "_helpers", lambda workspace: helper)
    monkeypatch.setattr(chat.llm_client, "get_llm_config", lambda: {
        "configured": True, "provider": "deepseek", "api_key": KEY,
        "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"})
    calls, processes = [], []

    def install(stream=None, stdout=None, **options):
        def popen(command, **kwargs):
            process = Process(events() if stream is None else stream, stdout=stdout, **options)
            calls.append((command, kwargs))
            processes.append(process)
            return process
        monkeypatch.setattr(chat.subprocess, "Popen", popen)

    install()
    emitted = []

    def run(**kwargs):
        values = {"prompt": "请比较两个产品方向并画图。", "workspace": tmp_path,
                  "tool_handler": lambda name, arguments: {"ok": True},
                  "emit": lambda kind, data: emitted.append((kind, data)),
                  "cancel_event": threading.Event(), "conversation_id": "conversation-fixture"}
        values.update(kwargs)
        return chat.run_turn(**values)

    return SimpleNamespace(workspace=tmp_path, run=run, emitted=emitted, calls=calls,
                           processes=processes, install=install, helper=helper)


def test_new_and_followup_turns_reuse_exact_persisted_session_without_cli_history(isolated):
    first = isolated.run()
    assert first["status"] == "completed" and first["session_id"] == SID
    assert "--session-id" not in isolated.calls[0][0]
    second = isolated.run(prompt="再分平台比较。", session_id=first["session_id"])
    assert second["status"] == "completed"
    command, options = isolated.calls[-1]
    assert command[command.index("--session-id") + 1] == SID
    assert command[-1] == "-" and "再分平台比较" not in command
    assert options["shell"] is False and options["cwd"] == str(isolated.workspace)
    assert options["env"]["DSH_HOME"] == str(isolated.workspace / ".local/dsh-chat-home")
    assert options["env"]["DSH_PERMISSION_MODE"] == "workspace-write"
    assert command[command.index("--approval-policy") + 1] == "never"
    assert isolated.processes[-1].stdin.value.endswith("再分平台比较。")
    assert "[REDACTED]" not in second["content"]


def test_patch_exposes_full_business_action_tools_but_no_shell_or_secret(isolated):
    result = isolated.run()
    command, options = isolated.calls[0]
    patch = Path(command[command.index("--patch") + 1]).read_text(encoding="utf-8")
    assert "软件内的商品企划智能体" in patch
    assert "不要把底层运行器" in patch
    assert "回答身份问题时使用软件 Agent 身份" in isolated.processes[-1].stdin.value
    assert "name: '@deepseek-ai/dsh-mcp-client'" in patch
    assert "toolCallTimeoutMs: 600000" in patch
    assert "DSH_CHAT_MCP_TOKEN" in patch and options["env"]["DSH_CHAT_MCP_TOKEN"] not in patch
    assert KEY not in patch and KEY not in json.dumps(result)
    for plugin in ("tool-fs", "tool-bash", "tool-pwsh", "tool-web", "agent-instructions"):
        assert f"- id: {plugin}\n  disabled: true" in patch
    assert "- id: tool-subagent-fork\n  disabled: true" in patch
    assert "- id: tool-subagent\n  disabled: true" not in patch
    assert "- id: tool-subagent-control\n  disabled: true" not in patch
    assert "- id: tool-subagent\n  config:\n    provider: spawn" in patch
    assert "maxDepth: 1\n    agentPreset: product-research-chat-child" in patch
    assert "@deepseek-ai/dsh-agent-preset-registry" in patch
    assert "@deepseek-ai/dsh-agent-preset" in patch
    assert patch.count("name: '@deepseek-ai/dsh-mcp-client'") == 2
    child_preset = patch.split("- id: research-chat-child-agent-preset", 1)[1]
    assert "product-research-chat-child" in child_preset
    assert "research-chat-child-system-prompt" not in child_preset
    assert "dsh-system-prompt" not in child_preset
    assert "@deepseek-ai/dsh-mcp-client" in child_preset
    assert "DSH_CHAT_MCP_TOKEN" in child_preset
    assert "tool-bash" not in child_preset and "tool-fs" not in child_preset
    assert result["analysis_model"] == "deepseek-chat" and result["execution_model"] == "deepseek-flash"


@pytest.mark.parametrize("tool", sorted(chat._SUBAGENT_TOOLS))
def test_managed_subagent_tools_pass_the_runtime_event_allowlist(isolated, tool):
    stream = events()
    stream.insert(-1, {"type": "tool_call", "callId": "child-1", "tool": tool,
                       "input": {"task": "核对当前研究的来源分布"}})
    isolated.install(stream)

    result = isolated.run()

    assert result["status"] == "completed"
    projected = [data for kind, data in isolated.emitted if kind == "tool_call"]
    assert any(item.get("tool") == tool for item in projected)


def test_step_events_keep_final_lossless_and_hide_reasoning_and_credentials(isolated):
    isolated.install(events(text="完整答案 " + KEY + " Bearer private-access-token"))
    result = isolated.run()
    assert result["status"] == "completed"
    assert result["step_stream"] is True and "[REDACTED]" in result["content"]
    assert not any(kind == "thinking" for kind, _ in isolated.emitted)
    assert "private reasoning" not in json.dumps(isolated.emitted)
    assert KEY not in json.dumps(isolated.emitted) and "private-access-token" not in json.dumps(isolated.emitted)
    assert isolated.emitted[-1][0] == "final"
    assert next(data for kind, data in isolated.emitted if kind == "session")["session_id"] == SID


def test_successful_final_is_not_failed_when_child_holds_stdout_open(isolated):
    release = threading.Event()

    class DelayedEof(io.StringIO):
        def readline(self, size=-1):
            line = super().readline(size)
            if not line:
                release.wait(5)
            return line

    output = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events())
    isolated.install(stdout=DelayedEof(output))
    try:
        result = isolated.run()
        assert result["status"] == "completed"
        assert result["error"] is None
    finally:
        release.set()


def test_successful_final_is_not_failed_when_stdin_close_lags_after_child_exit(isolated):
    release = threading.Event()
    stdin = DelayedCloseInput(release)
    isolated.install(stdin=stdin)
    try:
        result = isolated.run()
        assert stdin.close_started.is_set()
        assert result["status"] == "completed"
        assert result["error"] is None
    finally:
        release.set()


@pytest.mark.parametrize("stream,code,expected", [
    (events(reason={"kind": "error", "error": {"code": "MODEL_FAIL", "message": "模型请求失败"}}), 1, "AGENT_NOT_COMPLETED"),
    (events(), 1, "AGENT_NOT_COMPLETED"),
    (events()[:-1], 0, "AGENT_NOT_COMPLETED"),
    ([*events(), {"type": "text", "text": "after final"}], 0, "AGENT_NOT_COMPLETED"),
    (["not JSON", *events()], 0, "INVALID_NDJSON"),
    ([events()[0], *events()], 0, "DUPLICATE_SESSION_EVENT"),
])
def test_nonzero_error_incomplete_or_malformed_turns_never_claim_success(isolated, stream, code, expected):
    isolated.install(stream, code=code)
    result = isolated.run()
    assert result["status"] == "failed" and result["error"]["code"] == expected


def test_resume_mismatch_fails_without_falling_back_to_new_session(isolated):
    result = isolated.run(session_id="session-another")
    assert result["status"] == "failed" and result["error"]["code"] == "SESSION_ID_MISMATCH"
    assert len(isolated.calls) == 1


def test_unknown_session_runtime_error_is_preserved_as_failure(isolated):
    isolated.install([{"type": "error", "message": 'session "unknown" does not exist'}], code=1)
    result = isolated.run(session_id="unknown")
    assert result["status"] == "failed" and "does not exist" in result["error"]["message"]
    assert result["session_id"] == "unknown"


def test_cancel_before_launch_does_not_read_config_or_start_process(isolated, monkeypatch):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(chat, "_helpers", lambda _: pytest.fail("runtime prepared after cancellation"))
    result = isolated.run(cancel_event=cancel)
    assert result["status"] == "cancelled" and not isolated.calls


def test_cancel_during_turn_terminates_process_and_reports_saved_session(isolated):
    cancel = threading.Event()
    isolated.install(events()[:-1], running=True)

    def emit(kind, data):
        if kind == "text":
            cancel.set()

    result = isolated.run(cancel_event=cancel, emit=emit)
    assert result["status"] == "cancelled" and result["session_id"] == SID
    assert isolated.processes[0].killed


def test_timeout_terminates_without_retry_or_fabricated_completion(isolated):
    isolated.install(events()[:-1], running=True)
    result = isolated.run(timeout=1)
    assert result["status"] == "timed_out" and result["error"]["code"] == "TIMEOUT"
    assert isolated.processes[0].killed and len(isolated.calls) == 1


def test_unexpected_native_tool_never_passes_as_success(isolated):
    stream = events()
    stream.insert(2, {"type": "tool_call", "tool": "pwsh", "input": {"command": "untrusted"}})
    isolated.install(stream)
    result = isolated.run()
    assert result["status"] == "failed" and result["error"]["code"] == "UNEXPECTED_TOOL"


def test_event_delivery_failure_is_a_failed_turn(isolated):
    def emit(kind, data):
        raise OSError("consumer disconnected")
    result = isolated.run(emit=emit)
    assert result["status"] == "failed" and result["error"]["code"] == "EVENT_DELIVERY_FAILED"


@pytest.mark.parametrize("changes,expected", [
    ({"session_id": "../secrets"}, "INVALID_SESSION_ID"),
    ({"conversation_id": "../escape"}, "INVALID_CONVERSATION_ID"),
    ({"timeout": float("nan")}, "INVALID_TIMEOUT"),
    ({"prompt": " "}, "INVALID_PROMPT"),
])
def test_invalid_invocation_never_launches(isolated, changes, expected):
    result = isolated.run(**changes)
    assert result["status"] == "failed" and result["error"]["code"] == expected
    assert not isolated.calls


def rpc(gateway, method, params=None):
    status, value = gateway.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    assert status == 200
    return value["result"]


def tool(gateway, name, arguments):
    result = rpc(gateway, "tools/call", {"name": name, "arguments": arguments})
    return result, json.loads(result["content"][0]["text"])


def test_mcp_schema_fixed_and_actions_mutating_not_read_only():
    calls = []
    with chat._Gateway(lambda name, args: calls.append((name, args)) or {"ok": True},
                       chat._Projection(lambda *_: None), threading.Event()) as gateway:
        schemas = rpc(gateway, "tools/list")["tools"]
        assert {row["name"] for row in schemas} == set(chat.TOOL_SCHEMAS)
        action = next(row for row in schemas if row["name"] == "research_action")
        assert action["annotations"]["readOnlyHint"] is False
        assert action["inputSchema"]["additionalProperties"] is False
        result, value = tool(gateway, "research_action", {"action": "retry_sources", "parameters": {"wave": 2, "platforms": ["jd"]}})
        assert not result["isError"] and value["ok"] is True
        assert calls == [("research_action", {"action": "retry_sources", "parameters": {"wave": 2, "platforms": ["jd"]}})]
        action["inputSchema"]["properties"]["action"]["type"] = "boolean"
        assert chat.TOOL_SCHEMAS["research_action"]["properties"]["action"]["type"] == "string"


@pytest.mark.parametrize("name,arguments", [
    ("query_evidence", {"limit": 200}),
    ("query_evidence", {"fields": [f"field_{index}" for index in range(40)]}),
    ("aggregate_evidence", {"metrics": [{"op": "count", "as": f"count_{index}"} for index in range(12)]}),
    ("aggregate_evidence", {"field": "price", "bins": 30}),
    ("web_search", {"query": "x" * 400}),
])
def test_mcp_exact_limits_are_accepted_by_real_business_tools(monkeypatch, name, arguments):
    monkeypatch.setattr(research_tools, "evidence_rows", lambda *_args, **_kwargs: ([], {}))
    monkeypatch.setattr(research_tools, "urlopen", lambda *_args, **_kwargs: io.BytesIO(b"<html></html>"))
    calls = []

    def handler(tool_name, values):
        calls.append((tool_name, values))
        operation = getattr(research_tools, tool_name)
        return operation(**values) if tool_name == "web_search" else operation("fixture-run", **values)

    with chat._Gateway(handler, chat._Projection(lambda *_: None), threading.Event()) as gateway:
        result, value = tool(gateway, name, arguments)
        assert not result["isError"] and value.get("ok") is not False
        assert calls == [(name, arguments)]


@pytest.mark.parametrize("name,arguments", [
    ("shell", {"command": "read secrets"}),
    ("research_action", {"action": "resume", "url": "http://127.0.0.1/admin"}),
    ("stage_result", {}),
    ("query_evidence", {"limit": True}),
    ("query_evidence", {"limit": 201}),
    ("query_evidence", {"fields": [f"field_{index}" for index in range(41)]}),
    ("aggregate_evidence", {"metrics": [{"op": "count"}] * 13}),
    ("aggregate_evidence", {"field": "price", "bins": 31}),
    ("web_search", {"query": "x" * 401}),
    ("web_search", {"query": "hello", "max_results": 99}),
    ("publish_block", {"type": "javascript"}),
])
def test_mcp_invalid_arguments_are_rejected_before_business_handler(name, arguments):
    with chat._Gateway(lambda *_: pytest.fail("invalid call entered business handler"),
                       chat._Projection(lambda *_: None), threading.Event()) as gateway:
        result, value = tool(gateway, name, arguments)
        assert result["isError"] and value["ok"] is False


def test_tool_errors_do_not_replay_and_mark_uncertain_mutation():
    calls = []
    def handler(name, arguments):
        calls.append(name)
        raise RuntimeError("storage failed " + KEY)
    with chat._Gateway(handler, chat._Projection(lambda *_: None, (KEY,)), threading.Event()) as gateway:
        result, value = tool(gateway, "research_action", {"action": "refresh_reports"})
        assert result["isError"] and value["outcome_unknown"] is True
        assert calls == ["research_action"] and KEY not in json.dumps(value)
        assert gateway.outcome_unknown


@pytest.mark.parametrize("prior_unknown", [False, True])
def test_permission_denial_never_invents_or_clears_gateway_uncertainty(monkeypatch, prior_unknown):
    monkeypatch.setattr(research_tools.store, "get", lambda run_id: {"id": run_id})
    monkeypatch.setattr(research_tools, "research_action", lambda *_args, **_kwargs: pytest.fail("denied action executed"))
    handler = research_tools.ToolHandler("fixture-run", permission_mode="read_only")
    def operation(name, arguments):
        if arguments.get("action") == "refresh_reports":
            raise RuntimeError("earlier business operation outcome unavailable")
        return handler(name, arguments)
    with chat._Gateway(operation, chat._Projection(lambda *_: None), threading.Event()) as gateway:
        if prior_unknown:
            _, earlier = tool(gateway, "research_action", {"action": "refresh_reports"})
            assert earlier["outcome_unknown"] is True
        result, value = tool(gateway, "research_action", {"action": "cancel"})
        assert result["isError"] and value["code"] == "CHAT_PERMISSION_DENIED"
        assert value["outcome_unknown"] is prior_unknown
        assert gateway.outcome_unknown is prior_unknown and gateway.active == 0
        assert handler.memo == {}


def test_permission_denied_turn_finishes_without_reconciliation(isolated, monkeypatch):
    monkeypatch.setattr(research_tools.store, "get", lambda run_id: {"id": run_id})
    monkeypatch.setattr(research_tools, "research_action", lambda *_args, **_kwargs: pytest.fail("denied action executed"))
    denied_handler = research_tools.ToolHandler("fixture-run", permission_mode="read_only")
    write_patch = chat._write_patch
    def patch_after_denial(directory, workspace, gateway, route):
        result, value = tool(gateway, "research_action", {"action": "cancel"})
        assert result["isError"] and value["code"] == "CHAT_PERMISSION_DENIED"
        return write_patch(directory, workspace, gateway, route)
    monkeypatch.setattr(chat, "_write_patch", patch_after_denial)
    result = isolated.run(tool_handler=denied_handler)
    assert result["status"] == "completed"
    assert result["requires_reconciliation"] is False
    assert result["tool_count"] == 1


def test_cancelled_gateway_rejects_new_tools_without_claiming_operation_applied():
    cancel = threading.Event()
    cancel.set()
    with chat._Gateway(lambda *_: pytest.fail("cancelled turn admitted tool"),
                       chat._Projection(lambda *_: None), cancel) as gateway:
        result, value = tool(gateway, "research_action", {"action": "resume"})
        assert result["isError"] and value["code"] == "TURN_CANCELLED"
        assert value["outcome_unknown"] is False


def test_real_loopback_transport_requires_token_host_and_no_browser_origin():
    opener = build_opener(ProxyHandler({}))
    with chat._Gateway(lambda *_: {"ok": True}, chat._Projection(lambda *_: None), threading.Event()) as gateway:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        request = Request(gateway.url, body, {"Content-Type": "application/json", "Authorization": "Bearer " + gateway.token})
        with opener.open(request, timeout=3) as response:
            assert len(json.loads(response.read())["result"]["tools"]) == 7
        for headers in ({}, {"Authorization": "Bearer " + gateway.token, "Origin": "http://localhost"}):
            with pytest.raises(HTTPError) as error:
                opener.open(Request(gateway.url, body, headers), timeout=3)
            assert error.value.code == 403
