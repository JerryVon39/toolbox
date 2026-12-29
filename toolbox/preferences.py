"""Keep workbench preferences with the user data rather than a loopback port."""

import json
import os
import re
import tempfile
import threading
from uuid import uuid4

from . import config

_lock = threading.Lock()
_tool_key = re.compile(r"params\.[a-z][a-z0-9-]{0,39}")
_draft_keys = {"params.qrcode", "params.markdown"}


class DraftConflict(Exception):
    """A different window updated or cleared the saved draft."""


def read():
    path = config.DATA_DIR / "preferences.json"
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def valid(key, value):
    if key in _draft_keys:
        # Legacy clients wrote every keystroke as a parameter. Require explicit
        # consent on new writes. An empty object clears a previous draft.
        return isinstance(value, dict) and (not value or (
            set(value) == {"remember_text", "text"} and value["remember_text"] == "1"
            and isinstance(value["text"], str)
        ))
    if key == "theme":
        return value in ("light", "dark")
    if key == "favorites":
        return (
            isinstance(value, list) and len(value) <= 64
            and all(isinstance(item, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", item) for item in value)
            and len(set(value)) == len(value)
        )
    return bool(_tool_key.fullmatch(key)) and isinstance(value, dict) and len(value) <= 32 and all(
        isinstance(name, str) and len(name) <= 64 and isinstance(item, str)
        for name, item in value.items()
    )


def save(key, value, *, only_if_missing=False, revision=None):
    path = config.DATA_DIR / "preferences.json"
    with _lock:
        values = read()
        if only_if_missing and key in values:
            return
        if key not in values and len(values) >= 64:
            raise ValueError("Too many preference entries")
        if key in _draft_keys:
            old = values.get(key)
            if revision != (old.get("revision") if isinstance(old, dict) else None):
                raise DraftConflict()
            if value:
                value = dict(value, revision=uuid4().hex)
        values[key] = value
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as stream:
                temp_path = stream.name
                json.dump(values, stream, ensure_ascii=True)
            os.replace(temp_path, path)
            temp_path = None
            if key in _draft_keys:
                return value.get("revision")
        finally:
            if temp_path is not None:
                os.unlink(temp_path)
