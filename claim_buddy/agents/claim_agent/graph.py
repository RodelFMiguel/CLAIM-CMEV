"""The Claim Agent: a LangGraph workflow from accident report to booked repair.

  intake ─ check_photos ─ estimate_damage ─ route_claim ─┬─ stp ───────────────┐
     │          ▲                                        ├─ underwriting ── refer ─┤ (approve)
     │          └── apply_photos ── await_photos ── request_photos ◄─ more_photos  │
     │                                                   ├─ decline ── notify_decline
     │                                                   └─ human ──── handoff_human
     │                                                                             ▼
     └──► handoff_human           make_offer ─ (offer to policyholder + tender to workshops, in parallel)
                                      │
                         await_event ⇄ apply_event      (policyholder and workshop replies, windows closing)
                                      │
              ┌───────────────────────┼───────────────────────┐
         self_repair          present_workshops          handoff_human
                                      │
                         await_choice ⇄ apply_choice
                                      │
                              book_repair ─ handover_finance

Rules decide every route and amount (rules.py). The LLM only rewords messages (messages.py).
Waits for people are LangGraph interrupts, resumed with Command(resume=event).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agents.guardrails import GuardedNotifier, check_report

from .rules import check_photos, compute_offer, route_claim
from .services import ServiceError, Services, default_services
from .state import ClaimState

REQUIRED_REPORT = ("claim_id", "policy_number", "vehicle_registration", "driver_name", "accident_at", "reported_at",
                   "photos_completed_at", "description", "photo_paths")
DECIDED_OFFER = ("accept", "reject")


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def build_graph(services: Services, checkpointer: Any = None):
    if not isinstance(services.notifier, GuardedNotifier):   # every outgoing message passes the guardrail
        services.notifier = GuardedNotifier(services.notifier)
    s = services

    def audit(node: str, event: str, /, **detail: Any) -> list[dict[str, Any]]:
        return [{"at": _iso(s.clock()), "node": node, "event": event, **detail}]

    async def send(state: ClaimState, recipient: str, kind: str, facts: dict[str, Any]) -> dict[str, Any]:
        claim_id = state["claim_id"]
        message = await s.writer.write(kind, {"claim_id": claim_id, **facts})
        await s.notifier.send(recipient, kind, message["text"], claim_id, message["source"])
        return {"at": _iso(s.clock()), "to": recipient, "kind": kind, "source": message["source"]}

    def policyholder(state: ClaimState) -> str:
        return f"policyholder:{state['policy']['policyholder']['id']}"

    def parts_for_message(state: ClaimState) -> list[dict[str, Any]]:
        return [{"part": p["part"], "operations": p["operations"]} for p in state["estimate"]["parts"]]

    def sla_update(state: ClaimState, outcome: str) -> dict[str, Any]:
        sla = dict(state.get("sla") or {})
        if not sla.get("started_at"):
            return sla
        elapsed = (s.clock() - datetime.fromisoformat(sla["started_at"])).total_seconds() / 60
        sla.update({"completed_at": _iso(s.clock()), "outcome": outcome, "elapsed_minutes": round(elapsed, 1),
                    "met": elapsed <= s.policy.sla_minutes})
        return sla

    # ------------------------------------------------------------ intake and assessment

    async def intake(state: ClaimState) -> dict[str, Any]:
        report, flags = check_report(state.get("report") or {})          # guardrails (module 8)
        missing = [k for k in REQUIRED_REPORT if report.get(k) in (None, "", [])]
        claim_id = report.get("claim_id") or state.get("claim_id") or "unknown"
        base = {"claim_id": claim_id, "report": report, "guardrail_flags": flags, "photo_requests": 0,
                "messages": [], "service_errors": {}}
        if flags:
            base["audit"] = audit("intake", "guardrail_flags", flags=flags)
        try:
            times = {k: datetime.fromisoformat(report[k]) for k in ("accident_at", "reported_at", "photos_completed_at")}
            if any(t.tzinfo is None for t in times.values()):
                raise ValueError("times need a UTC offset")
        except (KeyError, TypeError, ValueError) as exc:
            missing.append(f"times: {exc}")
        if missing:
            return {**base, "status": "human_review", "next": "handoff_human",
                    "handoff_reasons": [f"report incomplete or invalid: {', '.join(map(str, missing))}"],
                    "audit": base.get("audit", []) + audit("intake", "report_invalid", problems=missing)}

        accident_date = times["accident_at"].date().isoformat()
        number, driver = report["policy_number"], report["driver_name"]
        calls = {
            "policy": s.policy_admin.get_policy(number),
            "cover": s.policy_admin.get_cover_facts(number, accident_date, report["vehicle_registration"], driver),
            "excess": s.policy_admin.get_applicable_excess(number, accident_date, driver),
            "history": s.policy_admin.get_claims_history(number, accident_date),
            "watch": s.policy_admin.check_watch_list(number),
        }
        results = await asyncio.gather(*calls.values(), return_exceptions=True)
        facts = dict(zip(calls, results))
        errors = {k: str(v) for k, v in facts.items() if isinstance(v, Exception)}
        sla = {"started_at": report["photos_completed_at"], "target_minutes": s.policy.sla_minutes,
               "deadline": _iso(times["photos_completed_at"] + timedelta(minutes=s.policy.sla_minutes))}
        if errors:
            return {**base, "sla": sla, "service_errors": errors, "status": "human_review", "next": "handoff_human",
                    "handoff_reasons": [f"policy administration unavailable or policy not found: {errors}"],
                    "audit": base.get("audit", []) + audit("intake", "policy_facts_unavailable", errors=errors)}
        return {**base, **facts, "sla": sla, "status": "assessing", "next": "check_photos",
                "audit": base.get("audit", []) + audit("intake", "policy_facts_loaded", policy_number=number,
                                                       vehicle_class=facts["policy"]["vehicle"]["vehicle_class"])}

    async def check_photos_node(state: ClaimState) -> dict[str, Any]:
        report = state["report"]
        result = check_photos(report["photo_paths"], s.photo_root,
                              datetime.fromisoformat(report["accident_at"]).date(),
                              datetime.fromisoformat(report["photos_completed_at"]), s.policy)
        return {"photos": result, "audit": audit("check_photos", "photos_checked", usable=result["usable"],
                                                 problems=[p["code"] for p in result["problems"]])}

    async def estimate_damage(state: ClaimState) -> dict[str, Any]:
        if state["photos"]["insufficient"]:
            return {"estimate": None, "estimate_error": None,
                    "audit": audit("estimate_damage", "skipped_insufficient_photos")}
        vehicle_class = state["policy"]["vehicle"]["vehicle_class"]
        try:
            estimate = await s.damage.estimate(state["claim_id"], vehicle_class, state["report"]["photo_paths"])
        except ServiceError as exc:
            return {"estimate": None, "estimate_error": str(exc),
                    "audit": audit("estimate_damage", "estimate_failed", error=str(exc))}
        return {"estimate": estimate, "estimate_error": None,
                "audit": audit("estimate_damage", "estimated", status=estimate["status"],
                               estimate=estimate.get("estimate"), versions=estimate.get("versions"))}

    async def route(state: ClaimState) -> dict[str, Any]:
        decision = route_claim({**state, "service_errors": state.get("service_errors")}, s.policy)
        citations, missing = [], []
        for section_id in decision["required_sections"]:
            reasons = [h["reason"] for h in decision["deciding_rules"] if h["section"] == section_id]
            query = f"Claims handler policy section {section_id}. " + " ".join(reasons)
            found = s.retriever.find(section_id, query)
            (citations.append(found.citation()) if found else missing.append(section_id))
        if missing:
            rule = {"rule": "policy_section_not_retrieved", "outcome": "human", "section": "6.3",
                    "reason": f"governing sections {missing} not retrieved"
                              + (f" ({s.retriever.error})" if getattr(s.retriever, "error", None) else "")}
            decision = {**decision, "outcome": "human", "deciding_rules": [rule, *decision["deciding_rules"]],
                        "all_rules": [rule, *decision["all_rules"]]}
        decision.update({"citations": citations, "missing_sections": missing,
                         "retriever": getattr(s.retriever, "mode", "unknown")})
        outcome = decision["outcome"]
        reasons = [h["reason"] for h in decision["deciding_rules"]]
        update: dict[str, Any] = {"route": decision, "status": "routed",
                                  "audit": audit("route_claim", "routed", outcome=outcome,
                                                 rules=[h["rule"] for h in decision["all_rules"]],
                                                 sections=[c["section"] for c in citations],
                                                 policy_version=decision["policy_version"])}
        if outcome == "human":
            update["handoff_reasons"] = reasons
        if outcome == "decline":
            update["decline_reasons"] = reasons
        return update

    # ------------------------------------------------------------ photo requests (3.3)

    async def request_photos(state: ClaimState) -> dict[str, Any]:
        msg = await send(state, policyholder(state), "more_photos", {"min_photos": s.policy.min_photos})
        return {"photo_requests": state.get("photo_requests", 0) + 1, "status": "awaiting_photos", "messages": [msg],
                "audit": audit("request_photos", "photos_requested", request=state.get("photo_requests", 0) + 1)}

    async def await_photos(state: ClaimState) -> dict[str, Any]:
        event = interrupt({"claim_id": state["claim_id"], "waiting_for": "photos",
                           "expected": {"type": "photos", "photo_paths": ["..."], "submitted_at": "ISO 8601"}})
        return {"pending_event": event}

    async def apply_photos(state: ClaimState) -> dict[str, Any]:
        event = state.get("pending_event") or {}
        new = check_report({"photo_paths": event.get("photo_paths") or []})[0]["photo_paths"]
        report = dict(state["report"])
        report["photo_paths"] = list(dict.fromkeys([*report["photo_paths"], *new]))
        submitted = event.get("submitted_at") or _iso(s.clock())
        report["photos_completed_at"] = submitted
        sla = {**state["sla"], "started_at": submitted,
               "deadline": _iso(datetime.fromisoformat(submitted) + timedelta(minutes=s.policy.sla_minutes))}
        return {"report": report, "sla": sla, "status": "assessing",
                "audit": audit("apply_photos", "photos_received", added=len(new), sla_restarted_at=submitted)}

    # ------------------------------------------------------------ underwriting (6.2)

    async def refer_underwriting(state: ClaimState) -> dict[str, Any]:
        msg = await send(state, policyholder(state), "underwriting_in_progress", {})
        case = {k: state.get(k) for k in ("claim_id", "report", "policy", "cover", "excess", "history", "watch",
                                         "estimate", "route")}
        try:
            verdict = await s.underwriting.refer(case)
        except ServiceError as exc:
            verdict = {"decision": "unavailable", "reasons": [str(exc)]}
        decision = verdict.get("decision")
        update: dict[str, Any] = {"underwriting": verdict, "status": "underwriting", "messages": [msg],
                                  "audit": audit("refer_underwriting", "verdict", decision=decision,
                                                 rules_version=verdict.get("rules_version"))}
        if decision in ("approve", "approve_with_conditions"):
            excess = verdict.get("excess_total") or state["excess"]["total_excess"]
            if not compute_offer(state["estimate"], excess)["below_excess"]:   # else the below-excess notice says it all
                update["messages"].append(await send(state, policyholder(state), "underwriting_approved", {}))
            update["next"] = "make_offer"
        elif decision == "decline":
            # Only reasons written for the policyholder are sent (underwriting rules 8.3).
            update.update(next="notify_decline",
                          decline_reasons=verdict.get("customer_reasons") or ["the claim is not covered by your policy"])
        else:
            update.update(next="handoff_human",
                          handoff_reasons=[f"underwriting {decision}: {'; '.join(verdict.get('reasons') or [])}"])
        return update

    # ------------------------------------------------------------ offer and tender (7, 8)

    async def make_offer(state: ClaimState) -> dict[str, Any]:
        excess_total = (state.get("underwriting") or {}).get("excess_total") or state["excess"]["total_excess"]
        offer = compute_offer(state["estimate"], excess_total)
        if offer["below_excess"]:
            msg = await send(state, policyholder(state), "below_excess", offer)
            return {"offer": offer, "status": "closed_below_excess", "next": "end", "messages": [msg],
                    "sla": sla_update(state, "closed_below_excess"),
                    "audit": audit("make_offer", "below_excess", **offer)}
        now = s.clock()
        offer.update(sent_at=_iso(now), response=None,
                     window_ends=_iso(now + timedelta(minutes=s.policy.offer_window_minutes)))
        msgs = [await send(state, policyholder(state), "offer",
                           {"offer": offer, "parts": parts_for_message(state),
                            "window_minutes": s.policy.offer_window_minutes})]
        try:
            panel = await s.workshops.panel(state["policy"]["vehicle"]["vehicle_class"])
        except ServiceError as exc:
            panel = []
            msgs.append(await send(state, "claims_operations", "handler_case",
                                   {"reasons": [f"workshop network unavailable: {exc}"]}))
        tender = {"round": 0, "panel": panel, "sent": [], "responses": {}, "window_closed": False}
        tender, more = await send_round(state, tender, offer)
        return {"offer": offer, "tender": tender, "status": "offered", "messages": msgs + more,
                "audit": audit("make_offer", "offer_and_tender_sent", repair_amount=offer["repair_amount"],
                               insurer_pays=offer["insurer_pays"], workshops=tender["sent"][-1]["workshop_ids"])}

    async def send_round(state: ClaimState, tender: dict[str, Any], offer: dict[str, Any]):
        already = {w for r in tender["sent"] for w in r["workshop_ids"]}
        remaining = [w for w in tender["panel"] if w["workshop_id"] not in already]
        batch = remaining[:s.policy.tender_first_round_size] if tender["round"] == 0 else remaining
        now = s.clock()
        tender = {**tender, "round": tender["round"] + 1, "window_closed": False,
                  "window_ends": _iso(now + timedelta(minutes=s.policy.tender_window_minutes)),
                  "sent": [*tender["sent"], {"round": tender["round"] + 1,
                                             "workshop_ids": [w["workshop_id"] for w in batch]}]}
        vehicle = state["policy"]["vehicle"]
        payload = {"claim_id": state["claim_id"], "round": tender["round"], "repair_amount": offer["repair_amount"],
                   "photos": state["report"]["photo_paths"], "lines": state["estimate"]["lines"],
                   "window_ends": tender["window_ends"]}
        msgs = []
        for w in batch:
            await s.workshops.send_tender(w, payload)
            msgs.append(await send(state, f"workshop:{w['workshop_id']}", "tender",
                                   {"vehicle": f"{vehicle['model_year']} {vehicle['make']} {vehicle['model']}",
                                    "parts": parts_for_message(state), "repair_amount": offer["repair_amount"],
                                    "window_minutes": s.policy.tender_window_minutes}))
        return tender, msgs

    async def await_event(state: ClaimState) -> dict[str, Any]:
        tender, offer = state["tender"], state["offer"]
        current = tender["sent"][-1]["workshop_ids"]
        event = interrupt({
            "claim_id": state["claim_id"], "waiting_for": "replies",
            "policyholder_pending": offer.get("response") is None,
            "workshops_pending": [w for w in current if w not in tender["responses"]],
            "offer_window_ends": offer["window_ends"], "tender_window_ends": tender["window_ends"],
            "events": ["ph_response(decision=accept|reject)", "workshop_response(workshop_id, decision=accept|decline)",
                       "offer_window_closed", "tender_window_closed"]})
        return {"pending_event": event}

    async def apply_event(state: ClaimState) -> dict[str, Any]:
        event = state.get("pending_event") or {}
        kind = event.get("type")
        offer, tender = dict(state["offer"]), dict(state["tender"])
        tender["responses"] = dict(tender["responses"])
        current = tender["sent"][-1]["workshop_ids"]
        log, msgs = [], []
        if kind == "ph_response" and offer.get("response") is None and event.get("decision") in DECIDED_OFFER:
            offer.update(response=event["decision"], responded_at=_iso(s.clock()))
            log += audit("apply_event", "policyholder_replied", decision=event["decision"])
        elif kind == "offer_window_closed" and offer.get("response") is None:
            offer.update(response="no_response", responded_at=_iso(s.clock()))
            log += audit("apply_event", "offer_window_closed")
        elif (kind == "workshop_response" and event.get("workshop_id") in current
              and event["workshop_id"] not in tender["responses"] and event.get("decision") in ("accept", "decline")):
            tender["responses"][event["workshop_id"]] = event["decision"]
            log += audit("apply_event", "workshop_replied", workshop_id=event["workshop_id"],
                         decision=event["decision"])
        elif kind == "tender_window_closed":
            tender["window_closed"] = True
            log += audit("apply_event", "tender_window_closed", round=tender["round"])
        else:
            log += audit("apply_event", "event_ignored", event=event)

        update: dict[str, Any] = {"offer": offer, "tender": tender, "audit": log}
        if offer.get("response") == "reject":
            return {**update, "next": "self_repair"}
        if offer.get("response") == "no_response":
            return {**update, "next": "handoff_human",
                    "handoff_reasons": ["no answer to the offer within the acceptance window (7.3)"]}

        round_closed = tender["window_closed"] or all(w in tender["responses"] for w in current)
        accepted = [w for w in tender["panel"] if tender["responses"].get(w["workshop_id"]) == "accept"]
        if round_closed and not accepted:
            already = {w for r in tender["sent"] for w in r["workshop_ids"]}
            if tender["round"] < s.policy.tender_max_rounds and any(w["workshop_id"] not in already
                                                                    for w in tender["panel"]):
                tender, msgs = await send_round(state, tender, offer)
                return {**update, "tender": tender, "messages": msgs, "next": "await_event",
                        "audit": log + audit("apply_event", "second_tender_round",
                                             workshops=tender["sent"][-1]["workshop_ids"])}
            return {**update, "next": "handoff_human",
                    "handoff_reasons": [f"no panel workshop accepted after {tender['round']} rounds (8.4)"]}
        if offer.get("response") == "accept" and round_closed and accepted:
            return {**update, "next": "present_workshops"}
        return {**update, "next": "await_event"}

    # ------------------------------------------------------------ choice and booking (9)

    async def present_workshops(state: ClaimState) -> dict[str, Any]:
        tender = state["tender"]
        accepted = [w for w in tender["panel"] if tender["responses"].get(w["workshop_id"]) == "accept"]
        now = s.clock()
        tender = {**tender, "accepted": accepted,
                  "choice_window_ends": _iso(now + timedelta(minutes=s.policy.choice_window_minutes))}
        msg = await send(state, policyholder(state), "workshop_list",
                         {"workshops": accepted, "window_minutes": s.policy.choice_window_minutes})
        return {"tender": tender, "status": "awaiting_choice", "messages": [msg],
                "audit": audit("present_workshops", "list_sent", workshops=[w["workshop_id"] for w in accepted])}

    async def await_choice(state: ClaimState) -> dict[str, Any]:
        event = interrupt({"claim_id": state["claim_id"], "waiting_for": "workshop_choice",
                           "options": [w["workshop_id"] for w in state["tender"]["accepted"]],
                           "choice_window_ends": state["tender"]["choice_window_ends"],
                           "events": ["ph_choice(workshop_id)", "choice_window_closed"]})
        return {"pending_event": event}

    async def apply_choice(state: ClaimState) -> dict[str, Any]:
        event = state.get("pending_event") or {}
        options = {w["workshop_id"]: w for w in state["tender"]["accepted"]}
        if event.get("type") == "ph_choice" and event.get("workshop_id") in options:
            chosen = options[event["workshop_id"]]
            return {"chosen_workshop": chosen, "next": "book_repair",
                    "audit": audit("apply_choice", "workshop_chosen", workshop_id=chosen["workshop_id"])}
        if event.get("type") == "choice_window_closed":
            return {"next": "handoff_human", "handoff_reasons": ["no workshop chosen within the window (9.1)"],
                    "audit": audit("apply_choice", "choice_window_closed")}
        return {"next": "await_choice", "audit": audit("apply_choice", "event_ignored", event=event)}

    async def book_repair(state: ClaimState) -> dict[str, Any]:
        offer, chosen = state["offer"], state["chosen_workshop"]
        msgs = [await send(state, policyholder(state), "booking_ph",
                           {"workshop": chosen, "excess": offer["excess"], "insurer_pays": offer["insurer_pays"]}),
                await send(state, f"workshop:{chosen['workshop_id']}", "booking_workshop",
                           {"repair_amount": offer["repair_amount"], "excess": offer["excess"]})]
        for w in state["tender"]["accepted"]:
            if w["workshop_id"] != chosen["workshop_id"]:
                msgs.append(await send(state, f"workshop:{w['workshop_id']}", "not_selected", {}))
        sla = sla_update(state, "booked")
        if not sla.get("met", True):
            msgs.append(await send(state, "claims_operations", "sla_breach",
                                   {"elapsed_minutes": sla["elapsed_minutes"], "target_minutes": sla["target_minutes"]}))
        return {"status": "booked", "sla": sla, "messages": msgs,
                "audit": audit("book_repair", "booked", workshop_id=chosen["workshop_id"], sla=sla)}

    def assessment(state: ClaimState, kind: str) -> dict[str, Any]:
        offer, estimate = state["offer"], state["estimate"]
        return {"claim_id": state["claim_id"], "kind": kind, "policy_number": state["report"]["policy_number"],
                "policyholder_id": state["policy"]["policyholder"]["id"],
                "workshop": state.get("chosen_workshop"), "currency": "SGD",
                "approved_lines": [{k: l[k] for k in ("part", "operation", "range")} for l in estimate["lines"]],
                "repair_amount": offer["repair_amount"], "excess": offer["excess"],
                "insurer_pays": offer["insurer_pays"], "estimate_versions": estimate["versions"],
                "route": state["route"]["outcome"], "underwriting": state.get("underwriting"),
                "conditions": (state.get("underwriting") or {}).get("conditions") or [],
                "vehicle_registration": state["report"]["vehicle_registration"],
                "driver_name": state["report"]["driver_name"],
                "accident_date": state["report"]["accident_at"][:10], "booked_at": _iso(s.clock()),
                "policy_version": state["route"]["policy_version"]}

    async def finance_handover(state: ClaimState, kind: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Hands the assessment to Finance. If Finance does not answer, operations is told to hand it over
        by hand; the repair booking itself stands."""
        try:
            return await s.finance.handover(assessment(state, kind)), []
        except ServiceError as exc:
            msg = await send(state, "claims_operations", "handler_case",
                             {"reasons": [f"finance handover ({kind}) failed, hand over manually: {exc}"]})
            return {"status": "handover_failed", "error": str(exc)}, [msg]

    async def handover_finance(state: ClaimState) -> dict[str, Any]:
        result, msgs = await finance_handover(state, "panel_repair")
        return {"finance": result, "messages": msgs, "audit": audit("handover_finance", "handed_over", **result)}

    async def self_repair(state: ClaimState) -> dict[str, Any]:
        msgs = [await send(state, policyholder(state), "self_repair", {"excess": state["offer"]["excess"]})]
        msgs += await withdraw_tenders(state)
        result, more = await finance_handover(state, "reimbursement")
        return {"status": "self_repair", "finance": result, "messages": msgs + more,
                "sla": sla_update(state, "self_repair"), "audit": audit("self_repair", "reimbursement_route", **result)}

    async def withdraw_tenders(state: ClaimState) -> list[dict[str, Any]]:
        tender = state.get("tender") or {}
        out = []
        for r in tender.get("sent", []):
            for w in r["workshop_ids"]:
                if tender["responses"].get(w) != "decline":
                    out.append(await send(state, f"workshop:{w}", "tender_withdrawn", {}))
        return out

    # ------------------------------------------------------------ endings

    async def notify_decline(state: ClaimState) -> dict[str, Any]:
        reasons = state.get("decline_reasons") or ["not covered"]
        msg = await send(state, policyholder(state), "decline", {"reasons": reasons})
        return {"status": "declined", "messages": [msg], "sla": sla_update(state, "declined"),
                "audit": audit("notify_decline", "declined", reasons=reasons)}

    async def handoff_human(state: ClaimState) -> dict[str, Any]:
        reasons = state.get("handoff_reasons") or ["handoff requested"]
        msgs = [await send(state, "claims_handler", "handler_case", {"reasons": reasons})]
        if state.get("policy"):
            msgs.append(await send(state, policyholder(state), "human_review", {}))
        msgs += await withdraw_tenders(state)
        return {"status": "human_review", "messages": msgs, "sla": sla_update(state, "human_review"),
                "audit": audit("handoff_human", "handed_to_human", reasons=reasons)}

    # ------------------------------------------------------------ wiring

    g = StateGraph(ClaimState)
    for name, fn in [("intake", intake), ("check_photos", check_photos_node), ("estimate_damage", estimate_damage),
                     ("route_claim", route), ("request_photos", request_photos), ("await_photos", await_photos),
                     ("apply_photos", apply_photos), ("refer_underwriting", refer_underwriting),
                     ("make_offer", make_offer), ("await_event", await_event), ("apply_event", apply_event),
                     ("present_workshops", present_workshops), ("await_choice", await_choice),
                     ("apply_choice", apply_choice), ("book_repair", book_repair),
                     ("handover_finance", handover_finance), ("self_repair", self_repair),
                     ("notify_decline", notify_decline), ("handoff_human", handoff_human)]:
        g.add_node(name, fn)

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", lambda st: st["next"], ["check_photos", "handoff_human"])
    g.add_edge("check_photos", "estimate_damage")
    g.add_edge("estimate_damage", "route_claim")
    g.add_conditional_edges("route_claim", lambda st: {
        "stp": "make_offer", "underwriting": "refer_underwriting", "more_photos": "request_photos",
        "decline": "notify_decline", "human": "handoff_human"}[st["route"]["outcome"]],
        ["make_offer", "refer_underwriting", "request_photos", "notify_decline", "handoff_human"])
    g.add_edge("request_photos", "await_photos")
    g.add_edge("await_photos", "apply_photos")
    g.add_edge("apply_photos", "check_photos")
    g.add_conditional_edges("refer_underwriting", lambda st: st["next"],
                            ["make_offer", "notify_decline", "handoff_human"])
    g.add_conditional_edges("make_offer", lambda st: END if st["next"] == "end" else "await_event",
                            ["await_event", END])
    g.add_edge("await_event", "apply_event")
    g.add_conditional_edges("apply_event", lambda st: st["next"],
                            ["await_event", "present_workshops", "self_repair", "handoff_human"])
    g.add_edge("present_workshops", "await_choice")
    g.add_edge("await_choice", "apply_choice")
    g.add_conditional_edges("apply_choice", lambda st: st["next"], ["await_choice", "book_repair", "handoff_human"])
    g.add_edge("book_repair", "handover_finance")
    for end in ("handover_finance", "self_repair", "notify_decline", "handoff_human"):
        g.add_edge(end, END)
    return g.compile(checkpointer=checkpointer)


# Module-level graph for Aegra (aegra.json), which supplies its own PostgreSQL checkpointer.
graph = build_graph(default_services())
