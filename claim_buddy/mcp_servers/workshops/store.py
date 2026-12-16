"""Workshop network: the panel of approved workshops and the repair tenders sent to them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..common import InputError, connect, now_iso, require

VEHICLE_CLASSES = ("hatchback_small", "sedan_standard", "suv_crossover", "van_commercial")

# Fictional workshops. WS-09 is suspended from the panel, so it is never tendered.
WORKSHOPS = [
    ("WS-01", "Ubi Motor Works", "Ubi", "hatchback_small sedan_standard suv_crossover", True, "active"),
    ("WS-02", "Kaki Bukit Auto Body", "Kaki Bukit", "hatchback_small sedan_standard suv_crossover van_commercial",
     True, "active"),
    ("WS-03", "Sin Ming Car Clinic", "Sin Ming", "hatchback_small sedan_standard", True, "active"),
    ("WS-04", "Jurong Panel and Paint", "Jurong East", "sedan_standard suv_crossover van_commercial", True, "active"),
    ("WS-05", "Tampines Autocraft", "Tampines", "hatchback_small sedan_standard suv_crossover", True, "active"),
    ("WS-06", "Woodlands Collision Centre", "Woodlands",
     "hatchback_small sedan_standard suv_crossover van_commercial", True, "active"),
    ("WS-07", "Bukit Merah Motor Repair", "Bukit Merah", "sedan_standard suv_crossover", True, "active"),
    ("WS-08", "Pandan Commercial Vehicles", "Pandan Loop", "van_commercial", True, "active"),
    ("WS-09", "Geylang Quick Fix", "Geylang", "hatchback_small sedan_standard", True, "suspended"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS workshops (
  workshop_id TEXT PRIMARY KEY, name TEXT NOT NULL, area TEXT NOT NULL, vehicle_classes TEXT NOT NULL,
  gst_registered INTEGER NOT NULL, panel_status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tenders (
  tender_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, workshop_id TEXT NOT NULL REFERENCES workshops,
  round INTEGER NOT NULL, job TEXT NOT NULL, sent_at TEXT NOT NULL, UNIQUE (claim_id, workshop_id, round));
"""


class WorkshopStore:
    def __init__(self, path: Path) -> None:
        self.conn = connect(path)
        self.conn.executescript(SCHEMA)
        if not self.conn.execute("SELECT 1 FROM workshops LIMIT 1").fetchone():
            self.conn.executemany("INSERT INTO workshops VALUES (?,?,?,?,?,?)",
                                  [(i, n, a, c, int(g), s) for i, n, a, c, g, s in WORKSHOPS])

    @staticmethod
    def _workshop(row) -> dict[str, Any]:
        return {"workshop_id": row["workshop_id"], "name": row["name"], "area": row["area"],
                "vehicle_classes": row["vehicle_classes"].split(), "gst_registered": bool(row["gst_registered"]),
                "panel_status": row["panel_status"], "synthetic": True}

    def list_panel(self, vehicle_class: str) -> dict[str, Any]:
        if vehicle_class not in VEHICLE_CLASSES:
            raise InputError(f"vehicle_class must be one of {', '.join(VEHICLE_CLASSES)}")
        rows = self.conn.execute("SELECT * FROM workshops WHERE panel_status = 'active' ORDER BY workshop_id")
        panel = [self._workshop(r) for r in rows if vehicle_class in r["vehicle_classes"].split()]
        return {"vehicle_class": vehicle_class, "workshops": panel}

    def list_workshops(self) -> dict[str, Any]:
        rows = self.conn.execute("SELECT * FROM workshops ORDER BY workshop_id")
        return {"workshops": [self._workshop(r) for r in rows]}

    def get_workshop(self, workshop_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM workshops WHERE workshop_id = ?",
                                (require(workshop_id, "workshop_id", 20),)).fetchone()
        if row is None:
            raise InputError(f"no workshop {workshop_id}")
        return self._workshop(row)

    def send_tender(self, claim_id: str, workshop_id: str, round_number: int, job: dict[str, Any]) -> dict[str, Any]:
        claim_id = require(claim_id, "claim_id", 60)
        workshop = self.get_workshop(workshop_id)
        if workshop["panel_status"] != "active":
            raise InputError(f"{workshop_id} is not an active panel workshop")
        if not isinstance(round_number, int) or round_number < 1:
            raise InputError("round must be a positive integer")
        tender_id = f"TND-{claim_id}-{workshop_id}-{round_number}"
        self.conn.execute("INSERT OR IGNORE INTO tenders VALUES (?,?,?,?,?,?)",
                          (tender_id, claim_id, workshop_id, round_number, json.dumps(job), now_iso()))
        row = self.conn.execute("SELECT * FROM tenders WHERE tender_id = ?", (tender_id,)).fetchone()
        return {"tender_id": tender_id, "claim_id": claim_id, "workshop_id": workshop_id, "round": round_number,
                "sent_at": row["sent_at"]}

    def list_tenders(self, claim_id: str | None = None, workshop_id: str | None = None) -> dict[str, Any]:
        if not claim_id and not workshop_id:
            raise InputError("give claim_id or workshop_id")
        sql, args = "SELECT * FROM tenders WHERE 1=1", []
        if claim_id:
            sql, args = sql + " AND claim_id = ?", [*args, claim_id]
        if workshop_id:
            sql, args = sql + " AND workshop_id = ?", [*args, workshop_id]
        rows = self.conn.execute(sql + " ORDER BY sent_at, workshop_id", args)
        return {"tenders": [{"tender_id": r["tender_id"], "claim_id": r["claim_id"], "workshop_id": r["workshop_id"],
                             "round": r["round"], "job": json.loads(r["job"]), "sent_at": r["sent_at"]} for r in rows]}
