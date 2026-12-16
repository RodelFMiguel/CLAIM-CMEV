"""Finance Agent: records payables from the Claim Agent, matches invoices to them and pays under the
Financial Payment Policy.

Invoice processing is a LangGraph graph:

    load ─ gather ─ assess ─ cite ─ execute ─ advise ─ END

  load      the payable (Finance's own store) and the invoice (invoice MCP server)
  gather    the payee account (payments), the workshop's GST registration (workshops), the premium
            today when a hold depends on it (policy admin), payments already made, releases, approvals
  assess    rules.assess_invoice(): Python, no language model
  cite      retrieves each policy section the decision rests on; a missing one means refer (11.2)
  execute   schedules the payment (payments MCP) and updates the payable
  advise    tells the payee or the submitter, through the notifications server and the guardrail

The other actions (register a payable, release a hold, approve a payment, show a claim) are plain
functions on FinanceAgent; the A2A service (a2a_server.py) exposes all of them.
"""

from __future__ import annotations

import asyncio
import operator
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import defaults
from typing import Annotated, Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.claim_agent.messages import sgd
from agents.claim_agent.policy_text import PolicyRetriever, make_retriever
from agents.claim_agent.services import McpPolicyService, SafeRetriever, ServiceError
from agents.guardrails import GuardedNotifier

from .rules import PaymentPolicy, assess_invoice, check_payable, load_payment_policy
from .store import FinanceStore

BUDDY_ROOT = Path(__file__).resolve().parents[2]
SGT = timezone(timedelta(hours=8))
HOLD_CODES = ("hold_until_premium_paid", "hold_until_licence_checked")
STATUS = {"pay": "paid", "nothing_payable": "closed_nothing_payable", "hold": "on_hold",
          "awaiting_approval": "awaiting_approval", "refer_to_human": "referred", "reject": "awaiting_invoice"}


@dataclass
class FinanceServices:
    policy: PaymentPolicy
    retriever: PolicyRetriever
    store: FinanceStore
    invoices: Any          # agents.clients.McpInvoices
    payments: Any          # agents.clients.McpPayments
    workshops: Any         # agents.clients.McpWorkshopNetwork
    policy_admin: Any      # McpPolicyService
    notifier: Any          # McpNotifier or OutboxNotifier
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(SGT).replace(microsecond=0))


def default_finance_services() -> FinanceServices:
    from agents.clients import McpInvoices, McpNotifier, McpPayments, McpWorkshopNetwork, url

    md = BUDDY_ROOT / "policies" / "financial_payment_policy.md"
    mode = defaults.retriever_mode()
    persist = Path(os.getenv("CLAIM_BUDDY_CHROMA_DIR", BUDDY_ROOT / "data" / "chroma_claims_policy"))
    db = Path(os.getenv("CLAIM_BUDDY_FINANCE_DB", BUDDY_ROOT / "data" / "finance.db"))
    return FinanceServices(
        policy=load_payment_policy(BUDDY_ROOT / "policies" / "financial_payment_policy.yaml"),
        retriever=SafeRetriever(lambda: make_retriever(md, mode, persist, collection="financial_payment_policy"), mode),
        store=FinanceStore(db), invoices=McpInvoices(), payments=McpPayments(), workshops=McpWorkshopNetwork(),
        policy_admin=McpPolicyService(url("policy")), notifier=McpNotifier(sender="finance_agent"))


class InvoiceState(TypedDict, total=False):
    claim_id: str
    invoice_id: str
    row: dict[str, Any] | None          # the payable as stored
    record: dict[str, Any]              # the invoice as stored by the invoice server
    ctx: dict[str, Any]
    stop: dict[str, Any]                # a decision made before the rules could run
    decision: dict[str, Any]
    citations: list[dict[str, str]]
    payment: dict[str, Any] | None
    advice: list[dict[str, str]]
    audit: Annotated[list[dict[str, Any]], operator.add]


def advice_text(claim_id: str, decision: dict[str, Any], kind: str, to_payee: bool, payment: dict[str, Any] | None) -> str:
    d = decision
    number = d.get("invoice_number") or d.get("invoice_id")
    if d["decision"] == "pay":
        who = "the excess paid to you by the policyholder" if kind == "panel_repair" else "your excess"
        return (f"Claim {claim_id}: payment advice. We will pay {sgd(d['amount_payable'])} for invoice {number} "
                f"in the payment run on {payment['scheduled_for']}. Invoice total {sgd(d['invoice_total'])}, less "
                f"{who} of {sgd(d['excess'])}. Reference {payment['reference']}.")
    if d["decision"] == "nothing_payable":
        return (f"Claim {claim_id}: invoice {number} totals {sgd(d['invoice_total'])}, which does not exceed the "
                f"excess of {sgd(d['excess'])}, so nothing is payable. The claim payment is closed.")
    if d["decision"] == "reject":
        return (f"Claim {claim_id}: we cannot accept invoice {number}. " + "; ".join(d["reasons"]) +
                ". Please correct it and submit it again.")
    if d["decision"] == "hold":
        if any(f["rule"] in ("no_account", "account_not_verified") for f in d["findings"]) and to_payee:
            return (f"Claim {claim_id}: invoice {number} is approved for {sgd(d['amount_payable'])}, but we need "
                    f"to verify your bank account before paying. Our finance team will contact you.")
        return (f"Claim {claim_id}: invoice {number} is approved for {sgd(d['amount_payable'])}. Payment is waiting "
                f"for a final check, and we will pay as soon as it is complete.")
    return f"Claim {claim_id}: invoice {number} is being reviewed by our finance team. We will update you shortly."


def build_invoice_graph(s: FinanceServices, checkpointer: Any = None):
    notifier = s.notifier if isinstance(s.notifier, GuardedNotifier) else GuardedNotifier(s.notifier)

    def audit(node: str, event: str, /, **detail: Any) -> list[dict[str, Any]]:
        return [{"at": s.clock().isoformat(), "node": node, "event": event, **detail}]

    def stop(decision: str, reason: str, sections: list[str], invoice_id: str | None) -> dict[str, Any]:
        return {"decision": decision, "reasons": [reason], "invoice_id": invoice_id, "invoice_number": None,
                "invoice_total": None, "excess": None, "amount_payable": None, "payee_id": None, "findings": [],
                "required_sections": sections, "policy_version": s.policy.version_tag}

    async def load(state: InvoiceState) -> dict[str, Any]:
        claim_id, invoice_id = state["claim_id"], state["invoice_id"]
        row = s.store.get(claim_id)
        if row is None:
            return {"row": None, "stop": stop("reject", f"no payable recorded for claim {claim_id}", ["3.1"], invoice_id),
                    "audit": audit("load", "no_payable")}
        try:
            record = await s.invoices.get(invoice_id)
        except ServiceError as exc:
            return {"row": row, "stop": stop("refer_to_human", f"invoice server unavailable: {exc}", [], invoice_id),
                    "audit": audit("load", "invoice_unavailable", error=str(exc))}
        return {"row": row, "record": record, "audit": audit("load", "loaded", status=row["status"])}

    async def gather(state: InvoiceState) -> dict[str, Any]:
        if state.get("stop"):
            return {}
        payable = state["row"]["payable"]
        panel = payable["kind"] == "panel_repair"
        payee_id = payable["workshop"]["workshop_id"] if panel else payable["policyholder_id"]
        codes = {c.get("code") for c in payable.get("conditions") or []}
        today = s.clock().date().isoformat()
        calls: dict[str, Any] = {"payee": s.payments.get_payee(payee_id), "payments": s.payments.list(payable["claim_id"])}
        if panel:
            calls["workshop"] = s.workshops.get_workshop(payee_id)
        if "hold_until_premium_paid" in codes:
            calls["premium"] = s.policy_admin.get_cover_facts(payable["policy_number"], today,
                                                              payable["vehicle_registration"], payable["driver_name"])
        results = dict(zip(calls, await asyncio.gather(*calls.values(), return_exceptions=True)))
        errors = {k: str(v) for k, v in results.items() if isinstance(v, Exception) and k != "premium"}
        if errors:
            return {"stop": stop("refer_to_human", f"finance facts unavailable: {errors}", [], state["invoice_id"]),
                    "audit": audit("gather", "facts_unavailable", errors=errors)}
        premium = results.get("premium")
        ctx = {"payable": payable, "record": state["record"], "payee": results["payee"],
               "payments": results["payments"], "today": s.clock().date(),
               "workshop_gst_registered": (results.get("workshop") or {}).get("gst_registered"),
               "premium": None if isinstance(premium, Exception) else premium,
               "released": set(s.store.releases(payable["claim_id"])),
               "approved_invoices": set(s.store.approvals(payable["claim_id"])),
               "authorised_invoices": s.store.authorisations(payable["claim_id"])}
        return {"ctx": ctx, "audit": audit("gather", "facts_read", payee=payee_id)}

    async def assess(state: InvoiceState) -> dict[str, Any]:
        decision = state["stop"] if state.get("stop") else assess_invoice(state["ctx"], s.policy)
        return {"decision": decision, "audit": audit("assess", "decided", decision=decision["decision"],
                                                     rules=[f["rule"] for f in decision["findings"]])}

    async def cite(state: InvoiceState) -> dict[str, Any]:
        decision = state["decision"]
        citations, missing = [], []
        for section_id in decision["required_sections"]:
            found = s.retriever.find(section_id, f"payment policy {section_id}: " + "; ".join(decision["reasons"]))
            (citations.append(found.citation()) if found else missing.append(section_id))
        if missing and decision["decision"] != "refer_to_human":
            decision = {**decision, "decision": "refer_to_human", "superseded": decision["decision"],
                        "reasons": [f"policy section(s) {', '.join(missing)} could not be retrieved (11.2)"]}
        return {"decision": decision, "citations": citations,
                "audit": audit("cite", "cited", sections=[c["section"] for c in citations], missing=missing)}

    async def execute(state: InvoiceState) -> dict[str, Any]:
        decision, claim_id = state["decision"], state["claim_id"]
        payment = None
        if decision["decision"] == "pay":
            authorised = s.store.authorisations(claim_id).get(state["invoice_id"])
            approver = (authorised or {}).get("by") or s.store.approvals(claim_id).get(state["invoice_id"], "finance_agent")
            try:
                payment = await s.payments.create_payment(claim_id, state["invoice_id"], decision["payee_id"],
                                                          decision["amount_payable"], approver)
            except ServiceError as exc:   # the payments server refused or is down: a person takes over
                decision = {**decision, "decision": "refer_to_human", "superseded": "pay",
                            "reasons": [f"payment could not be scheduled: {exc}"]}
        if state.get("row"):
            s.store.set_status(claim_id, STATUS[decision["decision"]], state["invoice_id"])
        s.store.record_decision(claim_id, state["invoice_id"], {**decision, "payment": payment,
                                                                "citations": state.get("citations")})
        return {"decision": decision, "payment": payment,
                "audit": audit("execute", "recorded", decision=decision["decision"],
                               payment_id=(payment or {}).get("payment_id"))}

    async def advise(state: InvoiceState) -> dict[str, Any]:
        decision, claim_id = state["decision"], state["claim_id"]
        record = state.get("record") or {}
        row = state.get("row") or {}
        kind = row.get("kind", "panel_repair")
        submitter = record.get("submitted_by", "")
        payee = (f"workshop:{decision['payee_id']}" if decision.get("payee_id", "") and decision["payee_id"].startswith("WS-")
                 else f"policyholder:{decision['payee_id']}" if decision.get("payee_id") else "")
        to = payee if decision["decision"] == "pay" else submitter
        sent = []
        if to.startswith(("workshop:", "policyholder:")):
            text = advice_text(claim_id, decision, kind, to == payee, state.get("payment"))
            try:
                await notifier.send(to, f"finance_{decision['decision']}", text, claim_id, "template")
                sent.append({"to": to, "kind": f"finance_{decision['decision']}"})
            except ServiceError:
                pass   # the decision stands; the advice can be re-sent from the record
        if decision["decision"] in ("refer_to_human", "awaiting_approval", "hold"):
            try:
                await notifier.send("finance_officer", f"finance_{decision['decision']}",
                                    f"Claim {claim_id}, invoice {state['invoice_id']}: {decision['decision']}. "
                                    + "; ".join(decision["reasons"]), claim_id, "template")
                sent.append({"to": "finance_officer", "kind": f"finance_{decision['decision']}"})
            except ServiceError:
                pass
        return {"advice": sent, "audit": audit("advise", "advised", to=[m["to"] for m in sent])}

    g = StateGraph(InvoiceState)
    for name, fn in (("load", load), ("gather", gather), ("assess", assess), ("cite", cite), ("execute", execute),
                     ("advise", advise)):
        g.add_node(name, fn)
    g.add_edge(START, "load")
    for a, b in (("load", "gather"), ("gather", "assess"), ("assess", "cite"), ("cite", "execute"),
                 ("execute", "advise"), ("advise", END)):
        g.add_edge(a, b)
    return g.compile(checkpointer=checkpointer)


class FinanceAgent:
    """Every Finance action. process_invoice runs the graph; the rest are record-keeping."""

    def __init__(self, services: FinanceServices) -> None:
        self.s = services
        self.graph = build_invoice_graph(services)

    def register_payable(self, payable: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payable, dict):
            return {"status": "referred", "reasons": ["handover is not a JSON object (3.1)"]}
        missing = check_payable(payable)
        if missing:
            return {"status": "referred", "claim_id": payable.get("claim_id"),
                    "reasons": [f"handover missing {', '.join(missing)} (3.1)"]}
        existing = self.s.store.get(payable["claim_id"])
        if existing and existing["status"] == "paid":
            return {"status": "referred", "claim_id": payable["claim_id"],
                    "reasons": ["claim already paid; a second handover needs a finance officer (3.2)"]}
        self.s.store.put(payable)
        return {"status": "awaiting_invoice", "claim_id": payable["claim_id"], "payable_id": f"PBL-{payable['claim_id']}",
                "kind": payable["kind"], "replaced": existing is not None, "policy_version": self.s.policy.version_tag}

    async def process_invoice(self, claim_id: str, invoice_id: str) -> dict[str, Any]:
        state = await self.graph.ainvoke({"claim_id": claim_id, "invoice_id": invoice_id})
        return {**{k: v for k, v in state["decision"].items() if k != "required_sections"}, "claim_id": claim_id,
                "citations": state.get("citations") or [], "payment": state.get("payment"),
                "advice": state.get("advice") or [], "agent": "finance_agent"}

    async def _rerun(self, claim_id: str) -> dict[str, Any] | None:
        row = self.s.store.get(claim_id)
        if row and row["last_invoice_id"] and row["status"] in ("on_hold", "awaiting_approval"):
            return await self.process_invoice(claim_id, row["last_invoice_id"])
        return None

    async def release_hold(self, claim_id: str, code: str, released_by: str) -> dict[str, Any]:
        if code not in HOLD_CODES:
            return {"status": "refused", "reasons": [f"code must be one of {', '.join(HOLD_CODES)}"]}
        if not released_by:
            return {"status": "refused", "reasons": ["a release needs the officer's name (8.3)"]}
        if self.s.store.get(claim_id) is None:
            return {"status": "refused", "reasons": [f"no payable for {claim_id}"]}
        self.s.store.release(claim_id, code, released_by)
        return {"status": "released", "claim_id": claim_id, "code": code, "released_by": released_by,
                "rerun": await self._rerun(claim_id)}

    async def approve_payment(self, claim_id: str, invoice_id: str, approved_by: str) -> dict[str, Any]:
        if not approved_by:
            return {"status": "refused", "reasons": ["an approval needs the approver's name (9.1)"]}
        if self.s.store.get(claim_id) is None:
            return {"status": "refused", "reasons": [f"no payable for {claim_id}"]}
        self.s.store.approve(claim_id, invoice_id, approved_by)
        return {"status": "approved", "claim_id": claim_id, "invoice_id": invoice_id, "approved_by": approved_by,
                "rerun": await self._rerun(claim_id)}

    async def officer_payment(self, claim_id: str, invoice_id: str, officer: str, reason: str) -> dict[str, Any]:
        """Section 9.3: a named finance officer authorises payment of a referred, held or over-limit invoice.
        The invoice is then run through the same rules, so a rejection, an unverified payee or an earlier
        payment still stops it, and the amount is still the invoice total less the excess."""
        if not officer:
            return {"status": "refused", "reasons": ["an officer payment needs the officer's name (9.3)"]}
        if not reason:
            return {"status": "refused", "reasons": ["an officer payment needs a recorded reason (9.3)"]}
        row = self.s.store.get(claim_id)
        if row is None:
            return {"status": "refused", "reasons": [f"no payable for {claim_id}"]}
        if row["status"] == "paid":
            return {"status": "refused", "reasons": [f"{claim_id} is already paid (9.2)"]}
        invoice_id = invoice_id or row["last_invoice_id"]
        if not invoice_id:
            return {"status": "refused", "reasons": [f"no invoice has been submitted for {claim_id}"]}
        self.s.store.authorise(claim_id, invoice_id, officer, reason)
        result = await self.process_invoice(claim_id, invoice_id)
        return {**result, "status": "authorised", "authorised_by": officer}

    def get_claim(self, claim_id: str) -> dict[str, Any]:
        row = self.s.store.get(claim_id)
        return {"claim_id": claim_id, "payable": row, "decisions": self.s.store.decisions(claim_id),
                "releases": self.s.store.releases(claim_id), "approvals": self.s.store.approvals(claim_id),
                "authorisations": self.s.store.authorisations(claim_id)}

    def list_payables(self) -> dict[str, Any]:
        return {"payables": [{k: r[k] for k in ("claim_id", "kind", "status", "last_invoice_id", "updated_at")}
                             for r in self.s.store.all_payables()]}

    async def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """One A2A request: {"action": ..., ...}."""
        action = request.get("action")
        if action == "register_payable":
            return self.register_payable(request.get("payable"))
        if action == "process_invoice":
            return await self.process_invoice(str(request["claim_id"]), str(request["invoice_id"]))
        if action == "release_hold":
            return await self.release_hold(str(request["claim_id"]), str(request.get("code", "")),
                                           str(request.get("released_by", "")))
        if action == "approve_payment":
            return await self.approve_payment(str(request["claim_id"]), str(request["invoice_id"]),
                                              str(request.get("approved_by", "")))
        if action == "officer_payment":
            return await self.officer_payment(str(request["claim_id"]), str(request.get("invoice_id") or ""),
                                              str(request.get("officer", "")).strip(),
                                              str(request.get("reason", "")).strip())
        if action == "get_claim":
            return self.get_claim(str(request["claim_id"]))
        if action == "list_payables":
            return self.list_payables()
        raise ValueError("action must be register_payable, process_invoice, release_hold, approve_payment, "
                         "officer_payment, get_claim or list_payables")


def __getattr__(name: str) -> Any:
    """`graph` for Aegra (aegra.json): the invoice-processing graph, built on first access so that
    importing this module does not open the finance database."""
    if name == "graph":
        return build_invoice_graph(default_finance_services())
    raise AttributeError(name)
