"""Keep the regression suite independent of a user's data and credentials."""
from __future__ import annotations

import ipaddress
from pathlib import Path
import socket
from tempfile import TemporaryDirectory

import pytest


def pytest_addoption(parser):
    parser.addoption("--browser-tests", action="store_true", help="Run the optional Playwright browser fixtures.")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--browser-tests"):
        return
    skip = pytest.mark.skip(reason="Playwright scenarios require an installed browser; enable with --browser-tests")
    for item in items:
        if item.path.name.endswith("_browser.py"):
            item.add_marker(skip)


def pytest_configure(config):
    temp = TemporaryDirectory(prefix="planning-tests-", ignore_cleanup_errors=True)
    root = Path(temp.name)
    data = root / "data"
    data.mkdir()
    env = pytest.MonkeyPatch()
    for name in (
        "MVP_APP_ROOT", "MVP_DB_URL", "MVP_LLM_CONFIG_PATH", "MVP_LLM_API_KEY",
        "MVP_LLM_BASE_URL", "MVP_LLM_MODEL", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL", "TIKHUB_API_KEY", "APIFY_TOKEN", "COZE_API_TOKEN",
        "COZE_WORKLOAD_IDENTITY_API_KEY", "COZE_INTEGRATION_MODEL_BASE_URL",
        "MVP_PREVIEW_MODE", "MVP_ENTERPRISE_TOKEN", "MVP_ENTERPRISE_TRUSTED_HOSTS",
        "MVP_USE_DSH", "DSH_NPM_CACHE", "MVP_LLM_ALLOW_LOCAL_TEST_CONFIG",
        "MVP_ENTERPRISE_COLLECTOR_URL", "MVP_ENTERPRISE_COLLECTOR_TOKEN",
        "MVP_ENTERPRISE_COLLECTOR_PLATFORMS", "MVP_CREATIVE_MATERIAL_CATALOG",
        "PIPELINE_ALLOW_LOCAL_CONFIG", "PIPELINE_RUNS_DIR", "PROJECT_ARCHIVE_DIR",
    ):
        env.delenv(name, raising=False)
    for name, value in {
        "MVP_USER_DATA_DIR": root,
        "MVP_DATA_DIR": data,
    }.items():
        env.setenv(name, str(value))
    config.add_cleanup(temp.cleanup)
    config.add_cleanup(env.undo)


@pytest.fixture
def collector_runtime_stub(monkeypatch):
    """Represent optional runtime directories while the individual tests fake adapter calls."""
    from mvp.pipeline import collectors

    real_is_dir = Path.is_dir

    def is_dir(path):
        runtime = collectors.ROOT / "third_party"
        known = {runtime / "cn-scraper-mcp/src", runtime / "runtime/curl_cffi"}
        return path in known or real_is_dir(path)

    monkeypatch.setattr(Path, "is_dir", is_dir)


@pytest.fixture(autouse=True)
def block_external_python_network(monkeypatch):
    """Allow Unix sockets and loopback servers used by local browser fixtures."""
    def check(host):
        if host is None or host == "localhost":
            return
        try:
            if ipaddress.ip_address(host).is_loopback:
                return
        except ValueError:
            pass
        raise OSError("External network is disabled in this test suite")

    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    resolve = socket.getaddrinfo

    def guarded_connect(sock, address):
        if isinstance(address, tuple):
            check(address[0])
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        if isinstance(address, tuple):
            check(address[0])
        return connect_ex(sock, address)

    def guarded_resolve(host, *args, **kwargs):
        check(host)
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)
