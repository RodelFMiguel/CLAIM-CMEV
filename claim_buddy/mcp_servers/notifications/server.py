"""Notifications MCP server: the outbox for every message Claim Buddy sends.

    .venv/bin/python -m mcp_servers.notifications.server        # http://127.0.0.1:8204/mcp

Nothing is delivered by SMS or e-mail in this demo: messages are stored, and the demo desk (ui/)
shows each recipient their inbox. Settings: CLAIM_BUDDY_NOTIFY_DB (default data/notifications.db),
NOTIFY_MCP_HOST / _PORT.
"""

from __future__ import annotations

import os
import re
from functools import cache
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from ..common import APPEND, READ_ONLY, InputError, answer, connect, db_path, now_iso, require

RECIPIENT = re.compile(r"^(policyholder:PH-\d{3}|workshop:WS-\d{2}|claims_handler|claims_operations|finance_officer)$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  message_id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL, recipient TEXT NOT NULL,
  kind TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL, sender TEXT NOT NULL, sent_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_claim ON messages (claim_id);
CREATE INDEX IF NOT EXISTS messages_recipient ON messages (recipient);
"""


class Outbox:
    def __init__(self, path: Path) -> None:
        self.conn = connect(path)
        self.conn.executescript(SCHEMA)

    def send(self, claim_id: str, recipient: str, kind: str, text: str, source: str, sender: str) -> dict[str, Any]:
        if not RECIPIENT.match(recipient or ""):
            raise InputError("recipient must be policyholder:PH-nnn, workshop:WS-nn, claims_handler, "
                             "claims_operations or finance_officer")
        args = (require(claim_id, "claim_id", 60), recipient, require(kind, "kind", 40),
                require(text, "text", 4000), require(source, "source", 120), require(sender, "sender", 40), now_iso())
        cur = self.conn.execute("INSERT INTO messages (claim_id, recipient, kind, text, source, sender, sent_at) "
                                "VALUES (?,?,?,?,?,?,?)", args)
        return {"message_id": cur.lastrowid, "status": "stored", "sent_at": args[-1]}

    def list(self, claim_id: str | None, recipient: str | None) -> dict[str, Any]:
        if not claim_id and not recipient:
            raise InputError("give claim_id or recipient")
        sql, params = "SELECT * FROM messages WHERE 1=1", []
        if claim_id:
            sql, params = sql + " AND claim_id = ?", [*params, claim_id]
        if recipient:
            sql, params = sql + " AND recipient = ?", [*params, recipient]
        return {"messages": [dict(r) for r in self.conn.execute(sql + " ORDER BY message_id", params)]}


@cache
def outbox() -> Outbox:
    return Outbox(db_path("CLAIM_BUDDY_NOTIFY_DB", "notifications.db"))


mcp = FastMCP("Claim Buddy notifications")


@mcp.tool(annotations=APPEND)
def send_message(claim_id: str, recipient: str, kind: str, text: str, source: str = "template",
                 sender: str = "claim_agent") -> str:
    """Send a message to a policyholder, a workshop or an internal team, and keep it on the claim."""
    return answer(lambda: outbox().send(claim_id, recipient, kind, text, source, sender))


@mcp.tool(annotations=READ_ONLY)
def list_messages(claim_id: str = "", recipient: str = "") -> str:
    """Messages on a claim, or a recipient's inbox, oldest first."""
    return answer(lambda: outbox().list(claim_id or None, recipient or None))


if __name__ == "__main__":
    mcp.run(transport="http", host=os.getenv("NOTIFY_MCP_HOST", "127.0.0.1"),
            port=int(os.getenv("NOTIFY_MCP_PORT", "8204")))
