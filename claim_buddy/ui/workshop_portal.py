"""Fictitious workshop portal: each panel workshop sees the repair jobs tendered to it and accepts or declines them.

    http://127.0.0.1:8400/workshop            pick a workshop (no real sign-in: synthetic demo)
    http://127.0.0.1:8400/workshop/WS-02      that workshop's jobs

It runs inside the demo desk because the Claim Agent's waiting claims live there. Jobs come from the Workshops
MCP server (the tender records the Claim Agent wrote: photos, approved lines, job value), and each answer is the
same `workshop_response` event the desk's buttons send, so the Claim Agent applies its usual rules: accept or
decline only, the current round only, one answer per workshop.

A workshop sees only its own jobs, and only what it needs to quote: the car, the photos, the parts and the job
value. The policyholder's name and the registration appear once the job is booked with that workshop.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from langgraph.types import Command
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from agents import conversation_log as log
from agents.claim_agent.services import ServiceError

if TYPE_CHECKING:
    from ui.desk import Desk

# What a workshop sees for each job, worked out from the Claim Agent's state. "open" is the only one it can answer.
LABELS = {
    "open": ("Awaiting your answer", "#8a5a12"),
    "accepted": ("Accepted: waiting for the policyholder to choose", "#3b4f8f"),
    "won": ("Booked with you", "#1d6b52"),
    "paid": ("Booked with you · claim paid and closed", "#1d6b52"),
    "not_chosen": ("Accepted · the policyholder chose another workshop", "#6b7385"),
    "declined": ("You declined", "#6b7385"),
    "expired": ("Closed: the answer window ended", "#6b7385"),
    "withdrawn": ("Withdrawn: the claim no longer needs a panel repair", "#6b7385"),
    "unknown": ("Closed: this claim is no longer on the desk", "#6b7385"),
}


def job_status(workshop_id: str, state: dict[str, Any] | None, waiting: dict[str, Any] | None) -> str:
    """One workshop's view of one tendered claim. `state` is None when the desk no longer holds the claim."""
    if not state:
        return "unknown"
    tender = state.get("tender") or {}
    chosen = (state.get("chosen_workshop") or {}).get("workshop_id")
    if chosen == workshop_id:
        return "paid" if state.get("status") == "closed" else "won"
    answer = (tender.get("responses") or {}).get(workshop_id)
    if answer == "decline":
        return "declined"
    if answer == "accept":
        if chosen:
            return "not_chosen"
        return "accepted" if (waiting or {}).get("waiting_for") in ("replies", "workshop_choice", "choice") else "withdrawn"
    current = (tender.get("sent") or [{}])[-1].get("workshop_ids", [])
    if (waiting or {}).get("waiting_for") == "replies" and workshop_id in current and not tender.get("window_closed"):
        return "open"
    if state.get("status") in ("self_repair", "human_review", "declined"):
        return "withdrawn"
    return "expired"


class WorkshopPortal:
    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.network = desk.services.workshops

    async def _state(self, claim_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if claim_id not in self.desk.claims:
            return None, None
        return await self.desk.snapshot(claim_id)

    # ------------------------------------------------------------ pages

    async def choose(self, request: Request) -> HTMLResponse:
        from ui.desk import esc, page
        try:
            workshops = await self.network.list_workshops()
        except ServiceError as exc:
            return page("Workshop portal", f"<p class='err'>Workshops server unavailable: {esc(exc)}</p>")
        rows = []
        for w in workshops:
            open_jobs = 0
            if w["panel_status"] == "active":
                for t in await self.network.tenders_for(w["workshop_id"]):
                    state, waiting = await self._state(t["claim_id"])
                    open_jobs += job_status(w["workshop_id"], state, waiting) == "open"
            link = (f"<a href='/workshop/{esc(w['workshop_id'])}'>{esc(w['workshop_id'])} {esc(w['name'])}</a>"
                    if w["panel_status"] == "active" else f"{esc(w['workshop_id'])} {esc(w['name'])}")
            rows.append(f"<tr><td>{link}</td><td>{esc(w['area'])}</td>"
                        f"<td class='muted'>{esc(', '.join(c.replace('_', ' ') for c in w['vehicle_classes']))}</td>"
                        f"<td>{'<b>' + str(open_jobs) + ' new</b>' if open_jobs else '<span class=muted>none</span>'}"
                        f"{'' if w['panel_status'] == 'active' else ' · <span class=err>suspended from the panel</span>'}"
                        f"</td></tr>")
        body = (f"<h1>Workshop portal</h1><section><p class='muted'>A fictitious portal for the demo's panel workshops. "
                f"Pick a workshop to see the repair jobs offered to it; there is no real sign-in.</p>"
                f"<table><tr><th>Workshop</th><th>Area</th><th>Repairs</th><th>Jobs awaiting an answer</th></tr>"
                f"{''.join(rows)}</table></section>")
        return page("Workshop portal", body)

    async def jobs(self, request: Request) -> HTMLResponse:
        from ui.desk import esc, page
        workshop_id = request.path_params["workshop_id"]
        try:
            workshop = await self.network.get_workshop(workshop_id)
            tenders = await self.network.tenders_for(workshop_id)
        except ServiceError as exc:
            return page("Workshop portal", f"<p class='err'>{esc(exc)}</p><p><a href='/workshop'>All workshops</a></p>")
        cards: dict[str, list[str]] = {"open": [], "booked": [], "past": []}
        for t in sorted(tenders, key=lambda t: t["sent_at"], reverse=True):
            state, waiting = await self._state(t["claim_id"])
            status = job_status(workshop_id, state, waiting)
            group = "open" if status == "open" else "booked" if status in ("won", "paid") else "past"
            cards[group].append(self._card(workshop_id, t, state or {}, status))
        notice = request.query_params.get("notice", "")
        body = [f"<h1>{esc(workshop['name'])} <span class='pill'>{esc(workshop_id)}</span></h1>",
                f"<p class='muted'>{esc(workshop['area'])} · panel workshop · <a href='/workshop'>switch workshop</a> · "
                f"<a href='/workshop/{esc(workshop_id)}'>refresh</a></p>",
                f"<p class='err' role='status'>{esc(notice)}</p>" if notice else "",
                self._section("New jobs", cards["open"],
                              "No jobs waiting. New repair requests appear here when a claim is tendered to you."),
                self._section("Booked with you", cards["booked"], "None yet."),
                self._section("Past jobs", cards["past"], "None.")]
        return page(f"{workshop['name']}: jobs", "".join(body))

    async def respond(self, request: Request) -> RedirectResponse:
        workshop_id, claim_id = request.path_params["workshop_id"], request.path_params["claim_id"]
        decision = str((await request.form()).get("decision"))
        back = f"/workshop/{quote(workshop_id)}"
        state, waiting = await self._state(claim_id)
        if decision not in ("accept", "decline") or job_status(workshop_id, state, waiting) != "open":
            return RedirectResponse(f"{back}?notice={quote(f'{claim_id} is no longer open for an answer.')}", 303)
        event = {"type": "workshop_response", "workshop_id": workshop_id, "decision": decision}
        log.record(sender=f"Workshop {workshop_id} (portal)", receiver=log.AGENT, channel="portal", kind="request",
                   subject="workshop_response", payload={"claim_id": claim_id, "decision": decision})
        with log.for_claim(claim_id):   # the Claim Agent's own calls that follow are logged as the Claim Agent's
            new_state = await self.desk.graph.ainvoke(Command(resume=event), self.desk.config(claim_id))
        self.desk.claims[claim_id]["status"] = new_state.get("status")
        return RedirectResponse(f"{back}#{quote(claim_id)}", 303)

    # ------------------------------------------------------------ page parts

    @staticmethod
    def _section(title: str, cards: list[str], empty: str) -> str:
        from ui.desk import esc
        return (f"<section><h2>{esc(title)} ({len(cards)})</h2>"
                + ("".join(cards) or f"<p class='muted'>{esc(empty)}</p>") + "</section>")

    @staticmethod
    def _card(workshop_id: str, tender: dict[str, Any], state: dict[str, Any], status: str) -> str:
        from ui.desk import esc
        job, claim_id = tender["job"], tender["claim_id"]
        vehicle = (state.get("policy") or {}).get("vehicle") or {}
        car = " ".join(str(vehicle.get(k, "")) for k in ("model_year", "make", "model")).strip() or "vehicle"
        label, colour = LABELS[status]
        photos = "".join(f"<img src='/photos/{esc(p)}' alt='damage photo {esc(p)}' data-full='/photos/{esc(p)}' "
                         f"style='width:150px;height:100px;object-fit:cover;border-radius:5px;cursor:zoom-in'>"
                         for p in job.get("photos") or [])
        lines = "".join(f"<tr><td>{esc(l.get('part', '').replace('-', ' '))}</td><td>{esc(l.get('operation'))}</td>"
                        f"<td class='muted'>{esc(', '.join(l.get('damage') or []))}</td></tr>"
                        for l in job.get("lines") or [])
        out = [f"<div id='{esc(claim_id)}' style='border:1px solid #dde1e8;border-left:5px solid {colour};"
               f"border-radius:6px;padding:12px 14px;margin:0 0 12px'>",
               f"<p style='margin:0 0 6px'><b>{esc(claim_id)}</b> · {esc(car)} · round {esc(tender['round'])} · "
               f"<span class='pill' style='background:{colour};color:#fff'>{esc(label)}</span></p>",
               f"<p style='margin:0 0 6px'>Job value <b>SGD {esc(job.get('repair_amount'))}</b> including GST, "
               f"for the work below."
               + (" Accept or decline only: counter-offers cannot be accepted." if status == "open" else "") + "</p>",
               f"<div style='display:flex;flex-wrap:wrap;gap:8px;margin:6px 0'>{photos}</div>",
               f"<table><tr><th>Part</th><th>Work</th><th>Damage seen</th></tr>{lines}</table>"]
        if status == "open":
            ends = str(job.get("window_ends") or "")[11:16]
            form = (lambda decision, cls, text: f"<form class='inline' method='post' "   # noqa: E731
                    f"action='/workshop/{esc(workshop_id)}/jobs/{esc(claim_id)}'><input type='hidden' name='decision' "
                    f"value='{decision}'><button class='{cls}'>{text}</button></form>")
            out.append(f"<p style='margin:8px 0 0'>{form('accept', 'go', 'Accept job')}{form('decline', 'no', 'Decline')}"
                       f" <span class='muted'>Answer by {esc(ends)}. If you accept, the policyholder may choose you "
                       f"from the workshops that accepted.</span></p>")
        elif status in ("won", "paid"):
            report, offer = state.get("report") or {}, state.get("offer") or {}
            out.append(f"<p style='margin:8px 0 0'><b>Car:</b> {esc(report.get('vehicle_registration'))} · "
                       f"<b>Owner:</b> {esc(report.get('driver_name'))} · collect the excess of "
                       f"<b>SGD {esc(offer.get('excess'))}</b> from the owner; the insurer pays "
                       f"<b>SGD {esc(offer.get('insurer_pays'))}</b> against your invoice.</p>")
        out.append("</div>")
        return "".join(out)
