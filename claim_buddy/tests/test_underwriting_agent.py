"""The Underwriting Agent: its rules on the seeded policies, its graph, and its A2A service."""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("langgraph", reason="the agents run in the course environment (.venv)")

import uvicorn

from agents.claim_agent.policy_text import SectionLookup, load_sections
from agents.claim_agent.services import A2AUnderwriting, ServiceError
from agents.underwriting_agent.a2a_server import create_app
from agents.underwriting_agent.graph import UnderwritingServices, build_underwriting_graph, review
from agents.underwriting_agent.rules import assess, load_underwriting_rules
from claim_fakes import (
    FakeDamage, MissingSections, ROOT, Run, StorePolicyAdmin, make_estimate, make_photos, make_services, report,
)
from mcp_servers.policy_admin.data import initialise_database
from mcp_servers.policy_admin.store import PolicyStore

RULES = load_underwriting_rules(ROOT / "policies" / "underwriting_rules.yaml")
UW_MD = ROOT / "policies" / "underwriting_rules.md"
PEOPLE = {
    "POL-1001": ("SKP3168L", "Lim Mei Ling"), "POL-1002": ("SNB2471D", "Rahman bin Yusof"),
    "POL-1003": ("SGX5520K", "Priya Nair"), "POL-1004": ("SLH8803E", "Marcus Teo"),
    "POL-1006": ("SNE7732H", "Ethan Wong"), "POL-1007": ("GBE6610T", "Faizal Hamid"),
}
MID = make_estimate()                                                 # high with GST about SGD 1,555
BIG = make_estimate(lines=(("front-door", "replace", "1028.00", "1656.00"), ("front-door", "paint", "420.00", "624.00"),
                           ("fender", "replace", "346.00", "663.00"), ("headlight", "replace", "554.00", "780.00")))
HUGE = make_estimate(lines=(("front-door", "replace", "2500.00", "3500.00"), ("back-door", "replace", "2000.00",
                                                                                "3000.00")))


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    db = tmp_path_factory.mktemp("uw") / "policy.db"
    initialise_database(db)
    return PolicyStore(db)


def case(policy="POL-1001", estimate=MID, driver=None, accident="2026-12-15T08:40:00+08:00",
         reported="2026-12-15T09:05:00+08:00"):
    plate, name = PEOPLE[policy]
    return {"claim_id": "CB-UW-1", "estimate": estimate, "route": {"outcome": "underwriting"},
            "report": report([], policy_number=policy, vehicle_registration=plate, driver_name=driver or name,
                             accident_at=accident, reported_at=reported)}


def facts(store, c):
    r = c["report"]
    day = r["accident_at"][:10]
    return {"cover": store.get_cover_facts(r["policy_number"], day, r["vehicle_registration"], r["driver_name"]),
            "excess": store.get_applicable_excess(r["policy_number"], day, r["driver_name"]),
            "history": store.get_claims_history(r["policy_number"], day),
            "watch": store.check_watch_list(r["policy_number"]), "report": r, "estimate": c["estimate"]}


def decide(store, **kw):
    return assess(facts(store, case(**kw)), RULES)


# ---------------------------------------------------------------- the rules on the seeded scenarios

def test_new_policy_alone_is_approved(store):
    d = decide(store, policy="POL-1002")
    assert d["decision"] == "approve" and d["risk_points"] == 2 and d["conditions"] == []
    assert d["required_sections"] == ["7.5"]


def test_two_claims_is_approved_with_a_renewal_flag(store):
    d = decide(store, policy="POL-1003")
    assert d["decision"] == "approve_with_conditions"
    assert [c["code"] for c in d["conditions"]] == ["flag_renewal_review"]


def test_young_inexperienced_driver_pays_the_driver_excess(store):
    d = decide(store, policy="POL-1006", estimate=BIG)
    assert d["decision"] == "approve_with_conditions" and d["risk_points"] == 3
    assert d["excess_total"] == "6000.00"
    assert [c["code"] for c in d["conditions"]] == ["driver_excess"]


def test_young_driver_with_a_large_estimate_goes_to_a_person(store):
    d = decide(store, policy="POL-1006", estimate=HUGE)
    assert d["decision"] == "refer_to_human" and d["risk_points"] == 4
    assert d["required_sections"] == ["5.6"]


def test_watch_list_goes_to_a_person_and_is_never_a_customer_reason(store):
    d = decide(store, policy="POL-1007")
    assert d["decision"] == "refer_to_human" and d["customer_reasons"] == []
    assert any(f["rule"] == "watch_list" and f["section"] == "5.1" for f in d["findings"])


def test_premium_within_grace_holds_payment(store):
    d = decide(store, policy="POL-1004", accident="2026-11-20T10:00:00+08:00", reported="2026-11-20T11:00:00+08:00")
    assert d["decision"] == "approve_with_conditions"
    assert [c["code"] for c in d["conditions"]] == ["hold_until_premium_paid"]


def test_premium_beyond_grace_is_declined_with_a_customer_reason(store):
    f = facts(store, case(policy="POL-1004", accident="2026-11-20T10:00:00+08:00",
                          reported="2026-11-20T11:00:00+08:00"))
    f["cover"]["overdue_instalments"][0]["days_overdue"] = 45
    d = assess(f, RULES)
    assert d["decision"] == "decline" and d["required_sections"] == ["4.2"]
    assert d["customer_reasons"] == ["a premium was unpaid for more than 30 days on the date of the accident"]


def test_unnamed_driver_needs_a_licence_check_and_pays_unnamed_excess(store):
    d = decide(store, driver="Jane Doe")
    assert d["decision"] == "approve_with_conditions" and d["excess_total"] == "3000.00"
    assert {c["code"] for c in d["conditions"]} == {"hold_until_licence_checked", "driver_excess"}


@pytest.mark.parametrize("hours, decision, points", [(30, "approve", 1), (80, "refer_to_human", 0)])
def test_report_delay(store, hours, decision, points):
    d = decide(store, reported=f"2026-12-{15 + hours // 24}T{8 + hours % 24:02d}:40:00+08:00")
    assert d["decision"] == decision and d["risk_points"] == points


def test_incomplete_estimate_goes_to_a_person(store):
    d = decide(store, estimate=make_estimate(status="incomplete"))
    assert d["decision"] == "refer_to_human" and d["required_sections"] == ["3.3"]


def test_weak_damage_evidence_goes_to_a_person(store):
    assert decide(store, estimate=make_estimate(confidence=0.6))["decision"] == "refer_to_human"


# ---------------------------------------------------------------- the graph

def uw_services(store, *, fail=False, retriever=None):
    return UnderwritingServices(rules=RULES, retriever=retriever or SectionLookup(load_sections(UW_MD)),
                                policy_admin=StorePolicyAdmin(store, fail=fail))


def test_graph_returns_a_cited_verdict(store):
    verdict = asyncio.run(review(build_underwriting_graph(uw_services(store)), case(policy="POL-1006", estimate=BIG)))
    assert verdict["decision"] == "approve_with_conditions" and verdict["claim_id"] == "CB-UW-1"
    assert {c["section"] for c in verdict["citations"]} == {"7.1", "7.5"}
    assert "SGD 6000.00" in verdict["note"] and verdict["rules_version"] == "underwriting-rules@0.1.0"


def test_graph_refers_when_policy_admin_is_down(store):
    verdict = asyncio.run(review(build_underwriting_graph(uw_services(store, fail=True)), case()))
    assert verdict["decision"] == "refer_to_human" and verdict["citations"][0]["section"] == "3.3"


def test_graph_refers_when_a_rule_cannot_be_retrieved(store):
    verdict = asyncio.run(review(build_underwriting_graph(uw_services(store, retriever=MissingSections())), case()))
    assert verdict["decision"] == "refer_to_human"
    assert verdict["superseded"]["decision"] == "approve"


def test_graph_refers_an_incomplete_referral(store):
    bad = case()
    del bad["report"]["accident_at"]
    verdict = asyncio.run(review(build_underwriting_graph(uw_services(store)), bad))
    assert verdict["decision"] == "refer_to_human" and "accident_at" in verdict["reasons"][0]


# ---------------------------------------------------------------- over A2A, and from the Claim Agent

@pytest.fixture(scope="module")
def a2a_url(store):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"
    app = create_app(build_underwriting_graph(uw_services(store)), url=url)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield url
    server.should_exit = True
    thread.join(timeout=5)


def test_a2a_round_trip(a2a_url):
    verdict = asyncio.run(A2AUnderwriting(a2a_url).refer(case(policy="POL-1003")))
    assert verdict["decision"] == "approve_with_conditions" and verdict["agent"] == "underwriting_agent"


def test_a2a_unreachable_is_a_service_error():
    with pytest.raises(ServiceError):
        asyncio.run(A2AUnderwriting("http://127.0.0.1:9/", timeout_seconds=2).refer(case()))


def test_claim_agent_uses_the_underwriting_agent(tmp_path, a2a_url):
    photos = make_photos(tmp_path / "photos")
    s = make_services(tmp_path, FakeDamage(make_estimate()), underwriting=A2AUnderwriting(a2a_url))
    plate, name = PEOPLE["POL-1002"]
    run = Run(s, report(photos, policy_number="POL-1002", vehicle_registration=plate, driver_name=name))
    assert run.state["route"]["outcome"] == "underwriting"
    assert run.state["underwriting"]["decision"] == "approve"
    assert run.state["status"] == "offered"
    assert run.kinds("policyholder") == ["underwriting_in_progress", "underwriting_approved", "offer"]


# ---------------------------------------------------------------- the document and the rule file agree

def test_rules_document_states_the_rule_file_values():
    text = UW_MD.read_text()
    rf = RULES.rf
    expected = [f"Version {RULES.policy_version}", f"more than {RULES.grace_period_days} days",
                f"less than {RULES.refer_new_policy_days_under} days", f"{RULES.refer_claims_at_least} or more claims",
                f"more than {RULES.refer_report_delay_hours_over:.0f} hours", f"below {RULES.min_mean_damage_confidence}",
                f"{RULES.refer_risk_points_at_least} points or more", f"less than {rf['new_policy_days_under']} days",
                f"more than {rf['report_delay_hours_over']} hours", f"under {rf['young_driver_age_under']}",
                f"less than {rf['inexperienced_licence_years_under']} years",
                f"above SGD {float(rf['estimate_high_over']):,.0f}", f"above SGD {float(rf['large_estimate_high_over']):,.0f}",
                f"within {RULES.response_minutes} minutes"]
    assert [e for e in expected if e not in text] == []
    sections = {s.section_id for s in load_sections(UW_MD)}
    assert {"3.3", "4.1", "4.2", "5.1", "5.6", "6.1", "7.1", "7.5", "8.2"} <= sections
    assert re.search(r"Version 0\.1\.0", text)
