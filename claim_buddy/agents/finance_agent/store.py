"""The Finance Agent's own records: payables, decisions, hold releases, payment approvals and officer payment authorisations."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mcp_servers.common import connect

SGT = timezone(timedelta(hours=8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS payables (
  claim_id TEXT PRIMARY KEY, kind TEXT NOT NULL, payable TEXT NOT NULL, status TEXT NOT NULL,
  last_invoice_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
  decision_id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL, invoice_id TEXT, decision TEXT NOT NULL,
  at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS releases (
  claim_id TEXT NOT NULL, code TEXT NOT NULL, released_by TEXT NOT NULL, at TEXT NOT NULL,
  PRIMARY KEY (claim_id, code));
CREATE TABLE IF NOT EXISTS approvals (
  claim_id TEXT NOT NULL, invoice_id TEXT NOT NULL, approved_by TEXT NOT NULL, at TEXT NOT NULL,
  PRIMARY KEY (claim_id, invoice_id));
CREATE TABLE IF NOT EXISTS authorisations (
  claim_id TEXT NOT NULL, invoice_id TEXT NOT NULL, authorised_by TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL,
  PRIMARY KEY (claim_id, invoice_id));
"""


def _now() -> str:
    return datetime.now(SGT).replace(microsecond=0).isoformat()


class FinanceStore:
    def __init__(self, path: Path) -> None:
        self.conn = connect(path)
        self.conn.executescript(SCHEMA)

    def get(self, claim_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM payables WHERE claim_id = ?", (claim_id,)).fetchone()
        if row is None:
            return None
        return {"claim_id": row["claim_id"], "kind": row["kind"], "status": row["status"],
                "last_invoice_id": row["last_invoice_id"], "payable": json.loads(row["payable"]),
                "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def put(self, payable: dict[str, Any]) -> None:
        now = _now()
        self.conn.execute(
            "INSERT INTO payables VALUES (?,?,?,?,NULL,?,?) ON CONFLICT(claim_id) DO UPDATE SET kind=excluded.kind, "
            "payable=excluded.payable, status=excluded.status, last_invoice_id=NULL, updated_at=excluded.updated_at",
            (payable["claim_id"], payable["kind"], json.dumps(payable, ensure_ascii=False), "awaiting_invoice", now, now))

    def set_status(self, claim_id: str, status: str, invoice_id: str | None) -> None:
        self.conn.execute("UPDATE payables SET status = ?, last_invoice_id = COALESCE(?, last_invoice_id), "
                          "updated_at = ? WHERE claim_id = ?", (status, invoice_id, _now(), claim_id))

    def record_decision(self, claim_id: str, invoice_id: str | None, decision: dict[str, Any]) -> None:
        self.conn.execute("INSERT INTO decisions (claim_id, invoice_id, decision, at) VALUES (?,?,?,?)",
                          (claim_id, invoice_id, json.dumps(decision, ensure_ascii=False, default=str), _now()))

    def decisions(self, claim_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM decisions WHERE claim_id = ? ORDER BY decision_id", (claim_id,))
        return [{"invoice_id": r["invoice_id"], "at": r["at"], **json.loads(r["decision"])} for r in rows]

    def release(self, claim_id: str, code: str, by: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO releases VALUES (?,?,?,?)", (claim_id, code, by, _now()))

    def releases(self, claim_id: str) -> dict[str, str]:
        return {r["code"]: r["released_by"] for r in
                self.conn.execute("SELECT * FROM releases WHERE claim_id = ?", (claim_id,))}

    def approve(self, claim_id: str, invoice_id: str, by: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO approvals VALUES (?,?,?,?)", (claim_id, invoice_id, by, _now()))

    def approvals(self, claim_id: str) -> dict[str, str]:
        return {r["invoice_id"]: r["approved_by"] for r in
                self.conn.execute("SELECT * FROM approvals WHERE claim_id = ?", (claim_id,))}

    def authorise(self, claim_id: str, invoice_id: str, by: str, reason: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO authorisations VALUES (?,?,?,?,?)",
                          (claim_id, invoice_id, by, reason, _now()))

    def authorisations(self, claim_id: str) -> dict[str, dict[str, str]]:
        return {r["invoice_id"]: {"by": r["authorised_by"], "reason": r["reason"], "at": r["at"]} for r in
                self.conn.execute("SELECT * FROM authorisations WHERE claim_id = ?", (claim_id,))}

    def all_payables(self) -> list[dict[str, Any]]:
        return [self.get(r["claim_id"]) for r in
                self.conn.execute("SELECT claim_id FROM payables ORDER BY updated_at DESC")]
