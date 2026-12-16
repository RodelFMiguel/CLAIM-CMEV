"""Invoice MCP server: stores invoices that workshops and policyholders submit, and flags duplicates.

    .venv/bin/python -m mcp_servers.invoices.server        # http://127.0.0.1:8205/mcp

It records facts (who sent what, when, and whether it repeats an earlier invoice); the Finance
Agent decides whether the invoice is valid and payable under the Financial Payment Policy.

An invoice is JSON:
  {"invoice_number": "INV-0042", "invoice_date": "2026-12-18", "claim_id": "CB-0001", "currency": "SGD",
   "issuer": {"type": "workshop", "id": "WS-02", "name": "Kaki Bukit Auto Body", "gst_registered": true},
   "lines": [{"part": "fender", "operation": "repair", "amount": "300.00"}, ...],
   "subtotal": "...", "gst": "...", "total": "...", "paid": false}

read_invoice_image drafts that JSON from a photo of a paper invoice with a local vision model
(Ollama qwen2.5vl); the submitter must confirm the draft before submitting it.

Settings: CLAIM_BUDDY_INVOICE_DB (default data/invoices.db), INVOICE_MCP_HOST / _PORT,
CLAIM_BUDDY_PHOTO_ROOT for read_invoice_image.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from functools import cache
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from ..common import APPEND, BUDDY_ROOT, READ_ONLY, InputError, answer, connect, db_path, now_iso, require

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
  invoice_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, submitted_by TEXT NOT NULL, received_at TEXT NOT NULL,
  issuer_id TEXT, invoice_number TEXT, content_hash TEXT NOT NULL, invoice TEXT NOT NULL, duplicate_of TEXT);
CREATE INDEX IF NOT EXISTS invoices_claim ON invoices (claim_id);
"""


def content_hash(invoice: dict[str, Any]) -> str:
    """The same invoice content, whoever sends it and whatever the key order."""
    return hashlib.sha256(json.dumps(invoice, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class InvoiceStore:
    def __init__(self, path: Path) -> None:
        self.conn = connect(path)
        self.conn.executescript(SCHEMA)

    def submit(self, claim_id: str, submitted_by: str, invoice: Any) -> dict[str, Any]:
        claim_id, submitted_by = require(claim_id, "claim_id", 60), require(submitted_by, "submitted_by", 40)
        if not isinstance(invoice, dict):
            raise InputError("invoice must be a JSON object")
        issuer_id = str((invoice.get("issuer") or {}).get("id") or "") or None
        number = str(invoice.get("invoice_number") or "") or None
        digest = content_hash(invoice)
        earlier = self.conn.execute(
            "SELECT invoice_id FROM invoices WHERE content_hash = ? OR "
            "(issuer_id IS NOT NULL AND issuer_id = ? AND invoice_number = ?) ORDER BY received_at LIMIT 1",
            (digest, issuer_id, number)).fetchone()
        count = self.conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
        invoice_id = f"IVC-{count + 1:05d}"
        self.conn.execute("INSERT INTO invoices VALUES (?,?,?,?,?,?,?,?,?)",
                          (invoice_id, claim_id, submitted_by, now_iso(), issuer_id, number, digest,
                           json.dumps(invoice, ensure_ascii=False), earlier["invoice_id"] if earlier else None))
        return self.get(invoice_id)

    def get(self, invoice_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM invoices WHERE invoice_id = ?",
                                (require(invoice_id, "invoice_id", 30),)).fetchone()
        if row is None:
            raise InputError(f"no invoice {invoice_id}")
        return {"invoice_id": row["invoice_id"], "claim_id": row["claim_id"], "submitted_by": row["submitted_by"],
                "received_at": row["received_at"], "duplicate_of": row["duplicate_of"],
                "content_hash": row["content_hash"], "invoice": json.loads(row["invoice"])}

    def list(self, claim_id: str) -> dict[str, Any]:
        rows = self.conn.execute("SELECT invoice_id FROM invoices WHERE claim_id = ? ORDER BY received_at",
                                 (require(claim_id, "claim_id", 60),))
        return {"claim_id": claim_id, "invoices": [self.get(r["invoice_id"]) for r in rows]}


def read_image(path: str) -> dict[str, Any]:
    """Draft invoice JSON from a photo with Ollama qwen2.5vl. The draft is never treated as submitted."""
    root = Path(os.getenv("CLAIM_BUDDY_PHOTO_ROOT", BUDDY_ROOT / "data" / "photos")).expanduser()
    target = (root / require(path, "path", 300)).resolve()
    if root.resolve() not in target.parents or target.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        raise InputError("path must be a JPEG or PNG inside the photo folder")
    if not target.is_file():
        raise InputError(f"no file {path}")
    try:
        from langchain_core.messages import HumanMessage
        from langchain_ollama import ChatOllama
        model = ChatOllama(model=os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl:7b"), temperature=0, format="json",
                           base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
        image = base64.b64encode(target.read_bytes()).decode()
        reply = model.invoke([HumanMessage(content=[
            {"type": "text", "text": "Read this motor repair invoice. Reply with JSON only, with keys invoice_number, "
             "invoice_date (YYYY-MM-DD), issuer {name, gst_registered}, lines [{part, operation, amount}], subtotal, "
             "gst, total, paid. Copy amounts exactly; use null for anything you cannot read."},
            {"type": "image_url", "image_url": f"data:image/jpeg;base64,{image}"}])])
        draft = json.loads(reply.content)
    except Exception as exc:  # noqa: BLE001 - a draft is a convenience; without it the submitter types the invoice
        raise InputError(f"could not read the invoice image ({type(exc).__name__}); enter it by hand") from exc
    return {"draft": draft, "needs_confirmation": True, "model": os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl:7b")}


@cache
def store() -> InvoiceStore:
    return InvoiceStore(db_path("CLAIM_BUDDY_INVOICE_DB", "invoices.db"))


mcp = FastMCP("Claim Buddy invoices")


@mcp.tool(annotations=APPEND)
def submit_invoice(claim_id: str, submitted_by: str, invoice_json: str) -> str:
    """Store an invoice for a claim. Returns its invoice_id and, if it repeats an earlier invoice
    (same issuer and number, or same content), the earlier invoice's id in duplicate_of."""
    def run():
        try:
            invoice = json.loads(invoice_json)
        except json.JSONDecodeError as exc:
            raise InputError(f"invoice_json is not valid JSON: {exc.msg}") from exc
        return store().submit(claim_id, submitted_by, invoice)
    return answer(run)


@mcp.tool(annotations=READ_ONLY)
def get_invoice(invoice_id: str) -> str:
    """One stored invoice with who submitted it, when, and whether it is a duplicate."""
    return answer(lambda: store().get(invoice_id))


@mcp.tool(annotations=READ_ONLY)
def list_invoices(claim_id: str) -> str:
    """Every invoice submitted for a claim, oldest first."""
    return answer(lambda: store().list(claim_id))


@mcp.tool(annotations=READ_ONLY)
def read_invoice_image(path: str) -> str:
    """Draft invoice JSON from a photo of a paper invoice (relative to the photo folder) using a local
    vision model. The draft must be checked by the submitter; it is not stored."""
    return answer(lambda: read_image(path))


if __name__ == "__main__":
    mcp.run(transport="http", host=os.getenv("INVOICE_MCP_HOST", "127.0.0.1"),
            port=int(os.getenv("INVOICE_MCP_PORT", "8205")))
