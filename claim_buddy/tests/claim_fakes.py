"""Test doubles for the Claim Agent: real policy facts, canned estimates, a clock we control."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from PIL import Image

import asyncio

from agents.claim_agent.graph import build_graph
from agents.claim_agent.messages import MessageWriter
from agents.claim_agent.policy_text import SectionLookup, load_sections
from agents.claim_agent.rules import load_claims_policy
from agents.claim_agent.services import (
    DemoWorkshopNetwork, OutboxFinance, OutboxNotifier, ServiceError, Services, UnavailableUnderwriting,
)
from mcp_servers.policy_admin.data import initialise_database
from mcp_servers.policy_admin.store import InputError, PolicyStore

ROOT = Path(__file__).resolve().parents[1]
SGT = timezone(timedelta(hours=8))
T0 = datetime(2026, 12, 15, 9, 12, tzinfo=SGT)   # photos complete


def money(v: Decimal) -> str:
    return str(v.quantize(Decimal("0.01")))


def make_estimate(lines=(("fender", "repair", "220.00", "334.00"), ("fender", "paint", "260.00", "414.00"),
                         ("headlight", "replace", "492.00", "681.00")),
                  status="complete", hidden=(), confidence=0.9, reasons=()) -> dict[str, Any]:
    parts: dict[str, dict[str, Any]] = {}
    for part, op, *_ in lines:
        p = parts.setdefault(part, {"part": part, "operations": [], "damage_confidence": {"dent": confidence}})
        p["operations"].append(op)
    low = sum(Decimal(l[2]) for l in lines)
    high = sum(Decimal(l[3]) for l in lines)
    gst = Decimal("1.09")
    totals = None
    if status == "complete":
        totals = {"with_gst": {"low": money(low * gst), "middle": money((low + high) / 2 * gst),
                               "high": money(high * gst)}, "offer_basis": "middle"}
    return {
        "status": status, "status_reasons": list(reasons), "parts": list(parts.values()),
        "lines": [{"part": p, "operation": o, "range": [lo, hi], "support_status": "supported"}
                  for p, o, lo, hi in lines],
        "estimate": totals, "hidden_damage_risk": [{"part": h, "reason": "dent covers 40%"} for h in hidden],
        "versions": {"cost_table": "ct-test", "policy": "claims-handler-policy@0.1.0"}, "synthetic_prices": True,
    }


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


class StorePolicyAdmin:
    """The real policy admin queries, called in-process instead of over MCP."""

    def __init__(self, store: PolicyStore, fail: bool = False) -> None:
        self.store, self.fail = store, fail

    async def _run(self, fn, *args):
        if self.fail:
            raise ServiceError("policy_admin: connection refused")
        try:
            return fn(*args)
        except InputError as exc:
            raise ServiceError(str(exc)) from exc

    async def get_policy(self, n):
        return await self._run(self.store.get_policy, n)

    async def get_cover_facts(self, n, d, reg, driver):
        return await self._run(self.store.get_cover_facts, n, d, reg, driver)

    async def get_applicable_excess(self, n, d, driver):
        return await self._run(self.store.get_applicable_excess, n, d, driver)

    async def get_claims_history(self, n, d):
        return await self._run(self.store.get_claims_history, n, d)

    async def check_watch_list(self, n):
        return await self._run(self.store.check_watch_list, n)


class FakeDamage:
    def __init__(self, *estimates: dict[str, Any] | Exception) -> None:
        self.queue = list(estimates)
        self.calls: list[tuple[str, str, list[str]]] = []

    async def estimate(self, claim_id, vehicle_class, photo_paths):
        self.calls.append((claim_id, vehicle_class, list(photo_paths)))
        result = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        if isinstance(result, Exception):
            raise result
        return result


class FakeUnderwriting:
    def __init__(self, verdict: dict[str, Any]) -> None:
        self.verdict, self.cases = verdict, []

    async def refer(self, case):
        self.cases.append(case)
        return self.verdict


class MissingSections:
    mode = "test-missing"
    error = None

    def find(self, section_id, query):
        return None

    def search(self, query, k=4):
        return []


def make_photos(folder: Path, names=("p1.jpg", "p2.jpg"), shade: int = 0) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(names):
        Image.new("RGB", (64, 48), (40 * i + shade, 90, 160)).save(folder / name)
    return list(names)


def make_services(tmp: Path, damage: FakeDamage, *, underwriting=None, retriever=None, policy_fail=False,
                  clock: FakeClock | None = None) -> Services:
    db = tmp / "policy.db"
    initialise_database(db)
    return Services(
        policy=load_claims_policy(ROOT / "policies" / "claims_handler_policy.yaml"),
        retriever=retriever or SectionLookup(load_sections(ROOT / "policies" / "claims_handler_policy.md")),
        writer=MessageWriter(use_llm=False),
        damage=damage,
        policy_admin=StorePolicyAdmin(PolicyStore(db), fail=policy_fail),
        underwriting=underwriting or UnavailableUnderwriting(),
        workshops=DemoWorkshopNetwork(),
        notifier=OutboxNotifier(),
        finance=OutboxFinance(),
        photo_root=tmp / "photos",
        clock=clock or FakeClock(),
    )


def report(photos: list[str], **overrides: Any) -> dict[str, Any]:
    base = {
        "claim_id": "CB-0001", "policy_number": "POL-1001", "vehicle_registration": "SKP 3168 L",
        "driver_name": "Lim Mei Ling", "accident_at": "2026-12-15T08:40:00+08:00",
        "reported_at": "2026-12-15T09:05:00+08:00", "photos_completed_at": T0.isoformat(),
        "location": "Bedok North Ave 3", "description": "Hit a bollard while parking; front left damaged.",
        "injury": False, "third_party": False, "photo_paths": photos,
    }
    return {**base, **overrides}


class Run:
    """Drives one claim through the graph, resuming interrupts with events."""

    def __init__(self, services, claim_report):
        self.s = services
        self.graph = build_graph(services, checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": claim_report["claim_id"]}}
        self.state = asyncio.run(self.graph.ainvoke({"report": claim_report}, self.config))

    def send(self, event):
        self.state = asyncio.run(self.graph.ainvoke(Command(resume=event), self.config))
        return self

    @property
    def waiting(self):
        return self.state.get("__interrupt__", [None])[0].value if self.state.get("__interrupt__") else None

    def kinds(self, to_prefix=""):
        return [m["kind"] for m in self.s.notifier.messages if m["to"].startswith(to_prefix)]
