"""Isolated browser tests for research chat UI; all API routes are local mocks."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - optional browser test dependency
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/mvp/static"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.conversations: dict[str, dict] = {}
        self.messages: dict[str, list[dict]] = {}
        self.attachment_ids: list[list[str]] = []
        self.deleted_conversations: list[str] = []
        self.deleted_turns: list[tuple[str, str]] = []
        self.cleared_conversations: list[str] = []
        self.upload_received = threading.Event()
        self.release_upload = threading.Event()
        self.event_received = threading.Event()
        self.release_events = threading.Event()
        self.delete_received = threading.Event()
        self.release_delete = threading.Event()
        self.hold_upload = False
        self.hold_events = False
        self.hold_delete = False
        self.sequence = 0

    def conversation_list(self):
        with self.lock:
            return list(self.conversations.values())


def _chart_block():
    return {
        "type": "chart", "title": "研究样本观察",
        "option": {
            "tooltip": {"renderMode": "html"},
            "xAxis": {"type": "category", "data": ["痛点 A", "痛点 B"]},
            "yAxis": {"type": "value"},
            "series": [{"type": "bar", "data": [12, 8]}],
        },
    }


def _run(run_id="test-run"):
    return {"id": run_id, "project_id": 22 if run_id == "other-run" else 11, "category": "测试研究", "selected": "研究产品",
            "mode": "existing", "status": "completed", "results": {}, "stages": []}


def _response(handler, value, status=200, content_type="application/json"):
    data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    try:
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError):
        pass


def _handler(state):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LocalChatMock/1"

        def log_message(self, *_args):
            return

        def read_body(self):
            size = int(self.headers.get("Content-Length", "0"))
            return self.rfile.read(min(size, 8_000_000))

        def do_GET(self):
            parsed = urlsplit(self.path)
            path = parsed.path
            if path == "/research" or path == "/research.html":
                # Exercise the editable chat source even before generated HTML is synchronized.
                html = (STATIC / "research.html").read_text(encoding="utf-8")
                html, replacements = re.subn(r'<script data-workbench-ui="chat">[\s\S]*?</script>',
                    lambda _match: '<script data-workbench-ui="chat">\n' + (STATIC / "ui-chat.js").read_text(encoding="utf-8") + '\n</script>', html, count=1)
                assert replacements == 1
                html = html.replace("\n</head>", '\n<style data-chat-test-source>\n' + (STATIC / "ui-chat.css").read_text(encoding="utf-8") + '\n</style>\n</head>', 1)
                return _response(self, html.encode("utf-8"), content_type="text/html; charset=utf-8")
            if path == "/chat-assets":
                return _response(self, {"error": "not a directory"}, 404)
            if path.startswith("/chat-assets/"):
                relative = (STATIC / "chat-vendor" / path.removeprefix("/chat-assets/")).resolve()
                if not relative.is_relative_to((STATIC / "chat-vendor").resolve()) or not relative.is_file():
                    return _response(self, {"error": "missing mock asset"}, 404)
                return self.serve_file(relative)
            if path.startswith("/api/v1/research/runs/") and "/chat" in path:
                match = re.fullmatch(r"/api/v1/research/runs/([^/]+)/chat(?:/(.*))?", path)
                if not match:
                    return _response(self, {}, 404)
                run_id, route = match.group(1), match.group(2) or ""
                if route == "capabilities":
                    return _response(self, {"capabilities": {"runtime": {"name": "isolated test runtime"}, "permission_mode": "full"}})
                if route == "conversations":
                    with state.lock:
                        items = [item for item in state.conversations.values() if item["run_id"] == run_id]
                    return _response(self, {"conversations": items})
                if route.startswith("conversations/"):
                    cid = route.split("/", 1)[1]
                    with state.lock:
                        conversation = state.conversations.get(cid)
                        messages = list(state.messages.get(cid, []))
                    if not conversation or conversation["run_id"] != run_id:
                        return _response(self, {"message": "missing conversation"}, 404)
                    return _response(self, {"conversation": conversation, "messages": messages, "active_turn": None})
                if route.startswith("turns/") and route.endswith("/events"):
                    if state.hold_events:
                        state.event_received.set()
                        state.release_events.wait(5)
                    with state.lock:
                        state.sequence += 1
                        seq = state.sequence
                        conversation_id = next((cid for cid, rows in state.messages.items() if rows and rows[-1].get("turn_id") == "turn-1"), "c-1")
                        message_id = "answer-1"
                        content = "已读取当前任务的证据样本。\n\n`<img src=x onerror=window.parent.__chatHostInjected=1>`\n\n$$x^2 + 1$$\n\n```echarts\n" + json.dumps(_chart_block()["option"], ensure_ascii=False) + "\n```"
                        messages = state.messages.setdefault(conversation_id, [])
                        if not any(row.get("id") == message_id for row in messages):
                            messages.append({"id": message_id, "role": "assistant", "content": content, "status": "completed", "turn_id": "turn-1", "blocks": [_chart_block(), {"type": "evidence", "stage": "wave2", "snapshot_id": "snapshot-wave2", "evidence_id": "e-01", "text": "尺寸偏小", "source_url": "https://example.test/evidence"}, {"type": "mermaid", "title": "流程关系", "code": "flowchart LR\n A[证据] --> B[产品改进]"}], "attachments": []})
                    events = [
                        {"sequence": seq, "type": "status", "turn_id": "turn-1", "data": {"status": "running"}},
                        {"sequence": seq + 1, "type": "text_delta", "turn_id": "turn-1", "data": {"text": content}},
                        {"sequence": seq + 2, "type": "block", "turn_id": "turn-1", "data": {"block": _chart_block()}},
                        {"sequence": seq + 3, "type": "block", "turn_id": "turn-1", "data": {"block": {"type": "evidence", "stage": "wave2", "snapshot_id": "snapshot-wave2", "evidence_id": "e-01", "text": "尺寸偏小", "source_url": "https://example.test/evidence"}}},
                        {"sequence": seq + 4, "type": "block", "turn_id": "turn-1", "data": {"block": {"type": "mermaid", "title": "流程关系", "code": "flowchart LR\n A[证据] --> B[产品改进]"}}},
                        {"sequence": seq + 5, "type": "done", "turn_id": "turn-1", "data": {"status": "completed", "message_id": message_id}},
                    ]
                    body = b"".join(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n" for event in events)
                    return _response(self, body, content_type="application/x-ndjson")
                return _response(self, {})
            if path == "/api/v1/projects/active":
                return _response(self, {"project": {"id": getattr(state, "active_project_id", 11)}})
            if path.endswith("/questionnaire"):
                return _response(self, {"questionnaire": {"enabled": False, "status": "disabled"}, "source": None, "job": None, "history_count": 0})
            if path == "/api/v1/projects":
                return _response(self, {"projects": [{"id": 11, "name": "隔离测试项目一"}, {"id": 22, "name": "隔离测试项目二"}]})
            if path == "/api/v1/llm/status":
                return _response(self, {"configured": False, "api_key_configured": False, "base_url": "", "model": ""})
            if path == "/api/v1/product-agent/status":
                return _response(self, {"ready": True, "status_label": "隔离浏览器测试", "message": "测试使用本地模拟 API。"})
            if path == "/api/v1/research/capabilities":
                return _response(self, {"collectors": {"collection_routes": {
                    platform: {"default": "local", "options": [
                        {"id": route, "label": "本地 Skill" if route == "local" else "API",
                         "available": True, "configured": False, "requires_browser": route == "local",
                         "provider": "isolated_fixture", "description": "本地隔离测试，不访问采集服务。"}
                        for route in ("local", "api")]}
                    for platform in ("douyin", "xiaohongshu", "bilibili", "weibo", "taobao", "tmall", "jd")
                }}})
            if path == "/api/v1/workflow/nodes" or path == "/api/v1/capabilities":
                return _response(self, {})
            if path == "/api/v1/research/runs":
                project_id = parse_qs(parsed.query).get("project_id", ["11"])[0]
                rows = [_run("test-run")] if project_id == "11" else [_run("other-run")] if project_id == "22" else []
                return _response(self, {"runs": rows})
            match = re.fullmatch(r"/api/v1/research/runs/([^/]+)(?:/(stages))?", path)
            if match:
                return _response(self, {"run": _run(match.group(1))} if match.group(2) is None else {"stages": []})
            return _response(self, {}, 404)

        def do_POST(self):
            path = urlsplit(self.path).path
            if path == "/api/v1/projects/active":
                body = json.loads(self.read_body() or b"{}")
                state.active_project_id = body.get("project_id", 11)
                return _response(self, {"project": {"id": state.active_project_id}})
            match = re.fullmatch(r"/api/v1/research/runs/([^/]+)/chat(?:/(.*))?", path)
            if not match:
                self.read_body()
                return _response(self, {}, 404)
            run_id, route = match.group(1), match.group(2) or ""
            if route == "conversations":
                self.read_body()
                cid = "c-1"
                item = {"id": cid, "run_id": run_id, "title": "研究对话", "updated_at": "2026-11-10T10:00:00Z"}
                with state.lock:
                    state.conversations[cid] = item
                    state.messages.setdefault(cid, [])
                return _response(self, {"conversation": item})
            if route.startswith("conversations/") and route.endswith("/messages"):
                body = json.loads(self.read_body() or b"{}")
                cid = route.split("/")[1]
                turn_id = "turn-1"
                state.attachment_ids.append(body.get("attachment_ids", []))
                with state.lock:
                    state.messages.setdefault(cid, []).append({"id": "user-1", "role": "user", "content": body.get("content", ""), "status": "completed", "turn_id": turn_id, "attachments": [{"id": attachment_id, "name": "evidence.txt", "mime_type": "text/plain", "size": 11, "download_href": "/api/v1/research/runs/"+run_id+"/chat/attachments/"+attachment_id} for attachment_id in body.get("attachment_ids", [])], "blocks": []})
                return _response(self, {"turn_id": turn_id, "message_id": "user-1", "status": "queued", "events_href": f"/api/v1/research/runs/{run_id}/chat/turns/{turn_id}/events"})
            if route == "attachments":
                self.read_body()
                state.upload_received.set()
                if state.hold_upload:
                    state.release_upload.wait(5)
                return _response(self, {"attachment": {"id": "att-1", "name": "evidence.txt", "mime_type": "text/plain", "size": 11, "download_href": f"/api/v1/research/runs/{run_id}/chat/attachments/att-1"}})
            if route.startswith("turns/") and route.endswith("/stop"):
                self.read_body()
                return _response(self, {"status": "cancelled"})
            self.read_body()
            return _response(self, {}, 404)

        def do_DELETE(self):
            path = urlsplit(self.path).path
            match = re.fullmatch(r"/api/v1/research/runs/([^/]+)/chat/conversations/([^/]+)(?:/(messages|turns/([^/]+)))?", path)
            if not match:
                return _response(self, {}, 404)
            run_id, cid, operation, turn_id = match.groups()
            if state.hold_delete:
                state.delete_received.set()
                state.release_delete.wait(5)
            with state.lock:
                item = state.conversations.get(cid)
                if not item or item.get("run_id") != run_id:
                    return _response(self, {"message": "missing conversation"}, 404)
                if operation == "messages":
                    state.messages[cid] = []
                    state.cleared_conversations.append(cid)
                    return _response(self, {"id": cid, "cleared": True})
                if operation and operation.startswith("turns/"):
                    state.messages[cid] = [message for message in state.messages.get(cid, []) if message.get("turn_id") != turn_id]
                    state.deleted_turns.append((cid, turn_id))
                    return _response(self, {"id": cid, "turn_id": turn_id, "deleted": True})
                state.conversations.pop(cid)
                state.messages.pop(cid, None)
                state.deleted_conversations.append(cid)
            return _response(self, {"id": cid, "deleted": True})

        def serve_file(self, path):
            payload = path.read_bytes()
            suffix = path.suffix.lower()
            types = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".woff": "font/woff", ".png": "image/png", ".jpg": "image/jpeg"}
            return _response(self, payload, content_type=types.get(suffix, "application/octet-stream"))

    return Handler


@pytest.mark.skipif(sync_playwright is None, reason="Browser delete test requires Playwright")
def test_delete_conversation_removes_it_and_selects_the_next_saved_chat():
    executable = EDGE if EDGE.exists() else None
    if executable is None:
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    state.hold_delete = True
    for cid, title, updated_at, content in (
        ("c-1", "旧对话", "2026-11-10T10:00:00Z", "这条对话将被删除。"),
        ("c-2", "保留对话", "2026-11-10T11:00:00Z", "另一条对话仍保留。"),
    ):
        state.conversations[cid] = {"id": cid, "run_id": "test-run", "title": title, "updated_at": updated_at}
        state.messages[cid] = [{"id": "answer-" + cid, "role": "assistant", "content": content,
                                "status": "completed", "blocks": []}]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(executable), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            row = page.locator('[data-conversation-row="c-1"]')
            delete_button = row.locator('.chat-delete-conversation')
            row.wait_for(state="visible", timeout=20000)
            page.get_by_text("这条对话将被删除。", exact=True).wait_for(state="visible")
            # The action stays inside the card without taking a permanent column.
            assert delete_button.evaluate("node => getComputedStyle(node).opacity") == "0"
            assert row.locator('button button').count() == 0
            card_box = row.locator('.chat-conversation').bounding_box()
            action_box = delete_button.bounding_box()
            title_box = row.locator('.chat-conversation > span').bounding_box()
            assert card_box["x"] <= action_box["x"]
            assert action_box["x"] + action_box["width"] <= card_box["x"] + card_box["width"]
            assert title_box["x"] + title_box["width"] <= action_box["x"]
            row.hover()
            page.wait_for_function("getComputedStyle(document.querySelector('[data-conversation-row=\"c-1\"] .chat-delete-conversation')).opacity === '1'")
            page.mouse.move(1300, 500)
            page.wait_for_function("getComputedStyle(document.querySelector('[data-conversation-row=\"c-1\"] .chat-delete-conversation')).opacity === '0'")
            # Keyboard focus also reveals the action without requiring a mouse.
            row.locator('.chat-conversation').focus()
            page.wait_for_function("getComputedStyle(document.querySelector('[data-conversation-row=\"c-1\"] .chat-delete-conversation')).opacity === '1'")
            page.once("dialog", lambda dialog: dialog.accept())
            delete_button.click()
            assert state.delete_received.wait(timeout=5)
            delete_button = page.locator('[data-conversation-row="c-1"] .chat-delete-conversation')
            assert delete_button.is_visible()
            assert delete_button.is_disabled()
            assert delete_button.get_attribute("aria-label") == "正在删除对话"
            state.release_delete.set()
            page.wait_for_function("window.WorkbenchChat?.snapshot().conversationId === 'c-2' && window.WorkbenchChat.snapshot().messageCount === 1", timeout=20000)
            page.get_by_text("另一条对话仍保留。", exact=True).wait_for(state="visible")
            assert state.deleted_conversations == ["c-1"]
            assert page.locator('[data-conversation-row="c-1"]').count() == 0
            assert page.locator('[data-conversation-row="c-2"]').count() == 1
            assert not errors, "Browser errors: " + " | ".join(errors)
            touch_page = browser.new_page(viewport={"width": 1440, "height": 1000}, has_touch=True)
            touch_page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            touch_delete = touch_page.locator('[data-conversation-row="c-2"] .chat-delete-conversation')
            touch_delete.wait_for(state="visible", timeout=20000)
            assert touch_delete.evaluate("node => Number(getComputedStyle(node).opacity)") > 0
            assert touch_delete.evaluate("node => getComputedStyle(node).pointerEvents") == "auto"
            touch_box = touch_delete.bounding_box()
            assert touch_box["width"] >= 40 and touch_box["height"] >= 40
            touch_page.close()
            browser.close()
    finally:
        state.release_delete.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(sync_playwright is None, reason="Browser history cleanup test requires Playwright")
def test_delete_turn_keeps_the_conversation_entry_without_a_reset_action():
    executable = EDGE if EDGE.exists() else None
    if executable is None:
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    state.hold_delete = True
    state.conversations["c-1"] = {"id": "c-1", "run_id": "test-run", "title": "保留会话", "updated_at": "2026-11-10T10:00:00Z"}
    state.messages["c-1"] = [
        {"id": "user-1", "role": "user", "turn_id": "1" * 32, "content": "删除这一轮", "status": "completed"},
        {"id": "answer-1", "role": "assistant", "turn_id": "1" * 32, "content": "第一轮回答", "status": "completed", "blocks": []},
        {"id": "user-2", "role": "user", "turn_id": "2" * 32, "content": "保留这一轮", "status": "completed"},
        {"id": "answer-2", "role": "assistant", "turn_id": "2" * 32, "content": "第二轮回答", "status": "completed", "blocks": []},
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(executable), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            assert page.locator('[data-message-id="user-1"] .chat-delete-turn').count() == 0
            page.locator('[data-message-id="answer-1"] .chat-delete-turn').wait_for(state="visible", timeout=20000)
            user_text = page.locator('[data-message-id="user-1"] .chat-markdown')
            assert user_text.evaluate("node => getComputedStyle(node).borderTopWidth") == "0px"
            assert user_text.evaluate("node => Number.parseFloat(getComputedStyle(node).backgroundColor.split(',').at(-1)) || 0") == 0
            turn_delete = page.locator('[data-message-id="answer-1"] .chat-delete-turn')
            assert turn_delete.evaluate("node => getComputedStyle(node).borderTopWidth") == "0px"
            copy_button = page.locator('[data-message-id="answer-1"] .chat-copy-message')
            assert copy_button.get_attribute("aria-label") == "复制回答"
            assert copy_button.locator(".chat-icon").count() == 1
            page.locator('[data-message-id="answer-1"]').hover()
            expect(copy_button).to_have_css("opacity", "1")
            assert copy_button.evaluate("node => getComputedStyle(node).borderTopWidth") == "0px"
            refresh_button = page.locator('.chat-thread-toolbar button[aria-label="刷新会话"]')
            export_button = page.locator('.chat-thread-toolbar button[aria-label="导出对话"]')
            assert refresh_button.evaluate("node => getComputedStyle(node).borderTopWidth") == "0px"
            assert export_button.evaluate("node => getComputedStyle(node).borderTopWidth") == "0px"
            assert page.locator('[data-conversation-row="c-1"] .chat-delete-conversation').count() == 1
            assert page.locator('[data-conversation-row="c-1"] .chat-clear-conversation').count() == 0
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator('[data-message-id="answer-1"] .chat-delete-turn').click()
            assert state.delete_received.wait(timeout=5)
            delete_button = page.locator('[data-message-id="answer-1"] .chat-delete-turn')
            assert delete_button.is_visible()
            assert delete_button.is_disabled()
            assert delete_button.get_attribute("aria-label") == "正在删除这一轮问答"
            state.release_delete.set()
            page.wait_for_function("window.WorkbenchChat?.snapshot().messageCount === 2", timeout=20000)
            assert state.deleted_turns == [("c-1", "1" * 32)]
            assert page.get_by_text("第二轮回答", exact=True).is_visible()
            assert page.get_by_text("第一轮回答", exact=True).count() == 0
            assert page.locator('[data-conversation-row="c-1"]').count() == 1
            assert not errors, "Browser errors: " + " | ".join(errors)
            browser.close()
    finally:
        state.release_delete.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(sync_playwright is None, reason="Browser chat history test requires Playwright")
def test_chat_sidebar_hides_project_and_run_picker_but_keeps_current_run_conversation():
    if not EDGE.exists():
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    state.conversations["c-1"] = {"id": "c-1", "run_id": "test-run", "title": "项目一对话", "updated_at": "2026-11-10T10:00:00Z"}
    state.messages["c-1"] = [{"id": "answer-1", "role": "assistant", "content": "只属于第一个项目。", "status": "completed", "blocks": []}]
    state.conversations["c-2"] = {"id": "c-2", "run_id": "other-run", "title": "项目二对话", "updated_at": "2026-11-10T11:00:00Z"}
    state.messages["c-2"] = [{"id": "answer-2", "role": "assistant", "content": "只属于第二个项目。", "status": "completed", "blocks": []}]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(EDGE), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'test-run' && window.WorkbenchChat.snapshot().messageCount === 1", timeout=20000)
            assert page.locator("#chat-conversation-sidebar .chat-project-section").count() == 0
            assert page.locator("#chat-conversation-sidebar #chat-project-select").count() == 0
            assert page.locator("#chat-conversation-sidebar .chat-project-run").count() == 0
            assert page.locator("#chat-conversation-sidebar .chat-conversation").count() == 1
            assert page.get_by_text("只属于第一个项目。", exact=True).is_visible()
            assert page.locator("#chat-conversation-sidebar").inner_text().find("研究任务") == -1
            new_conversation = page.locator(".chat-new-conversation")
            sidebar_box = page.locator(".chat-sidebar").bounding_box()
            button_box = new_conversation.bounding_box()
            assert button_box["width"] >= sidebar_box["width"] - 38, (sidebar_box, button_box)
            assert button_box["height"] >= 40, button_box
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(sync_playwright is None, reason="Browser smoke test requires Playwright")
def test_chat_ui_renders_rich_content_and_ignores_late_upload_and_stream_responses():
    executable = EDGE if EDGE.exists() else None
    if executable is None:
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(executable), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            page.locator("#ui-research-chat .chat-conversations").wait_for(state="visible", timeout=20000)
            page.locator("#ui-research-chat textarea").wait_for(state="visible")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'test-run'", timeout=20000)
            page.wait_for_function("document.body.dataset.runReady === 'true'", timeout=20000)

            # Upload results are discarded if the user changes the active run while the server responds.
            state.hold_upload = True
            page.locator("#ui-research-chat input[type=file]").set_input_files({"name": "evidence.txt", "mimeType": "text/plain", "buffer": b"local fixture"})
            assert state.upload_received.wait(5)
            page.evaluate("window.WorkbenchChat.syncRun({id:'other-run',category:'其他任务',status:'completed'})")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'other-run'")
            state.release_upload.set()
            page.wait_for_function("window.WorkbenchChat?.snapshot().uploading === 0")
            assert page.locator(".chat-attachment-chip").count() == 0

            # Resume the mock task and verify a real API-shaped turn with chart, evidence and Mermaid blocks.
            page.evaluate("window.WorkbenchChat.syncRun({id:'test-run',category:'测试研究',selected:'研究产品',status:'completed'})")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'test-run'")
            page.locator("#ui-research-chat .chat-new-conversation").click()
            page.wait_for_function("window.WorkbenchChat?.snapshot().conversationId === 'c-1'")
            state.hold_upload = False
            page.locator("#ui-research-chat input[type=file]").set_input_files({"name": "evidence.txt", "mimeType": "text/plain", "buffer": b"local fixture"})
            page.locator("#ui-research-chat .chat-attachment-chip").wait_for(state="visible")
            page.locator("#ui-research-chat textarea").fill("请比较主要痛点，并制作图表")
            page.locator("#ui-research-chat button.chat-send").click()
            page.get_by_text("已读取当前任务的证据样本。", exact=False).wait_for(timeout=15000)
            page.locator("#ui-research-chat .chat-block-chart canvas").first.wait_for(state="visible", timeout=15000)
            page.locator("#ui-research-chat .chat-block-mermaid svg").wait_for(state="visible", timeout=20000)
            assistant = page.locator("#ui-research-chat .chat-message-assistant").last
            assistant.hover()
            message_actions = assistant.locator(".chat-message-head .chat-copy-message, .chat-message-head .chat-delete-turn")
            assert message_actions.count() == 2
            for action in message_actions.all():
                style = action.evaluate("element => { const style = getComputedStyle(element); return {border: style.borderTopStyle, outline: style.outlineStyle, background: style.backgroundColor, shadow: style.boxShadow, radius: style.borderRadius}; }")
                assert style == {"border": "none", "outline": "none", "background": "rgba(0, 0, 0, 0)", "shadow": "none", "radius": "8px"}, style
            assert "证据" in "".join(page.locator("#ui-research-chat .chat-block-mermaid svg text").all_text_contents())
            assert page.evaluate("window.__chatHostInjected === undefined")
            assert page.locator("#ui-research-chat .chat-block-evidence").count() == 1
            assert state.attachment_ids == [["att-1"]]
            page.wait_for_function("window.WorkbenchChat?.snapshot().activeTurn === null && window.WorkbenchChat?.snapshot().loading === false")
            assert page.locator("#ui-research-chat .katex").count() > 0

            # Rich-content blocks use the same secure renderer; the full ECharts block catalog is interactive.
            options = [
                {"title": {"text": "bar"}, "xAxis": {"type": "category", "data": ["A", "B"]}, "yAxis": {"type": "value"}, "series": [{"type": "bar", "data": [1, 2]}]},
                {"xAxis": {"type": "category", "data": ["A", "B"]}, "yAxis": {"type": "value"}, "series": [{"type": "line", "data": [1, 2]}]},
                {"xAxis": {"type": "category", "data": ["A", "B"]}, "yAxis": {"type": "value"}, "series": [{"type": "line", "areaStyle": {}, "data": [1, 2]}]},
                {"series": [{"type": "pie", "data": [{"name": "A", "value": 1}, {"name": "B", "value": 2}]}]},
                {"xAxis": {}, "yAxis": {}, "series": [{"type": "scatter", "data": [[1, 2], [2, 3]]}]},
                {"radar": {"indicator": [{"name": "A", "max": 10}, {"name": "B", "max": 10}]}, "series": [{"type": "radar", "data": [{"value": [3, 5]}]}]},
                {"xAxis": {"type": "category", "data": ["A"]}, "yAxis": {"type": "category", "data": ["B"]}, "visualMap": {"min": 0, "max": 1}, "series": [{"type": "heatmap", "data": [[0, 0, 1]]}]},
                {"xAxis": {"type": "category", "data": ["A"]}, "yAxis": {"type": "value"}, "series": [{"type": "boxplot", "data": [[1, 2, 3, 4, 5]]}]},
                {"series": [{"type": "treemap", "data": [{"name": "A", "value": 1}, {"name": "B", "value": 2}]}]},
                {"series": [{"type": "sankey", "data": [{"name": "A"}, {"name": "B"}], "links": [{"source": "A", "target": "B", "value": 1}]}]},
                {"series": [{"type": "funnel", "data": [{"name": "A", "value": 2}, {"name": "B", "value": 1}]}]},
                {"series": [{"type": "gauge", "data": [{"value": 35}]}]},
            ]
            blocks = [{"type": "chart", "title": "类型 "+str(index), "option": option} for index, option in enumerate(options)]
            blocks += [{"type": "table", "title": "数据表", "columns": [{"key": "value", "label": "指标"}], "rows": [{"value": "='unsafe'"}]},
                       {"type": "html", "title": "隔离 HTML", "html": '<p id="isolated">预览内容</p><script>try{window.parent.__chatHostInjected=1}catch(e){}</script>'},
                       {"type": "image", "name": "像素图片", "url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/WZ8AAAAASUVORK5CYII="},
                       {"type": "file", "name": "研究附件", "url": "/api/v1/research/runs/test-run/chat/attachments/att-1", "mime_type": "text/plain"}]
            markdown = '支持 **Markdown 表格**\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n代码 `render()`\n\n```mermaid\nflowchart LR\n A --> B\n```'
            markdown += '\n\n```html\n<p id="code-preview">源码预览</p>\n```'
            page.evaluate("data => window.WorkbenchChat.renderInto(document.querySelector('#ui-research-chat .chat-thread'), data.text, data.blocks)", {"text": markdown, "blocks": blocks})
            page.wait_for_function("Array.from(document.querySelectorAll('#ui-research-chat .chat-block-chart .chat-chart')).filter(node => echarts.getInstanceByDom(node)).length === 12", timeout=20000)
            assert page.locator("#ui-research-chat .chat-block-html iframe").count() == 0
            page.locator("#ui-research-chat .chat-block-html").get_by_role("button", name="打开 HTML", exact=True).click()
            preview = page.locator(".chat-modal[open] iframe.chat-html-preview")
            preview.wait_for(state="visible")
            assert "allow-same-origin" not in preview.get_attribute("sandbox")
            assert preview.get_attribute("referrerpolicy") == "no-referrer"
            preview.content_frame.locator("#isolated").wait_for(state="visible")
            assert page.evaluate("window.__chatHostInjected === undefined")
            assert page.locator(".chat-modal[open]").get_by_role("button", name="下载 HTML", exact=True).count() == 1
            page.locator(".chat-modal[open]").get_by_role("button", name="关闭", exact=True).click()
            preview.wait_for(state="detached")
            assert page.locator("iframe.chat-html-preview").count() == 0
            page.locator("#ui-research-chat .chat-code-bar").get_by_role("button", name="预览", exact=True).click()
            assert page.locator(".chat-modal[open]").count() == 1
            page.locator(".chat-modal[open] iframe.chat-html-preview").content_frame.locator("#code-preview").wait_for(state="visible")
            assert page.locator(".chat-modal[open]").get_by_role("button", name="打开 HTML", exact=True).count() == 0
            page.locator(".chat-modal[open]").get_by_role("button", name="关闭", exact=True).click()
            assert page.locator("#ui-research-chat .chat-block-table td").first.inner_text() == "='unsafe'"

            # A stream already in flight must not write an old answer into the next run's history.
            page.evaluate("window.WorkbenchChat.syncRun({id:'late-run',category:'慢速任务',status:'completed'})")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'late-run'")
            page.locator("#ui-research-chat .chat-new-conversation").click()
            page.wait_for_function("window.WorkbenchChat?.snapshot().conversationId && !window.WorkbenchChat.snapshot().loading")
            state.hold_events = True
            page.locator("#ui-research-chat textarea").fill("等待中的旧研究问题")
            page.locator("#ui-research-chat button.chat-send").click()
            assert state.event_received.wait(5)
            assert page.locator('[data-conversation-row="c-1"] .chat-delete-conversation').is_disabled()
            page.evaluate("window.WorkbenchChat.syncRun({id:'new-run',category:'切换后的研究',status:'completed'})")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'new-run'")
            state.release_events.set()
            page.wait_for_timeout(700)
            assert page.locator("#ui-research-chat .chat-markdown").count() == 0
            assert "切换后的研究" in page.locator("#ui-research-chat .chat-context").inner_text()
            assert not errors, "Browser errors: " + " | ".join(errors)
            browser.close()
    finally:
        state.release_upload.set()
        state.release_events.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(sync_playwright is None, reason="Browser error recovery test requires Playwright")
def test_chat_error_waits_for_done_and_remains_visible_in_refreshed_history():
    if not EDGE.exists():
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    error_sent, release_done = threading.Event(), threading.Event()
    failure = {"code": "EVENT_DELIVERY_FAILED", "message": '事件接收失败。<img src=x onerror=window.__chatErrorInjected=1>'}
    history_requests = []

    class ErrorHandler(_handler(state)):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path.endswith("/chat/conversations/c-1"):
                history_requests.append(path)
            if not path.endswith("/chat/turns/turn-1/events"):
                return super().do_GET()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            def emit(sequence, kind, data):
                event = {"sequence": sequence, "type": kind, "turn_id": "turn-1", "data": data}
                self.wfile.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
                self.wfile.flush()

            try:
                emit(1, "text_delta", {"text": "已保留的部分回答。"})
                emit(2, "error", {**failure, "debug": "unexpected-debug-value", "detail": {"trace": "unexpected-trace-value"}})
                error_sent.set()
                if not release_done.wait(10):
                    return
                with state.lock:
                    state.messages["c-1"].append({"id": "answer-final", "role": "assistant", "turn_id": "turn-1",
                        "content": "已保留的部分回答。", "status": "failed", "error": failure, "blocks": []})
                emit(3, "done", {"status": "failed", "message_id": "answer-final"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), ErrorHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(EDGE), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            page.wait_for_function("window.WorkbenchChat?.snapshot().runId === 'test-run' && !window.WorkbenchChat.snapshot().loading", timeout=20000)
            page.locator("#ui-research-chat textarea").fill("请继续研究")
            page.locator("#ui-research-chat .chat-send").click()
            assert error_sent.wait(5)
            inline_error = page.locator("#ui-research-chat .chat-message-assistant .chat-inline-error")
            inline_error.wait_for(state="visible")
            assert inline_error.inner_text() == failure["message"]
            assert page.locator("#ui-research-chat .chat-error").is_hidden()
            assert page.evaluate("window.WorkbenchChat.snapshot().activeTurn?.id === 'turn-1'")
            assert page.locator("#ui-research-chat .chat-stop").is_visible()
            assert page.locator("#ui-research-chat .chat-send").is_disabled()
            assert not history_requests, "An error event must not finish the stream or refresh history before done"
            assert "unexpected-debug-value" not in page.locator("body").inner_text()
            assert "unexpected-trace-value" not in page.locator("body").inner_text()
            assert page.evaluate("window.__chatErrorInjected === undefined")
            assert page.locator("#ui-research-chat .chat-message-assistant img").count() == 0

            release_done.set()
            page.wait_for_function("window.WorkbenchChat.snapshot().activeTurn === null && !window.WorkbenchChat.snapshot().loading")
            final_message = page.locator('#ui-research-chat .chat-message-assistant[data-message-id="answer-final"]')
            final_message.wait_for(state="visible")
            assert final_message.locator(".chat-message-status").inner_text() == "失败"
            assert "已保留的部分回答。" in final_message.inner_text()
            assert final_message.locator(".chat-inline-error").inner_text() == failure["message"]
            assert failure["code"] not in final_message.inner_text()
            assert page.locator("#ui-research-chat .chat-error").is_hidden()
            assert len(history_requests) == 1

            # A real page reload has no in-memory event error; it must use persisted assistant.error.
            page.reload(wait_until="domcontentloaded")
            page.wait_for_function("window.WorkbenchChat?.snapshot().messageCount === 2 && !window.WorkbenchChat.snapshot().loading", timeout=20000)
            persisted_error = page.locator('#ui-research-chat [data-message-id="answer-final"] .chat-inline-error')
            assert persisted_error.inner_text() == failure["message"]
            assert failure["code"] not in page.locator('#ui-research-chat [data-message-id="answer-final"]').inner_text()
            assert page.evaluate("window.WorkbenchChat.snapshot().activeTurn === null && window.__chatErrorInjected === undefined")
            assert page.locator("#ui-research-chat .chat-message-assistant img").count() == 0
            assert not errors, "Browser errors: " + " | ".join(errors)
            browser.close()
    finally:
        release_done.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(sync_playwright is None, reason="Browser layout test requires Playwright")
@pytest.mark.parametrize("width,height", [(1440, 1000), (390, 844), (360, 740), (390, 500)])
def test_chat_layout_keeps_history_titles_scroll_and_composer_usable(width, height):
    if not EDGE.exists():
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    for index in range(20):
        cid = f"layout-{index}"
        state.conversations[cid] = {"id": cid, "run_id": "test-run", "title": f"研究证据比较 {index}", "updated_at": "2026-11-10T10:00:00Z"}
        state.messages[cid] = [{"id": f"answer-{index}", "role": "assistant", "content": "## 长对话滚动\n\n" + "\n\n".join(f"{n}. 核对证据样本并补充验证计划。" for n in range(50)), "status": "completed", "blocks": []}]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(EDGE), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            page.wait_for_function("window.WorkbenchChat?.snapshot().messageCount === 1 && !window.WorkbenchChat.snapshot().loading", timeout=20000)
            page.wait_for_timeout(150)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator(".chat-send").bounding_box()["y"] >= 0
            assert page.locator(".chat-send").bounding_box()["y"] + page.locator(".chat-send").bounding_box()["height"] <= height
            assert page.locator(".chat-composer textarea").evaluate("n => getComputedStyle(n).resize") == "none"
            page.wait_for_function("(() => {const n=document.querySelector('.chat-thread');return n.scrollHeight-n.scrollTop-n.clientHeight<2})()", timeout=3000)

            # The conversation list scrolls instead of compressing titles to zero height.
            if width <= 760:
                page.locator(".chat-history-toggle").click()
                assert page.locator(".chat-history-toggle").get_attribute("aria-expanded") == "true"
            new_conversation = page.locator(".chat-new-conversation")
            sidebar_box = page.locator(".chat-sidebar").bounding_box()
            new_box = new_conversation.bounding_box()
            assert new_box["width"] >= sidebar_box["width"] - 38, (sidebar_box, new_box)
            assert new_box["height"] >= 40, new_box
            assert page.locator(".chat-conversation span").first.bounding_box()["height"] >= 12
            assert page.locator(".chat-conversations").evaluate("n => n.scrollHeight > n.clientHeight")
            page.locator(".chat-conversations").evaluate("n => n.scrollTop = n.scrollHeight")
            assert page.locator(".chat-conversation").last.is_visible()
            if width <= 760:
                page.locator(".chat-history-close").click()
                page.locator(".chat-sidebar").wait_for(state="hidden")
                assert page.locator(".chat-sidebar").is_hidden()
                page.locator(".chat-history-toggle").click()
                page.keyboard.press("Escape")
                page.locator(".chat-sidebar").wait_for(state="hidden")
                assert page.locator(".chat-sidebar").is_hidden()
                page.locator(".chat-history-toggle").click()
                backdrop = page.locator(".chat-history-backdrop")
                backdrop.click(position={"x": backdrop.bounding_box()["width"] - 20, "y": 80})
                page.locator(".chat-sidebar").wait_for(state="hidden")
                assert page.locator(".chat-sidebar").is_hidden()
                page.locator(".chat-history-toggle").click()
                page.locator(".chat-conversations").evaluate("n => n.scrollTop = 0")
                page.locator(".chat-conversation").first.click()
                page.locator(".chat-sidebar").wait_for(state="hidden")
                assert page.locator(".chat-sidebar").is_hidden()
                assert page.locator(".chat-history-toggle").get_attribute("aria-expanded") == "false"

            # Late rich-content growth follows the bottom until the user scrolls up to read.
            page.locator(".chat-thread").evaluate("n => n.scrollTop = n.scrollHeight")
            page.wait_for_timeout(100)
            page.locator(".chat-message").last.evaluate("n => {const late=document.createElement('div');late.style.height='350px';n.append(late)}")
            page.wait_for_timeout(100)
            assert page.locator(".chat-thread").evaluate("n => n.scrollHeight - n.scrollTop - n.clientHeight < 2")
            page.locator(".chat-thread").evaluate("n => n.scrollTop = 100")
            page.wait_for_timeout(100)
            page.locator(".chat-message").last.evaluate("n => {const late=document.createElement('div');late.style.height='350px';n.append(late)}")
            page.wait_for_timeout(100)
            assert page.locator(".chat-thread").evaluate("n => Math.abs(n.scrollTop - 100) < 2")

            # A wheel inside the thread changes its own scroll, preserving the surrounding page.
            page.locator(".chat-thread").evaluate("n => n.scrollTop = 0")
            outer_scroll = page.evaluate("scrollY")
            thread_box = page.locator(".chat-thread").bounding_box()
            page.mouse.move(thread_box["x"] + thread_box["width"] / 2, thread_box["y"] + min(45, thread_box["height"] / 2))
            page.mouse.wheel(0, 600)
            page.wait_for_timeout(150)
            assert page.locator(".chat-thread").evaluate("n => n.scrollTop > 0")
            assert abs(page.evaluate("scrollY") - outer_scroll) < 2
            page.locator(".chat-composer textarea").fill("长消息草稿\n" * 20)
            assert page.locator(".chat-send").bounding_box()["y"] + page.locator(".chat-send").bounding_box()["height"] <= height
            assert page.locator(".chat-thread").bounding_box()["height"] >= 70
            if width <= 760:
                assert page.locator(".chat-composer textarea").evaluate("n => parseFloat(getComputedStyle(n).fontSize)") >= 16
                assert page.locator(".chat-composer textarea").bounding_box()["height"] <= min(160, height * .22) + 1
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(sync_playwright is None, reason="Browser layout test requires Playwright")
@pytest.mark.parametrize("width,height", [(1440, 1000), (390, 844)])
def test_short_user_message_bubble_uses_content_width(width, height):
    if not EDGE.exists():
        pytest.skip("Installed Microsoft Edge is needed for the isolated UI browser test")
    state = MockState()
    cid = "short-message"
    state.conversations[cid] = {"id": cid, "run_id": "test-run", "title": "短消息", "updated_at": "2026-11-10T10:00:00Z"}
    state.messages[cid] = [{"id": "question-short", "role": "user", "content": "嗯", "status": "completed", "blocks": []}]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(EDGE), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/research?run=test-run#journey-discussion", wait_until="domcontentloaded")
            page.wait_for_function("window.WorkbenchChat?.snapshot().messageCount === 1 && !window.WorkbenchChat.snapshot().loading", timeout=20000)
            bubble_width = page.locator(".chat-message-user .chat-markdown").bounding_box()["width"]
            thread_width = page.locator(".chat-thread").bounding_box()["width"]
            assert bubble_width < min(160, thread_width * .4)
            assert page.locator(".chat-message-user .chat-markdown").evaluate("n => getComputedStyle(n).cornerShape") == "superellipse(1.5)"
            assert page.locator(".chat-send").evaluate("n => getComputedStyle(n).cornerShape") == "superellipse(1.15)"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

