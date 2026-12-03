"""Contract tests for the code-only official DSH inspection; no model calls."""
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

_FILE = Path(__file__).resolve().parents[1] / "scripts/dsh_agent.py"
_SPEC = importlib.util.spec_from_file_location("dsh_agent", _FILE)
agent = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(agent)
RID = "11111111-2222-4333-8444-555555555555"
SECRET = "sk-" + "fixture-only-redaction-value"


@pytest.fixture
def workspace(tmp_path):
    package = tmp_path / ".local/dsh-npm-cache/_npx/one/node_modules/@deepseek-ai/dsh"
    (package / "lib").mkdir(parents=True)
    (package / "lib/bin.js").write_text("// fixture", encoding="utf-8")
    (package / "package.json").write_text(json.dumps({"name": "@deepseek-ai/dsh",
        "version": agent.DSH_VERSION, "bin": {"dsh": "lib/bin.js"}}), encoding="utf-8")
    (tmp_path / "integrations/dsh").mkdir(parents=True)
    (tmp_path / "integrations/dsh/headless.patch.yml").write_text("[]", encoding="utf-8")
    skills = tmp_path / "integrations/dsh/skills/product-research"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("# Research fixture", encoding="utf-8")
    return tmp_path


@pytest.fixture
def versions(monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="v24.22.1\n" if len(command) == 2 else agent.DSH_VERSION + "\n")
    monkeypatch.setattr(agent.subprocess, "run", run)
    return calls


def probe(**changes):
    result = {"probe": agent.PROBE_NAME, "health": "ok", "run_id": RID,
              "run_status": "waiting_product_confirmation", "status_artifact_count": 8,
              "artifacts_run_id": RID, "artifacts_status": "waiting_product_confirmation", "artifact_count": 8}
    result.update(changes)
    return result


def event_stream(workspace, *, code_reason="completed", probe_data=None):
    return [
        {"type": "session", "sessionId": "session-fixture", "cwd": str(workspace)},
        {"type": "tool_call", "callId": "s", "tool": "skill", "input": {"name": "product-research"}},
        {"type": "tool_result", "callId": "s", "status": "completed",
         "result": '<skill_content name="product-research">\n# 双波商品企划\n</skill_content>'},
        {"type": "tool_call", "callId": "p", "tool": "pwsh",
         "input": {"description": "只读查询", "workdir": str(workspace), "command": agent.inspection_command(RID)}},
        {"type": "tool_result", "callId": "p", "status": "completed",
         "result": json.dumps(probe() if probe_data is None else probe_data)},
        {"type": "final", "sessionId": "session-fixture", "reason": {"kind": code_reason},
         "text": '{"skill_name":"product-research","artifact_count":999}'},
    ]


def encoded(events):
    return "\n".join(json.dumps(item, ensure_ascii=False) for item in events) + "\n"


def test_check_only_calls_versions_without_key_or_model(workspace, versions):
    result = agent.check_runtime(workspace, Path("node.exe"))
    assert result["dsh_version"] == agent.DSH_VERSION
    assert len(versions) == 2
    for command, options in versions:
        assert command[-1] == "--version"
        assert options["shell"] is False and options["timeout"] == 15
        assert options["cwd"] == str(workspace)


@pytest.mark.parametrize("version", ["v24.8.9", "v22.15.0", "garbage", "v24.9.0-nightly"])
def test_old_or_unrecognized_node_never_starts_dsh(workspace, monkeypatch, version):
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=version)
    monkeypatch.setattr(agent.subprocess, "run", run)
    with pytest.raises(agent.AgentError) as exc:
        agent.check_runtime(workspace, Path("node.exe"))
    assert exc.value.code == "NODE_VERSION_UNSUPPORTED"
    assert len(calls) == 1


@pytest.mark.parametrize("version,name", [("0.2.2", "@deepseek-ai/dsh"),
                                          ("0.2.2-rc.1", "unrelated-package")])
def test_only_fixed_official_manifest_is_accepted(workspace, version, name):
    manifest = next((workspace / ".local/dsh-npm-cache/_npx").glob("*/node_modules/@deepseek-ai/dsh/package.json"))
    info = json.loads(manifest.read_text())
    info.update(version=version, name=name)
    manifest.write_text(json.dumps(info))
    with pytest.raises(agent.AgentError) as exc:
        agent.find_dsh(workspace)
    assert exc.value.code == "DSH_NOT_INSTALLED"


def test_missing_binary_is_not_an_installation(workspace):
    agent.find_dsh(workspace).unlink()
    with pytest.raises(agent.AgentError):
        agent.find_dsh(workspace)


@pytest.mark.parametrize("payload", ["[]", '{"name":"@deepseek-ai/dsh","version":"0.2.2-rc.1","bin":null}'])
def test_malformed_manifest_is_skipped(workspace, payload):
    manifest = next((workspace / ".local/dsh-npm-cache/_npx").glob("*/node_modules/@deepseek-ai/dsh/package.json"))
    manifest.write_text(payload)
    with pytest.raises(agent.AgentError):
        agent.find_dsh(workspace)


def test_key_priority_and_independent_home_are_private(workspace):
    (workspace / ".local/deepseek.json").write_text(json.dumps({"api_key": "local-only-key", "base_url": "https://legacy.test/v1"}))
    child, secrets = agent.child_environment(workspace, Path("node.exe"), {"DEEPSEEK_API_KEY": SECRET, "PATH": "original"})
    assert child["DEEPSEEK_API_KEY"] == SECRET
    assert child["DSH_HOME"] == str(workspace / ".local/dsh-code-home")
    assert child["DSH_PERMISSION_MODE"] == "read-only"
    assert child["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "DEEPSEEK_BASE_URL" not in child
    assert SECRET in secrets
    child, _ = agent.child_environment(workspace, Path("node.exe"), {})
    assert child["DEEPSEEK_API_KEY"] == "local-only-key"


@pytest.mark.parametrize("payload", ["{}", "[]", "bad JSON", '{"api_key":5}'])
def test_missing_credentials_fail_without_echo(workspace, payload):
    (workspace / ".local/deepseek.json").write_text(payload)
    with pytest.raises(agent.AgentError) as exc:
        agent.child_environment(workspace, Path("node.exe"), {})
    assert exc.value.code == "MISSING_API_KEY"
    assert payload not in str(exc.value)


@pytest.mark.parametrize("value", ["../escape", "..", ".", "sub/../../escape"])
def test_output_stays_inside_distinct_project_subdirectory(workspace, value):
    with pytest.raises(agent.AgentError):
        agent.output_directory(value, workspace)


def test_nonempty_output_is_not_overwritten(workspace):
    output = workspace / "out"
    output.mkdir()
    (output / "keep.txt").write_text("keep")
    with pytest.raises(agent.AgentError) as exc:
        agent.output_directory(str(output), workspace)
    assert exc.value.code == "OUTPUT_NOT_EMPTY"
    assert (output / "keep.txt").read_text() == "keep"


@pytest.mark.parametrize("value", ["../confirm", RID + "/start", RID.replace("-", ""), "$(bad)"])
def test_invalid_id_cannot_enter_fixed_command(value):
    with pytest.raises(agent.AgentError):
        agent.inspection_command(value)


def test_fixed_prompt_has_three_read_operations_and_explicit_skill(workspace):
    command = agent.inspection_command(RID)
    assert command.count("scripts/dsh_research_bridge.py") == 3
    assert " health\n" in command and f" status {RID}\n" in command and f" artifacts {RID}\n" in command
    assert " -B -X utf8 " in command
    assert "create " not in command and "start " not in command and "resume " not in command and "confirm " not in command
    prompt = agent.inspection_prompt(RID, workspace)
    assert '{"name":"product-research"}' in prompt
    assert command in prompt and "禁止重试" in prompt


def test_tool_results_supply_facts_even_when_final_claim_differs(workspace):
    evidence = agent.tool_evidence(event_stream(workspace), RID, workspace)
    assert evidence["verified"] is True
    assert evidence["probe"]["artifact_count"] == 8
    assert evidence["skill_name"] == "product-research"


def test_assistant_self_report_is_not_evidence(workspace):
    events = [{"type": "final", "text": json.dumps(probe())}]
    assert agent.tool_evidence(events, RID, workspace)["verified"] is False


def test_malformed_tool_command_is_rejected_without_crashing(workspace):
    events = event_stream(workspace)
    events[3]["input"]["command"] = None
    assert agent.tool_evidence(events, RID, workspace)["verified"] is False


@pytest.mark.parametrize("changes", [{"run_id": "other"}, {"artifacts_run_id": "other"},
    {"artifact_count": 7}, {"artifact_count": True}, {"status_artifact_count": "8"},
    {"health": "bad"}, {"run_status": ""}, {"artifacts_status": "completed"}])
def test_inconsistent_real_outputs_are_not_verified(workspace, changes):
    events = event_stream(workspace, probe_data=probe(**changes))
    assert agent.tool_evidence(events, RID, workspace)["verified"] is False


@pytest.mark.parametrize("change", ["command", "workdir", "tool", "escalation", "result_error", "truncated"])
def test_unexpected_execution_or_failed_result_is_not_success(workspace, change):
    events = event_stream(workspace)
    if change == "command":
        events[3]["input"]["command"] += "\nWrite-Output 'fake'"
    elif change == "workdir":
        events[3]["input"]["workdir"] = str(workspace.parent)
    elif change == "tool":
        events[3]["tool"] = "bash"
    elif change == "escalation":
        events[3]["input"]["sandbox_permissions"] = "require_escalated"
    elif change == "result_error":
        events[4]["status"] = "error"
    else:
        events[4]["truncated"] = True
    assert agent.tool_evidence(events, RID, workspace)["verified"] is False


def test_completed_tool_with_nonzero_shell_exit_is_not_success(workspace):
    events = event_stream(workspace)
    events[4]["result"] += "\n[exit code: 2]"
    assert agent.tool_evidence(events, RID, workspace)["verified"] is False


def test_real_pwsh_json_stdout_with_constrained_language_stderr_is_preserved(workspace):
    events = event_stream(workspace, probe_data=probe(
        run_status="waiting_video_fallback", artifacts_status="waiting_video_fallback",
        artifact_count=18, status_artifact_count=18))
    warning = ("InvalidOperation: Cannot create type. Only core types are supported in this language mode.\r\n" * 2)
    events[4]["result"] += "\r\n[stderr]\n" + warning
    evidence = agent.tool_evidence(events, RID, workspace)
    assert evidence["verified"] is True
    assert evidence["probe"]["artifact_count"] == 18
    assert evidence["warnings"] == [{"call_id": "p", "stderr": warning}]


@pytest.mark.parametrize("prefix,suffix", [("unexpected\n", ""), ("", "\nextra stdout"),
                                           ("", "\n{}"), ("", "\nNaN")])
def test_stdout_must_be_one_complete_json_object(workspace, prefix, suffix):
    events = event_stream(workspace)
    events[4]["result"] = prefix + events[4]["result"] + suffix + "\n[stderr]\nretained warning\n"
    evidence = agent.tool_evidence(events, RID, workspace)
    assert evidence["verified"] is False
    assert evidence["warnings"][0]["stderr"] == "retained warning\n"


def test_json_only_in_stderr_cannot_supply_probe(workspace):
    events = event_stream(workspace)
    events[4]["result"] = "[stderr]\n" + events[4]["result"]
    evidence = agent.tool_evidence(events, RID, workspace)
    assert evidence["verified"] is False and evidence["probe"] is None
    assert evidence["warnings"]


@pytest.mark.parametrize("marker", ["[exit code: 2]", "[sandbox: file access denied under read-only mode]",
                                     "[timed out after 1000ms]", "[stopped: cancelled]", "[killed by signal: SIGTERM]"])
def test_execution_failure_markers_after_stderr_still_reject(workspace, marker):
    events = event_stream(workspace)
    events[4]["result"] += "\n[stderr]\nwarning\n" + marker
    evidence = agent.tool_evidence(events, RID, workspace)
    assert evidence["verified"] is False
    assert marker in evidence["warnings"][0]["stderr"]


@pytest.mark.parametrize("text", ["not JSON", "[]", "{}", '{"type":"final","a":NaN}', '{"type":"x","a":1e999}'])
def test_malformed_event_stream_fails(text):
    with pytest.raises(agent.AgentError):
        agent.parse_events(text)


def test_success_stores_redacted_session_events_final_and_verifiable_facts(workspace, versions, monkeypatch):
    observed = []
    events = event_stream(workspace)
    events[-1]["text"] += " " + SECRET + " token=opaque-session-secret"
    def run(command, prompt, cwd, env, timeout):
        observed.append((command, prompt, cwd, env, timeout))
        return 0, encoded(events), "credential " + SECRET, False
    monkeypatch.setattr(agent, "run_process", run)
    output = workspace / "out"
    result = agent.inspect_run(workspace, Path("node.exe"), RID, output, 30,
                               env={"DEEPSEEK_API_KEY": SECRET})
    assert result["ok"] and result["inspection_verified"] and result["agent_completed"]
    assert result["evidence"]["probe"]["artifact_count"] == 8
    assert len(observed) == 1
    command, prompt, cwd, child, timeout = observed[0]
    assert command[-6:] == ["--json", "--permission-mode", "read-only", "--approval-policy", "never", "-"]
    assert command[2:4] == ["--profile", "headless"]
    assert command.count("--patch") == 2 and SECRET not in " ".join(command) + prompt
    assert all(Path(command[i + 1]).is_absolute() for i, value in enumerate(command) if value == "--patch")
    assert (workspace / "integrations/dsh/skills").as_posix() in (output / "research-skill.patch.yml").read_text(encoding="utf-8")
    assert child["DEEPSEEK_API_KEY"] == SECRET and cwd == workspace
    assert result["automatic_retries"] == 0
    assert {"events.jsonl", "session.json", "final.json", "final.txt", "result.json", "stderr.txt", "invocation.json"} <= {p.name for p in output.iterdir()}
    for path in output.iterdir():
        text = path.read_text(encoding="utf-8")
        assert SECRET not in text and "opaque-session-secret" not in text


@pytest.mark.parametrize("exit_code,reason,timed_out", [(1, "completed", False), (0, "aborted", False), (124, "completed", True)])
def test_both_exit_zero_and_completed_terminal_are_required(workspace, versions, monkeypatch, exit_code, reason, timed_out):
    monkeypatch.setattr(agent, "run_process", lambda *args: (exit_code, encoded(event_stream(workspace, code_reason=reason)), "", timed_out))
    result = agent.inspect_run(workspace, Path("node.exe"), RID, workspace / "out", 30, env={"DEEPSEEK_API_KEY": SECRET})
    assert result["ok"] is False and result["agent_completed"] is False


def test_completed_model_without_tool_evidence_stays_unverified(workspace, versions, monkeypatch):
    events = event_stream(workspace)
    events = [events[0], events[-1]]
    monkeypatch.setattr(agent, "run_process", lambda *args: (0, encoded(events), "", False))
    result = agent.inspect_run(workspace, Path("node.exe"), RID, workspace / "out", 30, env={"DEEPSEEK_API_KEY": SECRET})
    assert result["agent_completed"] is True and result["ok"] is False
    assert result["evidence"]["probe"] is None


def test_timeout_kills_once_does_not_retry_and_retains_partial_output(workspace, monkeypatch):
    class Process:
        returncode = None
        pid = 999999
        def __init__(self):
            self.calls = []
        def communicate(self, **kwargs):
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                raise subprocess.TimeoutExpired("node", 5, output=b'{"type":"session"}\n')
            return '{"type":"session"}\n', "timeout"
    process = Process()
    starts, killed = [], []
    def popen(command, **kwargs):
        starts.append((command, kwargs))
        return process
    monkeypatch.setattr(agent.subprocess, "Popen", popen)
    monkeypatch.setattr(agent, "_terminate_tree", lambda child: killed.append(child))
    code, stdout, stderr, timed_out = agent.run_process(["node", "bin.js"], "fixed task", workspace, {}, 5)
    assert (code, timed_out) == (124, True) and "session" in stdout
    assert len(starts) == 1 and killed == [process]
    assert starts[0][1]["shell"] is False
    assert process.calls[0] == {"input": "fixed task", "timeout": 5}


@pytest.mark.parametrize("command", ["run", "prompt", "create", "start", "resume", "confirm", "shell"])
def test_no_general_prompt_or_mutating_command(command):
    with pytest.raises(SystemExit):
        agent.parser().parse_args([command, RID])


def test_check_main_never_needs_key_or_starts_model(workspace, monkeypatch, versions, capsys):
    monkeypatch.setattr(agent, "WORKSPACE", workspace)
    monkeypatch.setattr(agent, "find_node", lambda value: Path("node.exe"))
    monkeypatch.setattr(agent, "run_process", lambda *args: pytest.fail("model started"))
    assert agent.main(["check"]) == 0
    assert json.loads(capsys.readouterr().out)["model_called"] is False


def test_parser_redacts_accidental_key_argument(capsys):
    with pytest.raises(SystemExit):
        agent.parser().parse_args(["check", SECRET])
    assert SECRET not in capsys.readouterr().err


def test_prefixed_access_tokens_are_redacted():
    assert agent.redact({"DSH_BROWSER_TOKEN": "opaque", "inputTokens": 12}) == {"DSH_BROWSER_TOKEN": "[REDACTED]", "inputTokens": 12}
