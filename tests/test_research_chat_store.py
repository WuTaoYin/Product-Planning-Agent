"""Offline atomic chat storage regressions, including native Windows readers."""
import errno
import json
import os
import stat
import threading

import pytest

from mvp.services import research_chat_store as storage


def windows_error(code):
    error = PermissionError(errno.EACCES, "fixture replacement failure")
    error.winerror = code
    return error


@pytest.mark.parametrize("code", [5, 32, 33])
def test_atomic_json_retries_only_replacement_after_transient_windows_lock(tmp_path, monkeypatch, code):
    path = tmp_path / "conversation.json"
    original = '{"before": true}'
    path.write_text(original, encoding="utf-8")
    replace = storage.os.replace
    attempts, delays, serializations = [], [], []
    json_safe = storage.store.json_safe

    def capture_value(value):
        serializations.append(value)
        return json_safe(value)

    def blocked_replace(source, target):
        attempts.append(source)
        assert target == path
        assert path.read_text("utf-8") == original
        assert len(list(tmp_path.glob("*.tmp"))) == 1
        if len(attempts) < 3:
            raise windows_error(code)
        replace(source, target)

    monkeypatch.setattr(storage.store, "json_safe", capture_value)
    monkeypatch.setattr(storage.os, "replace", blocked_replace)
    monkeypatch.setattr(storage.time, "sleep", delays.append)
    # A scalar makes the serialization count independent of json_safe recursion.
    storage.atomic_json(path, "after")

    assert json.loads(path.read_text("utf-8")) == "after"
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert serializations == ["after"]
    assert delays == list(storage._SHARING_RETRY_DELAYS[:2])
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("code", [5, 32, 33])
def test_exhausted_replace_retries_preserve_original_and_clean_temporary(tmp_path, monkeypatch, code):
    path = tmp_path / "conversation.json"
    original = b'{"before": true}\n'
    path.write_bytes(original)
    error = windows_error(code)
    attempts, delays = [], []

    def fail(source, target):
        attempts.append(source)
        raise error

    monkeypatch.setattr(storage.os, "replace", fail)
    monkeypatch.setattr(storage.time, "sleep", delays.append)
    with pytest.raises(PermissionError) as raised:
        storage.atomic_json(path, {"after": True})

    assert raised.value is error
    assert len(attempts) == len(storage._SHARING_RETRY_DELAYS) + 1
    assert delays == list(storage._SHARING_RETRY_DELAYS)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("code", [None, 2, 3, 87, 112])
def test_unrelated_replace_errors_are_not_retried(tmp_path, monkeypatch, code):
    path = tmp_path / "conversation.json"
    original = b'{"before": true}'
    path.write_bytes(original)
    error = windows_error(code)
    attempts, delays = [], []

    def fail(source, target):
        attempts.append(source)
        raise error

    monkeypatch.setattr(storage.os, "replace", fail)
    monkeypatch.setattr(storage.time, "sleep", delays.append)
    with pytest.raises(PermissionError) as raised:
        storage.atomic_json(path, {"after": True})

    assert raised.value is error
    assert len(attempts) == 1 and delays == []
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("kind", ["missing", "directory", "read_only"])
def test_access_denied_to_nonreplaceable_target_is_not_retried(tmp_path, monkeypatch, kind):
    path = tmp_path / "conversation.json"
    if kind == "directory":
        path.mkdir()
    elif kind == "read_only":
        path.write_text('{"before": true}', encoding="utf-8")
        path.chmod(stat.S_IREAD)
    error = windows_error(5)
    attempts, delays = [], []

    def fail(source, target):
        attempts.append(source)
        raise error

    monkeypatch.setattr(storage.os, "replace", fail)
    monkeypatch.setattr(storage.time, "sleep", delays.append)
    try:
        with pytest.raises(PermissionError) as raised:
            storage.atomic_json(path, {"after": True})
        assert raised.value is error
        assert len(attempts) == 1 and delays == []
        assert not list(tmp_path.glob("*.tmp"))
        if kind == "read_only":
            assert json.loads(path.read_text("utf-8")) == {"before": True}
    finally:
        if kind == "read_only":
            path.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_serialization_failure_preserves_original_and_cleans_temporary(tmp_path):
    path = tmp_path / "conversation.json"
    original = b'{"before": true}'
    path.write_bytes(original)
    with pytest.raises(TypeError):
        storage.atomic_json(path, {"invalid": object()})
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


def test_mutate_does_not_repeat_change_when_replacement_retries(tmp_path, monkeypatch):
    path = tmp_path / "conversation.json"
    value = {"id": "c" * 32, "run_id": "run-fixture", "count": 0}
    path.write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setattr(storage, "conversation_path", lambda run_id, cid: path)
    monkeypatch.setattr(storage.time, "sleep", lambda seconds: None)
    replace = storage.os.replace
    attempts, changes = [], []

    def blocked_replace(source, target):
        attempts.append(source)
        if len(attempts) < 3:
            raise windows_error(5)
        replace(source, target)

    def change(current):
        changes.append(current["count"])
        current["count"] += 1

    monkeypatch.setattr(storage.os, "replace", blocked_replace)
    result = storage.mutate(value["run_id"], value["id"], change)
    assert changes == [0] and len(attempts) == 3
    assert result["count"] == json.loads(path.read_text("utf-8"))["count"] == 1
    assert not list(tmp_path.glob("*.tmp"))
    assert not list(tmp_path.glob("*.lock"))


@pytest.mark.skipif(os.name != "nt", reason="Windows open readers deny delete sharing")
def test_native_windows_reader_can_close_during_replace_retry(tmp_path, monkeypatch):
    path = tmp_path / "conversation.json"
    path.write_text('{"before": true}', encoding="utf-8")
    replace = storage.os.replace
    blocked, finished = threading.Event(), threading.Event()
    errors, observed_codes = [], []

    def observe_replace(source, target):
        try:
            return replace(source, target)
        except OSError as error:
            observed_codes.append(getattr(error, "winerror", None))
            blocked.set()
            raise

    def save():
        try:
            storage.atomic_json(path, {"after": True})
        except Exception as error:
            errors.append(error)
        finally:
            finished.set()

    monkeypatch.setattr(storage.os, "replace", observe_replace)
    with path.open("r", encoding="utf-8"):
        writer = threading.Thread(target=save)
        writer.start()
        assert blocked.wait(2), "held native reader did not block replacement"
        assert json.loads(path.read_text("utf-8")) == {"before": True}
    assert finished.wait(2), "replacement did not finish after reader closed"
    writer.join(timeout=2)
    assert not errors and observed_codes and set(observed_codes) <= {5, 32, 33}
    assert json.loads(path.read_text("utf-8")) == {"after": True}
    assert not list(tmp_path.glob("*.tmp"))
