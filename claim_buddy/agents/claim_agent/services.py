"""Everything the Claim Agent talks to, behind small interfaces.

Built so far, reached over MCP:
  damage estimation  (mcp_servers/damage_estimation, port 8201)
  policy admin       (mcp_servers/policy_admin, port 8202)

Not built yet, so stand-ins are used and each says so in its results:
  underwriting       A2AUnderwriting calls the Underwriting Agent's A2A service. If it does not
                     answer, the referral goes to a human (policy 6.2).
  workshop network   DemoWorkshopNetwork: a fixed panel list; tenders are recorded and answered
                     by events sent to the graph.
  notifications      OutboxNotifier: messages are kept in a list instead of being delivered.
  finance            OutboxFinance: handovers are kept in a list until the Finance Agent exists.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import defaults
from typing import Any, Protocol

from .messages import MessageWriter
from .policy_text import PolicyRetriever, Section, make_retriever
from .rules import ClaimsPolicy, load_claims_policy

BUDDY_ROOT = Path(__file__).resolve().parents[2]


SGT = timezone(timedelta(hours=8))


class ServiceError(RuntimeError):
    """A service the decision depends on did not answer usefully."""


# ---------------------------------------------------------------- MCP

class McpTools:
    """Calls one MCP server's tools and parses their JSON answers."""

    def __init__(self, url: str, name: str) -> None:
        self.url, self.name = url, name

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        from fastmcp import Client

        from agents import conversation_log as log
        me, them, claim = log.me(), f"{self.name} MCP", log.claim_of(arguments)
        log.record(sender=me, receiver=them, channel="MCP", kind="request", subject=tool, payload=arguments)
        try:
            async with Client(self.url) as client:
                result = await client.call_tool(tool, arguments)
            answer = json.loads(result.content[0].text)
        except Exception as exc:  # noqa: BLE001 - every failure mode means the same to the caller
            log.record(sender=them, receiver=me, channel="MCP", kind="error", subject=tool,
                       payload=f"{type(exc).__name__}: {exc}", claim_id=claim)
            raise ServiceError(f"{self.name}.{tool}: {type(exc).__name__}: {exc}") from exc
        log.record(sender=them, receiver=me, channel="MCP", kind="reply", subject=tool, payload=answer,
                   claim_id=claim or log.claim_of(answer))
        return answer


class DamageService(Protocol):
    async def estimate(self, claim_id: str, vehicle_class: str, photo_paths: list[str]) -> dict[str, Any]: ...


class PolicyService(Protocol):
    async def get_policy(self, policy_number: str) -> dict[str, Any]: ...
    async def get_cover_facts(self, policy_number: str, accident_date: str, vehicle_registration: str,
                              driver_name: str) -> dict[str, Any]: ...
    async def get_applicable_excess(self, policy_number: str, accident_date: str,
                                    driver_name: str) -> dict[str, Any]: ...
    async def get_claims_history(self, policy_number: str, as_of_date: str) -> dict[str, Any]: ...
    async def check_watch_list(self, policy_number: str) -> dict[str, Any]: ...


class McpDamageService:
    def __init__(self, url: str) -> None:
        self.tools = McpTools(url, "damage_estimation")

    async def estimate(self, claim_id: str, vehicle_class: str, photo_paths: list[str]) -> dict[str, Any]:
        return await self.tools.call("estimate_damage", claim_id=claim_id, vehicle_class=vehicle_class,
                                     photo_paths=photo_paths)


class McpPolicyService:
    def __init__(self, url: str) -> None:
        self.tools = McpTools(url, "policy_admin")

    async def get_policy(self, policy_number):
        return await self.tools.call("get_policy", policy_number=policy_number)

    async def get_cover_facts(self, policy_number, accident_date, vehicle_registration, driver_name):
        return await self.tools.call("get_cover_facts", policy_number=policy_number, accident_date=accident_date,
                                     vehicle_registration=vehicle_registration, driver_name=driver_name)

    async def get_applicable_excess(self, policy_number, accident_date, driver_name):
        return await self.tools.call("get_applicable_excess", policy_number=policy_number,
                                     accident_date=accident_date, driver_name=driver_name)

    async def get_claims_history(self, policy_number, as_of_date):
        return await self.tools.call("get_claims_history", policy_number=policy_number, as_of_date=as_of_date)

    async def check_watch_list(self, policy_number):
        return await self.tools.call("check_watch_list", policy_number=policy_number)


class UnderwritingService(Protocol):
    async def refer(self, case: dict[str, Any]) -> dict[str, Any]:
        """Returns {decision: approve | approve_with_conditions | decline | refer_to_human, reasons, ...}."""


class A2AUnderwriting:
    """The Underwriting Agent over A2A (course module 6): one message with the referral as JSON,
    one task back whose artifact holds the decision as JSON."""

    def __init__(self, base_url: str, timeout_seconds: float = 300.0) -> None:
        self.base_url, self.timeout = base_url, timeout_seconds

    async def refer(self, case: dict[str, Any]) -> dict[str, Any]:
        from agents import conversation_log as log
        claim = log.claim_of(case)
        log.record(sender=log.me(), receiver="Underwriting Agent", channel="A2A", kind="request",
                   subject="underwriting_review", payload=case, claim_id=claim)
        try:
            verdict = await self._refer(case)
        except Exception as exc:
            log.record(sender="Underwriting Agent", receiver=log.me(), channel="A2A", kind="error",
                       subject="underwriting_review", payload=str(exc), claim_id=claim)
            raise
        log.record(sender="Underwriting Agent", receiver=log.me(), channel="A2A", kind="reply",
                   subject="underwriting_review", payload=verdict, claim_id=claim)
        return verdict

    async def _refer(self, case: dict[str, Any]) -> dict[str, Any]:
        import httpx
        from a2a.client import A2ACardResolver, ClientConfig, create_client
        from a2a.helpers import new_text_message
        from a2a.types import Role, SendMessageRequest
        from google.protobuf.json_format import MessageToDict

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as http:
                card = await A2ACardResolver(httpx_client=http, base_url=self.base_url).get_agent_card()
                client = await create_client(agent=card, client_config=ClientConfig(streaming=False, httpx_client=http))
                try:
                    message = new_text_message(json.dumps(case, default=str), role=Role.ROLE_USER)
                    from agents import conversation_log as log
                    message.metadata.update({"sender": log.me()})
                    response = None
                    async for item in client.send_message(SendMessageRequest(message=message)):
                        response = item
                finally:
                    await client.close()
        except Exception as exc:  # noqa: BLE001 - any failure means no answer (policy 6.2)
            raise ServiceError(f"underwriting: {type(exc).__name__}: {exc}") from exc
        data = MessageToDict(response, preserving_proto_field_name=True) if response is not None else {}
        task = data.get("task", data)
        for artifact in task.get("artifacts", []):
            for part in artifact.get("parts", []):
                text = part.get("text")
                if isinstance(text, str):
                    try:
                        verdict = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(verdict, dict) and "decision" in verdict:
                        return verdict
        state = (task.get("status") or {}).get("state", "no response")
        raise ServiceError(f"underwriting: no decision returned (task {state})")


# ---------------------------------------------------------------- not built yet

class UnavailableUnderwriting:
    async def refer(self, case: dict[str, Any]) -> dict[str, Any]:
        raise ServiceError("the Underwriting Agent is switched off (CLAIM_BUDDY_UNDERWRITING=none)")


DEMO_PANEL = [
    {"workshop_id": "WS-01", "name": "Ubi Motor Works", "area": "Ubi",
     "classes": ["hatchback_small", "sedan_standard", "suv_crossover"]},
    {"workshop_id": "WS-02", "name": "Kaki Bukit Auto Body", "area": "Kaki Bukit",
     "classes": ["hatchback_small", "sedan_standard", "suv_crossover", "van_commercial"]},
    {"workshop_id": "WS-03", "name": "Sin Ming Car Clinic", "area": "Sin Ming",
     "classes": ["hatchback_small", "sedan_standard"]},
    {"workshop_id": "WS-04", "name": "Jurong Panel and Paint", "area": "Jurong East",
     "classes": ["sedan_standard", "suv_crossover", "van_commercial"]},
    {"workshop_id": "WS-05", "name": "Tampines Autocraft", "area": "Tampines",
     "classes": ["hatchback_small", "sedan_standard", "suv_crossover"]},
    {"workshop_id": "WS-06", "name": "Woodlands Collision Centre", "area": "Woodlands",
     "classes": ["hatchback_small", "sedan_standard", "suv_crossover", "van_commercial"]},
    {"workshop_id": "WS-07", "name": "Bukit Merah Motor Repair", "area": "Bukit Merah",
     "classes": ["sedan_standard", "suv_crossover"]},
    {"workshop_id": "WS-08", "name": "Pandan Commercial Vehicles", "area": "Pandan Loop",
     "classes": ["van_commercial"]},
]


class DemoWorkshopNetwork:
    """A fixed panel of fictional workshops. Tenders are recorded; replies arrive as graph events."""

    def __init__(self, panel: list[dict[str, Any]] | None = None) -> None:
        self.panel_list = panel or DEMO_PANEL
        self.tenders: list[dict[str, Any]] = []

    async def panel(self, vehicle_class: str) -> list[dict[str, Any]]:
        return [{k: w[k] for k in ("workshop_id", "name", "area")}
                for w in self.panel_list if vehicle_class in w["classes"]]

    async def send_tender(self, workshop: dict[str, Any], tender: dict[str, Any]) -> None:
        self.tenders.append({"workshop_id": workshop["workshop_id"], **tender})

    async def list_workshops(self) -> list[dict[str, Any]]:
        return [{"workshop_id": w["workshop_id"], "name": w["name"], "area": w["area"],
                 "vehicle_classes": w["classes"], "panel_status": "active"} for w in self.panel_list]

    async def get_workshop(self, workshop_id: str) -> dict[str, Any]:
        for w in await self.list_workshops():
            if w["workshop_id"] == workshop_id:
                return w
        raise ServiceError(f"no workshop {workshop_id}")

    async def tenders_for(self, workshop_id: str) -> list[dict[str, Any]]:
        return [{"claim_id": t["claim_id"], "workshop_id": workshop_id, "round": t["round"],
                 "sent_at": f"{t['claim_id']}-{t['round']}", "job": {k: v for k, v in t.items() if k != "workshop_id"}}
                for t in self.tenders if t["workshop_id"] == workshop_id]


class OutboxNotifier:
    """Keeps every message instead of delivering it, optionally appending to a JSONL file."""

    def __init__(self, path: Path | None = None) -> None:
        self.messages: list[dict[str, Any]] = []
        self.path = path

    async def send(self, recipient: str, kind: str, text: str, claim_id: str, source: str) -> None:
        record = {"claim_id": claim_id, "to": recipient, "kind": kind, "text": text, "source": source}
        self.messages.append(record)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(record, ensure_ascii=False) + "\n")


class OutboxFinance:
    def __init__(self) -> None:
        self.handovers: list[dict[str, Any]] = []

    async def handover(self, assessment: dict[str, Any]) -> dict[str, Any]:
        self.handovers.append(assessment)
        return {"payable_id": f"PAY-{assessment['claim_id']}-{assessment['kind']}", "status": "recorded",
                "note": "Finance Agent not deployed yet; handover recorded only"}


# ---------------------------------------------------------------- policy retrieval with fail-safe

class SafeRetriever:
    """Builds the configured retriever on first use. If it cannot be built, nothing is retrieved,
    so every decision falls to a human handler (policy 6.3) instead of going ahead uncited."""

    def __init__(self, factory: Callable[[], PolicyRetriever], mode: str) -> None:
        self._factory, self.mode = factory, mode
        self._retriever: PolicyRetriever | None = None
        self.error: str | None = None

    def find(self, section_id: str, query: str) -> Section | None:
        if self._retriever is None and self.error is None:
            try:
                self._retriever = self._factory()
            except Exception as exc:  # noqa: BLE001
                self.error = f"{type(exc).__name__}: {exc}"
        if self._retriever is None:
            return None
        try:
            return self._retriever.find(section_id, query)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            return None

    def search(self, query: str, k: int = 4) -> list[Section]:
        if self._retriever is None and self.error is None:
            try:
                self._retriever = self._factory()
            except Exception as exc:  # noqa: BLE001
                self.error = f"{type(exc).__name__}: {exc}"
        if self._retriever is None:
            return []
        try:
            return self._retriever.search(query, k)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            return []


@dataclass
class Services:
    policy: ClaimsPolicy
    retriever: Any
    writer: MessageWriter
    damage: DamageService
    policy_admin: PolicyService
    underwriting: UnderwritingService
    workshops: Any        # DemoWorkshopNetwork or agents.clients.McpWorkshopNetwork
    notifier: Any         # OutboxNotifier or agents.clients.McpNotifier (wrapped by the guardrail)
    finance: Any          # OutboxFinance or agents.clients.A2AFinance
    photo_root: Path
    # Singapore time, so every timestamp in the claim record and messages reads the same way.
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(SGT).replace(microsecond=0))


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    path = Path(value).expanduser() if value else default
    return path if path.is_absolute() else BUDDY_ROOT / path


def default_services() -> Services:
    """Services from environment settings; see the Claim Agent README. By default every service is the
    real one: the MCP servers, and the Underwriting and Finance Agents over A2A."""
    from agents.clients import A2AFinance, McpNotifier, McpWorkshopNetwork, url

    policy_dir = BUDDY_ROOT / "policies"
    mode = defaults.retriever_mode()
    persist = _path("CLAIM_BUDDY_CHROMA_DIR", BUDDY_ROOT / "data" / "chroma_claims_policy")
    outbox = os.getenv("CLAIM_BUDDY_OUTBOX")
    stand_ins = os.getenv("CLAIM_BUDDY_STAND_INS", "").split(",")   # e.g. "workshops,notifications,finance"
    return Services(
        policy=load_claims_policy(policy_dir / "claims_handler_policy.yaml"),
        retriever=SafeRetriever(lambda: make_retriever(policy_dir / "claims_handler_policy.md", mode, persist), mode),
        writer=MessageWriter(use_llm=defaults.llm_mode() == "ollama"),
        damage=McpDamageService(url("damage")),
        policy_admin=McpPolicyService(url("policy")),
        underwriting=(UnavailableUnderwriting() if os.getenv("CLAIM_BUDDY_UNDERWRITING", "a2a") == "none"
                      else A2AUnderwriting(url("underwriting"))),
        workshops=DemoWorkshopNetwork() if "workshops" in stand_ins else McpWorkshopNetwork(),
        notifier=(OutboxNotifier(_path("CLAIM_BUDDY_OUTBOX", Path(outbox)) if outbox else None)
                  if "notifications" in stand_ins else McpNotifier()),
        finance=OutboxFinance() if "finance" in stand_ins else A2AFinance(),
        photo_root=defaults.photo_root(),
    )
