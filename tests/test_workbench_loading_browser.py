"""Real-browser regression checks for uninterrupted foreground loading.

Only the shared UI and local HTTP fixtures run here; no project APIs or data are used.
"""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional browser dependency
    sync_playwright = None


STATIC = Path(__file__).resolve().parents[1] / "src/mvp/static"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class LoadingServer:
    def __init__(self):
        self.script = ""
        self.full_research = False
        self.api_requests = []
        self.unexpected_api = []
        self.run_reads = 0
        self.body_headers_sent = threading.Event()
        self.release_body = threading.Event()
        self.second_received = threading.Event()
        self.release_second = threading.Event()
        self.background_received = threading.Event()
        self.release_background = threading.Event()
        self.detail_headers_sent = threading.Event()
        self.release_detail = threading.Event()

    def html(self):
        core = (STATIC / "ui-core.js").read_text(encoding="utf-8")
        theme = (STATIC / "ui-theme.css").read_text(encoding="utf-8")
        return (
            '<!doctype html><html data-ui-surface="comments"><head><meta charset="utf-8">'
            f"<style>{theme}</style><script>{core}</script></head>"
            '<body data-ui-surface="comments"><main><h1 id="result">Preparing workspace</h1>'
            '<button id="refresh" type="button">Refresh</button>'
            '<section id="ui-research-chat"><button id="chat" type="button">Chat</button></section>'
            f"</main><script>{self.script}</script></body></html>"
        ).encode("utf-8")


def _handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, payload, status=200, content_type="application/json"):
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if state.full_research:
                if path == "/research":
                    return self.respond((STATIC / "research.html").read_bytes(), content_type="text/html; charset=utf-8")
                if path.startswith("/api/v1/"):
                    state.api_requests.append(path)
                    return self.research_api(path)
                if path.startswith("/chat-assets/"):
                    root = (STATIC / "chat-vendor").resolve()
                    asset = (root / path.removeprefix("/chat-assets/")).resolve()
                    if asset.is_relative_to(root) and asset.is_file():
                        types = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}
                        return self.respond(asset.read_bytes(), content_type=types.get(asset.suffix, "application/octet-stream"))
                    return self.respond({}, 404)
            if path == "/":
                return self.respond(state.html(), content_type="text/html; charset=utf-8")
            if path == "/api/v1/slow-body":
                data = b'{"value":"first"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.flush()
                state.body_headers_sent.set()
                state.release_body.wait(10)
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if path == "/api/v1/second":
                state.second_received.set()
                state.release_second.wait(10)
                return self.respond({"value": "second"})
            if path in {"/api/v1/background", "/api/v1/research/runs/test/chat/poll"}:
                state.background_received.set()
                state.release_background.wait(10)
                return self.respond({"value": "background"})
            if path == "/api/v1/fail":
                return self.respond({"message": "Fixture failure"}, status=503)
            return self.respond({"value": "ready"})

        def delayed_body(self, payload, received, release):
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.flush()
            received.set()
            release.wait(10)
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def research_api(self, path):
            run = {"id": "loading-test", "project_id": 11, "category": "Loading integration fixture",
                   "mode": "existing", "status": "waiting_product_confirmation", "stages": [],
                   "results": {"wave1": {"note": "Fixture wave1 snapshot", "ranking": []}}}
            stage = {"stage": "wave1", "title": "Fixture first wave", "status": "completed",
                     "snapshot_id": "loading-snapshot", "html_available": False, "result_available": True}
            if path == "/api/v1/projects":
                return self.respond({"projects": [{"id": 11, "name": "Loading fixture project"}]})
            if path == "/api/v1/projects/active":
                return self.respond({"project": {"id": 11, "name": "Loading fixture project"}})
            if path == "/api/v1/llm/status":
                return self.respond({"configured": False, "api_key_configured": False})
            if path == "/api/v1/product-agent/status":
                return self.respond({"ready": True, "status_label": "Local fixture"})
            if path == "/api/v1/research/capabilities":
                return self.respond({})
            if path == "/api/v1/research/runs":
                return self.respond({"runs": [run]})
            if path == "/api/v1/research/runs/loading-test":
                state.run_reads += 1
                if state.run_reads == 1:
                    return self.delayed_body({"run": run}, state.body_headers_sent, state.release_body)
                return self.respond({"run": run})
            if path == "/api/v1/research/runs/loading-test/stages":
                state.second_received.set()
                state.release_second.wait(10)
                return self.respond({"stages": [stage]})
            if path == "/api/v1/research/runs/loading-test/stages/wave1":
                detail = {**stage, "payload": run["results"]["wave1"], "rows": [], "result_origin": "registered_snapshot"}
                return self.delayed_body(detail, state.detail_headers_sent, state.release_detail)
            if path == "/api/v1/research/runs/loading-test/questionnaire":
                return self.respond({"questionnaire": {"enabled": False, "questions": []}})
            if path == "/api/v1/research/runs/loading-test/collection":
                return self.respond({"run_id": "loading-test", "available": False})
            if path == "/api/v1/research/runs/loading-test/voc":
                return self.respond({"voc": {}, "data_source": {"availability": "missing"}})
            if path == "/api/v1/research/runs/loading-test/chat/conversations":
                return self.respond({"conversations": []})
            if path == "/api/v1/research/runs/loading-test/chat/capabilities":
                return self.respond({"capabilities": {}})
            state.unexpected_api.append(path)
            return self.respond({"message": "Unknown local fixture route"}, 404)

    return Handler


@pytest.fixture(scope="module")
def loading_browser():
    executable = Path(os.environ.get("MVP_BROWSER_EXECUTABLE", str(EDGE)))
    if sync_playwright is None:
        pytest.skip("Loading browser regressions require Playwright")
    if not executable.is_file():
        pytest.skip("An installed browser is needed for loading browser regressions")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=str(executable))
        yield browser
        browser.close()


@pytest.fixture
def loading_server():
    state = LoadingServer()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        state.release_body.set()
        state.release_second.set()
        state.release_background.set()
        state.release_detail.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


FRAME_RECORDER = """() => {
  window.__loaderFrames = [];
  let previous = '';
  const record = () => {
    const loader = document.querySelector('.ui-request-loader');
    if (loader) {
      const entry = {
        visible: !loader.hidden,
        exiting: loader.classList.contains('is-exiting'),
        phase: window.__phase || '',
        busy: document.body.hasAttribute('data-ui-loading')
      };
      const signature = JSON.stringify(entry);
      if (signature !== previous) { window.__loaderFrames.push(entry); previous = signature; }
    }
    requestAnimationFrame(record);
  };
  requestAnimationFrame(record);
}"""


def _new_page(browser, reduced_motion="no-preference"):
    context = browser.new_context(viewport={"width": 1100, "height": 800}, reduced_motion=reduced_motion)
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(f"({FRAME_RECORDER})()")
    return context, page, errors


def _wait_hidden(page):
    page.wait_for_function("document.querySelector('.ui-request-loader')?.hidden === true")
    page.wait_for_function("window.__workbenchUiSnapshot().pending === 0")


@pytest.mark.parametrize("reduced_motion", ["no-preference", "reduce"])
def test_loading_covers_delayed_body_and_sequential_render(loading_browser, loading_server, reduced_motion):
    """Headers, body parsing, a long follow-up gap and final render form one entrance."""
    state, base = loading_server
    state.script = """
      window.__phase = 'headers';
      window.__startupTask = (async () => {
        const release = window.__workbenchUiAcquireLoading('Preparing test workspace');
        try {
          const response = await fetch('/api/v1/slow-body');
          window.__phase = 'body';
          await response.json();
          window.__phase = 'gap';
          await new Promise(resolve => setTimeout(resolve, 750));
          window.__phase = 'second';
          await (await fetch('/api/v1/second')).json();
          await new Promise(resolve => requestAnimationFrame(resolve));
          document.getElementById('result').textContent = 'Workspace ready';
          window.__phase = 'ready';
        } finally { release(); }
      })();
    """
    context, page, errors = _new_page(loading_browser, reduced_motion)
    try:
        page.goto(base, wait_until="domcontentloaded")
        page.wait_for_function("window.__phase === 'body'")
        assert state.body_headers_sent.is_set()
        page.wait_for_timeout(700)
        assert page.locator(".ui-request-loader").evaluate("e => !e.hidden && !e.classList.contains('is-exiting')")
        state.release_body.set()
        page.wait_for_function("window.__phase === 'gap'")
        page.wait_for_timeout(600)
        assert page.locator(".ui-request-loader").evaluate("e => !e.hidden && !e.classList.contains('is-exiting')")
        page.wait_for_function("window.__phase === 'second'")
        assert state.second_received.wait(3)
        page.wait_for_timeout(350)
        state.release_second.set()
        page.wait_for_function("window.__phase === 'ready'")
        _wait_hidden(page)
        page.wait_for_timeout(350)
        frames = page.evaluate("window.__loaderFrames")
        assert frames and frames[0]["visible"], frames
        assert all(row["visible"] and row["busy"] and not row["exiting"] for row in frames if row["phase"] != "ready"), frames
        visibility = [row["visible"] for i, row in enumerate(frames) if i == 0 or row["visible"] != frames[i - 1]["visible"]]
        assert visibility == [True, False], frames
        assert page.locator("#result").inner_text() == "Workspace ready"
        assert not errors
    finally:
        context.close()


def test_loading_failure_release_is_idempotent(loading_browser, loading_server):
    state, base = loading_server
    state.script = """
      window.__phase = 'initial';
      const release = window.__workbenchUiAcquireLoading('Initial');
      requestAnimationFrame(() => { window.__phase = 'ready'; release(); });
    """
    context, page, errors = _new_page(loading_browser)
    try:
        page.goto(base, wait_until="domcontentloaded")
        _wait_hidden(page)
        page.evaluate("""() => {
          window.__phase = 'operation';
          const first = window.__workbenchUiAcquireLoading('Operation');
          const second = window.__workbenchUiAcquireLoading('Dependent operation');
          first(); first();
          window.__releaseRemaining = second;
        }""")
        page.wait_for_timeout(700)
        assert page.locator(".ui-request-loader").evaluate("e => !e.hidden && !e.classList.contains('is-exiting')")
        page.evaluate("""async () => {
          try {
            const response = await fetch('/api/v1/fail');
            if (!response.ok) throw new Error((await response.json()).message);
          } catch (error) { window.__failure = error.message; }
          finally {
            window.__phase = 'ready';
            window.__releaseRemaining(); window.__releaseRemaining();
          }
        }""")
        _wait_hidden(page)
        assert page.evaluate("window.__failure") == "Fixture failure"
        assert page.evaluate("window.__workbenchUiSnapshot().pending") == 0
        assert not page.locator("body").get_attribute("aria-busy")
        assert not errors
    finally:
        context.close()


@pytest.mark.parametrize("chat", [False, True])
def test_background_and_chat_reads_do_not_reopen_loader(loading_browser, loading_server, chat):
    state, base = loading_server
    state.script = """
      window.__phase = 'initial';
      const release = window.__workbenchUiAcquireLoading('Initial');
      requestAnimationFrame(() => { window.__phase = 'ready'; release(); });
    """
    context, page, errors = _new_page(loading_browser)
    try:
        page.goto(base, wait_until="domcontentloaded")
        _wait_hidden(page)
        page.wait_for_timeout(1600)
        if chat:
            page.locator("#chat").click()
        endpoint = "/api/v1/research/runs/test/chat/poll" if chat else "/api/v1/background"
        page.evaluate("""endpoint => {
          window.__backgroundDone = false;
          window.__loaderFrames = [];
          fetch(endpoint).then(response => response.json()).finally(() => window.__backgroundDone = true);
        }""", endpoint)
        assert state.background_received.wait(3)
        page.wait_for_timeout(700)
        assert page.locator(".ui-request-loader").evaluate("e => e.hidden")
        state.release_background.set()
        page.wait_for_function("window.__backgroundDone")
        page.wait_for_timeout(350)
        assert not any(row["visible"] for row in page.evaluate("window.__loaderFrames"))
        assert not errors
    finally:
        context.close()


def test_research_startup_keeps_loader_through_actual_initialization(loading_browser, loading_server):
    """Use the complete application page and its own startup/loading ownership."""
    state, base = loading_server
    state.full_research = True
    context, page, errors = _new_page(loading_browser)
    blocked_mutations = []

    def isolate(route):
        request = route.request
        if request.method != "GET":
            blocked_mutations.append({"method": request.method, "url": request.url})
            route.abort("blockedbyclient")
        elif request.url.startswith(base + "/"):
            route.continue_()
        else:
            route.abort("blockedbyclient")

    context.route("**/*", isolate)
    page.expose_function("__loadingFixtureProgress", lambda: {
        "body": state.body_headers_sent.is_set(),
        "second": state.second_received.is_set(),
        "detail": state.detail_headers_sent.is_set(),
    })
    page.add_init_script("""(() => {
      window.__fullLoaderFrames = [];
      let previous = '';
      const record = () => {
        const loader = document.querySelector('.ui-request-loader');
        const journey = window.__workbenchJourneySnapshot?.();
        const ready = journey?.runId === 'loading-test' &&
          document.querySelector('#result > h3')?.textContent === 'Fixture first wave' &&
          document.getElementById('result')?.textContent.includes('loading-snapshot');
        window.__fullReady = !!ready;
        if (loader) {
          const entry = {visible:!loader.hidden, exiting:loader.classList.contains('is-exiting'), ready:!!ready};
          const signature = JSON.stringify(entry);
          if (signature !== previous) { window.__fullLoaderFrames.push(entry); previous = signature; }
        }
        requestAnimationFrame(record);
      };
      requestAnimationFrame(record);
    })()""")
    try:
        page.goto(base + "/research?run=loading-test", wait_until="domcontentloaded")
        page.wait_for_function("window.__workbenchUiSnapshot?.().loaderVisible === true")
        page.wait_for_function("async () => (await window.__loadingFixtureProgress()).body")
        page.wait_for_timeout(700)
        assert page.locator(".ui-request-loader").evaluate("e => !e.hidden && !e.classList.contains('is-exiting')")
        state.release_body.set()
        page.wait_for_function("async () => (await window.__loadingFixtureProgress()).second")
        page.wait_for_timeout(700)
        assert page.locator(".ui-request-loader").evaluate("e => !e.hidden && !e.classList.contains('is-exiting')")
        state.release_second.set()
        page.wait_for_function("window.__workbenchJourneySnapshot?.().runId === 'loading-test'")
        page.wait_for_function("async () => (await window.__loadingFixtureProgress()).detail")
        page.wait_for_timeout(700)
        assert page.locator(".ui-request-loader").evaluate("e => !e.hidden && !e.classList.contains('is-exiting')")
        state.release_detail.set()
        page.wait_for_function("window.__fullReady === true")
        _wait_hidden(page)
        page.wait_for_timeout(350)
        frames = page.evaluate("window.__fullLoaderFrames")
        assert frames and frames[0]["visible"], frames
        assert all(row["visible"] and not row["exiting"] for row in frames if not row["ready"]), frames
        visibility = [row["visible"] for i, row in enumerate(frames) if i == 0 or row["visible"] != frames[i - 1]["visible"]]
        assert visibility == [True, False], frames
        order = state.api_requests
        assert order.index("/api/v1/projects") < order.index("/api/v1/research/runs") < order.index("/api/v1/research/runs/loading-test") < order.index("/api/v1/research/runs/loading-test/stages"), order
        assert page.locator("#project").input_value() == "11"
        assert "Loading integration fixture" in page.locator("#runTitle").text_content()
        assert not blocked_mutations
        assert not state.unexpected_api
        assert not errors
    finally:
        context.close()
