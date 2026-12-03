"""Prepare and review one Douyin parent from normal visible UI in an isolated worker.

No signed API, hidden app state, media download, or automatic challenge handling.
The worker returns source evidence even when content/review cannot be completed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def now():
    return datetime.now(timezone.utc).isoformat()


def parse_url(url):
    if not isinstance(url, str):
        raise ValueError("official_video_url_required")
    parts = urlsplit(url)
    match = re.fullmatch(r"/video/([0-9]{10,24})/?", parts.path)
    if (parts.scheme != "https" or parts.hostname not in {"douyin.com", "www.douyin.com"}
            or parts.username or parts.password or parts.port is not None or not match):
        raise ValueError("official_video_url_required")
    return "https://www.douyin.com/video/" + match[1], match[1]


def _caption_from_page(page, video_id, deadline):
    """Read only the bound work's visible publication element, never its title."""
    from mvp.pipeline import douyin_native
    started = time.monotonic()
    selector = '[data-e2e="video-desc"]'
    result = {"status": "missing_content", "text": "",
        "source_url": "https://www.douyin.com/video/" + video_id, "source_selector": selector,
        "diagnostics": {"observations": 0, "candidate_count": 0, "visible_count": 0,
            "nonempty_count": 0, "candidate_scan_limit": 10, "publication_text_complete": "unknown"}}
    diagnostics = result["diagnostics"]
    try:
        while time.monotonic() < deadline:
            parsed = urlsplit(page.url)
            bound = (parsed.scheme == "https" and parsed.hostname in {"douyin.com", "www.douyin.com"}
                and not parsed.username and not parsed.password and parsed.port in {None, 443}
                and parsed.path.rstrip("/") == "/video/" + video_id)
            diagnostics["video_url_matches"] = bound
            if not bound:
                return {**result, "status": "unexpected_navigation", "reason": "caption_video_url_mismatch"}
            if douyin_native._blocked(page):
                return {**result, "status": "action_required", "reason": "official_page_login_or_verification"}
            nodes = page.locator(selector)
            candidate_count = nodes.count()
            diagnostics.update(observations=diagnostics["observations"] + 1,
                candidate_count=min(candidate_count, 1000000), visible_count=0, nonempty_count=0)
            for index in range(min(candidate_count, 10)):
                node = nodes.nth(index)
                if not node.is_visible():
                    continue
                diagnostics["visible_count"] += 1
                if time.monotonic() >= deadline:
                    return {**result, "status": "timeout", "reason": "caption_time_budget_exhausted"}
                text = node.inner_text(timeout=max(1, int((deadline-time.monotonic())*1000)))
                if text.strip():
                    diagnostics["nonempty_count"] += 1
                    return {**result, "status": "available", "text": text,
                        "content_basis": "visible_publication_caption"}
            remaining = deadline-time.monotonic()
            if remaining > 0:
                page.wait_for_timeout(min(200, max(1, int(remaining*1000))))
        return {**result, "reason": "caption_candidates_unavailable_before_deadline"}
    finally:
        diagnostics["elapsed_seconds"] = round(time.monotonic()-started, 3)


def _retain_verification(page, result):
    if result.get("status") != "action_required":
        return False
    result["verification_page_retained"] = True
    try:
        page.bring_to_front()
    except Exception:
        pass
    return True


def _caption_policy_native_status(video_id):
    """Keep the evidence schema explicit without reading the native summary UI."""
    return {
        "summary": "", "summary_origin": "unavailable", "content_basis": "metadata_only",
        "native_summary_status": "not_requested_caption_policy",
        "summary_source_url": f"https://www.douyin.com/video/{video_id}",
    }


def read_parent_content(video_id, port, timeout_seconds):
    """Read the bound work's visible publication text within one time budget."""
    from playwright.sync_api import sync_playwright
    from mvp.pipeline import douyin_native
    started = time.monotonic()
    deadline = started + timeout_seconds
    result = {"native_summary": _caption_policy_native_status(video_id),
        "caption": {"status": "missing_content", "text": "",
        "source_url": f"https://www.douyin.com/video/{video_id}"}, "ui_diagnostics": {
        "time_budget_seconds": timeout_seconds, "navigation_count": 0, "same_page_for_content_stages": True}}
    diagnostics = result["ui_diagnostics"]
    stage = "connect_browser"
    try:
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f"http://127.0.0.1:{port}",
                timeout=max(1, int((deadline-time.monotonic())*1000)))
            contexts = [context for context in browser.contexts if any(
                urlsplit(tab.url).hostname in {"douyin.com", "www.douyin.com"} for tab in context.pages)]
            if len(contexts) != 1:
                result["caption"].update(status="action_required", reason="prepared_platform_browser_required")
                return result
            page = douyin_native._existing_video_page(contexts[0], video_id)
            owns_page = page is None
            diagnostics["existing_page_reused"] = not owns_page
            if owns_page:
                page = contexts[0].new_page()
            retain_page = False
            try:
                if owns_page:
                    stage = "navigate_video"
                    diagnostics["navigation_count"] = 1
                    page.goto(result["caption"]["source_url"], wait_until="domcontentloaded",
                        timeout=max(1, int((deadline-time.monotonic())*1000)))
                stage = "publication_caption"
                if time.monotonic() >= deadline:
                    result["caption"] = {"status": "timeout", "text": "", "reason": "caption_time_budget_exhausted"}
                    return result
                caption = _caption_from_page(page, video_id, deadline)
                result["caption"] = caption
                retain_page = _retain_verification(page, caption)
                return result
            finally:
                if owns_page and not retain_page:
                    page.close(run_before_unload=False)
    except Exception as error:
        status = "timeout" if "timeout" in type(error).__name__.lower() else "failed"
        diagnostics.update(error_type=type(error).__name__, error_stage=stage)
        if stage == "publication_caption":
            result["caption"] = {"status": status, "text": "", "error_type": type(error).__name__}
        else:
            result["caption"] = {"status": status, "text": "", "error_type": type(error).__name__}
        return result
    finally:
        diagnostics["elapsed_seconds"] = round(time.monotonic()-started, 3)


def read_caption(video_id, port, timeout_seconds):
    """Read a visible official publication caption, never hidden application data."""
    from playwright.sync_api import sync_playwright
    from mvp.pipeline import douyin_native
    deadline = time.monotonic() + timeout_seconds
    result = {"status": "missing_content", "text": "", "source_url": "https://www.douyin.com/video/" + video_id}
    try:
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=max(1, int(timeout_seconds * 1000)))
            contexts = [context for context in browser.contexts if any(
                urlsplit(tab.url).hostname in {"douyin.com", "www.douyin.com"} for tab in context.pages)]
            if len(contexts) != 1:
                return {**result, "status": "action_required", "reason": "prepared_platform_browser_required"}
            page = douyin_native._existing_video_page(contexts[0], video_id)
            owns_page = page is None
            if owns_page:
                page = contexts[0].new_page()
            verification_page = False
            try:
                if owns_page:
                    page.goto(result["source_url"], wait_until="domcontentloaded", timeout=max(1, int((deadline-time.monotonic())*1000)))
                result = _caption_from_page(page, video_id, deadline)
                verification_page = _retain_verification(page, result)
                return result
            finally:
                if owns_page and not verification_page:
                    page.close(run_before_unload=False)
    except Exception as error:
        return {**result, "status": "failed", "error_type": type(error).__name__}
    return result


def default_scope():
    from mvp.pipeline.scope import confirmed
    return confirmed("消费品",
        "研究消费品的使用、购买、体验和设计反馈。", "不限地域", ["未讨论任何商品或体验的内容"])


def prepare(url, scope=None, timeout_seconds=30, *, native_reader=None, caption_reader=None, reviewer=None, session_options=None, evidence_sink=None, content_reader=None):
    from mvp.pipeline import collectors, douyin_native
    from mvp.pipeline.video_policy import apply_video_content_policy
    canonical, video_id = parse_url(url)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 90:
        raise ValueError("timeout_seconds_must_be_1_to_90")
    scope = scope or default_scope()
    if not isinstance(scope, dict) or scope.get("status") != "confirmed" or not scope.get("category"):
        raise ValueError("confirmed_research_scope_required")
    evidence = {"source_url": canonical, "video_id": video_id, "started_at": now(), "scope": scope}
    options = session_options if session_options is not None else collectors._session_options("douyin")
    if not options.get("browser_ready"):
        return {"status": "action_required", "reason": "prepared_platform_browser_required", "evidence": evidence, "parent": None}
    content = (content_reader or read_parent_content)(video_id, options["port"], timeout_seconds) if content_reader is not None or caption_reader is None else None
    if content is not None:
        evidence["ui_diagnostics"] = content.get("ui_diagnostics", {})
        caption = content.get("caption", {"status": "missing_content", "text": ""})
    else:
        caption = caption_reader(video_id, options["port"], min(timeout_seconds, 20))
    evidence["native_summary"] = _caption_policy_native_status(video_id)
    evidence["caption"] = caption
    evidence["content_policy"] = "visible_publication_caption_only"
    if evidence_sink:
        evidence_sink({"status": "preparing", "evidence": evidence, "parent": None})
    caption_status = caption.get("status") if isinstance(caption, dict) else "missing_content"
    if caption_status != "available" or not isinstance(caption.get("text"), str) or not caption["text"].strip():
        status = caption_status if caption_status in {"action_required", "failed", "timeout", "unexpected_navigation"} else "missing_content"
        return {"status": status, "reason": "parent_caption_" + status, "evidence": evidence, "parent": None}
    raw = {"id": video_id, "platform": "douyin", "source_url": canonical, "url": canonical,
           "title": "", "is_video": True, "desc": caption["text"],
           **_caption_policy_native_status(video_id)}
    raw = apply_video_content_policy(raw, "douyin", "caption")
    source = {"source_id": "douyin-parent-ui-" + video_id, "platform": "douyin",
              "collected_at": now(), "historical": False, "synthetic": False}
    parent = collectors._normalize(raw, "video", scope["category"], {"scope": scope}, source, 1)
    parent["source_url"] = canonical
    parent["url"] = canonical
    try:
        (reviewer or collectors._screen_videos)([parent], scope["category"], None, True, research_scope=scope)
    except Exception as error:
        evidence["review_error_type"] = type(error).__name__
        return {"status": "review_failed", "reason": "parent_review_failed", "evidence": evidence, "parent": None}
    evidence["reviewed_parent"] = parent
    evidence["finished_at"] = now()
    if not collectors._content_gate_passed(parent, "caption"):
        status = "irrelevant" if parent.get("relevance") == "irrelevant" else "review_failed"
        return {"status": status, "reason": "parent_" + status, "evidence": evidence, "parent": None}
    return {"status": "ready", "reason": None, "parent": parent, "evidence": evidence}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", required=True)
    parser.parse_args(argv)
    try:
        request = json.load(sys.stdin)
        def audit(value):
            if not request.get("audit_path"):
                return
            path = Path(request["audit_path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
            try:
                with temporary.open("x", encoding="utf-8") as stream:
                    json.dump(value, stream, ensure_ascii=False, allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        result = prepare(request["url"], request.get("scope"), request.get("timeout_seconds", 30), evidence_sink=audit)
    except Exception as error:
        result = {"status": "failed", "reason": "parent_prepare_failed", "error_type": type(error).__name__, "parent": None}
    print(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
