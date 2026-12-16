"""In-process stand-ins for the MCP servers and A2A agents, built on the servers' real stores.

The agents call these exactly as they call the MCP clients in agents/clients.py, so a test runs the
whole system's logic without starting a process.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from agents.claim_agent.policy_text import SectionLookup, load_sections
from agents.claim_agent.services import OutboxNotifier, ServiceError
from agents.finance_agent.graph import FinanceAgent, FinanceServices
from agents.finance_agent.rules import load_payment_policy
from agents.finance_agent.store import FinanceStore
from claim_fakes import ROOT, FakeClock, StorePolicyAdmin
from mcp_servers.common import InputError
from mcp_servers.invoices.server import InvoiceStore
from mcp_servers.payments.server import PaymentStore
from mcp_servers.policy_admin.data import initialise_database
from mcp_servers.policy_admin.store import PolicyStore
from mcp_servers.workshops.store import WorkshopStore


def _wrap(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except InputError as exc:
        raise ServiceError(str(exc)) from exc


class InProcWorkshops:
    def __init__(self, store: WorkshopStore) -> None:
        self.store = store

    async def panel(self, vehicle_class):
        return [{k: w[k] for k in ("workshop_id", "name", "area")}
                for w in _wrap(self.store.list_panel, vehicle_class)["workshops"]]

    async def get_workshop(self, workshop_id):
        return _wrap(self.store.get_workshop, workshop_id)

    async def send_tender(self, workshop, tender):
        _wrap(self.store.send_tender, tender["claim_id"], workshop["workshop_id"], tender["round"], tender)


class InProcInvoices:
    def __init__(self, store: InvoiceStore) -> None:
        self.store = store

    async def submit(self, claim_id, submitted_by, invoice):
        return _wrap(self.store.submit, claim_id, submitted_by, invoice)

    async def get(self, invoice_id):
        return _wrap(self.store.get, invoice_id)

    async def list(self, claim_id):
        return _wrap(self.store.list, claim_id)["invoices"]


class InProcPayments:
    def __init__(self, store: PaymentStore, clock) -> None:
        self.store, self.clock = store, clock

    async def get_payee(self, payee_id):
        return _wrap(self.store.get_payee, payee_id)

    async def verify_payee(self, payee_id, verified_by):
        return _wrap(self.store.record_verification, payee_id, verified_by)

    async def create_payment(self, claim_id, invoice_id, payee_id, amount, approved_by):
        return _wrap(self.store.create_payment, claim_id, invoice_id, payee_id, amount, approved_by,
                     today=self.clock().date())

    async def list(self, claim_id="", payee_id=""):
        return _wrap(self.store.list_payments, claim_id or None, payee_id or None)["payments"]


class InProcFinance:
    """The Finance Agent called in-process (same interface as agents.clients.A2AFinance)."""

    def __init__(self, agent: FinanceAgent) -> None:
        self.agent = agent

    async def handover(self, assessment):
        return self.agent.register_payable(assessment)

    async def request(self, **request):
        return await self.agent.handle(request)


class System:
    """Every store, adapter and the Finance Agent, sharing one clock and one outbox."""

    def __init__(self, tmp: Path, clock: FakeClock | None = None, retriever=None) -> None:
        self.clock = clock or FakeClock()
        initialise_database(tmp / "policy.db")
        self.policy_store = PolicyStore(tmp / "policy.db")
        self.workshop_store = WorkshopStore(tmp / "workshops.db")
        self.invoice_store = InvoiceStore(tmp / "invoices.db")
        self.payment_store = PaymentStore(tmp / "payments.db")
        self.notifier = OutboxNotifier()
        self.workshops = InProcWorkshops(self.workshop_store)
        self.invoices = InProcInvoices(self.invoice_store)
        self.payments = InProcPayments(self.payment_store, self.clock)
        self.finance_services = FinanceServices(
            policy=load_payment_policy(ROOT / "policies" / "financial_payment_policy.yaml"),
            retriever=retriever or SectionLookup(load_sections(ROOT / "policies" / "financial_payment_policy.md")),
            store=FinanceStore(tmp / "finance.db"), invoices=self.invoices, payments=self.payments,
            workshops=self.workshops, policy_admin=StorePolicyAdmin(self.policy_store), notifier=self.notifier,
            clock=self.clock)
        self.finance = FinanceAgent(self.finance_services)


def q(value) -> str:
    return str(Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP))


def make_invoice(claim_id: str, lines, *, issuer_id: str = "WS-02", issuer_name: str = "Kaki Bukit Auto Body",
                 gst_registered: bool = True, number: str = "INV-0001", invoice_date: str = "2026-12-15",
                 paid: bool = False, gst: str | None = None, total: str | None = None) -> dict[str, Any]:
    subtotal = sum(Decimal(a) for _, _, a in lines)
    tax = Decimal(gst) if gst is not None else (subtotal * Decimal("0.09") if gst_registered else Decimal(0))
    return {"invoice_number": number, "invoice_date": invoice_date, "claim_id": claim_id, "currency": "SGD",
            "issuer": {"type": "workshop", "id": issuer_id, "name": issuer_name, "gst_registered": gst_registered},
            "lines": [{"part": p, "operation": o, "amount": q(a)} for p, o, a in lines],
            "subtotal": q(subtotal), "gst": q(tax), "total": total or q(subtotal + Decimal(q(tax))), "paid": paid}


APPROVED = [{"part": "fender", "operation": "repair", "range": ["220.00", "334.00"]},
            {"part": "fender", "operation": "paint", "range": ["260.00", "414.00"]},
            {"part": "headlight", "operation": "replace", "range": ["492.00", "681.00"]}]


def make_payable(claim_id: str = "CB-F1", kind: str = "panel_repair", *, policy: str = "POL-1001",
                 ph: str = "PH-001", workshop: str = "WS-02", repair_amount: str = "1345.00", excess: str = "500.00",
                 conditions=(), plate: str = "SKP3168L", driver: str = "Lim Mei Ling") -> dict[str, Any]:
    return {"claim_id": claim_id, "kind": kind, "policy_number": policy, "policyholder_id": ph,
            "workshop": {"workshop_id": workshop, "name": "x", "area": "y"} if kind == "panel_repair" else None,
            "currency": "SGD", "approved_lines": APPROVED, "repair_amount": repair_amount, "excess": excess,
            "insurer_pays": q(Decimal(repair_amount) - Decimal(excess)), "conditions": list(conditions),
            "vehicle_registration": plate, "driver_name": driver, "accident_date": "2026-12-15",
            "booked_at": "2026-12-15T09:30:00+08:00", "route": "stp", "policy_version": "claims-handler-policy@0.1.0"}
