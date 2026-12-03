"""Public readiness for the embedded Agent, separate from workflow acceptance."""
from __future__ import annotations

import json
from pathlib import Path

from . import llm_client

ROOT = Path(__file__).resolve().parents[3]
VERSION = "0.2.2-rc.1"


def _read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def get_status() -> dict:
    installed = any(
        (info := _read_object(path)).get("name") == "@deepseek-ai/dsh"
        and info.get("version") == VERSION
        and (path.parent / "lib/bin.js").is_file()
        for path in (ROOT / ".local/dsh-npm-cache/_npx").glob("*/node_modules/@deepseek-ai/dsh/package.json")
    )
    verification = _read_object(ROOT / ".local/agent_runtime/verification.json")
    evidence = verification.get("evidence")
    runtime_info = verification.get("runtime")
    verified = bool(verification.get("ok") is True
                    and verification.get("agent_completed") is True
                    and isinstance(runtime_info, dict) and runtime_info.get("dsh_version") == VERSION
                    and isinstance(evidence, dict) and evidence.get("verified") is True
                    and evidence.get("skill_loaded") is True)
    dispatch = _read_object(ROOT / ".local/agent_runtime/dispatch_verification.json")
    dispatch_evidence = dispatch.get("evidence") or {}
    dispatch_runtime = dispatch.get("runtime") or {}
    dispatch_verified = bool(dispatch.get("ok") is True
                             and isinstance(dispatch_runtime, dict)
                             and dispatch_runtime.get("dsh_version") == VERSION
                             and isinstance(dispatch_evidence, dict)
                             and dispatch_evidence.get("skill_loaded") is True
                             and dispatch_evidence.get("tool_accepted") is True
                             and dispatch_evidence.get("pause_before_selection") is True)
    configured = llm_client.get_llm_config().get("configured", False)
    ready = installed and verified and bool(configured)
    if ready and dispatch_verified:
        label, message = "研究调度已验证", "流程技能与受限业务工具已联调；平台结果和阶段完成度以任务记录为准。"
    elif ready:
        label, message = "代码接口已连通", "流程技能和任务查询已验证；平台采集范围以每次任务实际结果为准。"
    elif not installed:
        label, message = "执行引擎待准备", "尚未找到项目固定版本的执行引擎。已有报告仍可审阅。"
    elif not configured:
        label, message = "等待模型配置", "填写模型接口信息后进行连接测试。"
    else:
        label, message = "等待接口联调", "运行时已准备，流程技能与业务工具仍需代码联调。"
    return {"ready": ready, "status_label": label, "message": message,
            "runtime_installed": installed, "code_integration_verified": verified,
            "dispatch_integration_verified": dispatch_verified,
            "workflow_execution": "embedded_dsh_dispatch_with_persistent_engine",
            "browser_execution": "existing_platform_collectors",
            "browser_agent_verified": False,
            "all_platforms_verified": False}
