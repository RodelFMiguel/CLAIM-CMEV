"""Policy administration facts for each seeded scenario, and the MCP layer around them."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
from datetime import date
from pathlib import Path

import pytest

os.environ.setdefault("CLAIM_BUDDY_POLICY_DB", str(Path(tempfile.mkdtemp()) / "policy_admin.db"))

from fastmcp import Client  # noqa: E402
from fastmcp.exceptions import ToolError  # noqa: E402

from mcp_servers.policy_admin.data import initialise_database  # noqa: E402
from mcp_servers.policy_admin.server import mcp  # noqa: E402
from mcp_servers.policy_admin.store import InputError, PolicyStore, months_before  # noqa: E402

ACCIDENT = "2026-12-15"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    path = tmp_path_factory.mktemp("policy") / "policy_admin.db"
    initialise_database(path)
    return PolicyStore(path)


def call(tool: str, **arguments):
    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool(tool, arguments)
            return json.loads(result.content[0].text)
    return asyncio.run(run())


# ---------------------------------------------------------------- scenarios

def test_clean_policy_is_in_force_with_standard_excess(store):
    facts = store.get_cover_facts("POL-1001", ACCIDENT, "SKP 3168 L", "lim mei ling")
    assert facts["in_force"] and facts["own_damage_cover"] and facts["premium_paid_up"]
    assert facts["vehicle"] == {"reported_registration": "SKP3168L", "insured_registration": "SKP3168L",
                                "matches": True, "vehicle_class": "sedan_standard"}
    assert facts["driver"]["named"] and facts["driver"]["age"] == 41 and facts["driver"]["licence_years"] == 20
    assert store.get_applicable_excess("POL-1001", ACCIDENT, "Lim Mei Ling")["total_excess"] == "500.00"


def test_new_policy_age_is_counted_from_inception(store):
    assert store.get_cover_facts("POL-1002", ACCIDENT, "SNB2471D", "Rahman bin Yusof")["policy_age_days"] == 44
    # A renewal keeps its first inception date, so a long-standing policy is not "new".
    assert store.get_cover_facts("POL-1001", ACCIDENT, "SKP3168L", "Lim Mei Ling")["policy_age_days"] > 2000


def test_claims_history_window(store):
    recent = store.get_claims_history("POL-1003", ACCIDENT)
    assert recent["claim_count"] == 2                       # the July 2025 claim is outside 12 months
    assert [c["loss_date"] for c in recent["claims"]] == ["2026-03-10", "2026-08-22"]
    assert store.get_claims_history("POL-1003", ACCIDENT, months=24)["claim_count"] == 3
    assert store.get_claims_history("POL-1001", ACCIDENT)["claim_count"] == 0
    assert store.get_claims_history("POL-1001", ACCIDENT, months=36)["claim_count"] == 1


def test_lapsed_policy(store):
    after = store.get_cover_facts("POL-1004", ACCIDENT, "SLH8803E", "Marcus Teo")
    assert not after["in_force"] and after["in_force_basis"] == "policy_lapsed"
    # Before the lapse took effect the policy was in force, but a premium was already unpaid.
    before = store.get_cover_facts("POL-1004", "2026-11-20", "SLH8803E", "Marcus Teo")
    assert before["in_force"] and not before["premium_paid_up"]
    assert before["overdue_instalments"] == [{"due_date": "2026-11-01", "amount": "145.00", "days_overdue": 19}]


def test_third_party_only_has_no_own_damage_cover(store):
    facts = store.get_cover_facts("POL-1005", ACCIDENT, "SJA4196B", "Chen Jia Hui")
    assert facts["in_force"] and not facts["own_damage_cover"]


def test_young_inexperienced_and_unnamed_driver_excess(store):
    ethan = store.get_applicable_excess("POL-1006", ACCIDENT, "Ethan Wong")
    assert ethan["driver"]["age"] == 22 and ethan["driver"]["licence_years"] == 1
    assert [i["item"] for i in ethan["items"]] == ["standard", "young_driver", "inexperienced_driver"]
    assert ethan["total_excess"] == "6000.00"
    assert store.get_applicable_excess("POL-1006", ACCIDENT, "Daniel Wong")["total_excess"] == "1000.00"
    stranger = store.get_applicable_excess("POL-1006", ACCIDENT, "Alex Tan")
    assert not stranger["driver"]["named"]
    assert [i["item"] for i in stranger["items"]] == ["standard", "unnamed_driver"]
    assert stranger["total_excess"] == "4000.00"


def test_watch_list_and_declined_claims(store):
    assert store.check_watch_list("POL-1007") == {
        "policy_number": "POL-1007", "matched": True,
        "matches": [{"entity_type": "vehicle", "reason_code": "prior_claim_under_investigation",
                     "added_date": "2026-10-20"}]}
    history = store.get_claims_history("POL-1007", ACCIDENT)
    assert history["claim_count"] == 1 and history["claim_count_excluding_declined_or_withdrawn"] == 0
    assert not store.check_watch_list("POL-1001")["matched"]


def test_low_sum_insured_policy(store):
    policy = store.get_policy("POL-1008")
    assert policy["sum_insured"] == "9000.00" and policy["vehicle"]["vehicle_class"] == "hatchback_small"


def test_expired_policy_is_not_in_force(store):
    facts = store.get_cover_facts("POL-1009", ACCIDENT, "SMQ9044A", "Benjamin Koh")
    assert not facts["in_force"] and facts["in_force_basis"] == "after_period_end"


def test_wrong_vehicle_is_reported_not_rejected(store):
    facts = store.get_cover_facts("POL-1001", ACCIDENT, "SGX5520K", "Lim Mei Ling")
    assert facts["vehicle"]["matches"] is False


def test_policy_record_carries_vehicle_class_and_schedule(store):
    policy = store.get_policy("pol-1001")
    assert policy["vehicle"]["vehicle_class"] == "sedan_standard"
    assert policy["excess_schedule"]["standard"] == "500.00"
    assert [d["relationship"] for d in policy["named_drivers"]] == ["policyholder", "spouse"]
    assert policy["synthetic"] is True


def test_find_by_vehicle_normalises_plate(store):
    assert [p["policy_number"] for p in store.find_policies_by_vehicle("skp 3168 l")["policies"]] == ["POL-1001"]


# ---------------------------------------------------------------- safeguards

@pytest.mark.parametrize("args, message", [
    (("POL-9999", ACCIDENT, "SKP3168L", "Lim Mei Ling"), "no policy"),
    (("1001", ACCIDENT, "SKP3168L", "Lim Mei Ling"), "policy_number"),
    (("POL-1001", "15/12/2026", "SKP3168L", "Lim Mei Ling"), "YYYY-MM-DD"),
    (("POL-1001", ACCIDENT, "NOT A PLATE", "Lim Mei Ling"), "vehicle_registration"),
    (("POL-1001", ACCIDENT, "SKP3168L", "Robert'); DROP TABLE policies;--"), "driver_name"),
])
def test_bad_input_is_refused(store, args, message):
    with pytest.raises(InputError, match=message):
        store.get_cover_facts(*args)


def test_connections_are_read_only(store):
    with store._read() as db, pytest.raises(sqlite3.OperationalError, match="readonly"):
        db.execute("DELETE FROM policies")


def test_seeding_twice_adds_nothing(tmp_path):
    path = tmp_path / "db.sqlite"
    initialise_database(path)
    initialise_database(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM policies").fetchone()[0] == 9


def test_months_before_handles_short_months():
    assert months_before(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert months_before(date(2026, 12, 15), 12) == date(2025, 12, 15)


# ---------------------------------------------------------------- MCP layer

def test_mcp_tools_are_read_only():
    async def run():
        async with Client(mcp) as client:
            return await client.list_tools()
    tools = {t.name: t for t in asyncio.run(run())}
    assert set(tools) == {"get_policy", "find_policies_by_vehicle", "get_cover_facts", "get_applicable_excess",
                          "get_claims_history", "check_watch_list"}
    assert all(t.annotations.read_only_hint for t in tools.values())


def test_mcp_returns_facts_and_refuses_bad_input():
    facts = call("get_cover_facts", policy_number="POL-1006", accident_date=ACCIDENT,
                 vehicle_registration="SNE 7732 H", driver_name="Ethan Wong")
    assert facts["in_force"] and facts["driver"]["age"] == 22
    with pytest.raises(ToolError, match="no policy"):
        call("get_policy", policy_number="POL-0000")
