"""The Finance Agent as an A2A service (course module 6 pattern).

    .venv/bin/python -m agents.finance_agent.a2a_server        # http://127.0.0.1:8302/

A request is one text part holding JSON with an "action":
  register_payable {payable}             from the Claim Agent when a repair is booked or self-sourced
  process_invoice  {claim_id, invoice_id} after an invoice is stored on the invoice server
  release_hold     {claim_id, code, released_by}     a finance officer releases a payment hold
  approve_payment  {claim_id, invoice_id, approved_by}  a finance approver approves above the limit
  get_claim        {claim_id}            payable, decisions, releases and approvals
  list_payables    {}
The reply is a task whose artifact "finance_result" holds the result as JSON.
Needs the invoice, payments, workshop, policy admin and notification MCP servers.
"""

from __future__ import annotations

import json
import os

import uvicorn
from a2a.helpers import new_task_from_user_message, new_text_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill, TaskState
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from agents import conversation_log as log
from agents.webpage import conversation_html, esc, page

from .graph import FinanceAgent, default_finance_services

HOST = os.getenv("FINANCE_A2A_HOST", "127.0.0.1")
PORT = int(os.getenv("FINANCE_A2A_PORT", "8302"))


class FinanceExecutor(AgentExecutor):
    def __init__(self, agent: FinanceAgent) -> None:
        self.agent = agent

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.update_status(state=TaskState.TASK_STATE_WORKING,
                                    message=new_text_message("Finance Agent is working on the request."))
        raw = " ".join(part.text for part in context.message.parts if part.text)
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("the request must be a JSON object")
            sender = str(context.message.metadata["sender"]) if "sender" in context.message.metadata else "caller"
            action = str(request.get("action", "request"))
            log.record(sender=sender, receiver=log.me(), channel="A2A", kind="request", subject=action, payload=request)
            with log.for_claim(log.claim_of(request)):
                result = await self.agent.handle(request)
            log.record(sender=log.me(), receiver=sender, channel="A2A", kind="reply", subject=action, payload=result,
                       claim_id=log.claim_of(request) or log.claim_of(result))
            await updater.add_artifact(name="finance_result",
                                       parts=[new_text_part(json.dumps(result, ensure_ascii=False, default=str),
                                                            media_type="application/json")])
            await updater.update_status(state=TaskState.TASK_STATE_COMPLETED,
                                        message=new_text_message(f"{request.get('action')} done"))
            print(f"Finance Agent: {request.get('action')} {request.get('claim_id') or (request.get('payable') or {}).get('claim_id', '')}"
                  f" -> {result.get('decision') or result.get('status')}")
        except Exception as exc:  # noqa: BLE001 - the caller treats a failed task as no answer
            await updater.update_status(state=TaskState.TASK_STATE_FAILED,
                                        message=new_text_message(f"Finance failed: {type(exc).__name__}: {exc}"))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("Finance requests are answered in seconds; cancellation is not supported.")


STATUS_LABEL = {"awaiting_invoice": "awaiting invoice", "on_hold": "on hold", "awaiting_approval": "awaiting approval",
                "paid": "paid", "referred": "referred", "closed_nothing_payable": "nothing payable"}


def _dashboard_html(agent: FinanceAgent, notes: dict[str, str] | None = None) -> str:
    notes = notes or {}
    payables = agent.s.store.all_payables()
    counts: dict[str, int] = {}
    for p in payables:
        counts[p["status"]] = counts.get(p["status"], 0) + 1
    stats = "".join(f"<span class='stat'><b>{esc(n)}</b>{esc(STATUS_LABEL.get(k, k))}</span>"
                    for k, n in counts.items()) or "<span class='muted'>No payables registered yet.</span>"
    sections = []
    for p in payables:
        detail = agent.get_claim(p["claim_id"])
        releases = ", ".join(f"{code} by {by}" for code, by in detail["releases"].items())
        approvals = ", ".join(f"{inv} by {by}" for inv, by in detail["approvals"].items())
        authorised = ", ".join(f"{inv} by {a['by']} ({a['reason']})" for inv, a in detail["authorisations"].items())
        pay_form = ""
        if p["status"] in ("on_hold", "awaiting_approval", "referred") and p.get("last_invoice_id"):
            pay_form = (
                f"<form class='officer-pay' method='post' action='/dashboard/pay'>"
                f"<input type='hidden' name='claim_id' value='{esc(p['claim_id'])}'>"
                f"<input type='hidden' name='invoice_id' value='{esc(p['last_invoice_id'])}'>"
                f"<b>Finance officer:</b> pay {esc(p['last_invoice_id'])} manually (section 9.3) "
                f"<input name='officer' placeholder='officer name' required size='14'> "
                f"<input name='reason' placeholder='reason, e.g. extra line checked with workshop' required size='38'> "
                f"<button>Authorise payment</button><br><span class='muted'>Clears referrals, section 8 holds and "
                f"the SGD limit. An unverified payee account, a rejected invoice or an earlier payment still stops it."
                f"</span></form>")
        decision_rows = []
        for d in detail["decisions"]:
            pay = d.get("payment") or {}
            decision_rows.append(
                f"<tr><td>{esc(d.get('invoice_id'))}<br><span class='muted'>{esc(d.get('at', '')[11:19])}</span></td>"
                f"<td><b>{esc(d.get('decision'))}</b></td>"
                f"<td>total SGD {esc(d.get('invoice_total'))} · payable SGD {esc(d.get('amount_payable'))}"
                + (f"<br>{esc(pay.get('payment_id'))} scheduled {esc(pay.get('scheduled_for'))}" if pay else "")
                + "</td><td class='muted'>" + esc("; ".join(d.get("reasons") or [])) + "</td>"
                f"<td class='muted'>{esc(', '.join(c['section'] for c in d.get('citations') or []))}</td></tr>")
        decisions_table = ("<table><tr><th>Invoice</th><th>Decision</th><th>Amounts</th><th>Reasons</th>"
                           "<th>Cited</th></tr>" + "".join(decision_rows) + "</table>") if decision_rows else (
                           "<p class='muted'>No invoice submitted yet.</p>")
        sections.append(
            f"<section id='{esc(p['claim_id'])}'><h2>{esc(p['claim_id'])} <span class='pill'>{esc(STATUS_LABEL.get(p['status'], p['status']))}"
            f"</span> <span class='muted'>{esc((p.get('kind') or '').replace('_', ' '))}</span></h2>"
            + decisions_table
            + (f"<p class='muted'>Holds released: {esc(releases)}</p>" if releases else "")
            + (f"<p class='muted'>Payments approved: {esc(approvals)}</p>" if approvals else "")
            + (f"<p class='muted'>Officer payments authorised: {esc(authorised)}</p>" if authorised else "")
            + (f"<p class='err'>{esc(notes[p['claim_id']])}</p>" if p["claim_id"] in notes else "")
            + pay_form + "</section>")
    body = (f"<h1>Finance Agent</h1><section>{stats}</section>"
            + ("".join(sections) if sections else
               "<section><p class='muted'>No payables registered yet. Book a repair or reject an offer at the "
               "claim desk, then submit an invoice, to see one here.</p></section>")
            + conversation_html(log.entries(), "Finance Agent conversation log",
                                "No messages yet. A booked repair handed over by the Claim Agent will appear here."))
    return page("Finance Agent", body, current="Finance Agent")


async def dashboard(request: Request) -> HTMLResponse:
    return HTMLResponse(_dashboard_html(request.app.state.agent, request.app.state.notes))


async def officer_pay(request: Request) -> RedirectResponse:
    """A finance officer authorises payment from this console (section 9.3). The Finance Agent reruns its rules."""
    form = await request.form()
    claim_id, officer = str(form.get("claim_id", "")), str(form.get("officer", "")).strip()
    payload = {"action": "officer_payment", "claim_id": claim_id, "invoice_id": str(form.get("invoice_id", "")),
               "officer": officer, "reason": str(form.get("reason", "")).strip()}
    sender = f"Finance officer {officer or '(unnamed)'} (Finance console)"
    with log.for_claim(claim_id):
        log.record(sender=sender, receiver=log.me(), channel="console", kind="request", subject="officer_payment",
                   payload=payload)
        result = await request.app.state.agent.handle(payload)
        log.record(sender=log.me(), receiver=sender, channel="console", kind="reply", subject="officer_payment",
                   payload=result)
    notes = request.app.state.notes
    notes.pop(claim_id, None)
    if result.get("status") == "refused":
        notes[claim_id] = "Not paid: " + "; ".join(result.get("reasons") or [])
    elif result.get("decision") != "pay":
        notes[claim_id] = f"Authorised, but the rules still say {result.get('decision')}: " + "; ".join(result.get("reasons") or [])
    return RedirectResponse(f"/dashboard#{claim_id}", status_code=303)


def agent_card(url: str) -> AgentCard:
    skills = [
        AgentSkill(id="register_payable", name="Record a claim payable",
                   description="Records the approved assessment handed over by the Claim Agent.",
                   tags=["finance", "claims"], examples=['{"action": "register_payable", "payable": {...}}'],
                   input_modes=["application/json"], output_modes=["application/json"]),
        AgentSkill(id="process_invoice", name="Match and pay an invoice",
                   description=("Matches a workshop or reimbursement invoice to the payable under the Financial "
                                "Payment Policy and pays, holds, rejects or refers it, citing the policy."),
                   tags=["finance", "invoice", "payment"],
                   examples=['{"action": "process_invoice", "claim_id": "CB-0001", "invoice_id": "IVC-00001"}'],
                   input_modes=["application/json"], output_modes=["application/json"]),
        AgentSkill(id="officer_actions", name="Finance officer actions",
                   description=("release_hold, approve_payment and officer_payment (section 9.3) by a named "
                                "officer; get_claim and list_payables."),
                   tags=["finance", "human-in-the-loop"],
                   examples=['{"action": "release_hold", "claim_id": "CB-0001", "code": "hold_until_licence_checked", '
                             '"released_by": "A. Tan"}'],
                   input_modes=["application/json"], output_modes=["application/json"]),
    ]
    return AgentCard(
        name="Claim Buddy Finance Agent",
        description="Pays motor claims under the Financial Payment Policy after matching invoices to the assessment.",
        version="0.1.0", default_input_modes=["application/json"], default_output_modes=["application/json"],
        capabilities=AgentCapabilities(streaming=False),
        supported_interfaces=[AgentInterface(protocol_binding="JSONRPC", url=url, protocol_version="1.0")],
        skills=skills)


def create_app(agent: FinanceAgent | None = None, url: str | None = None) -> Starlette:
    card = agent_card(url or f"http://{HOST}:{PORT}/")
    agent = agent or FinanceAgent(default_finance_services())
    handler = DefaultRequestHandler(agent_executor=FinanceExecutor(agent), task_store=InMemoryTaskStore(),
                                    agent_card=card)
    app = Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/")
                    + [Route("/dashboard", dashboard), Route("/dashboard/pay", officer_pay, methods=["POST"])])
    app.state.agent, app.state.notes = agent, {}
    return app


if __name__ == "__main__":
    log.set_agent("Finance Agent")
    print(f"Starting Claim Buddy Finance Agent at http://{HOST}:{PORT}/")
    uvicorn.run(create_app(), host=HOST, port=PORT)
