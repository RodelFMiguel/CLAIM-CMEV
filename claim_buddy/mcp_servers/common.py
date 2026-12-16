"""Shared plumbing for Claim Buddy's lightweight MCP servers: database paths, SQLite, JSON answers."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

BUDDY_ROOT = Path(__file__).resolve().parents[1]
SGT = timezone(timedelta(hours=8))
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
# Writes that only add records. Repeating one with the same key returns the first result.
APPEND = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


class InputError(ValueError):
    """The caller sent something the server will not act on; reported as a tool error."""


def db_path(env_var: str, default_name: str) -> Path:
    value = os.getenv(env_var)
    path = Path(value).expanduser() if value else BUDDY_ROOT / "data" / default_name
    return path if path.is_absolute() else BUDDY_ROOT / path


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def now_iso() -> str:
    return datetime.now(SGT).replace(microsecond=0).isoformat()


def answer(query: Callable[[], Any]) -> str:
    try:
        return json.dumps(query(), ensure_ascii=False)
    except InputError as exc:
        raise ToolError(str(exc)) from exc


def require(value: str, name: str, max_len: int = 200) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{name} is required")
    if len(value) > max_len:
        raise InputError(f"{name} is longer than {max_len} characters")
    return value.strip()
