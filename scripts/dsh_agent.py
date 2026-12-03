"""Run the installed official DSH from code for one bounded read-only probe.

No browser, shell launcher, free-form prompt, or research mutation is exposed.
The official runtime keeps its own session log; this wrapper saves a redacted
event projection and accepts inspection facts only from matched tool results.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

WORKSPACE = Path(__file__).resolve().parents[1]
DSH_VERSION = "0.2.2-rc.1"
MIN_NODE = (24, 9, 0)
MAX_CAPTURE_BYTES = 16 * 1024 * 1024
PROBE_NAME = "dsh-readonly-inspect-v1"
_SECRET_FIELD = re.compile(
    r"^(?:.*[-_])?(?:api[-_]?key|authorization|access[-_]?token|refresh[-_]?token|"
    r"token|password|passwd|secret|client[-_]?secret|credentials?|cookies?|set-cookie)$",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    r"\bsk-[A-Za-z0-9_-]{12,}|\bBearer\s+[^\s\"'<>]+|"
    r"(?i:access_token|refresh_token|api_key|token)=[^&\s\"'<>]+",
    re.IGNORECASE,
)


class AgentError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if _SECRET_FIELD.fullmatch(str(k)) else redact(v, secrets)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        return _SECRET_TEXT.sub("[REDACTED]", value)
    return value


def _json_write(path: Path, value: Any, secrets: tuple[str, ...] = ()) -> None:
    path.write_text(json.dumps(redact(value, secrets), ensure_ascii=False, indent=2,
                               allow_nan=False) + "\n", encoding="utf-8")


def validate_run_id(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise AgentError("INVALID_RUN_ID", "run_id 必须是带连字符的标准 UUID。") from None
    if str(parsed) != value.lower():
        raise AgentError("INVALID_RUN_ID", "run_id 必须是带连字符的标准 UUID。")
    return str(parsed)


def find_dsh(workspace: Path) -> Path:
    override = os.environ.get("DSH_NPM_CACHE", "").strip()
    cache = (Path(override).expanduser() if override else workspace / ".local/dsh-npm-cache") / "_npx"
    for manifest in sorted(cache.glob("*/node_modules/@deepseek-ai/dsh/package.json")):
        try:
            info = json.loads(manifest.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            continue
        binary = manifest.parent / "lib/bin.js"
        if (isinstance(info, dict) and info.get("name") == "@deepseek-ai/dsh"
                and info.get("version") == DSH_VERSION and isinstance(info.get("bin"), dict)
                and info["bin"].get("dsh") == "lib/bin.js" and binary.is_file()):
            return binary.resolve()
    raise AgentError("DSH_NOT_INSTALLED", f"本地 npx 缓存中没有完整的官方 dsh {DSH_VERSION}。")


def find_node(explicit: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    environment = os.environ if env is None else env
    selected = explicit or environment.get("DSH_NODE")
    if selected:
        candidate = Path(selected).expanduser().resolve()
        if candidate.is_file():
            return candidate
        raise AgentError("NODE_NOT_FOUND", "指定的 Node 可执行文件不存在。")
    bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe"
    if bundled.is_file():
        return bundled.resolve()
    executable = shutil.which("node", path=environment.get("PATH"))
    if executable:
        return Path(executable).resolve()
    raise AgentError("NODE_NOT_FOUND", "未找到 Node；可使用 --node 指定已安装的可执行文件。")


def _version(command: list[str], workspace: Path) -> str:
    try:
        result = subprocess.run(command, cwd=str(workspace), shell=False, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=15,
                                check=False)
    except subprocess.TimeoutExpired:
        raise AgentError("VERSION_TIMEOUT", "版本检查超时；未重试。") from None
    except OSError:
        raise AgentError("VERSION_FAILED", "无法启动本地运行时进行版本检查。") from None
    if result.returncode != 0:
        raise AgentError("VERSION_FAILED", "本地运行时版本检查失败。")
    return result.stdout.strip()


def check_runtime(workspace: Path, node: Path) -> dict[str, Any]:
    binary = find_dsh(workspace)
    node_version = _version([str(node), "--version"], workspace)
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", node_version)
    if not match or tuple(map(int, match.groups())) < MIN_NODE:
        raise AgentError("NODE_VERSION_UNSUPPORTED", "Node 版本必须至少为 24.9.0。")
    version = _version([str(node), str(binary), "--version"], workspace)
    if version != DSH_VERSION:
        raise AgentError("DSH_VERSION_MISMATCH", "官方 CLI 返回的版本与固定版本不一致。")
    return {"node": str(node), "node_version": node_version,
            "dsh_bin": str(binary), "dsh_version": version}


def child_environment(workspace: Path, node: Path,
                      env: Mapping[str, str] | None = None) -> tuple[dict[str, str], tuple[str, ...]]:
    child = dict(os.environ if env is None else env)
    key = child.get("DEEPSEEK_API_KEY") or child.get("MVP_LLM_API_KEY")
    if not key:
        try:
            private = json.loads((workspace / ".local/deepseek.json").read_text(encoding="utf-8-sig"))
            key = private.get("api_key") if isinstance(private, dict) else None
        except (OSError, ValueError, UnicodeError):
            key = None
    if not isinstance(key, str) or not key.strip():
        raise AgentError("MISSING_API_KEY", "缺少 DeepSeek API key；请设置环境变量或本地私有配置。")
    child["DEEPSEEK_API_KEY"] = key
    child["DSH_HOME"] = str(workspace / ".local/dsh-code-home")
    child["DSH_PERMISSION_MODE"] = "read-only"
    child["PYTHONDONTWRITEBYTECODE"] = "1"
    child["NO_COLOR"] = "1"
    child["PATH"] = str(node.parent) + os.pathsep + child.get("PATH", "")
    # The project JSON is an old OpenAI-compatible route. The official native
    # adapter owns its Messages endpoint; never import that legacy base URL.
    return child, tuple(v for k, v in child.items()
                        if isinstance(v, str) and (_SECRET_FIELD.fullmatch(k) or k.endswith("_API_KEY")))


def output_directory(value: str, workspace: Path) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    candidate = candidate.resolve()
    try:
        candidate.relative_to(workspace.resolve())
    except ValueError:
        raise AgentError("OUTPUT_OUTSIDE_WORKSPACE", "输出目录必须位于当前项目内。") from None
    if candidate == workspace.resolve():
        raise AgentError("INVALID_OUTPUT_DIR", "请指定项目内的独立输出子目录。")
    if candidate.exists() and (not candidate.is_dir() or any(candidate.iterdir())):
        raise AgentError("OUTPUT_NOT_EMPTY", "输出目录必须尚未创建或为空，避免覆盖已有结果。")
    return candidate


def inspection_command(run_id: str) -> str:
    """The only shell body this fixed inspection expects the model to execute."""
    run_id = validate_run_id(run_id)
    python = "& '.venv/Scripts/python.exe' -B -X utf8 'scripts/dsh_research_bridge.py' --timeout 15"
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$researchHealthJson = {python} health",
        "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        f"$researchStatusJson = {python} status {run_id}",
        "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        f"$researchArtifactsJson = {python} artifacts {run_id}",
        "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        "$researchHealth = $researchHealthJson | ConvertFrom-Json",
        "$researchStatus = $researchStatusJson | ConvertFrom-Json",
        "$researchArtifacts = $researchArtifactsJson | ConvertFrom-Json",
        "@{",
        f"  probe = '{PROBE_NAME}'",
        "  health = $researchHealth.status",
        "  run_id = $researchStatus.run.id",
        "  run_status = $researchStatus.run.status",
        "  status_artifact_count = @($researchStatus.run.artifacts).Count",
        "  artifacts_run_id = $researchArtifacts.run_id",
        "  artifacts_status = $researchArtifacts.status",
        "  artifact_count = @($researchArtifacts.artifacts).Count",
        "} | ConvertTo-Json -Compress -Depth 6",
    ])


def skill_patch(workspace: Path, directory: Path) -> Path:
    root = workspace / "integrations/dsh/skills"
    if not (root / "product-research/SKILL.md").is_file():
        raise AgentError("RESEARCH_SKILL_MISSING", "缺少商品研究 Skill 文件。")
    target = directory / "research-skill.patch.yml"
    target.write_text("- insert:\n    - id: product-research-skills\n"
                      "      name: '@deepseek-ai/dsh-skill-filesystem'\n"
                      "      config:\n        providerName: product-research\n"
                      "        includeDefaultRoots: false\n        customSkillDirs:\n          - "
                      + json.dumps(root.resolve().as_posix(), ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def inspection_prompt(run_id: str, workspace: Path) -> str:
    return (
        "这是一次已授权的只读联调检查，不是执行调研的任务。\n"
        "1. 先调用 skill 工具，参数严格为 {\"name\":\"product-research\"}，载入完整 Skill。\n"
        "2. 再调用一次 pwsh 工具，workdir 使用下述项目目录，command 原样使用代码块中的完整命令。\n"
        "3. 仅根据真实工具结果报告 skill_name、run_id、run_status、artifact_count；返回简短 JSON。\n"
        "若载入或任何桥接调用失败，停止并如实报告 blocked；禁止重试、换执行方法或提权。\n"
        "不调用 create/start/resume/confirm/cancel，不改数据、代码、配置，不读取密钥，不打开浏览器。\n"
        f"项目目录：{workspace}\n"
        "```powershell\n" + inspection_command(run_id) + "\n```\n"
    )


def _terminate_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                           shell=False, capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            process.kill()


def run_process(command: list[str], prompt: str, workspace: Path, env: dict[str, str],
                timeout: float) -> tuple[int, str, str, bool]:
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    try:
        process = subprocess.Popen(command, cwd=str(workspace), env=env, shell=False,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace", **options)
    except OSError:
        raise AgentError("LAUNCH_FAILED", "无法启动官方 dsh；未重试。") from None
    try:
        stdout, stderr = process.communicate(input=prompt, timeout=timeout)
        return process.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        _terminate_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            stdout, stderr = exc.output or "", exc.stderr or ""
        return 124, _as_text(stdout), _as_text(stderr), True
    except KeyboardInterrupt:
        _terminate_tree(process)
        raise AgentError("INTERRUPTED", "检查已中断；未自动重试。") from None


def _as_text(value: str | bytes) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value


def parse_events(stdout: str) -> list[dict[str, Any]]:
    if len(stdout.encode("utf-8")) > MAX_CAPTURE_BYTES:
        raise AgentError("OUTPUT_TOO_LARGE", "官方事件输出超过 16 MiB，不能验证。")
    events = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
            json.dumps(event, allow_nan=False)
        except (ValueError, TypeError):
            raise AgentError("INVALID_EVENT_STREAM", "官方 stdout 含无效 JSON 事件。") from None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise AgentError("INVALID_EVENT_STREAM", "官方 stdout 含无效事件结构。")
        events.append(event)
    return events


def _pwsh_output(text: str) -> tuple[str, str]:
    """Split the official renderer's stdout then optional [stderr] section.

    The renderer appends execution-failure markers after both streams. Those
    are checked against the original text separately, never treated as benign
    stderr. Only a complete JSON stdout object can supply inspection facts.
    """
    marker = re.search(r"(?m)^\[stderr\]\r?\n", text)
    if marker is None:
        return text, ""
    return text[:marker.start()], text[marker.end():]


def tool_evidence(events: list[dict[str, Any]], run_id: str, workspace: Path) -> dict[str, Any]:
    calls = {e.get("callId"): e for e in events if e.get("type") == "tool_call"}
    skill_loaded, probe = False, None
    warnings = []
    expected_command = inspection_command(run_id).replace("\r\n", "\n").strip()
    unexpected = []
    for call in calls.values():
        tool, inputs = call.get("tool"), call.get("input")
        if not isinstance(inputs, dict):
            unexpected.append(call.get("callId"))
            continue
        if tool == "skill" and inputs == {"name": "product-research"}:
            continue
        workdir = inputs.get("workdir")
        valid_cwd = isinstance(workdir, str) and Path(workdir).resolve() == workspace.resolve()
        command = inputs.get("command")
        if (tool != "pwsh" or not valid_cwd or not isinstance(command, str)
                or command.replace("\r\n", "\n").strip() != expected_command
                or inputs.get("sandbox_permissions", "use_default") != "use_default"):
            unexpected.append(call.get("callId"))
    for event in events:
        if event.get("type") != "tool_result" or event.get("status") != "completed" or event.get("truncated"):
            continue
        call = calls.get(event.get("callId"))
        if not call or event.get("error") or call.get("callId") in unexpected:
            continue
        text = event.get("result")
        if not isinstance(text, str):
            continue
        if call.get("tool") == "skill" and '<skill_content name="product-research">' in text:
            skill_loaded = True
        elif call.get("tool") == "pwsh":
            stdout, stderr = _pwsh_output(text)
            if stderr:
                warnings.append({"call_id": event.get("callId"), "stderr": stderr})
            if re.search(r"(?m)^\[(?:exit code: (?!0\])\d+\]|sandbox:|timed out|stopped:|killed by signal:)", text):
                continue
            try:
                value = json.loads(stdout)
                json.dumps(value, allow_nan=False)
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict) and value.get("probe") == PROBE_NAME:
                probe = value
    verified = bool(
        skill_loaded and not unexpected and probe and probe.get("health") == "ok"
        and probe.get("run_id") == run_id and probe.get("artifacts_run_id") == run_id
        and isinstance(probe.get("run_status"), str) and bool(probe["run_status"])
        and probe.get("run_status") == probe.get("artifacts_status")
        and type(probe.get("artifact_count")) is int and probe["artifact_count"] >= 0
        and type(probe.get("status_artifact_count")) is int
        and probe["artifact_count"] == probe["status_artifact_count"]
    )
    return {"verified": verified, "skill_loaded": skill_loaded,
            "skill_name": "product-research" if skill_loaded else None,
            "probe": probe, "unexpected_tool_call_ids": unexpected,
            "warnings": warnings}


def inspect_run(workspace: Path, node: Path, run_id: str, output: Path, timeout: float,
                *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    run_id = validate_run_id(run_id)
    if not 5 <= timeout <= 600:
        raise AgentError("INVALID_TIMEOUT", "检查超时必须为 5 到 600 秒。")
    runtime = check_runtime(workspace, node)
    child, secrets = child_environment(workspace, node, env)
    headless = workspace / "integrations/dsh/headless.patch.yml"
    if not headless.is_file():
        raise AgentError("MISSING_PATCH", "缺少商品调研 Skill 或 headless 配置补丁。")
    output = output_directory(str(output), workspace)
    output.mkdir(parents=True, exist_ok=True)
    patches = [skill_patch(workspace, output), headless]
    command = [str(node), runtime["dsh_bin"], "--profile", "headless"]
    for patch in patches:
        command.extend(["--patch", str(patch.resolve())])
    command.extend(["--json", "--permission-mode", "read-only", "--approval-policy", "never", "-"])
    _json_write(output / "invocation.json", {"runtime": runtime, "argv": command,
                "cwd": str(workspace), "dsh_home": child["DSH_HOME"],
                "run_id": run_id, "timeout_seconds": timeout, "automatic_retries": 0}, secrets)
    try:
        code, stdout, stderr, timed_out = run_process(command, inspection_prompt(run_id, workspace),
                                                     workspace, child, timeout)
    except AgentError as error:
        result = {"ok": False, "error": {"code": error.code, "message": error.message},
                  "run_id": run_id, "output_dir": str(output)}
        _json_write(output / "result.json", result, secrets)
        return result
    (output / "stderr.txt").write_text(redact(stderr[:MAX_CAPTURE_BYTES], secrets), encoding="utf-8")
    try:
        events = parse_events(stdout)
    except AgentError as error:
        (output / "events.invalid.txt").write_text(redact(stdout[:MAX_CAPTURE_BYTES], secrets), encoding="utf-8")
        result = {"ok": False, "error": {"code": error.code, "message": error.message},
                  "run_id": run_id, "process_exit_code": code, "timed_out": timed_out,
                  "output_dir": str(output)}
        _json_write(output / "result.json", result, secrets)
        return result
    safe_events = redact(events, secrets)
    (output / "events.jsonl").write_text("".join(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"
                                                    for event in safe_events), encoding="utf-8")
    sessions = [event for event in events if event["type"] == "session"]
    finals = [event for event in events if event["type"] == "final"]
    session = sessions[0] if len(sessions) == 1 else None
    final = finals[0] if len(finals) == 1 else None
    agent_completed = bool(code == 0 and not timed_out and session and final
                           and final.get("sessionId") == session.get("sessionId")
                           and isinstance(final.get("reason"), dict)
                           and final["reason"].get("kind") == "completed"
                           and events[-1] is final)
    evidence = tool_evidence(events, run_id, workspace)
    _json_write(output / "session.json", session, secrets)
    _json_write(output / "final.json", final, secrets)
    (output / "final.txt").write_text(redact(str(final.get("text", "")) if final else "", secrets), encoding="utf-8")
    ok = bool(agent_completed and evidence["verified"])
    result = {"ok": ok, "run_id": run_id, "runtime": runtime,
              "process_exit_code": code, "timed_out": timed_out,
              "agent_completed": agent_completed, "inspection_verified": evidence["verified"],
              "session_id": session.get("sessionId") if session else None,
              "event_count": len(events), "evidence": evidence,
              "output_dir": str(output), "automatic_retries": 0}
    if not ok:
        result["error"] = {"code": "TIMEOUT" if timed_out else "INSPECTION_NOT_VERIFIED",
                           "message": "检查未完成或缺少实际 Skill/桥接工具证据；没有自动重试或放宽权限。"}
    _json_write(output / "result.json", result, secrets)
    return redact(result, secrets)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        super().error(redact(message))


def parser() -> argparse.ArgumentParser:
    result = _ArgumentParser(description="从代码调用固定版本官方 DSH；仅提供只读联调检查。")
    result.add_argument("--node", help="已安装的 Node 可执行文件；默认使用本机 Codex runtime 或 PATH")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="只检查本地 Node 和 DSH --version，不调用模型")
    inspect = commands.add_parser("inspect", help="载入 product-research 并只读查询指定已有任务")
    inspect.add_argument("run_id")
    inspect.add_argument("--output-dir", required=True, help="项目内新的或空的结果目录")
    inspect.add_argument("--timeout", type=float, default=180, help="单次检查超时，5–600 秒；不自动重试")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        node = find_node(args.node)
        if args.command == "check":
            result = {"ok": True, "runtime": check_runtime(WORKSPACE, node), "model_called": False}
        else:
            result = inspect_run(WORKSPACE, node, args.run_id,
                                 output_directory(args.output_dir, WORKSPACE), args.timeout)
        print(json.dumps(redact(result), ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if result["ok"] else (124 if result.get("timed_out") else 2)
    except AgentError as error:
        print(json.dumps({"ok": False, "error": {"code": error.code, "message": error.message}},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    except OSError:
        print(json.dumps({"ok": False, "error": {"code": "FILE_ACCESS_FAILED", "message": "无法读取运行时或写入结果目录。"}},
                         ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
