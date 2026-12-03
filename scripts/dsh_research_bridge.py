"""Bounded DSH CLI for the existing local research API; standard library only.

This bridge does not implement research or authorize a product selection.
Examples::

    python scripts/dsh_research_bridge.py health
    python scripts/dsh_research_bridge.py list --project-id 1
    python scripts/dsh_research_bridge.py create --json-file request.json
    python scripts/dsh_research_bridge.py status <run-uuid>
    python scripts/dsh_research_bridge.py resume <run-uuid>

Requests are dispatched once. In particular, an uncertain create result must be
reconciled using list/status before a person decides whether to create again.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

BASE_URL = "http://127.0.0.1:8766"
RESEARCH_PATH = "/api/v1/research"
MAX_JSON_BYTES = 2 * 1024 * 1024
_SECRET_KEY = re.compile(
    r"^(?:(?:.*[-_])?api[-_]?key|authorization|"
    r"access[-_]?token|refresh[-_]?token|token|password|passwd|secret|"
    r"client[-_]?secret|credentials?|cookie|cookies|set-cookie)$", re.IGNORECASE,
)
_SECRET_VALUE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}|\bBearer\s+[^\s\"'<>]+", re.IGNORECASE)


def redact(value: Any) -> Any:
    """Redact credential fields and common API key patterns before JSON output."""
    if isinstance(value, dict):
        return {str(key): "[REDACTED]" if _SECRET_KEY.fullmatch(str(key)) else redact(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub("[REDACTED]", value)
    return value


class BridgeError(Exception):
    def __init__(self, code: str, message: str, *, status: int | None = None,
                 outcome_unknown: bool = False, next_action: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.outcome_unknown = outcome_unknown
        self.next_action = next_action

    def payload(self) -> dict:
        result: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.status is not None:
            result["http_status"] = self.status
        if self.outcome_unknown:
            result["outcome"] = "unknown"
        if self.next_action:
            result["next_action"] = self.next_action
        return {"ok": False, "error": result}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _local_transport(request: Request, timeout: float):
    # Proxy environment variables and redirects must not move this local call
    # (or its JSON body) to another server. There is deliberately no URL option.
    return build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout)


def _run_id(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise BridgeError("INVALID_RUN_ID", "run_id 必须是服务生成的 UUID。") from None
    if str(parsed) != value.lower():
        raise BridgeError("INVALID_RUN_ID", "run_id 必须采用带连字符的标准 UUID 格式。")
    return str(parsed)


def _positive_id(value: str) -> int:
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("必须是正整数") from None
    if result <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return result


def _timeout(value: str) -> float:
    try:
        result = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout 必须为 1 到 60 秒") from None
    if not 1 <= result <= 60:
        raise argparse.ArgumentTypeError("timeout 必须为 1 到 60 秒")
    return result


def _port(value: str) -> int:
    port = _positive_id(value)
    if port > 65535:
        raise argparse.ArgumentTypeError("端口须为 1 到 65535")
    return port


def _reject_nonfinite(value: str):
    raise ValueError("JSON 不允许非有限数字")


def read_json_file(path: str) -> dict:
    try:
        with Path(path).open("rb") as stream:
            content = stream.read(MAX_JSON_BYTES + 1)
        if len(content) > MAX_JSON_BYTES:
            raise BridgeError("INPUT_TOO_LARGE", "JSON 请求文件超过 2 MiB。")
        payload = json.loads(content.decode("utf-8-sig"), parse_constant=_reject_nonfinite)
        # The standard decoder also accepts e.g. 1e999 as infinity.
        json.dumps(payload, allow_nan=False)
    except BridgeError:
        raise
    except (OSError, ValueError, UnicodeError):
        # Do not echo the input, exception text, filename, or arbitrary secrets.
        raise BridgeError("INVALID_INPUT", "无法读取 UTF-8 JSON 对象文件。") from None
    if not isinstance(payload, dict):
        raise BridgeError("INVALID_INPUT", "JSON 请求必须是对象。")
    return payload


class ResearchBridge:
    """Only named operations are exposed; the business API validates payloads."""

    def __init__(self, *, timeout: float = 15, port: int = 8766, transport: Callable | None = None):
        if not 1 <= timeout <= 60:
            raise ValueError("timeout must be between 1 and 60 seconds")
        self.timeout = timeout
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        self.base_url = f"http://127.0.0.1:{port}"
        self._transport = transport or _local_transport

    def _request(self, method: str, path: str, payload: dict | None = None,
                 *, operation: str, project_id: int | None = None,
                 run_id: str | None = None) -> dict:
        data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token := os.environ.get("MVP_ENTERPRISE_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        request = Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self._transport(request, self.timeout) as response:
                if response.status < 200 or response.status >= 300:
                    raise self._http_error(response.status, method, operation, project_id, run_id)
                content = response.read(MAX_JSON_BYTES + 1)
            if len(content) > MAX_JSON_BYTES:
                raise self._uncertain_error("RESPONSE_TOO_LARGE", "本地服务 JSON 响应超过 2 MiB。",
                                            method, operation, project_id, run_id)
            result = json.loads(content.decode("utf-8"), parse_constant=_reject_nonfinite)
            if not isinstance(result, dict):
                raise ValueError("response is not an object")
            return result
        except BridgeError:
            raise
        except HTTPError as exc:
            # Do not echo server bodies: validation errors may contain inputs.
            status = exc.code
            exc.close()
            raise self._http_error(status, method, operation, project_id, run_id) from None
        except (URLError, OSError, http.client.HTTPException, TimeoutError):
            raise self._uncertain_error("LOCAL_SERVICE_UNAVAILABLE", "本地服务未连接或响应中断；本命令未自动重试。",
                                        method, operation, project_id, run_id) from None
        except (ValueError, UnicodeError):
            raise self._uncertain_error("INVALID_RESPONSE", "本地服务未返回有效 JSON 对象；本命令未自动重试。",
                                        method, operation, project_id, run_id) from None

    @staticmethod
    def _uncertain_error(code, message, method, operation, project_id, run_id):
        if method != "POST":
            return BridgeError(code, message)
        if operation == "create":
            query = "list" + (f" --project-id {project_id}" if type(project_id) is int and project_id > 0 else "")
            action = f"创建结果未知，勿直接重复创建。先运行 {query}，再用 status <run_id> 核对已有任务。"
        else:
            action = f"先运行 status {run_id} 核对任务状态，再决定是否继续。"
        return BridgeError(code, message, outcome_unknown=True, next_action=action)

    @classmethod
    def _http_error(cls, status, method, operation, project_id, run_id):
        if method == "POST" and status >= 500:
            error = cls._uncertain_error("HTTP_ERROR", "本地服务发生错误；本命令未自动重试。",
                                         method, operation, project_id, run_id)
            error.status = status
            return error
        message = "本地服务拒绝重定向。" if 300 <= status < 400 else "本地服务拒绝请求；请核对参数与任务状态。"
        return BridgeError("HTTP_ERROR", message, status=status)

    def health(self) -> dict:
        return self._request("GET", "/api/v1/health", operation="health")

    def capabilities(self) -> dict:
        return self._request("GET", RESEARCH_PATH + "/capabilities", operation="capabilities")

    def list_runs(self, project_id: int | None = None) -> dict:
        if project_id is not None and (type(project_id) is not int or project_id <= 0):
            raise BridgeError("INVALID_PROJECT_ID", "project_id 必须是正整数。")
        suffix = "" if project_id is None else f"?project_id={project_id}"
        return self._request("GET", RESEARCH_PATH + "/runs" + suffix, operation="list")

    def status(self, run_id: str) -> dict:
        return self._request("GET", RESEARCH_PATH + "/runs/" + _run_id(run_id), operation="status")

    def create(self, payload: dict) -> dict:
        settings = payload.get("settings")
        if isinstance(settings, dict) and "video_fallback" in settings:
            if settings["video_fallback"] not in ("caption", "native_only"):
                raise BridgeError("VIDEO_POLICY_NOT_AUTHORIZED", "桥接只允许 caption/native_only；其他视频处理策略请由用户在工作台确认。")
        result = self._request("POST", RESEARCH_PATH + "/runs", payload,
                               operation="create", project_id=payload.get("project_id"))
        state = result.get("run")
        try:
            _run_id(state.get("id") if isinstance(state, dict) else None)
        except BridgeError:
            raise self._uncertain_error("INVALID_RESPONSE", "创建响应缺少有效 run_id；本命令未自动重试。",
                                        "POST", "create", payload.get("project_id"), None) from None
        return result

    def start(self, run_id: str) -> dict:
        run_id = _run_id(run_id)
        return self._request("POST", f"{RESEARCH_PATH}/runs/{run_id}/start", operation="start", run_id=run_id)

    def resume(self, run_id: str) -> dict:
        run_id = _run_id(run_id)
        return self._request("POST", f"{RESEARCH_PATH}/runs/{run_id}/resume",
                             operation="resume", run_id=run_id)

    def artifacts(self, run_id: str) -> dict:
        run_id = _run_id(run_id)
        state = self.status(run_id).get("run")
        if not isinstance(state, dict) or not isinstance(state.get("artifacts"), list):
            raise BridgeError("INVALID_RESPONSE", "任务响应缺少产物清单。")
        return {"run_id": run_id, "status": state.get("status"), "artifacts": state["artifacts"]}


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        super().error(redact(message))


def parser() -> argparse.ArgumentParser:
    result = _ArgumentParser(description="本地商品调研桥接，仅访问 127.0.0.1，不提供选品确认。")
    result.add_argument("--timeout", type=_timeout, default=15, help="HTTP 超时秒数，1–60，默认 15")
    result.add_argument("--port", type=_port, metavar="PORT", default=8766,
                        help="本机工作台端口，默认 8766；默认启动的工作台使用 8000")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="查询已有主应用健康接口")
    commands.add_parser("capabilities", help="查询引擎能力")
    listing = commands.add_parser("list", help="列出已有调研任务")
    listing.add_argument("--project-id", type=_positive_id)
    creating = commands.add_parser("create", help="从 JSON 文件创建任务，不自动启动或重试")
    creating.add_argument("--json-file", required=True)
    for name, help_text in (("status", "查询任务"), ("start", "启动已有任务"),
                            ("resume", "恢复已有任务"), ("artifacts", "列出阶段产物，不下载文件")):
        subparser = commands.add_parser(name, help=help_text)
        subparser.add_argument("run_id")
    return result


def main(argv: list[str] | None = None, *, transport: Callable | None = None) -> int:
    args = parser().parse_args(argv)
    bridge = ResearchBridge(timeout=args.timeout, port=args.port, transport=transport)
    try:
        if args.command == "list":
            result = bridge.list_runs(args.project_id)
        elif args.command == "create":
            result = bridge.create(read_json_file(args.json_file))
        elif args.command in ("status", "start", "resume", "artifacts"):
            result = getattr(bridge, args.command)(args.run_id)
        else:
            result = getattr(bridge, args.command)()
        print(json.dumps(redact({"ok": True, **result}), ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except BridgeError as exc:
        print(json.dumps(redact(exc.payload()), ensure_ascii=False, indent=2), file=sys.stderr)
        return 3 if exc.outcome_unknown else 2
    except KeyboardInterrupt:
        # A signal may interrupt after the server has committed an operation.
        if args.command == "create":
            message = "创建结果未知，勿重复创建。先运行 list，再用 status <run_id> 核对已有任务。"
        elif args.command in ("start", "resume"):
            message = f"操作结果未知。先运行 status {args.run_id} 核对已有任务。"
        else:
            message = "查询已中断。"
        print(json.dumps(redact({"ok": False, "error": {"code": "INTERRUPTED", "message": message}}),
                         ensure_ascii=False), file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
