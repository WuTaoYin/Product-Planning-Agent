"""Embedded, bounded DSH admission of the existing persistent research engine.

DSH loads the native Skill and calls a run-bound MCP tool. The owning Python
process applies that one authorized start/resume directly to ``engine.start``;
it never calls its own public API or gives the model shell/file/network tools.
Business stages, reports, platform waits and human selection remain Python's
durable workflow. A DSH completion is not completion of market research.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from mvp.paths import user_data_root
from mvp.pipeline import store
from . import llm_client

ROOT = user_data_root() if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]
_GUARD = threading.RLock()
_ACTIVE = {"queued", "running"}
_TERMINAL = {"completed", "completed_with_gaps", "cancelled"}
_RESUMABLE = {"created", "failed", "interrupted", "waiting_sources", "waiting_survey", "waiting_video_fallback", "waiting_scoring"}
_MAX_BODY = 64 * 1024
_MAX_MODEL_BYTES = 16 * 1024 * 1024
_DISABLED_TOOLS = (
    "tool-plugin-manager", "tool-working-directory", "tool-bash", "tool-pwsh",
    "tool-jobs", "tool-fs", "tool-fs-search", "tool-subagent-control", "tool-subagent",
    "tool-subagent-fork", "tool-workflow", "tool-todo", "tool-goal", "tool-web",
)
_PUBLIC_FIELDS = (
    "id", "run_id", "operation", "status", "message", "tool_accepted",
    "created_at", "updated_at", "finished_at", "agent_completed", "requires_reconciliation",
    "analysis_model", "execution_model", "model_mapping", "model_warning",
    "audit_warning",
)
_helper = None


class DispatchError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _helpers(workspace: Path):
    global _helper
    if _helper is None:
        spec = importlib.util.spec_from_file_location("mvp_dsh_code_runtime", workspace / "scripts/dsh_agent.py")
        if spec is None or spec.loader is None:
            raise DispatchError("RUNTIME_HELPER_MISSING", "执行运行时适配文件缺失。")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _helper = module
    return _helper


def _safe(value):
    """No credential-shaped fields or values enter dispatch/audit output."""
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if re.search(r"(?:^|_)(?:api_key|token|password|secret|authorization|cookie)$", str(k), re.I)
                else _safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"\bsk-[A-Za-z0-9_-]{12,}|\bBearer\s+[^\s\"'<>]+", "[REDACTED]", value, flags=re.I)
    return value


def _public(record: dict | None) -> dict | None:
    return None if not isinstance(record, dict) else _safe({k: copy.deepcopy(record[k]) for k in _PUBLIC_FIELDS if k in record})


def _run_id(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise DispatchError("INVALID_RUN_ID", "任务编号必须是标准 UUID。") from None
    if str(parsed) != value.lower():
        raise DispatchError("INVALID_RUN_ID", "任务编号必须是标准 UUID。")
    return str(parsed)


def _eligible(state: dict, operation: str) -> None:
    if operation not in {"start", "resume"}:
        raise DispatchError("INVALID_OPERATION", "只支持启动或恢复已有调研任务。")
    if state.get("category_scope", {}).get("status") == "pending" or state["status"] == "waiting_category_confirmation":
        raise DispatchError("CATEGORY_CONFIRMATION_REQUIRED", "请先回答品类问题并确认研究范围，Agent 不能代为确认。")
    if state["status"] == "waiting_product_confirmation":
        raise DispatchError("HUMAN_SELECTION_REQUIRED", "请先由用户确认具体选品，Agent 不能代为确认。")
    if state["status"] in _TERMINAL:
        raise DispatchError("RUN_FINISHED", "任务已经结束；新调研请创建新任务。")
    if state["status"] == "running":
        raise DispatchError("RUN_ALREADY_RUNNING", "业务任务正在运行，请查看当前进度。")
    if state["status"] not in _RESUMABLE:
        raise DispatchError("RUN_NOT_RESUMABLE", "当前任务状态不能启动或恢复。")
    if operation == "start" and state["status"] != "created":
        raise DispatchError("RESUME_REQUIRED", "该任务已有执行记录，请明确选择恢复。")


_COLLECTION_CHANNEL_PLATFORMS = {
    "social": frozenset({"douyin", "xiaohongshu", "bilibili", "weibo"}),
    "commerce": frozenset({"taobao", "tmall", "jd"}),
}


def _collection_resources(state: dict) -> frozenset[str] | None:
    """Return isolated platform resources, or None for a conservative global hold.

    Persisted platform-only independent studies predate the channel marker. Their
    saved platform set is sufficient to identify the same resource boundary; old
    mixed studies and malformed/incomplete declarations keep the global lock.
    Taobao and Tmall share a browser/session even when their IDs differ.
    """
    settings = state.get("settings") or {}
    if not isinstance(settings, dict):
        return None
    platforms = settings.get("platforms")
    if (not isinstance(platforms, list) or not platforms
            or any(not isinstance(platform, str) for platform in platforms)):
        return None
    selected = frozenset(platforms)
    channel = settings.get("collection_channel")
    if channel is None and settings.get("research_track") in ("category", "product"):
        channel = next((name for name, allowed in _COLLECTION_CHANNEL_PLATFORMS.items()
                        if selected <= allowed), None)
    if (not isinstance(channel, str) or channel not in _COLLECTION_CHANNEL_PLATFORMS
            or not selected <= _COLLECTION_CHANNEL_PLATFORMS[channel]):
        return None
    return frozenset("alibaba" if platform in {"taobao", "tmall"} else platform for platform in selected)


def _live_slot(run_id: str, state: dict) -> None:
    if state.get("mode") != "live":
        return
    resources = _collection_resources(state)
    for other in store.list_runs():
        if other["id"] == run_id or other.get("mode") != "live":
            continue
        current = store.get(other["id"])
        ticket = current.get("agent_dispatch") or {}
        active = (current["status"] == "running" or ticket.get("status") in _ACTIVE | {"unknown"}
                  or ticket.get("requires_reconciliation"))
        if not active:
            continue
        occupied = _collection_resources(current)
        if resources is None or occupied is None or resources & occupied:
            raise DispatchError("LIVE_BROWSER_BUSY", "所选平台正在被另一个实时采集任务使用或等待核对；请稍后重试。其他空闲平台可独立采集。")


def model_route(config: dict) -> dict:
    """Explicitly map legacy analysis IDs onto the pinned native DSH catalog."""
    if not config.get("configured") or not isinstance(config.get("api_key"), str) or not config["api_key"].strip():
        raise DispatchError("MODEL_NOT_CONFIGURED", "请先配置 DeepSeek 模型接口。")
    try:
        parsed = urlsplit(str(config.get("base_url", "")))
        port = parsed.port
    except ValueError:
        raise DispatchError("UNSUPPORTED_MODEL_ENDPOINT", "内部 Agent 当前仅支持已配置的 DeepSeek 官方接口。") from None
    if (config.get("provider") != "deepseek" or parsed.scheme != "https"
            or parsed.hostname != "api.deepseek.com" or port not in (None, 443)
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise DispatchError("UNSUPPORTED_MODEL_ENDPOINT", "内部 Agent 当前仅支持已配置的 DeepSeek 官方接口。")
    analysis = config.get("model")
    mapping = {"deepseek-chat": "deepseek-flash", "deepseek-flash": "deepseek-flash", "deepseek-v4-pro": "deepseek-v4-pro"}
    if analysis not in mapping:
        raise DispatchError("UNSUPPORTED_EXECUTION_MODEL", "当前分析模型尚无已校验的官方 DSH 执行模型映射。")
    return {"analysis_model": analysis, "execution_model": mapping[analysis],
            "model_mapping": "legacy_deepseek_chat_to_official_flash" if analysis == "deepseek-chat" else "exact_official_model",
            "execution_endpoint": "https://api.deepseek.com/anthropic"}


class _Gateway:
    """One dispatch capability: stateless legacy Streamable HTTP MCP, loopback."""
    def __init__(self, service, context):
        self.service, self.context = service, context
        self.token = secrets.token_urlsafe(32)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def log_message(self, *args):
                pass

            def _send(self, status, payload=None):
                data = b"" if payload is None else json.dumps(_safe(payload), ensure_ascii=False, allow_nan=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                if data:
                    self.wfile.write(data)
                self.close_connection = True

            def do_POST(self):
                host = f"127.0.0.1:{owner.server.server_port}"
                origin = self.headers.get("Origin")
                if (self.path != "/mcp" or self.headers.get("Host") != host
                        or origin not in (None, f"http://{host}")
                        or not secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + owner.token)):
                    self._send(403, {"error": "forbidden"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= _MAX_BODY or self.headers.get("Transfer-Encoding"):
                        self._send(413, {"error": "invalid request size"})
                        return
                    request = json.loads(self.rfile.read(length).decode("utf-8"))
                    status, result = owner.dispatch(request)
                    self._send(status, result)
                except (ValueError, UnicodeError):
                    self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                except (BrokenPipeError, ConnectionResetError):
                    return

            def do_GET(self):
                self._send(405, {"error": "POST only; no SSE subscription"})

            do_DELETE = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}/mcp"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def dispatch(self, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        identity, method = request.get("id"), request["method"]
        if "id" not in request:
            return 202, None
        envelope = {"jsonrpc": "2.0", "id": identity}
        params = request.get("params") or {}
        if not isinstance(params, dict):
            return 200, {**envelope, "error": {"code": -32602, "message": "Invalid params"}}
        if method == "initialize":
            offered = params.get("protocolVersion")
            version = offered if offered in {"2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"} else "2025-11-25"
            return 200, {**envelope, "result": {"protocolVersion": version,
                "capabilities": {"tools": {}}, "serverInfo": {"name": "product-research-dispatch", "version": "1.0.0"}}}
        if method == "ping":
            return 200, {**envelope, "result": {}}
        if method == "tools/list":
            rid = self.context["run_id"]
            schema = {"type": "object", "properties": {"run_id": {"type": "string", "const": rid}},
                      "required": ["run_id"], "additionalProperties": False}
            tools = [{"name": name, "description": description, "inputSchema": schema,
                      "annotations": {"readOnlyHint": name in {"status", "artifacts"}, "openWorldHint": False}}
                     for name, description in (("status", "Read this exact research run's current persistent status."),
                         ("artifacts", "Read this exact run's generated artifact summary."),
                         (self.context["operation"], "Apply this one user-authorized workflow admission once; never confirms products or changes policies."))]
            return 200, {**envelope, "result": {"tools": tools}}
        if method == "tools/call":
            try:
                value = self.service._tool(self.context, params.get("name"), params.get("arguments"))
                result = {"content": [{"type": "text", "text": json.dumps(_safe(value), ensure_ascii=False, allow_nan=False)}],
                          "isError": False}
            except (DispatchError, KeyError) as error:
                code = getattr(error, "code", "RUN_NOT_FOUND")
                result = {"content": [{"type": "text", "text": json.dumps({"ok": False, "code": code,
                            "message": str(error)}, ensure_ascii=False)}], "isError": True}
            return 200, {**envelope, "result": result}
        # The installed official client first probes MCP 2026 server/discover;
        # method-not-found is its documented legacy initialization fallback.
        return 200, {**envelope, "error": {"code": -32601, "message": "Method not found"}}


class DispatchService:
    def __init__(self, *, workspace=ROOT, runner=None, executor=None):
        self.workspace = Path(workspace).resolve()
        self.runner = runner or self._run_model
        self.executor = executor or ThreadPoolExecutor(max_workers=2, thread_name_prefix="dsh-dispatch")
        self._contexts = {}
        self._jobs = {}

    def get_dispatch(self, run_id: str) -> dict | None:
        return _public(store.get(_run_id(run_id)).get("agent_dispatch"))

    def _directory(self, run_id, dispatch_id):
        return store.run_dir(run_id) / "agent_dispatch" / dispatch_id

    def _storage_warning(self, context, action, error):
        """An audit mirror failure never erases a durable business receipt."""
        def warn(state):
            record = state.get("agent_dispatch") or {}
            if record.get("id") != context["id"]:
                return
            record["audit_warning"] = "部分调度审计文件写入失败；业务回执以持久状态为准。"
            rows = record.setdefault("audit_warnings", [])
            rows.append({"time": store.utcnow(), "action": action, "error_type": type(error).__name__})
            record["audit_warnings"] = rows[-20:]
        try:
            store.mutate(context["run_id"], warn)
        except Exception:
            pass  # Preserve the original durable marker if storage is unavailable.

    def _update(self, context, **changes):
        with _GUARD:
            def update(state):
                record = state.get("agent_dispatch")
                if not record or record.get("id") != context["id"]:
                    raise DispatchError("STALE_DISPATCH", "调度票据已过期，不能推进任务。")
                record.update(_safe(changes), updated_at=store.utcnow())
            state = store.mutate(context["run_id"], update)
            record = state["agent_dispatch"]
            try:
                store.write_json(context["directory"] / "dispatch.json", _safe(record))
            except Exception as error:
                self._storage_warning(context, "dispatch_mirror", error)
            return record

    def _audit(self, context, action, **details):
        with _GUARD:
            record = _safe({"time": store.utcnow(), "action": action, **details})
            path = context["directory"] / "audit.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")

    def _audit_safe(self, context, action, **details):
        try:
            self._audit(context, action, **details)
        except Exception as error:
            self._storage_warning(context, action, error)

    def submit(self, run_id: str, operation="start", *, timeout=180) -> dict:
        run_id = _run_id(run_id)
        if type(timeout) not in (int, float) or not 5 <= timeout <= 600:
            raise DispatchError("INVALID_TIMEOUT", "调度超时须为 5 到 600 秒。")
        with _GUARD:
            state = store.get(run_id)
            current = state.get("agent_dispatch") or {}
            if current.get("status") in _ACTIVE:
                return {"run": state, "dispatch": _public(current)}
            if current.get("status") == "unknown" or current.get("requires_reconciliation"):
                raise DispatchError("DISPATCH_OUTCOME_UNKNOWN", "上次调度结果不确定，请先人工核对状态与审计；不会自动重放。")
            _eligible(state, operation)  # Human/finished gates precede runtime/key checks.
            _live_slot(run_id, state)
            config = llm_client.get_llm_config()
            route = model_route(config)
            identity = str(uuid.uuid4())
            now = store.utcnow()
            record = {"id": identity, "run_id": run_id, "operation": operation,
                      "status": "queued", "message": "等待内部 Agent 调用已授权业务工具。",
                      "tool_accepted": False, "created_at": now, "updated_at": now,
                      "requires_reconciliation": False, "effect": {"phase": "not_applied"},
                      **route}
            def claim(state):
                prior = state.get("agent_dispatch") or {}
                if prior.get("status") in _ACTIVE | {"unknown"} or prior.get("requires_reconciliation"):
                    raise DispatchError("DISPATCH_BUSY", "已有未结束调度，请刷新查看。")
                _eligible(state, operation)
                state["agent_dispatch"] = record
                store.event(state, "内部 Agent 调度已排队；业务流程仍使用已保存节点。", dispatch_id=identity)
            state = store.mutate(run_id, claim)
            directory = self._directory(run_id, identity)
            context = {"id": identity, "run_id": run_id, "operation": operation, "directory": directory,
                       "timeout": timeout, "config": config, "route": route,
                       "skill_loaded": False, "calls": {}, "violations": [], "tool_count": 0}
            try:
                directory.mkdir(parents=True, exist_ok=False)
                self._contexts[identity] = context
                store.write_json(directory / "dispatch.json", _safe(record))
                self._audit(context, "queued", operation=operation, business_status=state["status"])
                self._jobs[identity] = self.executor.submit(self._execute, context)
            except Exception:
                try:
                    self._update(context, status="failed", message="内部调度队列未能启动；没有调用业务工具。", finished_at=store.utcnow())
                finally:
                    context.pop("config", None)
                    self._contexts.pop(identity, None)
                raise DispatchError("QUEUE_FAILED", "内部调度队列未能启动；可查看审计后重新发起。") from None
            return {"run": state, "dispatch": _public(record)}

    def _observe(self, context, event):
        with _GUARD:
            kind = event.get("type")
            if kind == "tool_call":
                context["calls"][event.get("callId")] = event
                allowed = {"skill", "mcp__product_research__status", "mcp__product_research__artifacts",
                           "mcp__product_research__" + context["operation"]}
                if event.get("tool") not in allowed:
                    context["violations"].append(str(event.get("tool")))
                elif event.get("tool") == "skill" and event.get("input") != {"name": "product-research"}:
                    context["violations"].append("skill_arguments")
            elif kind == "tool_result":
                call = context["calls"].get(event.get("callId")) or {}
                if (call.get("tool") == "skill" and call.get("input") == {"name": "product-research"}
                        and event.get("status") == "completed" and not event.get("error")
                        and '<skill_content name="product-research">' in str(event.get("result", ""))):
                    context["skill_loaded"] = True
                    self._audit_safe(context, "skill_loaded", skill_name="product-research")

    def _tool(self, context, name, arguments):
        with _GUARD:
            if not isinstance(arguments, dict) or arguments != {"run_id": context["run_id"]}:
                raise DispatchError("TOOL_ARGUMENTS_DENIED", "工具只允许当前绑定任务，不接受其他字段。")
            if name not in {"status", "artifacts", context["operation"]}:
                raise DispatchError("TOOL_NOT_ALLOWED", "该工具不在当前调度授权范围。")
            context["tool_count"] += 1
            if context["tool_count"] > 12:
                raise DispatchError("TOOL_BUDGET_EXCEEDED", "本次调度工具次数已达上限；没有自动重试。")
            state = store.get(context["run_id"])
            current = state.get("agent_dispatch") or {}
            if current.get("id") != context["id"] or current.get("status") not in _ACTIVE:
                raise DispatchError("STALE_DISPATCH", "调度票据已关闭或过期。")
            if name in {"status", "artifacts"}:
                self._audit_safe(context, "tool_read", tool=name, business_status=state["status"])
                if name == "status":
                    return {"ok": True, "run_id": state["id"], "status": state["status"],
                            "category": state.get("category"), "mode": state.get("mode"),
                            "synthetic": state.get("synthetic", False),
                            "selected": state.get("selected"), "waiting_reason": state.get("waiting_reason"),
                            "artifact_count": len(state.get("artifacts", []))}
                return {"ok": True, "run_id": state["id"], "status": state["status"],
                        "mode": state.get("mode"), "synthetic": state.get("synthetic", False),
                        "artifact_count": len(state.get("artifacts", [])),
                        "artifacts": [{k: item.get(k) for k in ("name", "stage", "kind")}
                                      for item in state.get("artifacts", [])[:100]]}
            if not context["skill_loaded"] or context["violations"]:
                raise DispatchError("SKILL_NOT_VERIFIED", "尚未验证原生流程 Skill 已载入，不能推进任务。")
            if current.get("requires_reconciliation"):
                raise DispatchError("TOOL_OUTCOME_UNKNOWN", "已有未核对业务调用，不能重试。")
            effect = current.get("effect", {})
            if effect.get("phase") == "applied":
                self._audit_safe(context, "duplicate_effect_read", tool=name)
                return {"ok": True, "receipt": effect["receipt"], "duplicate": True}
            if effect.get("phase") != "not_applied":
                raise DispatchError("TOOL_OUTCOME_UNKNOWN", "已有未核对业务调用，不能重试。")
            _eligible(state, context["operation"])
            _live_slot(context["run_id"], state)
            self._update(context, effect={"phase": "applying", "before_status": state["status"]})
            self._audit_safe(context, "tool_effect_started", tool=name, before_status=state["status"])
            try:
                from mvp.pipeline import engine
                result = engine.start(context["run_id"])
                receipt = {"dispatch_id": context["id"], "run_id": context["run_id"],
                           "operation": name, "business_status": result["status"], "accepted_at": store.utcnow()}
                self._update(context, tool_accepted=True, effect={"phase": "applied", "receipt": receipt})
            except Exception as error:
                # A database commit may have succeeded before a later storage error.
                latest = store.get(context["run_id"]).get("agent_dispatch") or {}
                accepted = latest.get("effect", {})
                if (latest.get("id") == context["id"] and latest.get("tool_accepted")
                        and accepted.get("phase") == "applied"):
                    self._storage_warning(context, "receipt_post_commit", error)
                    return {"ok": True, "receipt": accepted["receipt"], "duplicate": False}
                self._update(context, effect={"phase": "unknown"}, requires_reconciliation=True,
                             message="业务工具返回中断；请核对实际状态，不会重复执行。")
                self._audit_safe(context, "tool_effect_unknown", error_type=type(error).__name__)
                raise DispatchError("TOOL_OUTCOME_UNKNOWN", "业务调用结果需要核对；不会自动重试。") from None
            self._audit_safe(context, "tool_effect_applied", receipt=receipt)
            return {"ok": True, "receipt": receipt, "duplicate": False}

    def _patch(self, context, gateway):
        lines = [f"- id: {name}\n  disabled: true" for name in _DISABLED_TOOLS]
        lines += ["- id: agent-default-model\n  config:\n    provider: deepseek-official\n    model: " + context["route"]["execution_model"],
                  "- insert:\n    - id: bound-research-tools\n      name: '@deepseek-ai/dsh-mcp-client'\n      config:\n"
                  "        serverName: product_research\n        transport: streamable-http\n"
                  f"        url: '{gateway.url}'\n        headers:\n"
                  "          Authorization: !!js \"'Bearer ' + process.env.DSH_RESEARCH_MCP_TOKEN\"\n"
                  "        toolCallTimeoutMs: 30000\n        failOnStartupError: true\n        reconnect:\n          enabled: false"]
        patch = context["directory"] / "dispatch.patch.yml"
        patch.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        return patch

    def _prompt(self, context):
        name = "mcp__product_research__" + context["operation"]
        arguments = json.dumps({"run_id": context["run_id"]}, ensure_ascii=False)
        return (
            "你是本软件的内部商品调研调度 Agent；本轮仅处理一个用户明确授权的业务推进。\n"
            "先调用原生 skill 工具，参数 {\"name\":\"product-research\"}。\n"
            "本嵌入式环境使用下述绑定 MCP 工具代替 Skill 中的 CLI 示例；无需命令行。\n"
            f"载入成功后调用 mcp__product_research__status({arguments})，"
            f"再调用一次 {name}({arguments})，最后调用 status 和 artifacts 阅读实际结果。\n"
            "业务工具一次返回接收回执后立即总结退出，Python后台自行执行到其已有暂停节点；不要轮询等待整项研究完成。\n"
            "不得确认选品、改变视频/问卷/缺渠道策略、跳过平台障碍、创建任务或调用其他工具。\n"
            "任一工具失败即停止并如实报告，不重试、不提权。返回已观察业务状态和是否已接收；"
            "工具接收不等于研究完成，平台等待、人工选品和回测标识必须保留。"
        )

    def _finish(self, context, result=None, error=None):
        # A handler can still be applying the tool after the model process exits.
        # Read and finalize under the same lock as tool admission, never a stale snapshot.
        with _GUARD:
            record = store.get(context["run_id"])["agent_dispatch"]
            applied = bool(record.get("tool_accepted") and record.get("effect", {}).get("phase") == "applied")
            unknown = record.get("effect", {}).get("phase") in {"applying", "unknown"}
            completed = bool(not error and (result or {}).get("agent_completed") and not context["violations"])
            if applied:
                status, message = "submitted", "已交给业务流程执行；请按任务实际节点查看进度和报告。"
            elif unknown:
                status, message = "unknown", "业务调用结果待人工核对；没有自动重放。"
            else:
                status, message = "failed", "内部 Agent 未提交业务推进；请查看失败原因后再决定。"
            self._update(context, status=status, message=message, finished_at=store.utcnow(),
                         agent_completed=completed, requires_reconciliation=unknown,
                         model_warning=None if completed else ("执行失败：" + type(error).__name__ if error
                             else (result or {}).get("error") or "Agent 未正常完成；业务状态独立保留。"))
            self._audit_safe(context, "dispatch_exception" if error else "dispatch_finished", status=status,
                             agent_completed=completed, tool_accepted=applied, violations=context["violations"])

    def _execute(self, context):
        try:
            with _GUARD:
                current = store.get(context["run_id"]).get("agent_dispatch") or {}
                if current.get("id") != context["id"] or current.get("status") != "queued":
                    return  # A recovered or superseded worker must never regain authority.
                self._update(context, status="running", message="内部 Agent 正在载入流程技能并调用绑定业务工具。")
            with _Gateway(self, context) as gateway:
                patch = self._patch(context, gateway)
                result = self.runner(context=context, gateway=gateway, patch=patch,
                                     prompt=self._prompt(context), on_event=lambda event: self._observe(context, event))
            self._finish(context, result=result)
        except Exception as error:
            try:
                self._finish(context, error=error)
            except Exception:
                pass  # The durable applying marker still prevents replay after storage failure.
        finally:
            with _GUARD:
                context.pop("config", None)
                self._contexts.pop(context["id"], None)

    def _run_model(self, *, context, gateway, patch, prompt, on_event):
        helper = _helpers(self.workspace)
        node = helper.find_node()
        runtime = helper.check_runtime(self.workspace, node)
        config = context["config"]
        key = config["api_key"]
        env = dict(os.environ)
        env.update(DEEPSEEK_API_KEY=key, DEEPSEEK_BASE_URL=context["route"]["execution_endpoint"],
                   DSH_HOME=str(self.workspace / ".local/dsh-dispatch-home"), DSH_PERMISSION_MODE="read-only",
                   DSH_RESEARCH_MCP_TOKEN=gateway.token, PYTHONDONTWRITEBYTECODE="1", NO_COLOR="1")
        env["PATH"] = str(node.parent) + os.pathsep + env.get("PATH", "")
        skill_patch = helper.skill_patch(self.workspace, patch.parent)
        command = [str(node), runtime["dsh_bin"], "--profile", "headless", "--patch",
                   str(skill_patch.resolve()), "--patch", str(patch.resolve()),
                   "--json", "--permission-mode", "read-only", "--approval-policy", "never", "-"]
        private_values = (key, gateway.token)
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        process = subprocess.Popen(command, cwd=str(self.workspace), env=env, shell=False,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace", **options)
        events, errors, malformed = [], [], []
        budget = [0]
        budget_guard = threading.Lock()
        overflow = threading.Event()

        def consume(stream, is_events):
            for line in iter(lambda: stream.readline(65537), ""):
                with budget_guard:
                    budget[0] += len(line.encode("utf-8"))
                    if budget[0] > _MAX_MODEL_BYTES:
                        overflow.set()
                        continue
                safe_line = helper.redact(line, private_values)
                if not is_events:
                    errors.append(safe_line)
                    continue
                try:
                    parsed = helper.parse_events(line)
                    if len(parsed) != 1:
                        raise ValueError("missing event")
                    event = helper.redact(parsed[0], private_values)
                    events.append(event)
                    on_event(event)
                except Exception:
                    malformed.append(safe_line[:2000])

        readers = [threading.Thread(target=consume, args=(process.stdout, True), daemon=True),
                   threading.Thread(target=consume, args=(process.stderr, False), daemon=True)]
        for reader in readers:
            reader.start()
        timed_out = False
        try:
            process.stdin.write(prompt)
            process.stdin.close()
            code = process.wait(timeout=context["timeout"])
        except subprocess.TimeoutExpired:
            timed_out = True
            helper._terminate_tree(process)
            try:
                code = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                code = 124
        except BaseException:
            helper._terminate_tree(process)
            raise
        for reader in readers:
            reader.join(timeout=3)
        (context["directory"] / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
        (context["directory"] / "stderr.txt").write_text("".join(errors), encoding="utf-8")
        finals = [e for e in events if e.get("type") == "final"]
        final = finals[0] if len(finals) == 1 else None
        sessions = [e for e in events if e.get("type") == "session"]
        session = sessions[0] if len(sessions) == 1 else None
        completed = bool(code == 0 and not timed_out and not malformed and not overflow.is_set()
                         and final and session and final.get("sessionId") == session.get("sessionId")
                         and isinstance(final.get("reason"), dict)
                         and final["reason"].get("kind") == "completed" and events[-1] is final)
        result = {"agent_completed": completed, "process_exit_code": code, "timed_out": timed_out,
                  "event_count": len(events), "runtime": runtime, "final": final,
                  "error": "TIMEOUT" if timed_out else (None if completed else "AGENT_NOT_COMPLETED")}
        reason_error = ((final or {}).get("reason") or {}).get("error")
        if not completed and not timed_out and isinstance(reason_error, dict):
            error_code = str(reason_error.get("code") or "AGENT_NOT_COMPLETED")[:80]
            error_message = str(reason_error.get("message") or "")[:400]
            result["error"] = helper.redact(f"{error_code}: {error_message}", private_values)
        store.write_json(context["directory"] / "model_result.json", helper.redact(result, private_values))
        return result

    def list_audit(self, run_id):
        run_id = _run_id(run_id)
        store.get(run_id)
        rows = []
        for path in sorted((store.run_dir(run_id) / "agent_dispatch").glob("*/dispatch.json")):
            try:
                rows.append(_public(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue
        return {"run_id": run_id, "dispatches": rows}

    def recover_interrupted(self):
        count = 0
        with _GUARD:
            for item in store.list_runs():
                state = store.get(item["id"])
                record = state.get("agent_dispatch") or {}
                if record.get("status") not in _ACTIVE or record.get("id") in self._contexts:
                    continue
                context = {"run_id": item["id"], "id": record["id"],
                           "directory": self._directory(item["id"], record["id"])}
                applied = bool(record.get("tool_accepted") and record.get("effect", {}).get("phase") == "applied")
                self._update(context, status="submitted" if applied else "unknown", requires_reconciliation=not applied,
                             message="重启后保留已接收业务回执；请查看任务状态。" if applied else "调度被重启中断，请人工核对；未自动重放。",
                             agent_completed=False, finished_at=store.utcnow())
                self._audit_safe(context, "recovered_without_replay", tool_accepted=applied)
                count += 1
        return count


_default = DispatchService()


def submit(run_id: str, operation="start", *, timeout=180):
    if os.environ.get("MVP_USE_DSH") != "1":
        from mvp.pipeline import engine

        if operation not in {"start", "resume"}:
            raise ValueError("未知研究操作")
        return {"run": engine.start(run_id), "executor": "builtin"}
    return _default.submit(run_id, operation, timeout=timeout)


def get_dispatch(run_id: str):
    return _default.get_dispatch(run_id)


def list_audit(run_id: str):
    return _default.list_audit(run_id)


def recover_interrupted():
    return _default.recover_interrupted()
