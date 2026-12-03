"""Filesystem locations shared by source and frozen preview builds."""
from __future__ import annotations

import os
from pathlib import Path
import sys


def resource_root() -> Path:
    configured = os.environ.get("MVP_APP_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return Path(__file__).resolve().parents[2]


def user_data_root() -> Path:
    configured = os.environ.get("MVP_USER_DATA_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return (Path(local_app_data) / "AI商品企划智能体-preview").resolve()
    return resource_root()
