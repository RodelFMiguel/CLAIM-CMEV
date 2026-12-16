"""Payments MCP server: payee accounts and the payment run.

    .venv/bin/python -m mcp_servers.payments.server        # http://127.0.0.1:8206/mcp

No money moves in this demo: a payment is a record scheduled for the next payment run. The server
refuses to pay an unverified account and never pays the same reference twice, whatever the caller
decided (Financial Payment Policy 7.1 and 10.1 enforced a second time).

Settings: CLAIM_BUDDY_PAYMENTS_DB (default data/payments.db), PAYMENTS_MCP_HOST / _PORT.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from ..common import APPEND, READ_ONLY, SGT, InputError, answer, connect, db_path, now_iso, require

# Fictional accounts. WS-05's bank details are not verified yet; PH-003 has no account on record.
PAYEES = [
    *[(f"WS-0{i}", "workshop", f"DBS ****{4100 + i}", 1) for i in range(1, 10) if i != 5],
    ("WS-05", "workshop", "OCBC ****7781", 0),
    *[(f"PH-00{i}", "policyholder", f"PayNow ****{2200 + i}", 1) for i in range(1, 10) if i != 3],
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS payees (
  payee_id TEXT PRIMARY KEY, payee_type TEXT NOT NULL, account_masked TEXT NOT NULL, verified INTEGER NOT NULL,
  verified_by TEXT, verified_at TEXT);
CREATE TABLE IF NOT EXISTS payments (
  payment_id TEXT PRIMARY KEY, reference TEXT NOT NULL UNIQUE, claim_id TEXT NOT NULL, invoice_id TEXT NOT NULL,
  payee_id TEXT NOT NULL REFERENCES payees, amount TEXT NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL,
  scheduled_for TEXT NOT NULL, approved_by TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def next_payment_run(today: date) -> date:
    """Payment runs are on working days; a payment approved today goes in the next run."""
    run = today + timedelta(days=1)
    while run.weekday() >= 5:
        run += timedelta(days=1)
    return run


class PaymentStore:
    def __init__(self, path: Path) -> None:
        self.conn = connect(path)
        self.conn.executescript(SCHEMA)
        if not self.conn.execute("SELECT 1 FROM payees LIMIT 1").fetchone():
            self.conn.executemany("INSERT INTO payees (payee_id, payee_type, account_masked, verified) VALUES (?,?,?,?)",
                                  PAYEES)

    def get_payee(self, payee_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM payees WHERE payee_id = ?", (require(payee_id, "payee_id", 20),)).fetchone()
        if row is None:
            return {"payee_id": payee_id, "on_record": False, "verified": False}
        return {"payee_id": row["payee_id"], "on_record": True, "payee_type": row["payee_type"],
                "account_masked": row["account_masked"], "verified": bool(row["verified"]),
                "verified_by": row["verified_by"], "verified_at": row["verified_at"]}

    def record_verification(self, payee_id: str, verified_by: str) -> dict[str, Any]:
        if not self.get_payee(payee_id)["on_record"]:
            raise InputError(f"no account on record for {payee_id}")
        self.conn.execute("UPDATE payees SET verified = 1, verified_by = ?, verified_at = ? WHERE payee_id = ?",
                          (require(verified_by, "verified_by", 60), now_iso(), payee_id))
        return self.get_payee(payee_id)

    def create_payment(self, claim_id: str, invoice_id: str, payee_id: str, amount: str, approved_by: str,
                       today: date | None = None) -> dict[str, Any]:
        claim_id, invoice_id = require(claim_id, "claim_id", 60), require(invoice_id, "invoice_id", 30)
        try:
            value = Decimal(amount)
        except (InvalidOperation, TypeError) as exc:
            raise InputError("amount must be a decimal string such as '1236.15'") from exc
        if value <= 0 or value != value.quantize(Decimal("0.01")):
            raise InputError("amount must be positive with at most two decimal places")
        reference = f"{claim_id}/{invoice_id}"
        existing = self.conn.execute("SELECT * FROM payments WHERE reference = ?", (reference,)).fetchone()
        if existing:
            return {**dict(existing), "repeat": True}
        payee = self.get_payee(payee_id)
        if not payee["verified"]:
            raise InputError(f"payee {payee_id} has no verified account; payment refused")
        count = self.conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
        row = (f"PAY-{count + 1:05d}", reference, claim_id, invoice_id, payee_id, str(value), "SGD", "scheduled",
               next_payment_run(today or datetime.now(SGT).date()).isoformat(), require(approved_by, "approved_by", 60),
               now_iso())
        self.conn.execute("INSERT INTO payments VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)
        return {**dict(self.conn.execute("SELECT * FROM payments WHERE reference = ?", (reference,)).fetchone()),
                "repeat": False}

    def list_payments(self, claim_id: str | None = None, payee_id: str | None = None) -> dict[str, Any]:
        sql, params = "SELECT * FROM payments WHERE 1=1", []
        if claim_id:
            sql, params = sql + " AND claim_id = ?", [*params, claim_id]
        if payee_id:
            sql, params = sql + " AND payee_id = ?", [*params, payee_id]
        return {"payments": [dict(r) for r in self.conn.execute(sql + " ORDER BY created_at", params)]}


@cache
def store() -> PaymentStore:
    return PaymentStore(db_path("CLAIM_BUDDY_PAYMENTS_DB", "payments.db"))


mcp = FastMCP("Claim Buddy payments")


@mcp.tool(annotations=READ_ONLY)
def get_payee(payee_id: str) -> str:
    """A payee's account on record (masked) and whether it is verified. Workshops are WS-nn,
    policyholders PH-nnn."""
    return answer(lambda: store().get_payee(payee_id))


@mcp.tool(annotations=APPEND)
def record_payee_verification(payee_id: str, verified_by: str) -> str:
    """Record that a named finance officer has verified a payee's account."""
    return answer(lambda: store().record_verification(payee_id, verified_by))


@mcp.tool(annotations=APPEND)
def create_payment(claim_id: str, invoice_id: str, payee_id: str, amount: str, approved_by: str) -> str:
    """Schedule a payment in the next payment run. Refused for an unverified payee. The reference is
    claim/invoice, so asking again for the same invoice returns the first payment (repeat: true)."""
    return answer(lambda: store().create_payment(claim_id, invoice_id, payee_id, amount, approved_by))


@mcp.tool(annotations=READ_ONLY)
def list_payments(claim_id: str = "", payee_id: str = "") -> str:
    """Payments for a claim or a payee, oldest first; with neither, every payment."""
    return answer(lambda: store().list_payments(claim_id or None, payee_id or None))


if __name__ == "__main__":
    mcp.run(transport="http", host=os.getenv("PAYMENTS_MCP_HOST", "127.0.0.1"),
            port=int(os.getenv("PAYMENTS_MCP_PORT", "8206")))
