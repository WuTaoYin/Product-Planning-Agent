"""Local structural diagnostics; never persist page HTML, cookies or account data."""
import os
import re
from pathlib import Path

from .store import write_json, utcnow


def record(platform, identifier, result):
    if not re.fullmatch(r"[a-z]+", platform) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(identifier)):
        return
    root = Path(__file__).resolve().parents[3]
    data = Path(os.environ.get("MVP_DATA_DIR", str(root / "mvp_data"))).resolve()
    if not data.is_relative_to(root):
        return
    allowed = ("status", "reason", "error_type", "stop_reason", "review_control_clicks", "diagnostics", "collected_unique_count")
    try:
        write_json(data / "collector_diagnostics" / f"{platform}-{identifier}.json",
                   {"platform": platform, "item_id": str(identifier), "observed_at": utcnow(),
                    **{key: result[key] for key in allowed if key in result}})
    except OSError:
        pass  # Diagnostic storage must not destroy a successfully read batch.


def product_panel_snapshot(page, platform):
    """One developer diagnostic per platform, cropped below the account header."""
    root = Path(__file__).resolve().parents[3]
    data = Path(os.environ.get("MVP_DATA_DIR", str(root / "mvp_data"))).resolve()
    if platform not in {"taobao", "tmall"} or not data.is_relative_to(root):
        return None
    path = data / "collector_diagnostics" / (platform + "-product-panel.png")
    try:
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            size = page.evaluate("()=>({width:innerWidth,height:innerHeight})")
            if size["height"] <= 240:
                return None
            page.screenshot(path=str(path), clip={"x": 0, "y": 200, "width": size["width"], "height": size["height"] - 200})
        return str(path)
    except Exception:
        return None
