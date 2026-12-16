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
from starlette.requests import Request
from starlette.responses import HTMLResponse
from starlette.routing import Route

from agents import conversation_log as log
from agents.webpage import conversation_html, esc, page

from .graph import build_underwriting_graph, default_underwriting_services, review

HOST = os.getenv("UNDERWRITING_A2A_HOST", "127.0.0.1")
PORT = int(os.getenv("UNDERWRITING_A2A_PORT", "8301"))
LOG_LIMIT = 200   # dashboard only: most recent referrals this process has reviewed, oldest dropped first


class UnderwritingExecutor(AgentExecutor):
    def __init__(self, graph) -> None:
        self.graph = graph
        self.log: list[dict] = []   # dashboard only; not read by the referral path

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.update_status(state=TaskState.TASK_STATE_WORKING,
                                    message=new_text_message("Underwriting Agent is reviewing the referral."))
        raw = " ".join(part.text for part in context.message.parts if part.text)
        case = None
        try:
            case = json.loads(raw)
            if not isinstance(case, dict):
                raise ValueError("the referral must be a JSON object")
            sender = str(context.message.metadata["sender"]) if "sender" in context.message.metadata else "caller"
            log.record(sender=sender, receiver=log.me(), channel="A2A", kind="request", subject="underwriting_review",
                       payload=case)
            with log.for_claim(log.claim_of(case)):
                verdict = await review(self.graph, case)
            log.record(sender=log.me(), receiver=sender, channel="A2A", kind="reply", subject="underwriting_review",
                       payload=verdict)
            await updater.add_artifact(name="underwriting_decision",
                                       parts=[new_text_part(json.dumps(verdict, ensure_ascii=False),
                                                            media_type="application/json")])
            await updater.update_status(state=TaskState.TASK_STATE_COMPLETED,
                                        message=new_text_message(f"Decision: {verdict['decision']}"))
            print(f"Underwriting Agent: {verdict['claim_id']} -> {verdict['decision']}")
            self.log.append({"case": case, "verdict": verdict})
            del self.log[:-LOG_LIMIT]
        except Exception as exc:  # noqa: BLE001 - the Claim Agent treats a failed task as no answer
            await updater.update_status(state=TaskState.TASK_STATE_FAILED,
                                        message=new_text_message(f"Underwriting failed: {type(exc).__name__}: {exc}"))
            self.log.append({"case": case, "error": f"{type(exc).__name__}: {exc}"})
            del self.log[:-LOG_LIMIT]

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("A referral is answered in seconds; cancellation is not supported.")


def _dashboard_html(executor: UnderwritingExecutor) -> str:
    entries = list(reversed(executor.log))
    counts: dict[str, int] = {}
    for e in entries:
        key = e["verdict"]["decision"] if "verdict" in e else "error"
        counts[key] = counts.get(key, 0) + 1
    stats = "".join(f"<span class='stat'><b>{esc(n)}</b>{esc(k.replace('_', ' '))}</span>"
                    for k, n in counts.items()) or "<span class='muted'>No referrals reviewed yet.</span>"
    rows = []
    for e in entries:
        case, verdict = e.get("case") or {}, e.get("verdict")
        claim_id = (case or {}).get("claim_id", "?")
        if verdict is None:
            rows.append(f"<tr><td>{esc(claim_id)}</td><td class='err' colspan=4>{esc(e.get('error'))}</td></tr>")
            continue
        conds = "; ".join(c.get("text", "") for c in verdict.get("conditions") or [])
        cites = ", ".join(c["section"] for c in verdict.get("citations") or [])
        rows.append(
            f"<tr><td>{esc(claim_id)}<br><span class='muted'>{esc(verdict.get('decided_at', '')[11:19])}</span></td>"
            f"<td><b>{esc(verdict.get('decision'))}</b>"
            + (f"<br>risk points {esc(verdict.get('risk_points'))}" if verdict.get("risk_points") is not None else "")
            + (f"<br>excess SGD {esc(verdict.get('excess_total'))}" if verdict.get("excess_total") else "") + "</td>"
            f"<td>{esc('; '.join(verdict.get('reasons') or []))}{'<br><i>' + esc(conds) + '</i>' if conds else ''}</td>"
            f"<td class='muted'>{esc(cites)}</td>"
            f"<td class='muted'>{esc(verdict.get('explanation') or verdict.get('explanation_source'))}</td></tr>")
    table = ("<table><tr><th>Claim</th><th>Decision</th><th>Reasons / conditions</th><th>Cited</th>"
             "<th>Explanation (RAG)</th></tr>" + "".join(rows) + "</table>") if rows else (
            "<p class='muted'>No referrals reviewed yet. Report a claim with an unnamed/young driver, "
            "a new policy or a watch-listed one at the claim desk to see one here.</p>")
    body = (f"<h1>Underwriting Agent</h1><section>{stats}</section>"
            f"<section><h2>Referrals reviewed this process ({len(entries)})</h2>{table}</section>"
            + conversation_html(log.entries(), "Underwriting Agent conversation log",
                                "No messages yet. A referral from the Claim Agent will appear here."))
    return page("Underwriting Agent", body, current="Underwriting Agent")


async def dashboard(request: Request) -> HTMLResponse:
    return HTMLResponse(_dashboard_html(request.app.state.executor))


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
    executor = UnderwritingExecutor(graph or build_underwriting_graph(default_underwriting_services()))
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=card)
    app = Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/")
                    + [Route("/dashboard", dashboard)])
    app.state.executor = executor
    return app


if __name__ == "__main__":
    log.set_agent("Underwriting Agent")
    print(f"Starting Claim Buddy Underwriting Agent at http://{HOST}:{PORT}/")
    uvicorn.run(create_app(), host=HOST, port=PORT)
