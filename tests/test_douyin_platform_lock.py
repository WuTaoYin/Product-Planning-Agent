"""Offline ownership checks for platform jobs."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from mvp.pipeline import platform_lock

def test_unknown_lock_never_stolen_or_released(tmp_path):
    lock = tmp_path / "douyin.json"
    lock.write_text("malformed unknown lock", encoding="utf-8")
    with pytest.raises(platform_lock.PlatformBusy):
        platform_lock.claim_douyin("new-job", tmp_path, path=lock)
    platform_lock.release_douyin("new-job", tmp_path, path=lock)
    assert lock.read_text(encoding="utf-8") == "malformed unknown lock"


def test_release_requires_matching_job_and_root(tmp_path):
    lock = tmp_path / "douyin.json"
    platform_lock.claim_douyin("job", tmp_path / "one", path=lock)
    platform_lock.release_douyin("other", tmp_path / "one", path=lock)
    platform_lock.release_douyin("job", tmp_path / "two", path=lock)
    assert lock.exists()
    platform_lock.release_douyin("job", tmp_path / "one", path=lock)
    assert not lock.exists()
