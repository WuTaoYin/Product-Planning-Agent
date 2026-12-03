"""DSH bridge transport/error contract and isolated real FastAPI integration."""
import importlib.util
import io
import json
import socket
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

import pytest
from fastapi.testclient import TestClient

from mvp import db
from mvp.app import app
from mvp.pipeline import engine, store

_PATH = Path(__file__).resolve().parents[1] / "scripts/dsh_research_bridge.py"
_SPEC = importlib.util.spec_from_file_location("dsh_research_bridge", _PATH)
bridge = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bridge)
RID = "11111111-2222-4333-8444-555555555555"


class Response:
    def __init__(self, value=None, *, raw=None, status=200):
        self.status = status
        self.body = io.BytesIO(json.dumps(value).encode() if raw is None else raw)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.body.close()

    def read(self, size):
        return self.body.read(size)


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{tmp_path / 'bridge.db'}")
    monkeypatch.setenv("PIPELINE_RUNS_DIR", str(tmp_path / "runs"))
    from mvp.services import llm_client
    monkeypatch.setattr(llm_client, "get_llm_config", lambda: {"configured": False})
    monkeypatch.setattr(llm_client, "sdk_available", lambda: False)
    db._engine = None
    db._SessionLocal = None
    db.init_db()
    store.initialize()
    calls = []
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        def transport(request, timeout):
            parsed = urlsplit(request.full_url)
            assert (parsed.scheme, parsed.hostname, parsed.port) == ("http", "127.0.0.1", 8766)
            calls.append((request.get_method(), parsed.path, request.data))
            response = client.request(request.get_method(), parsed.path + ("?" + parsed.query if parsed.query else ""),
                                      content=request.data, headers=dict(request.header_items()))
            return Response(raw=response.content, status=response.status_code)
        yield bridge.ResearchBridge(transport=transport), db.get_active_project_id(), calls, transport
    engine._running.clear()
    db.get_engine().dispose()
    db._engine = None
    db._SessionLocal = None


def test_real_health_capabilities_and_run_lifecycle_without_research(api_env):
    client, project_id, calls, _ = api_env
    assert client.health()["status"] == "ok"
    assert client.capabilities()["workflow"] == "two_wave_v1"
    assert client.list_runs(project_id) == {"runs": []}
    run = client.create({"project_id": project_id, "category": "文创", "mode": "backtest",
                         "settings": {"use_llm": False}})["run"]
    assert run["status"] == "waiting_category_confirmation" and run["synthetic"] is True
    assert client.status(run["id"])["run"]["id"] == run["id"]
    assert [r["id"] for r in client.list_runs(project_id)["runs"]] == [run["id"]]
    assert client.artifacts(run["id"]) == {"run_id": run["id"], "status": "waiting_category_confirmation", "artifacts": []}
    assert not any(path.endswith(("/start", "/resume", "/confirm", "/cancel")) for _, path, _ in calls)


def test_real_api_rejects_bad_payload_without_credentials_in_cli_output(api_env, tmp_path, capsys):
    _, project_id, _, transport = api_env
    value = "sk-" + "fixture-only-redaction-value"
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps({"project_id": project_id, "category": value, "api_key": value}), encoding="utf-8")
    assert bridge.main(["create", "--json-file", str(request_file)], transport=transport) == 2
    output = capsys.readouterr()
    assert value not in output.out + output.err
    assert json.loads(output.err)["error"]["http_status"] == 422


def test_real_start_and_resume_routes_keep_confirmation_gate(api_env, monkeypatch):
    client, project_id, calls, _ = api_env
    run = client.create({"project_id": project_id, "category": "文创"})["run"]
    store.mutate(run["id"], lambda state: state.update(status="waiting_product_confirmation"))
    # This real engine path rejects starting wave 2 before a user selection.
    with pytest.raises(bridge.BridgeError) as rejected:
        client.start(run["id"])
    assert rejected.value.status == 400
    with pytest.raises(bridge.BridgeError):
        client.resume(run["id"])
    assert store.get(run["id"])["selected"] is None
    assert store.get(run["id"])["status"] == "waiting_product_confirmation"
    # Resume has no policy body and preserves the existing settings.
    observed = []
    def no_research(rid):
        observed.append(rid)
        return store.get(rid)
    from mvp.services import dsh_dispatch
    monkeypatch.setattr(dsh_dispatch, "submit", lambda rid, operation: {"run": no_research(rid)})
    result = client.resume(run["id"])
    assert result["run"]["settings"]["video_fallback"] == "caption"
    assert observed == [run["id"]]
    assert calls[-1][2] is None
    assert not any(path.endswith(("/confirm", "/cancel")) for _, path, _ in calls)


@pytest.mark.parametrize("value", ["../confirm", RID + "/confirm", "https://evil.test/", "?x=1", RID.replace("-", "")])
def test_invalid_run_id_never_reaches_transport(value):
    def forbidden(*args):
        pytest.fail("invalid ID was sent")
    client = bridge.ResearchBridge(transport=forbidden)
    for operation in (client.status, client.start, client.resume, client.artifacts):
        with pytest.raises(bridge.BridgeError, match="UUID"):
            operation(value)


@pytest.mark.parametrize("command", ["confirm", "cancel", "request", "get", "post"])
def test_no_unsupported_command_or_arbitrary_url(command):
    with pytest.raises(SystemExit):
        bridge.parser().parse_args([command, RID])
    with pytest.raises(SystemExit):
        bridge.parser().parse_args(["--base-url", "https://evil.test", "health"])


def test_resume_cannot_change_policy_or_accept_json_file():
    with pytest.raises(SystemExit):
        bridge.parser().parse_args(["resume", RID, "--json-file", "resume.json"])


@pytest.mark.parametrize("policy", ["transcript", "manual_summary", "ASR", "other", None])
def test_create_cannot_enable_unapproved_video_fallback(policy):
    def forbidden(*args):
        pytest.fail("unapproved video policy was sent")
    client = bridge.ResearchBridge(transport=forbidden)
    with pytest.raises(bridge.BridgeError) as error:
        client.create({"project_id": 1, "category": "文创", "settings": {"video_fallback": policy}})
    assert error.value.code == "VIDEO_POLICY_NOT_AUTHORIZED"


@pytest.mark.parametrize("policy", ["caption", "native_only"])
def test_create_preserves_allowed_video_policy(policy):
    seen = []
    def transport(request, timeout):
        seen.append(json.loads(request.data))
        return Response({"run": {"id": RID}})
    client = bridge.ResearchBridge(transport=transport)
    client.create({"project_id": 1, "category": "文创", "settings": {"video_fallback": policy}})
    assert seen[0]["settings"]["video_fallback"] == policy


@pytest.mark.parametrize("failure", [socket.timeout(), ConnectionResetError(),
                                     HTTPError(bridge.BASE_URL, 503, "secret", {}, io.BytesIO(b"secret"))])
def test_create_unknown_outcome_never_retries_and_explains_reconciliation(failure, tmp_path, capsys):
    calls = []
    def transport(request, timeout):
        calls.append(request)
        raise failure
    file = tmp_path / "create.json"
    file.write_text('{"project_id":7,"category":"文创"}', encoding="utf-8")
    assert bridge.main(["create", "--json-file", str(file)], transport=transport) == 3
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["outcome"] == "unknown"
    assert "list --project-id 7" in error["next_action"] and "status <run_id>" in error["next_action"]
    assert len(calls) == 1


@pytest.mark.parametrize("raw", [b"not json", b"[]", b"{}", b'{"run":{"id":"invalid"}}',
                                 b"{\"value\":NaN}", b"x" * (bridge.MAX_JSON_BYTES + 1)])
def test_create_unreadable_response_has_unknown_outcome(raw):
    calls = []
    def transport(*args):
        calls.append(args)
        return Response(raw=raw)
    with pytest.raises(bridge.BridgeError) as error:
        bridge.ResearchBridge(transport=transport).create({"project_id": 1, "category": "文创"})
    assert error.value.outcome_unknown and len(calls) == 1


def test_keyboard_interrupt_during_create_does_not_retry(tmp_path, capsys):
    file = tmp_path / "create.json"
    file.write_text('{"project_id":1,"category":"文创"}', encoding="utf-8")
    calls = []
    def transport(*args):
        calls.append(args)
        raise KeyboardInterrupt
    assert bridge.main(["create", "--json-file", str(file)], transport=transport) == 130
    assert "创建结果未知" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert len(calls) == 1


def test_stdout_redacts_nested_credentials_and_key_patterns(capsys):
    secret = "sk-" + "fixture-only-redaction-value"
    def transport(*args):
        return Response({"token": "opaque credential", "data": [{"api_key": secret, "note": secret}],
                         "authorization": "Bearer opaque"})
    assert bridge.main(["capabilities"], transport=transport) == 0
    text = capsys.readouterr().out
    assert secret not in text and "opaque" not in text
    assert json.loads(text)["ok"] is True


@pytest.mark.parametrize("content", [b"[]", b"null", b"broken", b"{\"x\":NaN}", b'{"x":1e999}',
                                     b"\xff", b"x" * (bridge.MAX_JSON_BYTES + 1)])
def test_invalid_json_input_never_sends_request(content, tmp_path, capsys):
    file = tmp_path / "bad.json"
    file.write_bytes(content)
    def forbidden(*args):
        pytest.fail("invalid JSON sent to API")
    assert bridge.main(["create", "--json-file", str(file)], transport=forbidden) == 2
    assert json.loads(capsys.readouterr().err)["ok"] is False


def test_utf8_bom_request_and_fixed_method_host_timeout(tmp_path, capsys):
    file = tmp_path / "create.json"
    file.write_text('{"project_id":1,"category":"文创"}', encoding="utf-8-sig")
    def transport(request, timeout):
        assert request.full_url == "http://127.0.0.1:8766/api/v1/research/runs"
        assert request.get_method() == "POST" and timeout == 9
        assert json.loads(request.data)["category"] == "文创"
        return Response({"run": {"id": RID}})
    assert bridge.main(["--timeout", "9", "create", "--json-file", str(file)], transport=transport) == 0
    assert json.loads(capsys.readouterr().out)["run"]["id"] == RID


def test_default_transport_disables_proxies_and_redirects(monkeypatch):
    handlers_seen = []
    request_seen = []
    class Opener:
        def open(self, request, *, timeout):
            request_seen.append((request, timeout))
            return Response({"status": "ok"})
    def build(*handlers):
        handlers_seen.extend(handlers)
        return Opener()
    monkeypatch.setattr(bridge, "build_opener", build)
    assert bridge.ResearchBridge().health()["status"] == "ok"
    assert next(handler for handler in handlers_seen if isinstance(handler, bridge.ProxyHandler)).proxies == {}
    redirect = next(handler for handler in handlers_seen if isinstance(handler, bridge._NoRedirect))
    assert redirect.redirect_request(Request(bridge.BASE_URL), None, 302, "", {}, "https://evil.test") is None
    assert len(request_seen) == 1


def test_redirect_response_is_not_followed_or_echoed(capsys):
    def transport(*args):
        raise HTTPError(bridge.BASE_URL, 307, "redirect", {"Location": "https://evil.test"}, io.BytesIO(b"private"))
    assert bridge.main(["health"], transport=transport) == 2
    output = capsys.readouterr().err
    assert "evil.test" not in output and "private" not in output
    assert json.loads(output)["error"]["http_status"] == 307


def test_invalid_cli_argument_does_not_echo_api_key(capsys):
    secret = "sk-" + "fixture-only-redaction-value"
    with pytest.raises(SystemExit):
        bridge.main([secret])
    assert secret not in capsys.readouterr().err
