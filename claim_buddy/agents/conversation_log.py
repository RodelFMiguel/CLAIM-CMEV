"""In-memory log of the messages this process exchanged with other agents (A2A) and tool servers (MCP).

For the demo front ends only: each process records what it sent and received, and its page shows that.
Nothing reads it back into a decision, and it is lost on restart. Polling reads (get_claim, list_payables,
list_messages and the like) are left out so the log shows the conversation, not page refreshes.
"""

from __future__ import annotations

import json
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any

SGT = timezone(timedelta(hours=8))
QUIET = {"get_claim", "list_payables", "list_messages"}   # the desk reads these on every page load
SUMMARY_KEYS = ("action", "decision", "status", "kind", "recipient", "workshop_id", "invoice_id", "payment_id",
                "repair_amount", "amount_payable", "excess_total", "risk_points", "reasons")

AGENT = "Claim Agent"
_actor: ContextVar[str | None] = ContextVar("actor", default=None)
_claim: ContextVar[str | None] = ContextVar("claim", default=None)
_entries: deque[dict[str, Any]] = deque(maxlen=500)


def set_agent(name: str) -> None:
    global AGENT
    AGENT = name


def me() -> str:
    """Who this process is speaking as: the agent, or a person acting through the desk."""
    return _actor.get() or AGENT


@contextmanager
def acting(name: str):
    token = _actor.set(name)
    try:
        yield
    finally:
        _actor.reset(token)


@contextmanager
def for_claim(claim_id: str | None):
    """Tag every message inside the block with this claim, for tool calls whose arguments do not name it."""
    token = _claim.set(claim_id)
    try:
        yield
    finally:
        _claim.reset(token)


def claim_of(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("claim_id",):
        if payload.get(key):
            return str(payload[key])
    for nested in ("payable", "case", "report", "verdict"):
        found = claim_of(payload.get(nested))
        if found:
            return found
    return None


def summarise(payload: Any, limit: int = 220) -> str:
    if isinstance(payload, dict):
        parts = []
        for key in SUMMARY_KEYS:
            value = payload.get(key)
            if value in (None, "", []):
                continue
            if isinstance(value, list):
                value = "; ".join(str(v) for v in value[:3])
            parts.append(f"{key}: {value}")
        if parts:
            text = " · ".join(parts)
            return text if len(text) <= limit else text[:limit] + " …"
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + " …"


def record(*, sender: str, receiver: str, channel: str, kind: str, subject: str, payload: Any,
           claim_id: str | None = None) -> None:
    """kind is request, reply or error; subject is the tool name or A2A action."""
    if subject in QUIET:
        return
    _entries.append({
        "at": datetime.now(SGT).strftime("%H:%M:%S"), "claim_id": claim_id or claim_of(payload) or _claim.get(),
        "sender": sender, "receiver": receiver, "channel": channel, "kind": kind, "subject": subject,
        "summary": summarise(payload),
        "detail": json.dumps(payload, ensure_ascii=False, indent=1, default=str)[:6000]})


def entries(claim_id: str | None = None) -> list[dict[str, Any]]:
    rows = list(_entries)
    return [e for e in rows if e["claim_id"] == claim_id] if claim_id else rows
