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
            result = await self.agent.handle(request)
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
                   description="release_hold and approve_payment by a named officer; get_claim and list_payables.",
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
    handler = DefaultRequestHandler(agent_executor=FinanceExecutor(agent or FinanceAgent(default_finance_services())),
                                    task_store=InMemoryTaskStore(), agent_card=card)
    return Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/"))


if __name__ == "__main__":
    print(f"Starting Claim Buddy Finance Agent at http://{HOST}:{PORT}/")
    uvicorn.run(create_app(), host=HOST, port=PORT)
