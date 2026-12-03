"""Manual official-platform login helper for dedicated workspace Edge profiles.

Examples:
  python scripts/collector_login.py --platform taobao --status
  python scripts/collector_login.py --platform bilibili --open --capture
  python scripts/collector_login.py --platform douyin --status --export
  python scripts/collector_login.py --platform taobao --open --restore-session --status

Never enters passwords, solves verification, or clicks login confirmation. Cookies
and storage state remain in .local; stdout contains booleans and local paths only.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {
    "taobao": {"port": 9252, "url": "https://login.taobao.com/", "domains": ("taobao.com", "tmall.com"),
               "login_hosts": ("login.taobao.com",), "marker_groups": (("unb", "cookie2"),)},
    "bilibili": {"port": 9253, "url": "https://passport.bilibili.com/login", "domains": ("bilibili.com",),
                 "login_hosts": ("passport.bilibili.com",), "marker_groups": (("SESSDATA", "DedeUserID"),)},
    "douyin": {"port": 9222, "url": "https://www.douyin.com/", "domains": ("douyin.com",),
               "login_hosts": ("www.douyin.com",), "marker_groups": (("sessionid", "sid_guard"), ("sessionid", "uid_tt"), ("sessionid_ss", "sid_guard"))},
    "jd": {"port": 9254, "url": "https://passport.jd.com/new/login.aspx", "domains": ("jd.com",),
           "login_hosts": ("passport.jd.com",), "marker_groups": (("thor", "TrackID"), ("thor", "pin"), ("thor", "unick"))},
    "xiaohongshu": {"port": 9255, "url": "https://www.xiaohongshu.com/explore", "domains": ("xiaohongshu.com",),
                    "login_hosts": ("www.xiaohongshu.com",), "marker_groups": (("web_session", "a1"),)},
    "weibo": {"port": 9256, "url": "https://weibo.com/", "domains": ("weibo.com", "weibo.cn"),
               "login_hosts": ("weibo.com", "www.weibo.com", "weibo.cn"), "marker_groups": (("SUB",),)},
}


def workspace_path(relative: str) -> Path:
    path = (ROOT / relative).resolve()
    if path == ROOT.resolve() or not path.is_relative_to(ROOT.resolve()):
        raise ValueError("path must stay inside the workspace")
    return path


def allowed_host(host: str | None, domains: tuple[str, ...]) -> bool:
    return bool(host) and any(host == domain or host.endswith("." + domain) for domain in domains)


def official_url(url: str, spec: dict) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and allowed_host(parsed.hostname, spec["domains"])


def platform_cookies(context, spec: dict) -> list[dict]:
    return [cookie for cookie in context.cookies() if allowed_host(str(cookie.get("domain", "")).lstrip("."), spec["domains"])]


def markers_present(cookies: list[dict], spec: dict) -> bool:
    names = {str(cookie.get("name")) for cookie in cookies if cookie.get("value")}
    return any(all(name in names for name in group) for group in spec["marker_groups"])


def official_pages(browser, spec: dict) -> list[tuple[object, object]]:
    return [(context, page) for context in browser.contexts for page in context.pages if official_url(page.url, spec)]


def _endpoint_ready(port: int) -> bool:
    import httpx
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/json/version", timeout=2)
        payload = response.json()
        return response.status_code == 200 and isinstance(payload, dict) and str(payload.get("webSocketDebuggerUrl", "")).startswith("ws://127.0.0.1:")
    except Exception:
        return False


def _flag_value(command_line: str, name: str) -> str | None:
    flag = re.escape(name)
    pattern = rf'"{flag}=([^\"]+)"|{flag}="([^\"]+)"|{flag}=([^\s\"]+)'
    match = re.search(pattern, command_line, re.IGNORECASE)
    return next((value for value in match.groups() if value is not None), None) if match else None


def _port_process(port: int) -> dict:
    """Read only the listening owner; command lines never reach stdout."""
    if os.name != "nt":
        raise RuntimeError("visible switching requires Windows process ownership verification")
    command = (
        "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        f"$owners=@(Get-NetTCPConnection -State Listen -LocalPort {int(port)} | Select-Object -ExpandProperty OwningProcess -Unique);"
        "if($owners.Count -ne 1){throw 'ambiguous endpoint owner'};"
        "$item=Get-CimInstance Win32_Process -Filter ('ProcessId = '+$owners[0]);"
        "$item | Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=15,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("could not verify dedicated endpoint owner")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise RuntimeError("invalid endpoint owner metadata")
    return value


def _verify_dedicated_owner(platform: str, port: int, process: dict) -> bool:
    command_line = str(process.get("CommandLine") or "")
    executable = str(process.get("ExecutablePath") or "")
    if Path(executable).name.lower() != "msedge.exe" or re.search(r'(?:^|\s)"?--type(?:=|\s)', command_line):
        raise RuntimeError("endpoint is not an Edge browser main process")
    profile = _flag_value(command_line, "--user-data-dir")
    expected = workspace_path(f".local/browser_profiles/{platform}")
    if not profile or Path(profile).resolve() != expected or _flag_value(command_line, "--remote-debugging-port") != str(port):
        raise RuntimeError("endpoint does not belong to this workspace platform profile")
    return bool(re.search(r'(?:^|\s)"?--headless(?:=|\s|"|$)', command_line))


def _open_edge(platform: str, port: int, spec: dict, visible: bool = False, target_url: str | None = None) -> bool:
    if _endpoint_ready(port):
        return False
    candidates = [Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
                  Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Microsoft/Edge/Application/msedge.exe"]
    edge = next((candidate for candidate in candidates if candidate.is_file()), None)
    if edge is None:
        raise FileNotFoundError("Microsoft Edge executable not found")
    profile = workspace_path(f".local/browser_profiles/{platform}")
    profile.mkdir(parents=True, exist_ok=True)
    target_url = target_url or spec["url"]
    if not official_url(target_url, spec):
        raise ValueError("visible restart URL must be an official platform URL")
    # The pinned JD adapter requires a persistent headful browser. Keep the
    # existing hidden default for every other platform.
    headful = visible or platform == "jd"
    command = [str(edge), *([] if headful else ["--headless=new"]), f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1",
               "--user-data-dir=" + str(profile), "--no-first-run", "--no-default-browser-check", "--window-size=1280,900", target_url]
    subprocess.Popen(command, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(30):
        if _endpoint_ready(port):
            return True
        time.sleep(0.3)
    raise TimeoutError("dedicated Edge did not expose its local endpoint")


def switch_visible(platform: str, port: int, spec: dict, playwright_factory) -> bool:
    if not _endpoint_ready(port):
        return _open_edge(platform, port, spec, visible=True)
    headless = _verify_dedicated_owner(platform, port, _port_process(port))
    if not headless:
        return False
    target_url = spec["url"]
    with playwright_factory() as playwright:
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        pages = official_pages(browser, spec)
        if pages:
            # Keep a pending security-confirmation URL only in memory. It is
            # neither printed, persisted in helper logs, nor acted on.
            _, page = next(iter(pages))
            target_url = page.url
        # Revalidate the listening owner just before closing this one browser.
        _verify_dedicated_owner(platform, port, _port_process(port))
        session = browser.new_browser_cdp_session()
        try:
            session.send("Browser.close")
        except Exception:
            # Browser.close commonly tears down the transport before its reply.
            # The endpoint disappearance below is the actual success check.
            pass
    for _ in range(40):
        if not _endpoint_ready(port):
            return _open_edge(platform, port, spec, visible=True, target_url=target_url)
        time.sleep(0.25)
    raise TimeoutError("dedicated browser did not close gracefully; no process was killed")


def _atomic_json(path: Path, payload: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


@contextmanager
def session_lock(timeout: float = 15.0):
    """Serialize export/config writes across helper processes, without dependencies."""
    path = workspace_path(".local/collector_sessions.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if path.stat().st_size == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + timeout
        acquired = False
        while not acquired:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("local session update is busy") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def export_session(context, cookies: list[dict], platform: str, port: int, spec: dict) -> dict:
    if not markers_present(cookies, spec):
        return {"exported": False, "auth_marker_present": False}
    with session_lock():
        return _export_session_locked(context, cookies, platform, port, spec)


def _restore_origin(value, spec: dict) -> str | None:
    """Accept only exact HTTPS origins within this platform's domain boundary."""
    if not isinstance(value, str):
        return None
    try:
        parsed = urlparse(value)
        if (not official_url(value, spec) or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.path not in ("", "/")
                or parsed.params or parsed.query or parsed.fragment):
            return None
        return "https://" + parsed.hostname
    except (TypeError, ValueError):
        return None


def _stored_platform_state(platform: str, spec: dict, now: float) -> tuple[list, list, dict]:
    """Load bounded local state without extending expiration or exposing values."""
    path = workspace_path(f".local/cookies/{platform}_storage_state.json")
    if not path.is_file():
        return [], [], {"restore_status": "state_unavailable"}
    with path.open("rb") as stream:
        content = stream.read(2 * 1024 * 1024 + 1)
    if len(content) > 2 * 1024 * 1024:
        raise ValueError("stored session exceeds size limit")
    state = json.loads(content.decode("utf-8-sig"))
    if (not isinstance(state, dict) or not isinstance(state.get("cookies"), list)
            or not isinstance(state.get("origins", []), list)
            or len(state["cookies"]) > 2000 or len(state.get("origins", [])) > 100):
        raise ValueError("invalid stored session shape")
    cookies, origins = [], []
    rejected, expired = 0, 0
    for item in state["cookies"]:
        if not isinstance(item, dict):
            rejected += 1
            continue
        domain = item.get("domain")
        host = domain[1:] if isinstance(domain, str) and domain.startswith(".") else domain
        if (not isinstance(host, str) or not allowed_host(host, spec["domains"])
                or host.startswith(".") or host != host.strip()
                or not isinstance(item.get("name"), str) or not 1 <= len(item["name"]) <= 4096
                or not isinstance(item.get("value"), str) or len(item["value"]) > 65536
                or not isinstance(item.get("path"), str) or not item["path"].startswith("/")):
            rejected += 1
            continue
        expiry = item.get("expires", -1)
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not math.isfinite(expiry) or expiry < -1:
            rejected += 1
            continue
        if expiry != -1 and expiry <= now:
            expired += 1
            continue
        if (any(key in item and not isinstance(item[key], bool) for key in ("secure", "httpOnly"))
                or ("sameSite" in item and item["sameSite"] not in {"Strict", "Lax", "None"})
                or ("partitionKey" in item and _restore_origin(item["partitionKey"], spec) is None)):
            rejected += 1
            continue
        # Retain expiration and cookie scope exactly; never flatten to name/value.
        cookies.append({key: item[key] for key in ("name", "value", "domain", "path", "expires", "secure", "httpOnly", "sameSite", "partitionKey") if key in item})
    for item in state.get("origins", []):
        if not isinstance(item, dict):
            rejected += 1
            continue
        origin = _restore_origin(item.get("origin"), spec)
        entries = item.get("localStorage", [])
        if origin is None or not isinstance(entries, list) or len(entries) > 2000:
            rejected += 1
            continue
        valid = [dict(name=entry["name"], value=entry["value"]) for entry in entries
                 if isinstance(entry, dict) and isinstance(entry.get("name"), str)
                 and isinstance(entry.get("value"), str) and len(entry["name"]) <= 4096
                 and len(entry["value"]) <= 65536]
        rejected += len(entries) - len(valid)
        if valid:
            origins.append({"origin": origin, "localStorage": valid})
    return cookies, origins, {"restore_status": "validated", "restore_expired_cookie_count": expired,
                              "restore_rejected_entry_count": rejected}


def restore_session(browser, platform: str, spec: dict, now: float | None = None) -> dict:
    """Restore only an explicitly requested saved session into one existing context.

    Call while this platform is idle. No new browser context is created and no
    authenticated context is overwritten. Counts/booleans are the only output;
    marker presence after restoration is not server-side authentication proof.
    """
    result = {"session_restored": False, "restore_cookie_count": 0, "restore_origin_count": 0,
              "restore_status": "no_unique_official_context", "server_auth_verified": False}
    contexts = []
    for context, _page in official_pages(browser, spec):
        if not any(existing is context for existing in contexts):
            contexts.append(context)
    if len(contexts) != 1:
        return result
    context = contexts[0]
    if markers_present(platform_cookies(context, spec), spec):
        result.update(restore_status="skipped_existing_authenticated_context", auth_marker_present=True)
        return result
    try:
        with session_lock():
            cookies, origins, validation = _stored_platform_state(platform, spec, time.time() if now is None else now)
            result.update(validation)
            if not cookies and not origins:
                if result["restore_status"] == "validated":
                    result["restore_status"] = "no_usable_saved_state"
                return result
            if cookies:
                context.add_cookies(cookies)
                result.update(session_restored=True, restore_cookie_count=len(cookies))
            origin_failures = 0
            for origin in origins:
                page = None
                try:
                    page = context.new_page()
                    page.goto(origin["origin"], wait_until="domcontentloaded", timeout=15000)
                    restored = page.evaluate("""({origin, entries}) => {
                        if (window.location.origin !== origin) return false;
                        for (const entry of entries) localStorage.setItem(entry.name, entry.value);
                        return true;
                    }""", {"origin": origin["origin"], "entries": origin["localStorage"]})
                    if restored is True:
                        result["restore_origin_count"] += 1
                        result["session_restored"] = True
                    else:
                        origin_failures += 1
                except Exception:
                    origin_failures += 1
                finally:
                    if page is not None:
                        try:
                            page.close(run_before_unload=False)
                        except Exception:
                            pass
            result.update(restore_status=("partially_restored" if origin_failures else "restored") if result["session_restored"] else "restore_failed",
                          restore_origin_failure_count=origin_failures,
                          auth_marker_present=markers_present(platform_cookies(context, spec), spec))
    except Exception as error:
        result.update(restore_status="restore_failed", restore_error_type=type(error).__name__)
    return result


def _export_session_locked(context, cookies: list[dict], platform: str, port: int, spec: dict) -> dict:
    storage = context.storage_state()
    storage = {"cookies": cookies, "origins": [origin for origin in storage.get("origins", []) if official_url(origin.get("origin", ""), spec)]}
    cookies_path = workspace_path(f".local/cookies/{platform}.json")
    storage_path = workspace_path(f".local/cookies/{platform}_storage_state.json")
    # The pinned cn-scraper CookieFileManager accepts a name->value object;
    # Playwright's full cookie array belongs in storage_state, kept separately.
    _atomic_json(cookies_path, {str(cookie["name"]): str(cookie["value"]) for cookie in cookies if cookie.get("name") and cookie.get("value") is not None})
    _atomic_json(storage_path, storage)
    config_path = workspace_path(".local/collector_sessions.json")
    config = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.is_file() else {"version": 1, "platforms": {}}
    platforms = config.setdefault("platforms", {})
    settings = platforms.setdefault(platform, {})
    settings.update(browser_ready=True, port=port, cookies_path=cookies_path.relative_to(ROOT).as_posix(),
                    storage_state_path=storage_path.relative_to(ROOT).as_posix(), profile_dir=f".local/browser_profiles/{platform}")
    _atomic_json(config_path, config)
    return {"exported": True, "auth_marker_present": True, "cookies_file": cookies_path.relative_to(ROOT).as_posix(),
            "storage_state_file": storage_path.relative_to(ROOT).as_posix()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=tuple(PLATFORMS), required=True)
    parser.add_argument("--port", type=int, help="dedicated local CDP port; defaults depend on platform")
    parser.add_argument("--open", action="store_true", help="start this workspace platform Edge profile (JD visible as required by its adapter; other platforms hidden)")
    parser.add_argument("--visible", action="store_true", help="safely switch this verified workspace Edge profile to a visible window")
    parser.add_argument("--capture", action="store_true", help="capture only an unauthenticated official login page")
    parser.add_argument("--status", action="store_true", help="report authentication-marker presence without identities")
    parser.add_argument("--export", action="store_true", help="save platform-only local session after authentication markers exist")
    parser.add_argument("--restore-session", action="store_true", help="explicitly restore saved nonexpired platform state into one idle official context; do not overwrite an authenticated context")
    args = parser.parse_args()
    spec = PLATFORMS[args.platform]
    port = args.port or spec["port"]
    if not 1024 <= port <= 65535:
        raise ValueError("invalid local port")
    runtime = workspace_path("third_party/runtime")
    if runtime.is_dir():
        sys.path.insert(0, str(runtime))
    from playwright.sync_api import sync_playwright
    started = switch_visible(args.platform, port, spec, sync_playwright) if args.visible else _open_edge(args.platform, port, spec) if args.open else False
    result = {"platform": args.platform, "port": port, "browser_started": started, "auth_marker_present": False}
    if not _endpoint_ready(port):
        print(json.dumps({**result, "browser_ready": False, "exported": False}, ensure_ascii=False))
        return 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        pages = official_pages(browser, spec)
        if args.restore_session:
            result.update(restore_session(browser, args.platform, spec))
            pages = official_pages(browser, spec)
        if not pages and args.open and not args.restore_session:
            # A browser may create an extension welcome page first. Never select
            # pages[0], and never navigate unrelated returned pages.
            context = browser.new_context()
            page = context.new_page()
            page.goto(spec["url"], wait_until="domcontentloaded", timeout=30000)
            pages = official_pages(browser, spec)
        if not pages:
            print(json.dumps({**result, "browser_ready": True, "official_page_present": False, "exported": False}, ensure_ascii=False))
            return 0
        # Prefer the context with markers; otherwise prefer its official login URL.
        authenticated = [(context, page, platform_cookies(context, spec)) for context, page in pages if markers_present(platform_cookies(context, spec), spec)]
        if authenticated:
            context, page, cookies = authenticated[0]
        else:
            login_pages = [(context, page) for context, page in pages if urlparse(page.url).hostname in spec["login_hosts"]]
            context, page = next(iter(login_pages or pages))
            cookies = platform_cookies(context, spec)
        present = markers_present(cookies, spec)
        result.update(browser_ready=True, official_page_present=True, auth_marker_present=present)
        if args.export:
            result.update(export_session(context, cookies, args.platform, port, spec))
        if args.capture:
            if present:
                result["capture_skipped_authenticated"] = True
            elif urlparse(page.url).hostname in spec["login_hosts"]:
                page.wait_for_timeout(1200)
                # Authentication may complete while a QR scan is in progress.
                if markers_present(platform_cookies(context, spec), spec):
                    result.update(auth_marker_present=True, capture_skipped_authenticated=True)
                elif official_url(page.url, spec) and urlparse(page.url).hostname in spec["login_hosts"]:
                    screenshot = workspace_path(f".local/{args.platform}_login.png")
                    screenshot.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(screenshot), full_page=False)
                    result["capture_file"] = screenshot.relative_to(ROOT).as_posix()
            else:
                result["capture_skipped_not_login_page"] = True
        # Do not browser.close(): this is the dedicated persistent manual-login
        # session, and the human may still be scanning its QR code.
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Raw browser errors can contain cookies/URLs. Never print their values.
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}, ensure_ascii=False))
        raise SystemExit(1)
