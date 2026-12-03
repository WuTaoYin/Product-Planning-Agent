"""Private, bounded JSON credential storage for local provider adapters."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile


def read_private_json(path: Path) -> dict:
    limit = 64 * 1024
    try:
        with path.open("rb") as stream:
            content = stream.read(limit + 1)
    except FileNotFoundError:
        return {}
    except OSError:
        raise RuntimeError("无法读取本地供应商配置。") from None
    try:
        if len(content) > limit:
            raise ValueError
        value = json.loads(content.decode("utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, UnicodeError):
        raise ValueError("本地供应商配置格式无效，原文件未覆盖。") from None


def write_private_json(path: Path, data: dict) -> None:
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except (OSError, ValueError, TypeError):
        raise RuntimeError("无法保存本地供应商配置。") from None
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass


def validate_secret(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError("请填写有效的 API 密钥。")
    if any(not 33 <= ord(character) <= 126 for character in value):
        raise ValueError("API 密钥须为没有空白的 ASCII 字符。")
    return value
