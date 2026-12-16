"""The Underwriting Agent as an A2A service (course module 6 pattern).

    .venv/bin/python -m agents.underwriting_agent.a2a_server        # http://127.0.0.1:8301/

The Agent Card is served at /.well-known/agent-card.json. A request is one text part holding the
referral as JSON; the reply is a task whose artifact "underwriting_decision" holds the verdict as JSON.
Needs the policy admin MCP server (POLICY_MCP_URL, default http://127.0.0.1:8202/mcp).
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

from .graph import build_underwriting_graph, default_underwriting_services, review

HOST = os.getenv("UNDERWRITING_A2A_HOST", "127.0.0.1")
PORT = int(os.getenv("UNDERWRITING_A2A_PORT", "8301"))


class UnderwritingExecutor(AgentExecutor):
    def __init__(self, graph) -> None:
        self.graph = graph

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.update_status(state=TaskState.TASK_STATE_WORKING,
                                    message=new_text_message("Underwriting Agent is reviewing the referral."))
        raw = " ".join(part.text for part in context.message.parts if part.text)
        try:
            case = json.loads(raw)
            if not isinstance(case, dict):
                raise ValueError("the referral must be a JSON object")
            verdict = await review(self.graph, case)
            await updater.add_artifact(name="underwriting_decision",
                                       parts=[new_text_part(json.dumps(verdict, ensure_ascii=False),
                                                            media_type="application/json")])
            await updater.update_status(state=TaskState.TASK_STATE_COMPLETED,
                                        message=new_text_message(f"Decision: {verdict['decision']}"))
            print(f"Underwriting Agent: {verdict['claim_id']} -> {verdict['decision']}")
        except Exception as exc:  # noqa: BLE001 - the Claim Agent treats a failed task as no answer
            await updater.update_status(state=TaskState.TASK_STATE_FAILED,
                                        message=new_text_message(f"Underwriting failed: {type(exc).__name__}: {exc}"))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("A referral is answered in seconds; cancellation is not supported.")


def agent_card(url: str) -> AgentCard:
    skill = AgentSkill(
        id="underwriting_review",
        name="Underwriting review of a referred claim",
        description=("Reviews a motor own-damage claim referred under Claims Handler Policy 6.2 and returns "
                     "approve, approve_with_conditions, decline or refer_to_human, with reasons, conditions, "
                     "the driver's excess and cited Underwriting Rules sections."),
        tags=["insurance", "motor", "underwriting", "claims"],
        examples=['{"claim_id": "CB-0001", "report": {...}, "estimate": {...}, "route": {...}}'],
        input_modes=["application/json"], output_modes=["application/json"],
    )
    return AgentCard(
        name="Claim Buddy Underwriting Agent",
        description="Applies the Underwriting Rules to claims the Claim Agent refers.",
        version="0.1.0",
        default_input_modes=["application/json"], default_output_modes=["application/json"],
        capabilities=AgentCapabilities(streaming=False),
        supported_interfaces=[AgentInterface(protocol_binding="JSONRPC", url=url, protocol_version="1.0")],
        skills=[skill],
    )


def create_app(graph=None, url: str | None = None) -> Starlette:
    card = agent_card(url or f"http://{HOST}:{PORT}/")
    handler = DefaultRequestHandler(
        agent_executor=UnderwritingExecutor(graph or build_underwriting_graph(default_underwriting_services())),
        task_store=InMemoryTaskStore(), agent_card=card)
    return Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/"))


if __name__ == "__main__":
    print(f"Starting Claim Buddy Underwriting Agent at http://{HOST}:{PORT}/")
    uvicorn.run(create_app(), host=HOST, port=PORT)
