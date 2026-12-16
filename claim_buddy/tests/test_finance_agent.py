"""The Finance Agent: the payment policy's rules, its graph, the officer actions and its A2A service."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from decimal import Decimal

import pytest

pytest.importorskip("langgraph", reason="the agents run in the course environment (.venv)")

import uvicorn

from agents.claim_agent.policy_text import load_sections
from agents.clients import A2AFinance
from agents.finance_agent.a2a_server import create_app
from agents.finance_agent.rules import load_payment_policy
from claim_fakes import ROOT, MissingSections
from system_fakes import System, make_invoice, make_payable

POLICY = load_payment_policy(ROOT / "policies" / "financial_payment_policy.yaml")
GOOD = [("fender", "repair", "300.00"), ("fender", "paint", "350.00"), ("headlight", "replace", "580.00")]  # 1340.70


@pytest.fixture
def system(tmp_path):
    return System(tmp_path)


def submit_and_process(system, claim_id, invoice, submitted_by="workshop:WS-02"):
    record = asyncio.run(system.invoices.submit(claim_id, submitted_by, invoice))
    return asyncio.run(system.finance.process_invoice(claim_id, record["invoice_id"]))


def register(system, **kw):
    result = system.finance.register_payable(make_payable(**kw))
    assert result["status"] == "awaiting_invoice", result
    return result


# ---------------------------------------------------------------- panel repair

def test_matching_panel_invoice_is_paid_less_the_excess(system):
    register(system)
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD))
    assert d["decision"] == "pay" and d["invoice_total"] == "1340.70" and d["amount_payable"] == "840.70"
    assert d["payment"]["payee_id"] == "WS-02" and d["payment"]["scheduled_for"] == "2026-12-16"
    assert {c["section"] for c in d["citations"]} == {"5.4", "10.1"}
    advice = system.notifier.messages[-1]
    assert advice["to"] == "workshop:WS-02" and "SGD 840.70" in advice["text"]
    assert system.finance.get_claim("CB-F1")["payable"]["status"] == "paid"


def test_the_same_invoice_twice_is_a_duplicate_and_a_second_invoice_is_referred(system):
    register(system)
    submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD))
    assert submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD))["decision"] == "reject"
    second = submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD[:1], number="INV-0002"))
    assert second["decision"] == "refer_to_human" and "already paid" in second["reasons"][0]
    assert len(asyncio.run(system.payments.list("CB-F1"))) == 1


@pytest.mark.parametrize("extra, decision", [("59.00", "pay"), ("120.00", "refer_to_human")])
def test_tolerance_is_the_lower_of_5_percent_and_200(system, extra, decision):
    register(system)   # approved 1345.00: tolerance 67.25
    lines = [*GOOD[:2], ("headlight", "replace", str(580 + float(extra) / 1.09))]
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", lines))
    assert d["decision"] == decision
    assert POLICY.tolerance(__import__("decimal").Decimal("10000")) == __import__("decimal").Decimal("200.00")


def test_unapproved_line_is_referred(system):
    register(system)
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", [*GOOD[:2], ("bonnet", "paint", "100.00")]))
    assert d["decision"] == "refer_to_human" and "bonnet paint" in d["reasons"][0]
    assert system.notifier.messages[-1]["to"] == "finance_officer"


@pytest.mark.parametrize("change, section", [
    (dict(issuer_id="WS-04", issuer_name="Jurong Panel and Paint"), "5.1"),
    (dict(gst="50.00"), "4.2"),
    (dict(total="9999.00"), "4.2"),
    (dict(invoice_date="2026-12-01"), "4.4"),
    (dict(invoice_date="2026-12-31"), "4.4"),
])
def test_invalid_invoices_are_rejected_with_the_reason(system, change, section):
    register(system)
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD, **change))
    assert d["decision"] == "reject" and section in {f["section"] for f in d["findings"]}
    assert system.notifier.messages[-1]["to"] == "workshop:WS-02"
    assert system.finance.get_claim("CB-F1")["payable"]["status"] == "awaiting_invoice"   # can resubmit


def test_invoice_for_another_claim_and_missing_fields_are_rejected(system):
    register(system)
    assert submit_and_process(system, "CB-F1", make_invoice("CB-OTHER", GOOD))["decision"] == "reject"
    broken = make_invoice("CB-F1", GOOD, number="INV-9")
    del broken["gst"]
    d = submit_and_process(system, "CB-F1", broken)
    assert d["decision"] == "reject" and "gst" in d["reasons"][0]


def test_below_excess_is_nothing_payable(system):
    register(system)
    small = [("fender", "repair", "300.00")]
    assert submit_and_process(system, "CB-F1", make_invoice("CB-F1", small))["decision"] == "nothing_payable"
    assert system.finance.get_claim("CB-F1")["payable"]["status"] == "closed_nothing_payable"


def test_unverified_bank_account_is_held_until_verified(system):
    register(system, workshop="WS-05")
    inv = make_invoice("CB-F1", GOOD, issuer_id="WS-05", issuer_name="Tampines Autocraft")
    d = submit_and_process(system, "CB-F1", inv, submitted_by="workshop:WS-05")
    assert d["decision"] == "hold" and "bank account" in system.notifier.messages[-2]["text"]
    asyncio.run(system.payments.verify_payee("WS-05", "A. Tan"))
    again = asyncio.run(system.finance.process_invoice("CB-F1", d["invoice_id"]))
    assert again["decision"] == "pay"


def test_payment_above_the_limit_needs_a_named_approver(system):
    register(system, repair_amount="7000.00")
    big = [("fender", "repair", "2000.00"), ("fender", "paint", "1500.00"), ("headlight", "replace", "2900.00")]
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", big))          # 6976.00 - 500 = 6476.00
    assert d["decision"] == "awaiting_approval"
    assert system.finance.get_claim("CB-F1")["payable"]["status"] == "awaiting_approval"
    refused = asyncio.run(system.finance.approve_payment("CB-F1", d["invoice_id"], ""))
    assert refused["status"] == "refused"
    done = asyncio.run(system.finance.approve_payment("CB-F1", d["invoice_id"], "B. Lim"))
    assert done["rerun"]["decision"] == "pay" and done["rerun"]["payment"]["approved_by"] == "B. Lim"


# ---------------------------------------------------------------- officer payment (9.3)

def officer_pay(system, claim_id, invoice_id, officer="A. Tan", reason="checked with the workshop"):
    return asyncio.run(system.finance.officer_payment(claim_id, invoice_id, officer, reason))


def test_officer_can_pay_a_referred_invoice_at_the_rule_amount(system):
    register(system)
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", [*GOOD, ("bonnet", "paint", "100.00")]))
    assert d["decision"] == "refer_to_human"
    paid = officer_pay(system, "CB-F1", d["invoice_id"])
    assert paid["decision"] == "pay" and paid["amount_payable"] == str(Decimal(paid["invoice_total"]) - Decimal("500.00"))
    assert paid["payment"]["approved_by"] == "A. Tan" and "9.3" in {c["section"] for c in paid["citations"]}
    assert any(f["effect"] == "authorised" and "checked with the workshop" in f["reason"] for f in paid["findings"])
    claim = system.finance.get_claim("CB-F1")
    assert claim["payable"]["status"] == "paid" and claim["authorisations"][d["invoice_id"]]["by"] == "A. Tan"
    assert officer_pay(system, "CB-F1", d["invoice_id"])["status"] == "refused"        # 9.2: paid once


def test_officer_payment_needs_a_name_and_a_reason(system):
    register(system)
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", [*GOOD, ("bonnet", "paint", "100.00")]))
    assert officer_pay(system, "CB-F1", d["invoice_id"], officer="")["status"] == "refused"
    assert officer_pay(system, "CB-F1", d["invoice_id"], reason="")["status"] == "refused"
    assert asyncio.run(system.payments.list("CB-F1")) == []


def test_officer_payment_does_not_override_an_unverified_account_or_a_rejection(system):
    register(system, workshop="WS-05")
    inv = make_invoice("CB-F1", GOOD, issuer_id="WS-05", issuer_name="Tampines Autocraft")
    d = submit_and_process(system, "CB-F1", inv, submitted_by="workshop:WS-05")
    assert officer_pay(system, "CB-F1", d["invoice_id"])["decision"] == "hold"           # 7.1 still applies
    register(system, claim_id="CB-F2")
    bad = submit_and_process(system, "CB-F2", make_invoice("CB-F2", GOOD, gst="50.00"))
    assert officer_pay(system, "CB-F2", bad["invoice_id"])["decision"] == "reject"       # 4.2 still applies
    assert asyncio.run(system.payments.list("CB-F1")) == [] and asyncio.run(system.payments.list("CB-F2")) == []


# ---------------------------------------------------------------- underwriting conditions (8)

def test_overdue_premium_holds_until_released(system):
    register(system, policy="POL-1004", ph="PH-004", plate="SLH8803E", driver="Marcus Teo",
             conditions=[{"code": "hold_until_premium_paid", "owner": "finance", "text": "Hold"}])
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD))
    assert d["decision"] == "hold" and d["findings"][-1]["rule"] == "premium_unpaid"
    assert "final check" in system.notifier.messages[-2]["text"]      # the workshop is not told why
    released = asyncio.run(system.finance.release_hold("CB-F1", "hold_until_premium_paid", "A. Tan"))
    assert released["rerun"]["decision"] == "pay"


def test_unnamed_driver_licence_check_holds_until_released(system):
    register(system, conditions=[{"code": "hold_until_licence_checked", "owner": "finance", "text": "Hold"}])
    assert submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD))["decision"] == "hold"
    assert asyncio.run(system.finance.release_hold("CB-F1", "something_else", "A. Tan"))["status"] == "refused"
    assert asyncio.run(system.finance.release_hold("CB-F1", "hold_until_licence_checked", "A. Tan"))["rerun"][
        "decision"] == "pay"


# ---------------------------------------------------------------- reimbursement (6)

def test_reimbursement_has_no_cap_and_allows_a_different_operation(system):
    register(system, kind="reimbursement")
    own = [("fender", "replace", "4000.00"), ("headlight", "replace", "900.00")]   # far above the 1,345 offer
    inv = make_invoice("CB-F1", own, issuer_id=None, issuer_name="Own Choice Garage", paid=True)
    d = submit_and_process(system, "CB-F1", inv, submitted_by="policyholder:PH-001")
    assert d["decision"] == "pay" and d["amount_payable"] == "4841.00"          # 5341.00 - 500
    assert d["payment"]["payee_id"] == "PH-001" and {c["section"] for c in d["citations"]} == {"6.3", "10.1"}
    assert "your excess" in system.notifier.messages[-1]["text"]


def test_reimbursement_needs_a_paid_invoice_and_assessed_parts(system):
    register(system, kind="reimbursement")
    unpaid = make_invoice("CB-F1", GOOD, issuer_name="Own Choice Garage", issuer_id=None)
    assert submit_and_process(system, "CB-F1", unpaid, "policyholder:PH-001")["decision"] == "reject"
    extra = make_invoice("CB-F1", [*GOOD, ("bonnet", "repair", "200.00")], issuer_id=None,
                         issuer_name="Own Choice Garage", paid=True, number="INV-0007")
    assert submit_and_process(system, "CB-F1", extra, "policyholder:PH-001")["decision"] == "refer_to_human"


def test_reimbursement_to_a_policyholder_without_an_account_is_held(system):
    register(system, kind="reimbursement", ph="PH-003", policy="POL-1003")
    inv = make_invoice("CB-F1", GOOD, issuer_id=None, issuer_name="Own Choice Garage", paid=True)
    assert submit_and_process(system, "CB-F1", inv, "policyholder:PH-003")["decision"] == "hold"


# ---------------------------------------------------------------- handover and fallbacks

def test_incomplete_handover_is_referred(system):
    bad = make_payable()
    del bad["approved_lines"]
    assert system.finance.register_payable(bad)["status"] == "referred"


def test_invoice_for_an_unknown_claim_is_rejected(system):
    d = submit_and_process(system, "CB-NONE", make_invoice("CB-NONE", GOOD))
    assert d["decision"] == "reject" and "no payable" in d["reasons"][0]


def test_missing_policy_section_means_refer(tmp_path):
    system = System(tmp_path, retriever=MissingSections())
    register(system)
    d = submit_and_process(system, "CB-F1", make_invoice("CB-F1", GOOD))
    assert d["decision"] == "refer_to_human" and d["superseded"] == "pay"
    assert asyncio.run(system.payments.list("CB-F1")) == []


def test_policy_document_states_the_rule_file_values():
    text = (ROOT / "policies" / "financial_payment_policy.md").read_text()
    expected = [f"Version {POLICY.policy_version}", f"{POLICY.tolerance_percent}% of the approved amount",
                f"SGD {POLICY.tolerance_cap:,.0f}", f"SGD {POLICY.arithmetic_tolerance}", f"SGD {POLICY.gst_tolerance}",
                f"{POLICY.gst_rate * 100:.0f}% of the subtotal", f"up to SGD {POLICY.auto_pay_limit:,.0f}"]
    assert [e for e in expected if e not in text] == []
    assert {"3.1", "4.2", "5.3", "6.3", "7.1", "8.1", "8.2", "9.1", "9.3", "10.1", "11.2"} <= {
        s.section_id for s in load_sections(ROOT / "policies" / "financial_payment_policy.md")}


# ---------------------------------------------------------------- over A2A

@pytest.fixture
def finance_url(system):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"
    server = uvicorn.Server(uvicorn.Config(create_app(system.finance, url=url), host="127.0.0.1", port=port,
                                           log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield url
    server.should_exit = True
    thread.join(timeout=5)


def test_a2a_register_and_process(system, finance_url):
    client = A2AFinance(finance_url)
    assert asyncio.run(client.handover(make_payable()))["status"] == "awaiting_invoice"
    record = asyncio.run(system.invoices.submit("CB-F1", "workshop:WS-02", make_invoice("CB-F1", GOOD)))
    result = asyncio.run(client.request(action="process_invoice", claim_id="CB-F1", invoice_id=record["invoice_id"]))
    assert result["decision"] == "pay"
    assert asyncio.run(client.request(action="list_payables"))["payables"][0]["status"] == "paid"
