"""Clients for the Claim Buddy MCP servers and A2A agents, shared by the agents and the demo desk.

Every failure is raised as ServiceError, which the agents turn into a hand-off to a person.
"""

from __future__ import annotations

import json
import os
from typing import Any

from agents.claim_agent.services import McpTools, ServiceError

URLS = {
    "damage": ("DAMAGE_MCP_URL", "http://127.0.0.1:8201/mcp"),
    "policy": ("POLICY_MCP_URL", "http://127.0.0.1:8202/mcp"),
    "workshops": ("WORKSHOP_MCP_URL", "http://127.0.0.1:8203/mcp"),
    "notifications": ("NOTIFY_MCP_URL", "http://127.0.0.1:8204/mcp"),
    "invoices": ("INVOICE_MCP_URL", "http://127.0.0.1:8205/mcp"),
    "payments": ("PAYMENTS_MCP_URL", "http://127.0.0.1:8206/mcp"),
    "underwriting": ("UNDERWRITING_A2A_URL", "http://127.0.0.1:8301"),
    "finance": ("FINANCE_A2A_URL", "http://127.0.0.1:8302"),
}


def url(name: str) -> str:
    env, default = URLS[name]
    return os.getenv(env, default)


class McpWorkshopNetwork:
    """The panel and tenders on the workshop MCP server (same interface as DemoWorkshopNetwork)."""

    def __init__(self, base: str | None = None) -> None:
        self.tools = McpTools(base or url("workshops"), "workshops")

    async def panel(self, vehicle_class: str) -> list[dict[str, Any]]:
        result = await self.tools.call("list_panel", vehicle_class=vehicle_class)
        return [{k: w[k] for k in ("workshop_id", "name", "area")} for w in result["workshops"]]

    async def get_workshop(self, workshop_id: str) -> dict[str, Any]:
        return await self.tools.call("get_workshop", workshop_id=workshop_id)

    async def list_workshops(self) -> list[dict[str, Any]]:
        return (await self.tools.call("list_workshops"))["workshops"]

    async def tenders_for(self, workshop_id: str) -> list[dict[str, Any]]:
        return (await self.tools.call("list_tenders", workshop_id=workshop_id))["tenders"]

    async def send_tender(self, workshop: dict[str, Any], tender: dict[str, Any]) -> None:
        await self.tools.call("send_tender", claim_id=tender["claim_id"], workshop_id=workshop["workshop_id"],
                              round=tender["round"], job_json=json.dumps(tender, default=str))


class McpNotifier:
    """Messages stored on the notifications MCP server (same interface as OutboxNotifier)."""

    def __init__(self, base: str | None = None, sender: str = "claim_agent") -> None:
        self.tools, self.sender = McpTools(base or url("notifications"), "notifications"), sender

    async def send(self, recipient: str, kind: str, text: str, claim_id: str, source: str) -> None:
        await self.tools.call("send_message", claim_id=claim_id, recipient=recipient, kind=kind, text=text,
                              source=source, sender=self.sender)

    async def list(self, claim_id: str = "", recipient: str = "") -> list[dict[str, Any]]:
        return (await self.tools.call("list_messages", claim_id=claim_id, recipient=recipient))["messages"]


class McpInvoices:
    def __init__(self, base: str | None = None) -> None:
        self.tools = McpTools(base or url("invoices"), "invoices")

    async def submit(self, claim_id: str, submitted_by: str, invoice: dict[str, Any]) -> dict[str, Any]:
        return await self.tools.call("submit_invoice", claim_id=claim_id, submitted_by=submitted_by,
                                     invoice_json=json.dumps(invoice))

    async def get(self, invoice_id: str) -> dict[str, Any]:
        return await self.tools.call("get_invoice", invoice_id=invoice_id)

    async def list(self, claim_id: str) -> list[dict[str, Any]]:
        return (await self.tools.call("list_invoices", claim_id=claim_id))["invoices"]


class McpPayments:
    def __init__(self, base: str | None = None) -> None:
        self.tools = McpTools(base or url("payments"), "payments")

    async def get_payee(self, payee_id: str) -> dict[str, Any]:
        return await self.tools.call("get_payee", payee_id=payee_id)

    async def verify_payee(self, payee_id: str, verified_by: str) -> dict[str, Any]:
        return await self.tools.call("record_payee_verification", payee_id=payee_id, verified_by=verified_by)

    async def create_payment(self, claim_id: str, invoice_id: str, payee_id: str, amount: str,
                             approved_by: str) -> dict[str, Any]:
        return await self.tools.call("create_payment", claim_id=claim_id, invoice_id=invoice_id, payee_id=payee_id,
                                     amount=amount, approved_by=approved_by)

    async def list(self, claim_id: str = "", payee_id: str = "") -> list[dict[str, Any]]:
        return (await self.tools.call("list_payments", claim_id=claim_id, payee_id=payee_id))["payments"]


AGENT_NAMES = {url("underwriting"): "Underwriting Agent", url("finance"): "Finance Agent"}


async def call_agent(base_url: str, request: dict[str, Any], timeout: float = 300.0) -> dict[str, Any]:
    """Send one JSON request to an A2A agent and return the JSON object in its first artifact."""
    from agents import conversation_log as log
    them, action, claim = AGENT_NAMES.get(base_url, base_url), str(request.get("action", "request")), log.claim_of(request)
    log.record(sender=log.me(), receiver=them, channel="A2A", kind="request", subject=action, payload=request,
               claim_id=claim)
    try:
        result = await _call_agent(base_url, request, timeout)
    except Exception as exc:
        log.record(sender=them, receiver=log.me(), channel="A2A", kind="error", subject=action, payload=str(exc),
                   claim_id=claim)
        raise
    log.record(sender=them, receiver=log.me(), channel="A2A", kind="reply", subject=action, payload=result,
               claim_id=claim or log.claim_of(result))
    return result


async def _call_agent(base_url: str, request: dict[str, Any], timeout: float) -> dict[str, Any]:
    import httpx
    from a2a.client import A2ACardResolver, ClientConfig, create_client
    from a2a.helpers import new_text_message
    from a2a.types import Role, SendMessageRequest
    from google.protobuf.json_format import MessageToDict

    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            card = await A2ACardResolver(httpx_client=http, base_url=base_url).get_agent_card()
            client = await create_client(agent=card, client_config=ClientConfig(streaming=False, httpx_client=http))
            try:
                message = new_text_message(json.dumps(request, default=str), role=Role.ROLE_USER)
                from agents import conversation_log as log
                message.metadata.update({"sender": log.me()})
                response = None
                async for item in client.send_message(SendMessageRequest(message=message)):
                    response = item
            finally:
                await client.close()
    except Exception as exc:  # noqa: BLE001 - any failure means no answer
        raise ServiceError(f"{base_url}: {type(exc).__name__}: {exc}") from exc
    data = MessageToDict(response, preserving_proto_field_name=True) if response is not None else {}
    task = data.get("task", data)
    for artifact in task.get("artifacts", []):
        for part in artifact.get("parts", []):
            text = part.get("text")
            if isinstance(text, str):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    return parsed
    status = task.get("status") or {}
    detail = " ".join(p.get("text", "") for p in (status.get("message") or {}).get("parts", []))
    raise ServiceError(f"{base_url}: no result ({status.get('state', 'no response')}) {detail}".strip())


class A2AFinance:
    """The Finance Agent over A2A. handover() registers the claim's payable (same interface as OutboxFinance)."""

    def __init__(self, base: str | None = None) -> None:
        self.base = base or url("finance")

    async def handover(self, assessment: dict[str, Any]) -> dict[str, Any]:
        return await call_agent(self.base, {"action": "register_payable", "payable": assessment})

    async def request(self, **request: Any) -> dict[str, Any]:
        return await call_agent(self.base, request)
