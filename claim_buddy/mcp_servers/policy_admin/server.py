"""Policy administration MCP server for Claim Buddy.

Read-only tools over Streamable HTTP. They return facts from the policy administration
system; the Claim Agent and Underwriting Agent apply their rulebooks to them.

  get_policy                 the policy record, vehicle class and excess schedule
  find_policies_by_vehicle   policies for a registration number
  get_cover_facts            in force, premium, own-damage cover, vehicle and driver on a date
  get_applicable_excess      the deductible for this driver and date, item by item
  get_claims_history         earlier claims on the policy or vehicle in a window
  check_watch_list           whether the vehicle or policyholder is on the internal watch list

Run from the claim_buddy directory in the course environment:

    .venv/bin/python -m mcp_servers.policy_admin.server

Settings (optional): CLAIM_BUDDY_POLICY_DB (default data/policy_admin.db, created and seeded
with synthetic records when absent), POLICY_MCP_HOST / POLICY_MCP_PORT (default 127.0.0.1:8202).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .data import initialise_database
from .store import InputError, PolicyStore

log = logging.getLogger("claim_buddy.policy_admin_mcp")
BUDDY_ROOT = Path(__file__).resolve().parents[2]


def _db_path() -> Path:
    value = os.getenv("CLAIM_BUDDY_POLICY_DB")
    path = Path(value).expanduser() if value else BUDDY_ROOT / "data" / "policy_admin.db"
    return path if path.is_absolute() else BUDDY_ROOT / path


DB_PATH = _db_path()
initialise_database(DB_PATH)
store = PolicyStore(DB_PATH)

mcp = FastMCP("Claim Buddy policy administration")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _answer(query: Callable[[], dict[str, Any]]) -> str:
    try:
        return json.dumps(query(), ensure_ascii=False)
    except InputError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=READ_ONLY)
def get_policy(policy_number: str) -> str:
    """Get a motor policy: status, product and own-damage cover, period, policyholder, vehicle
    (including vehicle_class for the damage estimate), sum insured, excess schedule, NCD and
    named drivers.

    Args:
        policy_number: For example "POL-1001".
    """
    return _answer(lambda: store.get_policy(policy_number))


@mcp.tool(annotations=READ_ONLY)
def find_policies_by_vehicle(vehicle_registration: str) -> str:
    """List the policies, newest first, for a vehicle registration number such as "SKP 3168 L"."""
    return _answer(lambda: store.find_policies_by_vehicle(vehicle_registration))


@mcp.tool(annotations=READ_ONLY)
def get_cover_facts(policy_number: str, accident_date: str, vehicle_registration: str, driver_name: str) -> str:
    """Facts for deciding cover on the accident date. It does not decide.

    Returns whether the policy was in force and why, own-damage cover, policy age in days since
    first inception, premium instalments unpaid on that date, whether the reported vehicle is
    the insured one, and the driver's named status, age and years licensed.

    Args:
        policy_number: For example "POL-1001".
        accident_date: YYYY-MM-DD.
        vehicle_registration: As reported by the policyholder.
        driver_name: The driver at the time of the accident.
    """
    return _answer(lambda: store.get_cover_facts(policy_number, accident_date, vehicle_registration, driver_name))


@mcp.tool(annotations=READ_ONLY)
def get_applicable_excess(policy_number: str, accident_date: str, driver_name: str) -> str:
    """The excess (deductible) in the purchased policy for this driver on the accident date:
    the standard excess plus any young, inexperienced or unnamed driver excess, item by item."""
    return _answer(lambda: store.get_applicable_excess(policy_number, accident_date, driver_name))


@mcp.tool(annotations=READ_ONLY)
def get_claims_history(policy_number: str, as_of_date: str, months: int = 12) -> str:
    """Earlier claims on this policy or its vehicle with a loss date in the `months` before
    `as_of_date` (YYYY-MM-DD), with counts including and excluding declined or withdrawn claims."""
    return _answer(lambda: store.get_claims_history(policy_number, as_of_date, months))


@mcp.tool(annotations=READ_ONLY)
def check_watch_list(policy_number: str) -> str:
    """Whether the policy's vehicle or policyholder is on the internal watch list, with reason
    codes. A match is grounds for referral to a human, never for an automatic decline."""
    return _answer(lambda: store.check_watch_list(policy_number))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    host = os.getenv("POLICY_MCP_HOST", "127.0.0.1")
    port = int(os.getenv("POLICY_MCP_PORT", "8202"))
    log.info("Policy database %s (%s)", DB_PATH, store.dataset_info())
    mcp.run(transport="http", host=host, port=port)


if __name__ == "__main__":
    main()
