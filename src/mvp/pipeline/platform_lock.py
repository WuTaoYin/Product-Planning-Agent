"""Exclusive workspace ownership of the prepared Douyin browser.

An existing lock is always busy, including an unreadable or dead-owner lock.
Only the matching invocation may release it; recovery requires inspection.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path


DOUYIN_LOCK_PATH = Path(__file__).resolve().parents[3] / "data/platform_locks/douyin_visible_9222.json"


class PlatformBusy(ValueError):
    def __init__(self):
        super().__init__("douyin_platform_busy: 抖音浏览器已有任务占用或执行结果待核实，请等待原任务结束并核查后再采集。")


def claim_douyin(job_id, data_root, *, path=None, owner=None):
    lock_path = Path(path or DOUYIN_LOCK_PATH).resolve()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if owner is None:
        from mvp.pipeline.store import _process_info
        owner = {"pid": os.getpid(), "process_start_token": _process_info(os.getpid()).get("start_token")}
    try:
        with lock_path.open("x", encoding="utf-8") as stream:
            json.dump({"job_id": job_id, "data_root": str(Path(data_root).resolve()), "owner": owner}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise PlatformBusy() from None


def release_douyin(job_id, data_root, *, path=None):
    lock_path = Path(path or DOUYIN_LOCK_PATH).resolve()
    try:
        value = json.loads(lock_path.read_text(encoding="utf-8"))
        if isinstance(value, dict) and value.get("job_id") == job_id and value.get("data_root") == str(Path(data_root).resolve()):
            lock_path.unlink()
    except (OSError, ValueError):
        pass


@contextmanager
def douyin_lock(job_id, data_root, *, path=None, owner=None):
    claim_douyin(job_id, data_root, path=path, owner=owner)
    try:
        yield
    finally:
        release_douyin(job_id, data_root, path=path)
