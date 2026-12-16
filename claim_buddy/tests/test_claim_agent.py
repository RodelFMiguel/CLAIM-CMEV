"""The Claim Agent graph, end to end, for every route in the Claims Handler Policy."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

pytest.importorskip("langgraph", reason="the Claim Agent runs in the course environment (.venv)")


from agents.claim_agent.messages import guard, template
from agents.claim_agent.policy_text import load_sections
from agents.claim_agent.rules import load_claims_policy
from agents.claim_agent.services import ServiceError
from claim_fakes import (
    FakeClock, FakeDamage, FakeUnderwriting, MissingSections, ROOT, Run, make_estimate, make_photos,
    make_services, report,
)


@pytest.fixture
def photos(tmp_path):
    return make_photos(tmp_path / "photos")


def ws(run, wid, decision):
    return run.send({"type": "workshop_response", "workshop_id": wid, "decision": decision})


# ---------------------------------------------------------------- straight-through

def test_straight_through_claim_is_booked_within_the_hour(tmp_path, photos):
    clock = FakeClock()
    s = make_services(tmp_path, FakeDamage(make_estimate()), clock=clock)
    run = Run(s, report(photos))
    assert run.state["route"]["outcome"] == "stp"
    assert {c["section"] for c in run.state["route"]["citations"]} == {"6.1", "7.1"}

    offer = run.state["offer"]
    high_low = make_estimate()["estimate"]["with_gst"]
    assert offer["repair_amount"] == high_low["middle"]
    assert Decimal(offer["insurer_pays"]) == Decimal(offer["repair_amount"]) - Decimal("500.00")
    sedan_round1 = ["WS-01", "WS-02", "WS-03", "WS-04", "WS-05"]
    assert run.state["tender"]["sent"] == [{"round": 1, "workshop_ids": sedan_round1}]
    assert run.waiting["waiting_for"] == "replies"

    clock.advance(5)
    ws(run, "WS-01", "accept"); ws(run, "WS-02", "decline")
    run.send({"type": "ph_response", "decision": "accept"})
    assert run.state["status"] == "offered"           # round still open: no list yet (9.1)
    ws(run, "WS-03", "accept"); ws(run, "WS-04", "decline"); ws(run, "WS-05", "decline")
    assert run.state["status"] == "awaiting_choice"
    assert run.waiting["options"] == ["WS-01", "WS-03"]

    clock.advance(10)
    run.send({"type": "ph_choice", "workshop_id": "WS-99"})       # not on the list: ignored
    assert run.state["status"] == "awaiting_choice"
    run.send({"type": "ph_choice", "workshop_id": "WS-03"})
    assert run.state["status"] == "booked"
    assert run.state["sla"]["met"] and run.state["sla"]["elapsed_minutes"] == 15.0
    assert s.finance.handovers[0]["kind"] == "panel_repair"
    assert s.finance.handovers[0]["workshop"]["workshop_id"] == "WS-03"
    assert run.kinds("workshop:WS-01")[-1] == "not_selected"
    assert run.kinds("workshop:WS-03")[-1] == "booking_workshop"
    assert run.kinds("policyholder")[-1] == "booking_ph"


def test_rejected_offer_becomes_self_repair_with_reimbursement(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate()))
    run = Run(s, report(photos))
    ws(run, "WS-02", "decline")
    run.send({"type": "ph_response", "decision": "reject"})
    assert run.state["status"] == "self_repair"
    assert s.finance.handovers[0]["kind"] == "reimbursement"
    withdrawn = [m["to"] for m in s.notifier.messages if m["kind"] == "tender_withdrawn"]
    assert "workshop:WS-02" not in withdrawn and len(withdrawn) == 4


def test_second_tender_round_then_human_when_nobody_accepts(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate()))
    run = Run(s, report(photos))
    run.send({"type": "ph_response", "decision": "accept"})
    run.send({"type": "tender_window_closed"})
    assert run.state["tender"]["sent"][-1] == {"round": 2, "workshop_ids": ["WS-06", "WS-07"]}
    ws(run, "WS-06", "decline"); ws(run, "WS-07", "decline")
    assert run.state["status"] == "human_review"
    assert "no panel workshop accepted after 2 rounds (8.4)" in run.state["handoff_reasons"]


def test_no_answer_to_offer_goes_to_handler(tmp_path, photos):
    run = Run(make_services(tmp_path, FakeDamage(make_estimate())), report(photos))
    run.send({"type": "offer_window_closed"})
    assert run.state["status"] == "human_review"


def test_below_excess_closes_without_tender(tmp_path, photos):
    small = make_estimate(lines=(("mirror", "paint", "100.00", "200.00"),))
    s = make_services(tmp_path, FakeDamage(small))
    run = Run(s, report(photos))
    assert run.state["status"] == "closed_below_excess" and not s.workshops.tenders


# ---------------------------------------------------------------- declines and handoffs

@pytest.mark.parametrize("policy, plate, driver, section", [
    ("POL-1005", "SJA4196B", "Chen Jia Hui", "4.2"),    # third party only
    ("POL-1004", "SLH8803E", "Marcus Teo", "4.1"),      # lapsed
    ("POL-1009", "SMQ9044A", "Benjamin Koh", "4.1"),    # expired
])
def test_not_covered_is_declined_with_the_reason(tmp_path, photos, policy, plate, driver, section):
    s = make_services(tmp_path, FakeDamage(make_estimate()))
    run = Run(s, report(photos, policy_number=policy, vehicle_registration=plate, driver_name=driver))
    assert run.state["status"] == "declined"
    assert section in {c["section"] for c in run.state["route"]["citations"]}
    assert run.kinds("policyholder") == ["decline"]


def test_hidden_damage_goes_to_a_human_and_is_cited(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate(hidden=("fender",))))
    run = Run(s, report(photos))
    assert run.state["status"] == "human_review"
    assert {"6.3", "5.2"} <= {c["section"] for c in run.state["route"]["citations"]}
    assert run.kinds() == ["handler_case", "human_review"]


def test_injury_goes_to_a_human(tmp_path, photos):
    run = Run(make_services(tmp_path, FakeDamage(make_estimate())), report(photos, injury=True))
    assert run.state["status"] == "human_review"


def test_missing_policy_section_stops_automation(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate()), retriever=MissingSections())
    run = Run(s, report(photos))
    assert run.state["status"] == "human_review"
    assert run.state["route"]["deciding_rules"][0]["rule"] == "policy_section_not_retrieved"


def test_policy_admin_down_goes_to_a_human(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate()), policy_fail=True)
    run = Run(s, report(photos))
    assert run.state["status"] == "human_review" and run.kinds() == ["handler_case"]


def test_damage_service_down_goes_to_a_human(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(ServiceError("damage_estimation: connection refused")))
    run = Run(s, report(photos))
    assert run.state["status"] == "human_review"
    assert any("connection refused" in r for r in run.state["handoff_reasons"])


def test_unknown_policy_goes_to_a_human(tmp_path, photos):
    run = Run(make_services(tmp_path, FakeDamage(make_estimate())), report(photos, policy_number="POL-7777"))
    assert run.state["status"] == "human_review"


# ---------------------------------------------------------------- underwriting

def test_new_policy_refers_to_underwriting_which_is_not_built_yet(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate()))
    run = Run(s, report(photos, policy_number="POL-1002", vehicle_registration="SNB2471D",
                        driver_name="Rahman bin Yusof"))
    assert run.state["route"]["outcome"] == "underwriting"
    assert run.state["status"] == "human_review"
    assert run.state["underwriting"]["decision"] == "unavailable"


def test_underwriting_approval_returns_to_the_offer(tmp_path, photos):
    uw = FakeUnderwriting({"decision": "approve", "reasons": ["claims are unrelated"]})
    s = make_services(tmp_path, FakeDamage(make_estimate()), underwriting=uw)
    run = Run(s, report(photos, policy_number="POL-1003", vehicle_registration="SGX5520K", driver_name="Priya Nair"))
    assert {r["rule"] for r in run.state["route"]["deciding_rules"]} == {"claim_frequency"}
    assert run.state["status"] == "offered" and run.state["tender"]["sent"][0]["round"] == 1
    assert uw.cases[0]["claim_id"] == "CB-0001"
    assert run.kinds("policyholder") == ["underwriting_in_progress", "underwriting_approved", "offer"]


def test_young_driver_approved_but_excess_exceeds_repair(tmp_path, photos):
    uw = FakeUnderwriting({"decision": "approve_with_conditions", "reasons": ["young driver excess applies"]})
    big = make_estimate(lines=(("front-door", "replace", "1028.00", "1656.00"),
                               ("front-door", "paint", "420.00", "624.00"),
                               ("fender", "replace", "346.00", "663.00"), ("headlight", "replace", "554.00", "780.00")))
    s = make_services(tmp_path, FakeDamage(big), underwriting=uw)
    run = Run(s, report(photos, policy_number="POL-1006", vehicle_registration="SNE7732H", driver_name="Ethan Wong"))
    rules = {r["rule"] for r in run.state["route"]["all_rules"]}
    assert {"young_driver", "inexperienced_driver", "estimate_above_stp_limit"} <= rules
    assert run.state["status"] == "closed_below_excess" and run.state["offer"]["excess"] == "6000.00"
    assert not s.workshops.tenders
    assert run.kinds("policyholder") == ["underwriting_in_progress", "below_excess"]


def test_underwriting_decline_is_communicated(tmp_path, photos):
    uw = FakeUnderwriting({"decision": "decline", "reasons": ["premium overdue 45 days, grace period 30 days"],
                           "customer_reasons": ["a premium was unpaid for more than 30 days"]})
    s = make_services(tmp_path, FakeDamage(make_estimate()), underwriting=uw)
    run = Run(s, report(photos, policy_number="POL-1003", vehicle_registration="SGX5520K", driver_name="Priya Nair"))
    assert run.state["status"] == "declined"
    text = s.notifier.messages[-1]["text"]
    assert "more than 30 days" in text and "grace period" not in text   # internal reasons stay internal


def test_watch_list_message_never_mentions_the_watch_list(tmp_path, photos):
    s = make_services(tmp_path, FakeDamage(make_estimate()))
    Run(s, report(photos, policy_number="POL-1007", vehicle_registration="GBE6610T", driver_name="Faizal Hamid"))
    to_customer = " ".join(m["text"] for m in s.notifier.messages if m["to"].startswith("policyholder"))
    assert "watch" not in to_customer.lower()


# ---------------------------------------------------------------- more photos (3.3)

def test_no_damage_detected_asks_for_photos_then_continues(tmp_path, photos):
    clock = FakeClock()
    damage = FakeDamage(make_estimate(lines=(), status="no_damage_detected"), make_estimate())
    s = make_services(tmp_path, damage, clock=clock)
    run = Run(s, report(photos))
    assert run.state["status"] == "awaiting_photos" and run.waiting["waiting_for"] == "photos"
    make_photos(tmp_path / "photos", names=("p3.jpg",), shade=200)
    clock.advance(20)
    run.send({"type": "photos", "photo_paths": ["p3.jpg"], "submitted_at": clock().isoformat()})
    assert run.state["status"] == "offered"
    assert damage.calls[-1][2] == ["p1.jpg", "p2.jpg", "p3.jpg"]
    assert run.state["sla"]["started_at"] == clock().isoformat()     # the hour restarts at the last photo


def test_too_few_photos_then_human_after_two_requests(tmp_path):
    one = make_photos(tmp_path / "photos", names=("only.jpg",))
    run = Run(make_services(tmp_path, FakeDamage(make_estimate())), report(one))
    assert run.state["route"]["outcome"] == "more_photos"
    run.send({"type": "photos", "photo_paths": []})
    assert run.state["status"] == "awaiting_photos"
    run.send({"type": "photos", "photo_paths": []})
    assert run.state["status"] == "human_review"


# ---------------------------------------------------------------- the policy itself

def test_policy_document_states_the_rule_file_values():
    text = (ROOT / "policies" / "claims_handler_policy.md").read_text()
    p = load_claims_policy(ROOT / "policies" / "claims_handler_policy.yaml")
    expected = [f"SGD {p.stp_max_estimate_high:,.0f}", f"SGD {p.underwriting_max_estimate_high:,.0f}",
                f"{p.total_loss_share:.0%}", f"{p.min_mean_damage_confidence}", f"{p.max_report_delay_hours:.0f} hours",
                f"{p.new_policy_days} days", f"{p.offer_window_minutes} minutes", f"{p.choice_window_minutes} minutes",
                f"at least {p.min_photos} and at most {p.max_photos}", f"up to {p.tender_first_round_size} panel",
                "30%", f"Version {p.policy_version}"]
    assert [e for e in expected if e not in text] == []


def test_sections_parse_with_titles():
    sections = {s.section_id: s for s in load_sections(ROOT / "policies" / "claims_handler_policy.md")}
    assert {"3.2", "4.1", "4.2", "5.2", "6.1", "6.2", "6.3", "7.1", "8.4", "9.1"} <= set(sections)
    assert sections["6.1"].title == "Routing: Straight-through criteria"
    assert sections["6.1"].policy_version == "0.1.0"


def test_message_guard_keeps_amounts_exact():
    base = template("below_excess", {"claim_id": "CB-1", "repair_amount": "420.00", "excess": "500.00"})
    assert guard(base, base)
    assert not guard(base.replace("420.00", "400.00"), base)
    assert not guard(base + " You may also get SGD 50.00 back.", base)
    assert re.search(r"SGD 500\.00", base)


def test_the_desk_has_controls_for_every_wait_of_the_claim_agent():
    """The desk draws buttons by the interrupt's waiting_for name. A name it does not know leaves the claim stuck
    on screen (this happened with workshop_choice), so every name the graph uses must appear in the desk."""
    import re
    graph = (ROOT / "agents" / "claim_agent" / "graph.py").read_text()
    desk = (ROOT / "ui" / "desk.py").read_text()
    waits = set(re.findall(r'"waiting_for": "([a-z_]+)"', graph))
    assert waits and {w for w in waits if f'"{w}"' not in desk.split("async def actions", 1)[1]} == set()
