"""Offline dispatch contracts using real isolated persistence and a fake DSH."""
import copy
import json
import threading
from concurrent.futures import Future
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

import pytest

from mvp import db
from mvp.pipeline import engine, store
from mvp.services import dsh_dispatch as dispatch

CONFIG = {"configured": True, "provider": "deepseek", "api_key": "fixture-private-key",
          "model": "deepseek-chat", "base_url": "https://api.deepseek.com/v1"}


class DeferredExecutor:
    def __init__(self):
        self.tasks = []

    def submit(self, function, *args):
        future = Future()
        self.tasks.append((function, args, future))
        return future

    def run_next(self):
        function, args, future = self.tasks.pop(0)
        future.set_running_or_notify_cancel()
        result = function(*args)
        future.set_result(result)
        return result


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'dispatch.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    monkeypatch.setattr(dispatch.llm_client, "get_llm_config", lambda: copy.deepcopy(CONFIG))
    project_id = db.get_active_project_id()
    calls = []
    def accept(run_id):
        calls.append(run_id)
        return store.mutate(run_id, lambda state: state.update(status="running"))
    monkeypatch.setattr(engine, "start", accept)
    yield tmp_path, project_id, calls
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def create(project_id, *, mode="backtest", status="created"):
    run = store.create(project_id, "文创", mode,
                       {"use_llm": False, "video_fallback": "native_only", "allow_partial_sources": False}, None)
    if status != "created":
        run = store.mutate(run["id"], lambda state: state.update(status=status))
    return run


def load_skill(on_event):
    on_event({"type": "tool_call", "callId": "s", "tool": "skill", "input": {"name": "product-research"}})
    on_event({"type": "tool_result", "callId": "s", "status": "completed",
              "result": '<skill_content name="product-research">instructions</skill_content>'})


def rpc(gateway, method, params=None, *, identity=1):
    request = {"jsonrpc": "2.0", "id": identity, "method": method}
    if params is not None:
        request["params"] = params
    status, response = gateway.dispatch(request)
    assert status == 200
    return response


def call_tool(gateway, name, run_id, **extra):
    response = rpc(gateway, "tools/call", {"name": name, "arguments": {"run_id": run_id, **extra}})
    result = response["result"]
    return result, json.loads(result["content"][0]["text"])


def successful_runner(*, context, gateway, patch, prompt, on_event):
    load_skill(on_event)
    result, status = call_tool(gateway, "status", context["run_id"])
    assert not result["isError"]
    assert status["mode"] in {"live", "existing", "backtest"}
    assert status["synthetic"] is (status["mode"] == "backtest")
    assert status["category"] == "文创"
    result, value = call_tool(gateway, context["operation"], context["run_id"])
    assert not result["isError"] and value["receipt"]["run_id"] == context["run_id"]
    call_tool(gateway, "artifacts", context["run_id"])
    return {"agent_completed": True}


def service(isolated, runner=successful_runner):
    folder, _, _ = isolated
    executor = DeferredExecutor()
    return dispatch.DispatchService(workspace=folder, runner=runner, executor=executor), executor


def test_submit_is_queued_and_async_then_actual_tool_admits_python_engine(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    agent, executor = service(isolated)
    response = agent.submit(run["id"])
    assert response["dispatch"]["status"] == "queued"
    assert response["dispatch"]["tool_accepted"] is False
    assert store.get(run["id"])["status"] == "created" and calls == []
    assert len(executor.tasks) == 1
    executor.run_next()
    ticket = agent.get_dispatch(run["id"])
    assert ticket["status"] == "submitted" and ticket["tool_accepted"] is True
    assert ticket["agent_completed"] is True
    assert store.get(run["id"])["status"] == "running"
    assert calls == [run["id"]]
    assert agent.list_audit(run["id"])["dispatches"] == [ticket]


@pytest.mark.parametrize("status,code", [("waiting_product_confirmation", "HUMAN_SELECTION_REQUIRED"),
    ("completed", "RUN_FINISHED"), ("completed_with_gaps", "RUN_FINISHED"),
    ("cancelled", "RUN_FINISHED"), ("running", "RUN_ALREADY_RUNNING")])
def test_business_gates_precede_credentials_or_runtime(isolated, monkeypatch, status, code):
    _, project_id, calls = isolated
    run = create(project_id, status=status)
    monkeypatch.setattr(dispatch.llm_client, "get_llm_config", lambda: pytest.fail("config was read before gate"))
    agent, executor = service(isolated)
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(run["id"])
    assert error.value.code == code
    assert calls == [] and not executor.tasks and agent.get_dispatch(run["id"]) is None


def test_no_config_fails_without_reading_private_file_or_starting(isolated, monkeypatch):
    _, project_id, calls = isolated
    run = create(project_id)
    monkeypatch.setattr(dispatch.llm_client, "get_llm_config", lambda: {"configured": False})
    agent, executor = service(isolated)
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(run["id"])
    assert error.value.code == "MODEL_NOT_CONFIGURED"
    assert not calls and not executor.tasks and store.get(run["id"])["status"] == "created"


@pytest.mark.parametrize("model,expected", [("deepseek-chat", "deepseek-flash"),
                                          ("deepseek-flash", "deepseek-flash"), ("deepseek-v4-pro", "deepseek-v4-pro")])
def test_model_mapping_is_explicit_and_uses_native_messages_endpoint(model, expected):
    route = dispatch.model_route({**CONFIG, "model": model})
    assert route["analysis_model"] == model and route["execution_model"] == expected
    assert route["execution_endpoint"] == "https://api.deepseek.com/anthropic"


@pytest.mark.parametrize("changes", [{"provider": "coze-sdk"}, {"base_url": "https://elsewhere.test/v1"},
    {"base_url": "http://api.deepseek.com"}, {"base_url": "https://user:password@api.deepseek.com/v1"},
    {"base_url": "https://api.deepseek.com/v1?override=1"}, {"base_url": "https://api.deepseek.com/v1#fragment"},
    {"base_url": "https://api.deepseek.com:bad"}, {"model": "doubao"}, {"model": "deepseek-reasoner"}])
def test_unknown_routes_do_not_silently_change_models(changes):
    with pytest.raises(dispatch.DispatchError):
        dispatch.model_route({**CONFIG, **changes})


@pytest.mark.parametrize("operation", ["confirm", "create", "cancel", "shell", "POST"])
def test_only_start_or_resume_can_be_submitted(isolated, operation):
    _, project_id, calls = isolated
    run = create(project_id)
    agent, executor = service(isolated)
    with pytest.raises(dispatch.DispatchError):
        agent.submit(run["id"], operation)
    assert not calls and not executor.tasks


def test_duplicate_active_submission_does_not_spawn_another_agent(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    agent, executor = service(isolated)
    first = agent.submit(run["id"])
    second = agent.submit(run["id"], "resume")
    assert first["dispatch"]["id"] == second["dispatch"]["id"]
    assert len(executor.tasks) == 1 and not calls


def test_gateway_schema_lists_only_current_operation_and_bound_run(isolated):
    _, project_id, _ = isolated
    run = create(project_id, status="interrupted")
    observed = []
    def runner(**kwargs):
        gateway, context = kwargs["gateway"], kwargs["context"]
        response = rpc(gateway, "tools/list")
        tools = response["result"]["tools"]
        observed.extend(tools)
        return {"agent_completed": True}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"], "resume")
    executor.run_next()
    assert {tool["name"] for tool in observed} == {"status", "artifacts", "resume"}
    assert all(tool["inputSchema"]["additionalProperties"] is False for tool in observed)
    assert all(tool["inputSchema"]["properties"]["run_id"]["const"] == run["id"] for tool in observed)


@pytest.mark.parametrize("kind", ["before_skill", "wrong_run", "extra_args", "confirm", "start_on_resume", "shell_violation"])
def test_gateway_enforces_capability_not_model_prompt(isolated, kind):
    _, project_id, calls = isolated
    run = create(project_id)
    outcomes = []
    def runner(**kwargs):
        context, gateway, observe = kwargs["context"], kwargs["gateway"], kwargs["on_event"]
        if kind != "before_skill":
            load_skill(observe)
        if kind == "shell_violation":
            observe({"type": "tool_call", "callId": "bad", "tool": "pwsh", "input": {"command": "anything"}})
        name = "confirm" if kind == "confirm" else ("resume" if kind == "start_on_resume" else "start")
        rid = "11111111-2222-4333-8444-555555555555" if kind == "wrong_run" else context["run_id"]
        result, value = call_tool(gateway, name, rid, **({"selected": "bag"} if kind == "extra_args" else {}))
        outcomes.append((result, value))
        return {"agent_completed": True}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    assert outcomes[0][0]["isError"] is True
    assert not calls and store.get(run["id"])["status"] == "created"
    assert agent.get_dispatch(run["id"])["status"] == "failed"


def test_duplicate_mutation_returns_original_receipt_once(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    receipts = []
    def runner(**kwargs):
        load_skill(kwargs["on_event"])
        for _ in range(2):
            result, value = call_tool(kwargs["gateway"], "start", run["id"])
            assert result["isError"] is False
            receipts.append(value)
        return {"agent_completed": True}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    assert calls == [run["id"]]
    assert receipts[0]["receipt"] == receipts[1]["receipt"] and receipts[1]["duplicate"] is True


def test_model_failure_after_business_receipt_retains_submitted(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    def runner(**kwargs):
        successful_runner(**kwargs)
        return {"agent_completed": False, "error": "TIMEOUT"}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    ticket = agent.get_dispatch(run["id"])
    assert ticket["status"] == "submitted" and ticket["tool_accepted"]
    assert ticket["agent_completed"] is False and ticket["model_warning"] == "TIMEOUT"
    assert store.get(run["id"])["status"] == "running" and calls == [run["id"]]


def test_business_exception_after_claim_is_unknown_and_never_replayed(isolated, monkeypatch):
    _, project_id, calls = isolated
    run = create(project_id)
    def unknown(rid):
        calls.append(rid)
        store.mutate(rid, lambda state: state.update(status="running"))
        raise RuntimeError("pool submit failed")
    monkeypatch.setattr(engine, "start", unknown)
    def runner(**kwargs):
        load_skill(kwargs["on_event"])
        for _ in range(2):
            result, value = call_tool(kwargs["gateway"], "start", run["id"])
            assert result["isError"] and value["code"] == "TOOL_OUTCOME_UNKNOWN"
        return {"agent_completed": False}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    ticket = agent.get_dispatch(run["id"])
    assert ticket["status"] == "unknown" and ticket["requires_reconciliation"]
    assert calls == [run["id"]]
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(run["id"], "resume")
    assert error.value.code == "DISPATCH_OUTCOME_UNKNOWN"


def test_restart_marks_unfinished_unknown_without_replay(isolated):
    folder, project_id, calls = isolated
    run = create(project_id)
    original, original_queue = service(isolated)
    original.submit(run["id"])
    restarted = dispatch.DispatchService(workspace=folder, runner=successful_runner, executor=DeferredExecutor())
    assert restarted.recover_interrupted() == 1
    assert restarted.recover_interrupted() == 0
    assert restarted.get_dispatch(run["id"])["status"] == "unknown"
    assert not calls and len(original_queue.tasks) == 1
    assert store.get(run["id"])["status"] == "created"
    original_queue.run_next()  # A stale in-memory worker cannot regain admission.
    assert not calls and restarted.get_dispatch(run["id"])["status"] == "unknown"


def test_resume_preserves_explicit_policies_and_platform_wait(isolated):
    _, project_id, calls = isolated
    run = create(project_id, status="waiting_video_fallback")
    before = copy.deepcopy(run["settings"])
    agent, executor = service(isolated)
    agent.submit(run["id"], "resume")
    executor.run_next()
    state = store.get(run["id"])
    assert state["settings"] == before and state["selected"] is None
    assert calls == [run["id"]]


def test_model_status_cannot_fake_acceptance_without_gateway_call(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    def fake(**kwargs):
        load_skill(kwargs["on_event"])
        return {"agent_completed": True, "tool_accepted": True, "final": "all done"}
    agent, executor = service(isolated, fake)
    agent.submit(run["id"])
    executor.run_next()
    ticket = agent.get_dispatch(run["id"])
    assert ticket["status"] == "failed" and ticket["tool_accepted"] is False
    assert not calls and store.get(run["id"])["status"] == "created"


def test_live_browser_slot_checks_queued_dispatch_and_running_business(isolated):
    _, project_id, calls = isolated
    first = create(project_id, mode="live")
    second = create(project_id, mode="live")
    agent, executor = service(isolated)
    agent.submit(first["id"])
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(second["id"])
    assert error.value.code == "LIVE_BROWSER_BUSY"
    executor.run_next()
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(second["id"])
    assert error.value.code == "LIVE_BROWSER_BUSY" and calls == [first["id"]]


def test_live_browser_slot_rechecked_at_effect_time(isolated):
    _, project_id, calls = isolated
    first = create(project_id, mode="live")
    second = create(project_id, mode="live")
    agent, executor = service(isolated)
    agent.submit(first["id"])
    store.mutate(second["id"], lambda state: state.update(status="running"))
    executor.run_next()
    assert not calls
    assert agent.get_dispatch(first["id"])["status"] == "failed"


def create_channel(project_id, channel, platforms, *, marked=True):
    run = create(project_id, mode="live")
    def configure(state):
        state["settings"].update(research_track="category", platforms=platforms,
                                 include_existing=False, collect_ecommerce_reviews=False)
        if marked:
            state["settings"]["collection_channel"] = channel
    return store.mutate(run["id"], configure)


def test_independent_social_and_commerce_dispatches_run_in_parallel(isolated):
    _, project_id, calls = isolated
    social = create_channel(project_id, "social", ["douyin", "xiaohongshu"])
    commerce = create_channel(project_id, "commerce", ["taobao", "tmall", "jd"])
    agent, executor = service(isolated)
    agent.submit(social["id"])
    agent.submit(commerce["id"])
    assert len(executor.tasks) == 2
    executor.run_next()
    executor.run_next()
    assert calls == [social["id"], commerce["id"]]
    assert all(store.get(run["id"])["status"] == "running" for run in (social, commerce))


@pytest.mark.parametrize("first_channel,first_platforms,second_channel,second_platforms", [
    ("social", ["douyin"], "social", ["douyin", "weibo"]),
    ("commerce", ["taobao"], "commerce", ["tmall"]),
])
def test_independent_channels_still_exclude_shared_platforms(isolated, first_channel, first_platforms,
                                                           second_channel, second_platforms):
    _, project_id, calls = isolated
    first = create_channel(project_id, first_channel, first_platforms)
    second = create_channel(project_id, second_channel, second_platforms)
    agent, executor = service(isolated)
    agent.submit(first["id"])
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(second["id"])
    assert error.value.code == "LIVE_BROWSER_BUSY"
    executor.run_next()
    with pytest.raises(dispatch.DispatchError):
        agent.submit(second["id"])
    assert calls == [first["id"]]


def test_older_platform_only_independent_social_task_does_not_block_commerce(isolated):
    _, project_id, calls = isolated
    social = create_channel(project_id, "social", ["bilibili"], marked=False)
    commerce = create_channel(project_id, "commerce", ["jd"])
    agent, executor = service(isolated)
    agent.submit(social["id"])
    agent.submit(commerce["id"])
    executor.run_next()
    executor.run_next()
    assert calls == [social["id"], commerce["id"]]


@pytest.mark.parametrize("mixed_first", [True, False])
def test_mixed_legacy_live_task_retains_global_resource_hold(isolated, mixed_first):
    _, project_id, calls = isolated
    mixed = create_channel(project_id, None, ["douyin", "jd"], marked=False)
    social = create_channel(project_id, "social", ["weibo"])
    first, second = (mixed, social) if mixed_first else (social, mixed)
    agent, executor = service(isolated)
    agent.submit(first["id"])
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(second["id"])
    assert error.value.code == "LIVE_BROWSER_BUSY"
    assert not calls and len(executor.tasks) == 1


@pytest.mark.parametrize("status,reconcile", [("unknown", False), ("failed", True)])
def test_uncertain_dispatch_holds_its_platform_without_blocking_other_channel(isolated, status, reconcile):
    _, project_id, calls = isolated
    uncertain = create_channel(project_id, "social", ["douyin"])
    blocked = create_channel(project_id, "social", ["douyin"])
    allowed = create_channel(project_id, "commerce", ["jd"])
    store.mutate(uncertain["id"], lambda state: state.update(agent_dispatch={
        "status": status, "requires_reconciliation": reconcile}))
    agent, executor = service(isolated)
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(blocked["id"])
    assert error.value.code == "LIVE_BROWSER_BUSY"
    agent.submit(allowed["id"])
    executor.run_next()
    assert calls == [allowed["id"]]
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(uncertain["id"])
    assert error.value.code == "DISPATCH_OUTCOME_UNKNOWN"


def test_channel_resource_conflict_is_rechecked_before_engine_effect(isolated):
    _, project_id, calls = isolated
    first = create_channel(project_id, "commerce", ["taobao"])
    second = create_channel(project_id, "commerce", ["tmall"])
    agent, executor = service(isolated)
    agent.submit(first["id"])
    store.mutate(second["id"], lambda state: state.update(status="running"))
    executor.run_next()
    assert not calls
    assert agent.get_dispatch(first["id"])["status"] == "failed"


def test_dispatch_patch_hides_every_other_model_tool_and_keeps_no_credential(isolated):
    _, project_id, _ = isolated
    run = create(project_id)
    observed = []
    def runner(**kwargs):
        text = kwargs["patch"].read_text(encoding="utf-8")
        observed.append((text, kwargs["gateway"].token, kwargs["prompt"]))
        return {"agent_completed": False}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    text, token, prompt = observed[0]
    assert token not in text and CONFIG["api_key"] not in text + prompt
    assert "DSH_RESEARCH_MCP_TOKEN" in text and "enabled: false" in text
    assert all(f"- id: {name}\n  disabled: true" in text for name in dispatch._DISABLED_TOOLS)
    assert "tool-skill" not in text
    assert "mcp__product_research__start" in prompt


def test_public_status_exposes_no_keys_tokens_prompt_or_absolute_paths(isolated):
    folder, project_id, _ = isolated
    run = create(project_id)
    agent, executor = service(isolated)
    queued = agent.submit(run["id"])
    executor.run_next()
    outputs = [queued["dispatch"], agent.get_dispatch(run["id"]), agent.list_audit(run["id"])]
    text = json.dumps(outputs, ensure_ascii=False)
    assert CONFIG["api_key"] not in text and str(folder) not in text
    assert "prompt" not in text and "token" not in text and "execution_endpoint" not in text


def test_official_mcp_auto_probe_falls_back_and_notifications_are_accepted(isolated):
    _, project_id, _ = isolated
    run = create(project_id)
    observations = []
    def runner(**kwargs):
        gateway = kwargs["gateway"]
        discover = rpc(gateway, "server/discover", identity=7)
        assert discover == {"jsonrpc": "2.0", "id": 7, "error": {"code": -32601, "message": "Method not found"}}
        initialized = rpc(gateway, "initialize", {"protocolVersion": "2025-11-25"}, identity=8)
        assert initialized["result"]["protocolVersion"] == "2025-11-25"
        assert initialized["result"]["capabilities"] == {"tools": {}}
        assert gateway.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)
        observations.append(True)
        return {"agent_completed": False}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    assert observations == [True]


def test_http_gateway_is_loopback_authenticated_size_bounded_and_no_sse(isolated):
    _, project_id, _ = isolated
    run = create(project_id)
    observations = []
    opener = build_opener(ProxyHandler({}))
    def runner(**kwargs):
        gateway = kwargs["gateway"]
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        headers = {"Authorization": "Bearer " + gateway.token, "Content-Type": "application/json"}
        with opener.open(Request(gateway.url, data=payload, headers=headers), timeout=2) as response:
            assert response.status == 200
            assert len(json.load(response)["result"]["tools"]) == 3
        for changed in ({}, {**headers, "Origin": "https://evil.example"}, {**headers, "Host": "evil.example"}):
            with pytest.raises(HTTPError) as error:
                opener.open(Request(gateway.url, data=payload, headers=changed), timeout=2)
            assert error.value.code == 403
        with pytest.raises(HTTPError) as error:
            opener.open(Request(gateway.url, headers=headers), timeout=2)
        assert error.value.code == 405
        with pytest.raises(HTTPError) as error:
            opener.open(Request(gateway.url, data=b"x" * (dispatch._MAX_BODY + 1), headers=headers), timeout=2)
        assert error.value.code == 413
        observations.append(True)
        return {"agent_completed": False}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    assert observations == [True]


def test_business_action_gate_cannot_be_bypassed_by_wrong_native_skill(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    def runner(**kwargs):
        load_skill(kwargs["on_event"])
        kwargs["on_event"]({"type": "tool_call", "callId": "wrong", "tool": "skill", "input": {"name": "other"}})
        result, _ = call_tool(kwargs["gateway"], "start", run["id"])
        assert result["isError"]
        return {"agent_completed": True}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    executor.run_next()
    assert calls == [] and agent.get_dispatch(run["id"])["status"] == "failed"


def test_primary_python_human_wait_remains_untouched(isolated, monkeypatch):
    _, project_id, calls = isolated
    run = create(project_id)
    def wait_for_person(rid):
        calls.append(rid)
        return store.mutate(rid, lambda state: state.update(status="waiting_product_confirmation"))
    monkeypatch.setattr(engine, "start", wait_for_person)
    agent, executor = service(isolated)
    agent.submit(run["id"])
    executor.run_next()
    assert store.get(run["id"])["status"] == "waiting_product_confirmation"
    assert agent.get_dispatch(run["id"])["status"] == "submitted"
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(run["id"], "resume")
    assert error.value.code == "HUMAN_SELECTION_REQUIRED"
    assert calls == [run["id"]]


@pytest.mark.parametrize("failure", ["directory", "snapshot", "audit", "executor"])
def test_setup_failure_is_durable_failed_without_an_orphaned_queue(isolated, monkeypatch, failure):
    _, project_id, calls = isolated
    run = create(project_id)
    agent, executor = service(isolated)
    original_write = dispatch.store.write_json
    original_audit = agent._audit
    if failure == "directory":
        blocked = isolated[0] / "blocked-parent"
        blocked.write_text("ordinary file", encoding="utf-8")
        monkeypatch.setattr(agent, "_directory", lambda *_: blocked / "dispatch")
    elif failure == "snapshot":
        monkeypatch.setattr(dispatch.store, "write_json", lambda *_: (_ for _ in ()).throw(OSError("fixture")))
    elif failure == "audit":
        monkeypatch.setattr(agent, "_audit", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("fixture")))
    else:
        monkeypatch.setattr(executor, "submit", lambda *_: (_ for _ in ()).throw(RuntimeError("fixture")))
    with pytest.raises(dispatch.DispatchError) as error:
        agent.submit(run["id"])
    assert error.value.code == "QUEUE_FAILED"
    ticket = agent.get_dispatch(run["id"])
    assert ticket["status"] == "failed" and ticket["finished_at"] and not ticket["tool_accepted"]
    assert not calls and not executor.tasks and not agent._contexts
    assert store.get(run["id"])["agent_dispatch"]["effect"]["phase"] == "not_applied"
    # An explicit retry is a new ticket, not a replay of the failed attempt.
    monkeypatch.setattr(dispatch.store, "write_json", original_write)
    monkeypatch.setattr(agent, "_audit", original_audit)
    retry, _ = service(isolated)
    assert retry.submit(run["id"])["dispatch"]["id"] != ticket["id"]


@pytest.mark.parametrize("failure", ["mirror", "audit", "post_commit"])
def test_post_receipt_storage_failure_never_erases_applied_receipt(isolated, monkeypatch, failure):
    _, project_id, calls = isolated
    run = create(project_id)
    agent, executor = service(isolated)
    original_write, original_update, original_audit = dispatch.store.write_json, agent._update, agent._audit
    if failure == "mirror":
        def write(path, data):
            if data.get("tool_accepted"):
                raise OSError("fixture snapshot failure")
            return original_write(path, data)
        monkeypatch.setattr(dispatch.store, "write_json", write)
    elif failure == "audit":
        def audit(context, action, **details):
            if action == "tool_effect_applied":
                raise OSError("fixture audit failure")
            return original_audit(context, action, **details)
        monkeypatch.setattr(agent, "_audit", audit)
    else:
        def update(context, **changes):
            result = original_update(context, **changes)
            if changes.get("tool_accepted"):
                raise OSError("fixture response lost after commit")
            return result
        monkeypatch.setattr(agent, "_update", update)
    agent.submit(run["id"])
    executor.run_next()
    state = store.get(run["id"])
    ticket = agent.get_dispatch(run["id"])
    assert calls == [run["id"]]
    assert ticket["status"] == "submitted" and ticket["tool_accepted"]
    assert ticket["requires_reconciliation"] is False and ticket["audit_warning"]
    assert state["agent_dispatch"]["effect"]["phase"] == "applied"
    assert state["agent_dispatch"]["effect"]["receipt"]["run_id"] == run["id"]


def test_finalization_waits_for_inflight_handler_and_reads_latest_receipt(isolated, monkeypatch):
    _, project_id, calls = isolated
    run = create(project_id)
    entered, release, finalizing = threading.Event(), threading.Event(), threading.Event()
    handler_threads, outcomes = [], []
    def accept(rid):
        entered.set()
        assert release.wait(3)
        calls.append(rid)
        return store.mutate(rid, lambda state: state.update(status="running"))
    monkeypatch.setattr(engine, "start", accept)
    def runner(**kwargs):
        load_skill(kwargs["on_event"])
        handler = threading.Thread(target=lambda: outcomes.append(call_tool(kwargs["gateway"], "start", run["id"])))
        handler_threads.append(handler)
        handler.start()
        assert entered.wait(2)
        return {"agent_completed": False, "error": "TIMEOUT"}
    agent, executor = service(isolated, runner)
    original_finish = agent._finish
    def finish(*args, **kwargs):
        finalizing.set()
        return original_finish(*args, **kwargs)
    monkeypatch.setattr(agent, "_finish", finish)
    agent.submit(run["id"])
    worker = threading.Thread(target=executor.run_next)
    worker.start()
    assert entered.wait(2) and finalizing.wait(2)
    release.set()
    worker.join(3)
    for handler in handler_threads:
        handler.join(3)
    assert not worker.is_alive() and all(not handler.is_alive() for handler in handler_threads)
    assert outcomes and outcomes[0][0]["isError"] is False
    assert calls == [run["id"]] and agent.get_dispatch(run["id"])["status"] == "submitted"
    assert agent.get_dispatch(run["id"])["requires_reconciliation"] is False


def test_cancellation_after_queue_closes_admission_before_late_tool_call(isolated):
    _, project_id, calls = isolated
    run = create(project_id)
    outcomes = []
    def runner(**kwargs):
        load_skill(kwargs["on_event"])
        outcomes.append(call_tool(kwargs["gateway"], "start", run["id"]))
        return {"agent_completed": True}
    agent, executor = service(isolated, runner)
    agent.submit(run["id"])
    store.mutate(run["id"], lambda state: state.update(status="cancelled"))
    executor.run_next()
    assert outcomes[0][0]["isError"] and outcomes[0][1]["code"] == "RUN_FINISHED"
    assert calls == [] and store.get(run["id"])["status"] == "cancelled"
    assert agent.get_dispatch(run["id"])["status"] == "failed"
