"""Read-only queries against the policy administration database.

Each function returns facts as plain JSON-ready dictionaries. None decides cover, routing or
payment: the Underwriting Agent and Claim Agent apply their rulebooks to these facts. Every
query uses a fixed SQL statement with bound parameters on a read-only connection.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

POLICY_NUMBER = re.compile(r"^POL-\d{4,8}$")
REGISTRATION = re.compile(r"^[A-Z]{1,3}\d{1,4}[A-Z]$")
DRIVER_NAME = re.compile(r"^[A-Za-z][A-Za-z .'\-/]{0,79}$")


class InputError(ValueError):
    """An input the caller must correct, or a record that does not exist."""


def _money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def _date(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise InputError(f"{name} must be a date written YYYY-MM-DD") from None


def _policy_number(value: str) -> str:
    value = (value or "").strip().upper()
    if not POLICY_NUMBER.fullmatch(value):
        raise InputError("policy_number looks like POL-1001")
    return value


def normalise_registration(value: str) -> str:
    plate = re.sub(r"[\s-]", "", (value or "").upper())
    if not REGISTRATION.fullmatch(plate):
        raise InputError("vehicle_registration looks like SKP3168L (spaces allowed)")
    return plate


def _driver(value: str) -> str:
    name = " ".join((value or "").split())
    if not DRIVER_NAME.fullmatch(name):
        raise InputError("driver_name must be 1-80 letters, spaces or . ' - /")
    return name


def _years_between(start: date, end: date) -> int:
    """Whole years from start to end, as an age is counted."""
    return end.year - start.year - ((end.month, end.day) < (start.month, start.day))


def months_before(day: date, months: int) -> date:
    """The same day ``months`` earlier, moved back to the month's last day where it has no such day."""
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class PolicyStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def _policy_row(self, db: sqlite3.Connection, policy_number: str) -> sqlite3.Row:
        row = db.execute(
            """
            SELECT p.*, h.name AS policyholder_name, h.contact_channel,
                   v.registration, v.make, v.model, v.model_year, v.vehicle_class,
                   pr.name AS product_name, pr.own_damage_cover, pr.young_driver_age_under,
                   pr.inexperienced_licence_years_under
            FROM policies p
            JOIN policyholders h ON h.policyholder_id = p.policyholder_id
            JOIN vehicles v ON v.vehicle_id = p.vehicle_id
            JOIN products pr ON pr.product_code = p.product_code
            WHERE p.policy_number = ?
            """, (policy_number,)).fetchone()
        if row is None:
            raise InputError(f"no policy {policy_number}")
        return row

    @staticmethod
    def _in_force(row: sqlite3.Row, on: date) -> tuple[bool, str]:
        if on < date.fromisoformat(row["period_start"]):
            return False, "before_period_start"
        if on > date.fromisoformat(row["period_end"]):
            return False, "after_period_end"
        if row["status"] != "active" and row["status_effective_date"] and \
                on >= date.fromisoformat(row["status_effective_date"]):
            return False, f"policy_{row['status']}"
        return True, "in_period"

    def get_policy(self, policy_number: str) -> dict[str, Any]:
        number = _policy_number(policy_number)
        with self._read() as db:
            row = self._policy_row(db, number)
            drivers = db.execute(
                "SELECT driver_name, birth_date, licence_date, relationship FROM named_drivers "
                "WHERE policy_number = ? ORDER BY relationship <> 'policyholder', driver_name", (number,)).fetchall()
        return {
            "policy_number": number,
            "status": row["status"], "status_effective_date": row["status_effective_date"],
            "product": {"code": row["product_code"], "name": row["product_name"],
                        "own_damage_cover": bool(row["own_damage_cover"])},
            "inception_date": row["inception_date"],
            "period": {"start": row["period_start"], "end": row["period_end"]},
            "policyholder": {"id": row["policyholder_id"], "name": row["policyholder_name"],
                             "contact_channel": row["contact_channel"]},
            "vehicle": {"registration": row["registration"], "make": row["make"], "model": row["model"],
                        "model_year": row["model_year"], "vehicle_class": row["vehicle_class"]},
            "currency": "SGD",
            "sum_insured": _money(row["sum_insured_cents"]),
            "excess_schedule": {
                "standard": _money(row["standard_excess_cents"]),
                "young_driver": _money(row["young_driver_excess_cents"]),
                "young_driver_applies_under_age": row["young_driver_age_under"],
                "inexperienced_driver": _money(row["inexperienced_driver_excess_cents"]),
                "inexperienced_driver_applies_under_licence_years": row["inexperienced_licence_years_under"],
                "unnamed_driver": _money(row["unnamed_driver_excess_cents"]),
            },
            "ncd_percent": row["ncd_percent"],
            "premium_frequency": row["premium_frequency"],
            "named_drivers": [dict(d) for d in drivers],
            "synthetic": True,
        }

    def find_policies_by_vehicle(self, registration: str) -> dict[str, Any]:
        plate = normalise_registration(registration)
        with self._read() as db:
            rows = db.execute(
                """
                SELECT p.policy_number, p.status, p.period_start, p.period_end, p.product_code
                FROM policies p JOIN vehicles v ON v.vehicle_id = p.vehicle_id
                WHERE v.registration = ? ORDER BY p.period_start DESC
                """, (plate,)).fetchall()
        return {"vehicle_registration": plate, "policies": [dict(r) for r in rows]}

    def _driver_facts(self, db: sqlite3.Connection, row: sqlite3.Row, driver_name: str, on: date) -> dict[str, Any]:
        named = db.execute(
            "SELECT driver_name, birth_date, licence_date, relationship FROM named_drivers "
            "WHERE policy_number = ? AND lower(driver_name) = lower(?)",
            (row["policy_number"], driver_name)).fetchone()
        if named is None:
            return {"driver_name": driver_name, "named": False, "age": None, "licence_years": None,
                    "relationship": None}
        age = _years_between(date.fromisoformat(named["birth_date"]), on)
        licence = _years_between(date.fromisoformat(named["licence_date"]), on)
        return {"driver_name": named["driver_name"], "named": True, "age": age, "licence_years": licence,
                "relationship": named["relationship"]}

    def get_cover_facts(self, policy_number: str, accident_date: str, vehicle_registration: str,
                        driver_name: str) -> dict[str, Any]:
        number = _policy_number(policy_number)
        on = _date(accident_date, "accident_date")
        plate = normalise_registration(vehicle_registration)
        driver = _driver(driver_name)
        with self._read() as db:
            row = self._policy_row(db, number)
            in_force, basis = self._in_force(row, on)
            overdue = db.execute(
                "SELECT due_date, amount_cents, paid_date FROM premium_instalments "
                "WHERE policy_number = ? AND due_date <= ? AND (paid_date IS NULL OR paid_date > ?) "
                "ORDER BY due_date", (number, on.isoformat(), on.isoformat())).fetchall()
            driver_facts = self._driver_facts(db, row, driver, on)
        return {
            "policy_number": number,
            "accident_date": on.isoformat(),
            "in_force": in_force,
            "in_force_basis": basis,
            "policy_status": row["status"],
            "own_damage_cover": bool(row["own_damage_cover"]),
            "product_code": row["product_code"],
            "policy_age_days": (on - date.fromisoformat(row["inception_date"])).days,
            "premium_paid_up": not overdue,
            "overdue_instalments": [{"due_date": o["due_date"], "amount": _money(o["amount_cents"]),
                                     "days_overdue": (on - date.fromisoformat(o["due_date"])).days}
                                    for o in overdue],
            "vehicle": {"reported_registration": plate, "insured_registration": row["registration"],
                        "matches": plate == row["registration"], "vehicle_class": row["vehicle_class"]},
            "driver": driver_facts,
            "sum_insured": _money(row["sum_insured_cents"]),
            "currency": "SGD",
        }

    def get_applicable_excess(self, policy_number: str, accident_date: str, driver_name: str) -> dict[str, Any]:
        """The deductible in the purchased policy for this driver on this date, item by item."""
        number = _policy_number(policy_number)
        on = _date(accident_date, "accident_date")
        driver = _driver(driver_name)
        with self._read() as db:
            row = self._policy_row(db, number)
            facts = self._driver_facts(db, row, driver, on)
        items = [{"item": "standard", "amount_cents": row["standard_excess_cents"]}]
        if not facts["named"]:
            items.append({"item": "unnamed_driver", "amount_cents": row["unnamed_driver_excess_cents"]})
        else:
            if facts["age"] < row["young_driver_age_under"]:
                items.append({"item": "young_driver", "amount_cents": row["young_driver_excess_cents"]})
            if facts["licence_years"] < row["inexperienced_licence_years_under"]:
                items.append({"item": "inexperienced_driver",
                              "amount_cents": row["inexperienced_driver_excess_cents"]})
        total = sum(i["amount_cents"] for i in items)
        return {
            "policy_number": number, "accident_date": on.isoformat(), "driver": facts, "currency": "SGD",
            "items": [{"item": i["item"], "amount": _money(i["amount_cents"])} for i in items],
            "total_excess": _money(total),
        }

    def get_claims_history(self, policy_number: str, as_of_date: str, months: int = 12) -> dict[str, Any]:
        number = _policy_number(policy_number)
        as_of = _date(as_of_date, "as_of_date")
        if not isinstance(months, int) or not 1 <= months <= 60:
            raise InputError("months must be a whole number from 1 to 60")
        window_start = months_before(as_of, months)
        with self._read() as db:
            row = self._policy_row(db, number)
            claims = db.execute(
                "SELECT claim_ref, policy_number, vehicle_registration, loss_date, claim_type, amount_paid_cents, "
                "status FROM claims_history WHERE (policy_number = ? OR vehicle_registration = ?) "
                "AND loss_date > ? AND loss_date <= ? ORDER BY loss_date",
                (number, row["registration"], window_start.isoformat(), as_of.isoformat())).fetchall()
        listed = [{"claim_ref": c["claim_ref"], "policy_number": c["policy_number"],
                   "vehicle_registration": c["vehicle_registration"], "loss_date": c["loss_date"],
                   "claim_type": c["claim_type"], "amount_paid": _money(c["amount_paid_cents"]),
                   "status": c["status"]} for c in claims]
        return {
            "policy_number": number, "as_of_date": as_of.isoformat(), "months": months,
            "window": {"after": window_start.isoformat(), "up_to": as_of.isoformat()},
            "claim_count": len(listed),
            "claim_count_excluding_declined_or_withdrawn": sum(c["status"] not in ("declined", "withdrawn")
                                                               for c in listed),
            "claims": listed,
        }

    def check_watch_list(self, policy_number: str) -> dict[str, Any]:
        number = _policy_number(policy_number)
        with self._read() as db:
            row = self._policy_row(db, number)
            hits = db.execute(
                "SELECT entity_type, reason_code, added_date FROM watch_list "
                "WHERE (entity_type = 'vehicle' AND entity_ref = ?) "
                "OR (entity_type = 'policyholder' AND entity_ref = ?) ORDER BY entity_type",
                (row["registration"], row["policyholder_id"])).fetchall()
        return {"policy_number": number, "matched": bool(hits), "matches": [dict(h) for h in hits]}

    def dataset_info(self) -> dict[str, str]:
        with self._read() as db:
            return {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM dataset_info")}
