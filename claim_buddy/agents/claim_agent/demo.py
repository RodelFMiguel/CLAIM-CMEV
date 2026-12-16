"""Run one claim through the Claim Agent against the live MCP servers, scripting the people's replies.

Start the services first (scripts/start_all.sh starts all of them), then from claim_buddy/:

    CLAIM_BUDDY_POLICY_RETRIEVER=lookup CLAIM_BUDDY_LLM=none \\
    CLAIM_BUDDY_PHOTO_ROOT=~/CLAIM-CMEV/data/raw/cardd/CarDD_release/CarDD_COCO/test2017 \\
    .venv/bin/python -m agents.claim_agent.demo --photos 000023.jpg 000015.jpg

The photo root must be the same folder the damage server was started with.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .graph import build_graph
from .services import default_services

SGT = timezone(timedelta(hours=8))
DRIVERS = {  # the seeded policies' insured car and main driver
    "POL-1001": ("SKP3168L", "Lim Mei Ling"), "POL-1002": ("SNB2471D", "Rahman bin Yusof"),
    "POL-1003": ("SGX5520K", "Priya Nair"), "POL-1004": ("SLH8803E", "Marcus Teo"),
    "POL-1005": ("SJA4196B", "Chen Jia Hui"), "POL-1006": ("SNE7732H", "Ethan Wong"),
    "POL-1007": ("GBE6610T", "Faizal Hamid"), "POL-1008": ("SFT1185C", "Kavitha Raj"),
    "POL-1009": ("SMQ9044A", "Benjamin Koh"),
}


def _report(args: argparse.Namespace) -> dict[str, Any]:
    now = datetime.now(SGT).replace(microsecond=0)
    plate, driver = DRIVERS.get(args.policy, ("SKP3168L", "Lim Mei Ling"))
    return {
        "claim_id": args.claim_id, "policy_number": args.policy, "vehicle_registration": plate,
        "driver_name": driver, "accident_at": (now - timedelta(minutes=45)).isoformat(),
        "reported_at": (now - timedelta(minutes=30)).isoformat(), "photos_completed_at": now.isoformat(),
        "location": "Bedok North Ave 3", "description": "Hit a bollard while parking; front left damaged.",
        "injury": False, "third_party": False, "photo_paths": args.photos,
    }


def _events(state: dict[str, Any], ph_decision: str) -> list[dict[str, Any]]:
    """The scripted replies: the first two tendered workshops accept, the policyholder answers, then chooses."""
    sent = state["tender"]["sent"][0]["workshop_ids"]
    replies = [{"type": "workshop_response", "workshop_id": w, "decision": "accept" if i < 2 else "decline"}
               for i, w in enumerate(sent)]
    return [replies[0], {"type": "ph_response", "decision": ph_decision}, *replies[1:]]


async def main(args: argparse.Namespace) -> dict[str, Any]:
    services = default_services()
    graph = build_graph(services, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": args.claim_id}}
    state = await graph.ainvoke({"report": _report(args)}, config)
    if state.get("status") == "offered":
        for event in _events(state, args.policyholder):
            state = await graph.ainvoke(Command(resume=event), config)
            if state.get("status") != "offered":
                break
    if state.get("status") == "awaiting_choice":
        options = state["__interrupt__"][0].value["options"]
        state = await graph.ainvoke(Command(resume={"type": "ph_choice", "workshop_id": options[-1]}), config)

    print(f"\n=== {args.claim_id}: {state.get('status')}  (route: {state['route']['outcome'] if state.get('route') else '-'})")
    if state.get("route"):
        for hit in state["route"]["deciding_rules"]:
            print(f"  rule {hit['rule']} -> {hit['outcome']} (section {hit['section']}): {hit['reason']}")
    if state.get("estimate"):
        est = state["estimate"]
        print(f"  estimate: {est['status']}  {json.dumps(est.get('estimate'))}")
        for line in est.get("lines", []):
            print(f"    {line['part']:<14} {line['operation']:<8} {line.get('range')}  {line.get('support_status')}")
    if state.get("offer"):
        print(f"  offer: {json.dumps(state['offer'])}")
    print("\n--- messages")
    messages = (services.notifier.messages if hasattr(services.notifier.inner, "messages")
                else [{**m, "to": m["recipient"]} for m in await services.notifier.list(claim_id=args.claim_id)])
    for m in messages:
        print(f"[{m['to']}] {m['kind']}\n  {m['text']}\n")
    if state.get("finance"):
        print(f"--- finance handover: {json.dumps(state['finance'])}")
    if state.get("sla"):
        print(f"--- SLA: {json.dumps(state['sla'])}")
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--policy", default="POL-1001")
    parser.add_argument("--photos", nargs="+", required=True, help="paths relative to CLAIM_BUDDY_PHOTO_ROOT")
    parser.add_argument("--claim-id", default="CB-DEMO-0001")
    parser.add_argument("--policyholder", choices=["accept", "reject"], default="accept")
    asyncio.run(main(parser.parse_args()))
