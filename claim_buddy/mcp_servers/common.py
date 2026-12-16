"""Shared plumbing for Claim Buddy's lightweight MCP servers: database paths, SQLite, JSON answers."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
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


class ThreadConnection:
    """One SQLite connection per thread. FastMCP runs sync tools on worker threads, and concurrent calls on a
    single shared connection fail with 'database is locked' or 'API misuse'."""

    def __init__(self, path: Path) -> None:
        self._path, self._local = path, threading.local()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._path, isolation_level=None, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn(), name)


_SETUP_LOCK = threading.RLock()


def cache(factory: Callable[[], Any]) -> Callable[[], Any]:
    """Thread-safe replacement for functools.cache on a server's store() factory. Two concurrent first tool calls
    would otherwise each create and seed the database at once, and one fails with 'database is locked'."""
    made: list[Any] = []

    def wrapper() -> Any:
        if not made:
            with _SETUP_LOCK:
                if not made:
                    made.append(factory())
        return made[0]

    return wrapper


def connect(path: Path) -> ThreadConnection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = ThreadConnection(path)
    conn.execute("PRAGMA journal_mode=WAL")   # persistent in the file; never set per thread, it ignores the busy timeout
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
