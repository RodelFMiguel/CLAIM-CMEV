"""Claim Buddy demo desk: one page to play the policyholder, the workshops and the finance officer.

    .venv/bin/python -m ui.desk        # http://127.0.0.1:8400/

It runs the Claim Agent graph in this process (checkpointed in memory, so claims waiting for a reply
are lost on restart; Aegra with PostgreSQL is the durable way to run it) and calls everything else
over the network: the six MCP servers and the Underwriting and Finance Agents over A2A. Start those
first with scripts/start_all.sh, which also starts this desk.

Every button sends the same event a real channel would (a policyholder's app, a workshop portal,
a finance console) and the page shows what the agents did with it.
"""

from __future__ import annotations

import html
import json
import os
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import uvicorn
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from agents.claim_agent.graph import build_graph
from agents.claim_agent.services import SGT, ServiceError, default_services
from agents import conversation_log as log
from agents.clients import A2AFinance, McpInvoices, McpNotifier, McpPayments
from agents.webpage import LOG_CSS, conversation_html
from ui.workshop_portal import WorkshopPortal

POLICIES = {   # the seeded synthetic policies: registration, main driver, what the scenario shows
    "POL-1001": ("SKP3168L", "Lim Mei Ling", "clean: straight-through"),
    "POL-1002": ("SNB2471D", "Rahman bin Yusof", "new policy: underwriting approves"),
    "POL-1003": ("SGX5520K", "Priya Nair", "two claims: approve with renewal flag"),
    "POL-1004": ("SLH8803E", "Marcus Teo", "lapsed on 1 Dec: declined today"),
    "POL-1005": ("SJA4196B", "Chen Jia Hui", "third party only: declined"),
    "POL-1006": ("SNE7732H", "Ethan Wong", "driver 22: SGD 6,000 excess"),
    "POL-1007": ("GBE6610T", "Faizal Hamid", "watch list: referred to a person"),
    "POL-1008": ("SFT1185C", "Kavitha Raj", "older car: possible total loss"),
    "POL-1009": ("SMQ9044A", "Benjamin Koh", "expired: declined"),
}
CSS = """
html.framed header{display:none}html.framed main{padding:12px 16px}
.picker{max-height:330px;overflow:auto;border:1px solid #eceef2;padding:6px;display:flex;flex-wrap:wrap;gap:6px}
.thumb{width:132px;border:2px solid #e3e6ec;border-radius:6px;background:#fff;font-size:12px;cursor:pointer;overflow:hidden}
.thumb img{width:100%;height:88px;object-fit:cover;display:block;background:#eceef2;cursor:zoom-in}
.thumb span{display:block;padding:3px 5px}.thumb:has(input:checked){border-color:#1d6b52;background:#eaf5f0}
.shots{display:flex;flex-wrap:wrap;gap:10px}.shot{margin:0;width:220px}
.shot img{width:220px;height:150px;object-fit:cover;border-radius:6px;cursor:zoom-in;display:block;background:#eceef2}
.shot figcaption{font-size:12px;color:#5b6475;margin-top:3px}
#lightbox{position:fixed;inset:0;background:rgba(10,14,22,.85);display:flex;align-items:center;justify-content:center;
z-index:10;cursor:zoom-out}#lightbox[hidden]{display:none}#lightbox img{max-width:92vw;max-height:84vh;border-radius:6px}
#lightbox p{color:#fff;text-align:center;margin:8px 0 0}
body{font:15px/1.5 system-ui,sans-serif;margin:0;background:#f5f6f8;color:#1d2330}
header{background:#1d2330;color:#fff;padding:14px 28px}header a{color:#fff;text-decoration:none;font-weight:700}
main{max-width:1180px;margin:0 auto;padding:20px 28px}section{background:#fff;border:1px solid #dde1e8;border-radius:8px;
padding:16px 20px;margin:0 0 16px}h1{font-size:22px;margin:4px 0 12px}h2{font-size:16px;margin:0 0 10px}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:5px 8px;border-bottom:1px solid #eceef2;
vertical-align:top;font-size:14px}th{color:#5b6475;font-weight:600}.pill{display:inline-block;padding:1px 9px;
border-radius:10px;background:#e8ecf5;font-size:13px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
button{font:inherit;padding:5px 12px;margin:2px 4px 2px 0;border-radius:6px;border:1px solid #9aa3b5;background:#fff;
cursor:pointer}button.go{background:#1d6b52;color:#fff;border-color:#1d6b52}button.no{background:#a33;color:#fff;
border-color:#a33}input,select,textarea{font:inherit;padding:4px 6px;border:1px solid #c3c9d4;border-radius:5px}
textarea{width:100%;font-family:ui-monospace,monospace;font-size:13px}.muted{color:#6b7385;font-size:13px}
pre{white-space:pre-wrap;margin:0;font:inherit}form.inline{display:inline}.err{color:#a33;font-weight:600}
"""


LIGHTBOX = """
<div id='lightbox' hidden role='dialog' aria-label='Photo preview'><div><img alt=''><p></p></div></div>
<script>(function(){var box=document.getElementById('lightbox'),img=box.querySelector('img'),cap=box.querySelector('p');
document.addEventListener('click',function(e){var t=e.target;if(t.tagName==='IMG'&&t.dataset.full){e.preventDefault();
img.src=t.dataset.full;img.alt=t.alt;cap.textContent=t.alt+' · click anywhere or press Esc to close';box.hidden=false}
else if(!box.hidden&&box.contains(t)){box.hidden=true}});
document.addEventListener('keydown',function(e){if(e.key==='Escape')box.hidden=true});
var picked=document.getElementById('picked');function count(){if(!picked)return;var n=document.querySelectorAll(
"form input[name=photo]:checked").length;picked.textContent=n+' selected'+(n<2?' (pick at least two)':'')}
document.addEventListener('change',count);count()})()</script>"""

LOADER = """
<div id='busy' hidden role='status' aria-live='polite'><div class='busy-card'>
<div class='busy-head'><span class='spin'></span><b id='busy-title'>Working</b></div>
<ol id='busy-steps'></ol><p class='muted' id='busy-time'></p>
<p class='muted'>Steps are what the backend runs for this action; the highlight follows typical timing,
not live progress. Watch the log terminal, the agent dashboards or LangSmith for the real trace.</p></div></div>
<style>
#busy{position:fixed;inset:0;background:rgba(29,35,48,.55);display:flex;align-items:center;justify-content:center;z-index:9}
#busy[hidden]{display:none}.busy-card{background:#fff;border-radius:10px;padding:20px 24px;max-width:560px;width:calc(100% - 32px)}
.busy-head{display:flex;gap:10px;align-items:center;font-size:17px;margin-bottom:8px}
.spin{width:18px;height:18px;border:3px solid #d6dbe6;border-top-color:#1d6b52;border-radius:50%;animation:sp 0.8s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}#busy-steps{margin:6px 0 8px 18px;padding:0}
#busy-steps li{padding:3px 0;color:#9aa3b5}#busy-steps li.done{color:#1d6b52}#busy-steps li.done::marker{content:'✓  '}
#busy-steps li.now{color:#1d2330;font-weight:600}
@media (prefers-reduced-motion:reduce){.spin{animation:none}}
</style>
<script>
(function(){
const S={
 create:['Claim Agent: check the report and guardrails (Python)',
  'Damage estimation MCP: part + damage models on each photo, price the lines',
  'Policy admin MCP: cover, excess, claims history, watch list',
  'Claim Agent: route by the Claims Handler Policy, cite the sections',
  'Underwriting Agent (A2A), if referred: rules, RAG explanation via Ollama',
  'Workshops MCP: tender the repair to the panel',
  'Notifications MCP: send the offer to the policyholder'],
 ph_response:['Claim Agent: record the policyholder\\'s answer','Notifications MCP: confirm or withdraw tenders','Waiting state saved; page refreshes'],
 workshop_response:['Claim Agent: record the workshop\\'s answer','Check whether a choice can be offered','Notifications MCP: send the workshop list if ready'],
 ph_choice:['Claim Agent: book the chosen workshop','Notifications MCP: tell the policyholder and workshops',
  'Finance Agent (A2A): register the payable','Stop the one-hour clock'],
 photos:['Claim Agent: add the new photos','Damage estimation MCP: re-estimate','Claim Agent: route again'],
 timer:['Claim Agent: apply the window timeout','Notifications MCP: send any follow-up'],
 invoice:['Invoices MCP: store the invoice','Finance Agent (A2A): match lines and totals to the assessment',
  'Finance Agent: check payee, holds and approval limit (Financial Payment Policy)',
  'Payments MCP: schedule the payment, or hold / refer','Notifications MCP: notify','Claim Agent: close the claim once paid'],
 officer:['Finance Agent (A2A): record the officer\\'s action','Finance Agent: rerun the invoice checks','Payments MCP: schedule if now payable','Claim Agent: close the claim once paid']};
const T={create:'Processing the claim',invoice:'Finance Agent is checking the invoice',officer:'Finance Agent is updating the payable',ph_choice:'Booking the repair'};
function kind(f){const a=f.getAttribute('action')||'';if(a==='/claims')return'create';if(a.endsWith('/invoice'))return'invoice';
 if(a.endsWith('/officer'))return'officer';const t=(f.querySelector("[name=type]")||{}).value||'';
 if(t.endsWith('_window_closed'))return'timer';return S[t]?t:'timer';}
document.addEventListener('submit',function(e){const f=e.target;if(f.method.toLowerCase()!=='post')return;
 const k=kind(f),steps=S[k],ol=document.getElementById('busy-steps');ol.innerHTML='';
 steps.forEach(s=>{const li=document.createElement('li');li.textContent=s;ol.appendChild(li)});
 document.getElementById('busy-title').textContent=T[k]||'Claim Agent is working';
 document.getElementById('busy').hidden=false;f.querySelectorAll('button').forEach(b=>b.disabled=true);
 const lis=[...ol.children],t0=Date.now(),per=k==='create'?2500:1200;let i=0;
 function tick(){const n=Math.min(lis.length-1,Math.floor((Date.now()-t0)/per));
  lis.forEach((li,j)=>li.className=j<n?'done':j===n?'now':'');
  document.getElementById('busy-time').textContent=Math.floor((Date.now()-t0)/1000)+' s elapsed';}
 tick();setInterval(tick,300);});
window.addEventListener('pageshow',function(e){if(e.persisted)document.getElementById('busy').hidden=true;});
})();
</script>"""


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{esc(title)}</title>"
                        f"<meta name='viewport' content='width=device-width,initial-scale=1'><style>{CSS}{LOG_CSS}</style></head>"
                        f"<body><script>if(window.top!==window.self)document.documentElement.className='framed'</script>"
                        f"<header><a href='/all' style='color:#cfd6e6'>All agents</a> "
                        f"<a href='/' style='color:#fff;font-weight:700'>Claim desk</a> "
                        f"<a href='http://127.0.0.1:8301/dashboard' style='color:#cfd6e6'>Underwriting Agent</a> "
                        f"<a href='http://127.0.0.1:8302/dashboard' style='color:#cfd6e6'>Finance Agent</a> "
                        f"<a href='/workshop' style='color:#cfd6e6'>Workshop portal</a> "
                        f"<span class='muted' style='color:#aab'>"
                        f"· synthetic data · not a real insurer</span></header><main>{body}</main>{LOADER}{LIGHTBOX}</body></html>")


def photo_picker(photos: list[str], checked: tuple[str, ...] = ()) -> str:
    """Thumbnails with a tick box each. Clicking the picture opens it full size; clicking the box selects it."""
    return "".join(
        f"<label class='thumb'><img src='/photos/{esc(p)}' alt='damage photo {esc(p)}' loading='lazy' "
        f"data-full='/photos/{esc(p)}'><span><input type='checkbox' name='photo' value='{esc(p)}'"
        f"{' checked' if p in checked else ''}> {esc(p)}</span></label>" for p in photos)


def damage_photos(state: dict[str, Any]) -> str:
    paths = (state.get("report") or {}).get("photo_paths") or []
    if not paths:
        return ""
    issues: dict[str, str] = {}
    for prob in (state.get("photos") or {}).get("problems") or []:
        issues.setdefault(prob.get("photo", ""), prob.get("code", "").replace("_", " "))
    cards = "".join(
        f"<figure class='shot'><img src='/photos/{esc(p)}' alt='damage photo {esc(p)}' data-full='/photos/{esc(p)}'>"
        f"<figcaption>{esc(p)}" + (f" · <b class='err'>{esc(issues[p])}</b>" if p in issues else "")
        + "</figcaption></figure>" for p in paths)
    return (f"<section><h2>Damage photos ({len(paths)})</h2><div class='shots'>{cards}</div>"
            f"<p class='muted'>Click a photo to see it full size. These are what the damage server assessed.</p></section>")


async def all_agents(request: Request) -> HTMLResponse:
    """Every agent on one screen: the desk (where the Claim Agent runs) beside the Underwriting and Finance Agents'
    own pages. Each pane is the agent's real page, so actions in the desk show up live in the other two."""
    return HTMLResponse(f"""<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Claim Buddy: all agents</title>
<meta name='viewport' content='width=device-width,initial-scale=1'><style>
html,body{{margin:0;height:100%;font:14px/1.4 system-ui,sans-serif;background:#1d2330}}
.top{{color:#fff;padding:8px 16px;display:flex;gap:16px;align-items:baseline}}.top a{{color:#cfd6e6;text-decoration:none}}
.top .muted{{color:#aab;font-size:12px}}
.wall{{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);grid-template-rows:1fr 1fr;gap:6px;
padding:0 6px 6px;height:calc(100% - 40px);box-sizing:border-box}}
.pane{{background:#f5f6f8;border-radius:6px;display:flex;flex-direction:column;overflow:hidden;min-height:0}}
.pane.desk{{grid-row:1 / span 2}}
.pane h2{{margin:0;padding:6px 12px;font-size:13px;color:#fff;display:flex;justify-content:space-between}}
.pane h2 a{{color:#fff;opacity:.8;font-weight:400;text-decoration:none}}
.desk h2{{background:#1d6b52}}.uw h2{{background:#3b4f8f}}.fin h2{{background:#8a5a12}}
iframe{{border:0;flex:1;width:100%;background:#f5f6f8}}
@media (max-width:900px){{.wall{{grid-template-columns:1fr;grid-template-rows:auto;height:auto}}
.pane{{height:80vh}}.pane.desk{{grid-row:auto}}}}
</style></head><body>
<div class='top'><b>Claim Buddy · all agents</b><a href='/'>Claim desk only</a>
<span class='muted'>Left: the desk, where the Claim Agent runs. Right: the Underwriting and Finance Agents' own pages,
refreshing every 5 seconds. Synthetic data, not a real insurer.</span></div>
<div class='wall'>
<div class='pane desk'><h2>Claim Agent · claim desk (8400)<a href='/' target='_blank'>open ↗</a></h2>
<iframe name='desk' src='/' title='Claim desk'></iframe></div>
<div class='pane uw'><h2>Underwriting Agent (8301)<a href='http://127.0.0.1:8301/dashboard' target='_blank'>open ↗</a></h2>
<iframe src='http://127.0.0.1:8301/dashboard' title='Underwriting Agent'></iframe></div>
<div class='pane fin'><h2>Finance Agent (8302)<a href='http://127.0.0.1:8302/dashboard' target='_blank'>open ↗</a></h2>
<iframe src='http://127.0.0.1:8302/dashboard' title='Finance Agent'></iframe></div>
</div></body></html>""")


class Desk:
    def __init__(self, services=None) -> None:
        self.services = services or default_services()
        self.graph = build_graph(self.services, checkpointer=InMemorySaver())
        self.claims: dict[str, dict[str, Any]] = {}
        self.notes = McpNotifier()
        self.invoices, self.payments, self.finance = McpInvoices(), McpPayments(), A2AFinance()
        self.photo_root = self.services.photo_root

    def photos(self, limit: int = 80) -> list[str]:
        if not self.photo_root.is_dir():
            return []
        return sorted(p.name for p in self.photo_root.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})[:limit]

    @staticmethod
    def config(claim_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": claim_id}}

    async def close_if_paid(self, claim_id: str, result: dict[str, Any]) -> None:
        """When the Finance Agent reports the payable paid, record the closure in the Claim Agent's own state
        (status 'closed' plus an audit entry naming the payment), so the desk and the audit trail agree."""
        fin = await self.finance.request(action="get_claim", claim_id=claim_id)
        payable = fin.get("payable") or {}
        if payable.get("status") != "paid":
            return
        state, _ = await self.snapshot(claim_id)
        if state.get("status") not in ("booked", "self_repair"):
            return
        paid = [d for d in fin.get("decisions") or [] if d.get("payment")]
        result = paid[-1] if paid else result
        payment = result.get("payment") or {}
        entry = {"at": datetime.now(SGT).replace(microsecond=0).isoformat(), "node": "finance_agent",
                 "event": "claim_closed", "closed_from": state.get("status"),
                 "invoice_id": result.get("invoice_id"), "payment_id": payment.get("payment_id"),
                 "amount_payable": result.get("amount_payable"), "scheduled_for": payment.get("scheduled_for")}
        await self.graph.aupdate_state(self.config(claim_id), {"status": "closed", "audit": [entry]})
        self.claims[claim_id]["status"] = "closed"
        self.claims[claim_id]["finance_note"] = (f"{result.get('invoice_id')}: paid {payment.get('payment_id')} "
                                                 f"(approved by {payment.get('approved_by') or 'finance_agent'}); claim closed")
        self.claims[claim_id]["closed_from"] = state.get("status")

    async def snapshot(self, claim_id: str):
        snap = await self.graph.aget_state(self.config(claim_id))
        waiting = [i.value for t in snap.tasks for i in t.interrupts]
        return snap.values, (waiting[0] if waiting else None)

    # ------------------------------------------------------------ pages

    async def photo(self, request: Request) -> Response:
        """Serve one damage photo from the shared photo folder, for previews only. Paths outside it are refused."""
        root = self.photo_root.resolve()
        path = (root / request.path_params["name"]).resolve()
        if root not in path.parents or not path.is_file() or path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
            return Response("not found", status_code=404)
        return FileResponse(path, headers={"Cache-Control": "max-age=3600"})

    async def reconcile(self, claim_id: str) -> None:
        """A finance officer can pay from the Finance Agent's own console, outside the desk. Pick that up here."""
        if self.claims.get(claim_id, {}).get("status") in ("booked", "self_repair"):
            try:
                await self.close_if_paid(claim_id, {})
            except ServiceError:
                pass   # the Finance Agent is down: the claim stays as it is and is checked again on the next view

    async def home(self, request: Request) -> HTMLResponse:
        for cid in list(self.claims):
            await self.reconcile(cid)
        rows = "".join(
            f"<tr><td><a href='/claims/{esc(cid)}'>{esc(cid)}</a></td><td>{esc(c['policy'])}</td>"
            f"<td>{esc(c['created'])}</td><td><span class='pill'>{esc(c.get('status'))}</span></td></tr>"
            for cid, c in sorted(self.claims.items(), reverse=True)) or "<tr><td colspan=4 class='muted'>No claims yet.</td></tr>"
        options = "".join(f"<option value='{p}'>{p} · {esc(d)} · {esc(s)}</option>" for p, (_, d, s) in POLICIES.items())
        photos = self.photos()
        photo_boxes = photo_picker(photos, checked=('000023.jpg', '000015.jpg')) or (
            f"<p class='err'>No photos in {esc(self.photo_root)}</p>")
        body = f"""
<h1>Claims</h1>
<section><table><tr><th>Claim</th><th>Policy</th><th>Reported</th><th>Status</th></tr>{rows}</table></section>
<section><h2>Report an accident (as the policyholder)</h2>
<form method='post' action='/claims'>
<p>Policy <select name='policy'>{options}</select>
 Driver (blank = main driver) <input name='driver' size='18' placeholder='e.g. Jane Doe'></p>
<p>Accident <input name='minutes_ago' value='45' size='4'> minutes ago ·
 <label><input type='checkbox' name='injury'> someone was injured</label> ·
 <label><input type='checkbox' name='third_party'> another vehicle involved</label></p>
<p><input name='description' size='90' value='Hit a bollard while parking; front left damaged.'></p>
<p class='muted'>Photos from {esc(self.photo_root)} (CarDD test photos work with the damage model). Tick at least two;
click a picture to see it full size. <b id='picked'></b></p>
<div class='picker'>{photo_boxes}</div>
<p><button class='go'>Submit claim: photos are all in, the hour starts now</button></p></form></section>"""
        body += conversation_html(log.entries(), "Claim Agent conversation log (all claims)",
                                  "No messages yet. Report a claim to see the Claim Agent talk to the other agents.")
        return page("Claim Buddy desk", body)

    async def create(self, request: Request) -> RedirectResponse:
        form = await request.form()
        policy = str(form.get("policy"))
        plate, driver, _ = POLICIES.get(policy, POLICIES["POL-1001"])
        now = datetime.now(SGT).replace(microsecond=0)
        minutes = max(1, int(str(form.get("minutes_ago") or "45")))
        # Time-based, so IDs stay unique across desk restarts: the MCP servers keep their records (tenders,
        # messages, invoices) and would otherwise mix a new claim with an old one of the same ID.
        claim_id = f"CB-{now:%m%d-%H%M%S}"
        while claim_id in self.claims:
            claim_id = f"{claim_id}x"
        report = {
            "claim_id": claim_id, "policy_number": policy, "vehicle_registration": plate,
            "driver_name": str(form.get("driver") or "").strip() or driver,
            "accident_at": (now - timedelta(minutes=minutes)).isoformat(),
            "reported_at": (now - timedelta(minutes=max(0, minutes - 10))).isoformat(),
            "photos_completed_at": now.isoformat(), "location": "Singapore",
            "description": str(form.get("description") or ""), "injury": bool(form.get("injury")),
            "third_party": bool(form.get("third_party")), "photo_paths": form.getlist("photo"),
        }
        self.claims[claim_id] = {"policy": policy, "created": now.strftime("%H:%M:%S"), "status": "assessing"}
        with log.for_claim(claim_id):
            state = await self.graph.ainvoke({"report": report}, self.config(claim_id))
        self.claims[claim_id]["status"] = state.get("status")
        return RedirectResponse(f"/claims/{claim_id}", status_code=303)

    async def event(self, request: Request) -> RedirectResponse:
        claim_id = request.path_params["claim_id"]
        form = await request.form()
        event = {k: v for k, v in form.items() if k != "photo"}
        if event.get("type") == "photos":
            event["photo_paths"] = form.getlist("photo")
            event["submitted_at"] = datetime.now(SGT).replace(microsecond=0).isoformat()
        with log.for_claim(claim_id):
            state = await self.graph.ainvoke(Command(resume=event), self.config(claim_id))
        self.claims[claim_id]["status"] = state.get("status")
        return RedirectResponse(f"/claims/{claim_id}", status_code=303)

    async def invoice(self, request: Request) -> RedirectResponse:
        claim_id = request.path_params["claim_id"]
        form = await request.form()
        workshop = str(form.get("submitted_by")).split(":")[-1]
        try:
            with log.acting(f"Workshop {workshop} (via desk)"), log.for_claim(claim_id):
                record = await self.invoices.submit(claim_id, str(form.get("submitted_by")),
                                                    json.loads(str(form.get("invoice"))))
                result = await self.finance.request(action="process_invoice", claim_id=claim_id,
                                                    invoice_id=record["invoice_id"])
            self.claims[claim_id]["finance_note"] = f"{record['invoice_id']}: {result.get('decision')}"
            await self.close_if_paid(claim_id, result)
        except (ServiceError, json.JSONDecodeError) as exc:
            self.claims[claim_id]["finance_note"] = f"error: {exc}"
        return RedirectResponse(f"/claims/{claim_id}#finance", status_code=303)

    async def officer(self, request: Request) -> RedirectResponse:
        claim_id = request.path_params["claim_id"]
        form = await request.form()
        action, name = str(form.get("action")), str(form.get("officer") or "").strip()
        try:
            with log.acting(f"Finance officer {name or '(unnamed)'} (via desk)"), log.for_claim(claim_id):
                if action == "verify_payee":
                    await self.payments.verify_payee(str(form.get("payee_id")), name)
                    last = (await self.finance.request(action="get_claim", claim_id=claim_id))["payable"]["last_invoice_id"]
                    result = await self.finance.request(action="process_invoice", claim_id=claim_id, invoice_id=last)
                elif action == "release_hold":
                    result = await self.finance.request(action="release_hold", claim_id=claim_id,
                                                        code=str(form.get("code")), released_by=name)
                elif action == "officer_payment":
                    result = await self.finance.request(action="officer_payment", claim_id=claim_id,
                                                        invoice_id=str(form.get("invoice_id")), officer=name,
                                                        reason=str(form.get("reason") or "").strip())
                    if result.get("status") == "refused" or result.get("decision") != "pay":
                        result = {"status": f"not paid ({'; '.join(result.get('reasons') or [])})"}
                    else:
                        result = {**result, "status": "paid by officer"}
                else:
                    result = await self.finance.request(action="approve_payment", claim_id=claim_id,
                                                        invoice_id=str(form.get("invoice_id")), approved_by=name)
                self.claims[claim_id]["finance_note"] = f"{action}: {result.get('status') or result.get('decision')}"
                await self.close_if_paid(claim_id, result)
        except ServiceError as exc:
            self.claims[claim_id]["finance_note"] = f"error: {exc}"
        return RedirectResponse(f"/claims/{claim_id}#finance", status_code=303)

    async def claim(self, request: Request) -> HTMLResponse:
        claim_id = request.path_params["claim_id"]
        if claim_id not in self.claims:
            return page("Not found", "<p>No such claim on this desk.</p>")
        await self.reconcile(claim_id)
        state, waiting = await self.snapshot(claim_id)
        try:
            messages = await self.notes.list(claim_id=claim_id)
        except ServiceError as exc:
            messages = [{"recipient": "desk", "kind": "error", "text": str(exc), "sent_at": "", "sender": "desk"}]
        body = [f"<h1>{esc(claim_id)} <span class='pill'>{esc(state.get('status'))}</span></h1>",
                damage_photos(state), "<div class='grid'><div>", self.summary(state), "</div><div>",
                await self.actions(claim_id, state, waiting), "</div></div>",
                await self.finance_panel(claim_id, state),
                conversation_html(log.entries(claim_id), "Agent conversation for this claim"),
                self.message_table(messages), self.audit_table(state)]
        return page(claim_id, "".join(body))

    # ------------------------------------------------------------ page parts

    @staticmethod
    def summary(state: dict[str, Any]) -> str:
        out = ["<section><h2>Assessment</h2><table>"]
        report = state.get("report") or {}
        out.append(f"<tr><th>Policy</th><td>{esc(report.get('policy_number'))} · {esc(report.get('driver_name'))} · "
                   f"{esc(report.get('vehicle_registration'))}</td></tr>")
        est = state.get("estimate") or {}
        if est:
            totals = (est.get("estimate") or {}).get("with_gst") or {}
            out.append(f"<tr><th>Estimate</th><td>{esc(est.get('status'))}"
                       + (f": SGD {esc(totals.get('low'))} – {esc(totals.get('middle'))} – {esc(totals.get('high'))} with GST"
                          if totals else "") + "</td></tr>")
            for line in est.get("lines", []):
                rng = line.get("range")
                out.append(f"<tr><td class='muted'>{esc(line['part'])}</td><td class='muted'>{esc(line['operation'])} · "
                           f"{esc(' – '.join(rng) if rng else line.get('support_status'))}</td></tr>")
        route = state.get("route") or {}
        if route:
            rules = "<br>".join(f"{esc(h['rule'])} → {esc(h['outcome'])} ({esc(h['section'])}): {esc(h['reason'])}"
                                for h in route.get("deciding_rules", [])) or "all straight-through criteria met"
            cites = ", ".join(f"{esc(c['section'])} {esc(c['title'])}" for c in route.get("citations", []))
            out.append(f"<tr><th>Route</th><td><b>{esc(route.get('outcome'))}</b><br>{rules}<br>"
                       f"<span class='muted'>Cited: {cites}</span></td></tr>")
        uw = state.get("underwriting")
        if uw:
            conds = "; ".join(c.get("text", "") for c in uw.get("conditions") or [])
            out.append(f"<tr><th>Underwriting</th><td><b>{esc(uw.get('decision'))}</b>"
                       f"{' · risk points ' + esc(uw.get('risk_points')) if uw.get('risk_points') is not None else ''}<br>"
                       f"{esc('; '.join(uw.get('reasons') or []))}{'<br>Conditions: ' + esc(conds) if conds else ''}"
                       + (f"<br><i>{esc(uw['explanation'])}</i>" if uw.get("explanation") else "")
                       + f"<br><span class='muted'>RAG: retrieved "
                       f"{esc(', '.join(r['section'] for r in (uw.get('rag') or {}).get('retrieved', [])))}"
                       f" · explanation: {esc(uw.get('explanation_source'))}</span></td></tr>")
        elif route and route.get("outcome") != "underwriting":
            why = {"stp": "straight-through: no underwriting rule applied, so the Claim Agent made the offer itself",
                   "decline": "declined on cover before any referral", "human": "sent to a person instead",
                   "more_photos": "waiting for more photos first"}.get(route.get("outcome"), f"route {route.get('outcome')}")
            out.append(f"<tr><th>Underwriting</th><td class='muted'>Underwriting Agent not involved ({esc(why)}). "
                       f"A new policy (POL-1002), recent claims (POL-1003), an unnamed or young driver, or a "
                       f"watch-listed vehicle (POL-1007) sends a claim there.</td></tr>")
        offer = state.get("offer")
        if offer:
            out.append(f"<tr><th>Offer</th><td>repair SGD {esc(offer['repair_amount'])} · excess SGD {esc(offer['excess'])}"
                       f" · we pay SGD {esc(offer['insurer_pays'])} · answer: {esc(offer.get('response') or 'waiting')}</td></tr>")
        if state.get("chosen_workshop"):
            out.append(f"<tr><th>Workshop</th><td>{esc(state['chosen_workshop']['name'])}</td></tr>")
        if state.get("handoff_reasons"):
            out.append(f"<tr><th>Handed to a person</th><td>{esc('; '.join(state['handoff_reasons']))}</td></tr>")
        sla = state.get("sla") or {}
        if sla:
            out.append(f"<tr><th>One hour</th><td>started {esc(sla.get('started_at', '')[11:19])}"
                       + (f" · finished in {esc(sla.get('elapsed_minutes'))} min · {'met' if sla.get('met') else 'missed'}"
                          if sla.get("completed_at") else f" · deadline {esc(sla.get('deadline', '')[11:19])}") + "</td></tr>")
        if state.get("guardrail_flags"):
            out.append(f"<tr><th>Guardrail flags</th><td>{esc(state['guardrail_flags'])}</td></tr>")
        out.append("</table></section>")
        return "".join(out)

    async def actions(self, claim_id: str, state: dict[str, Any], waiting: dict[str, Any] | None) -> str:
        def button(label: str, cls: str = "", **event: str) -> str:
            fields = "".join(f"<input type='hidden' name='{esc(k)}' value='{esc(v)}'>" for k, v in event.items())
            return (f"<form class='inline' method='post' action='/claims/{esc(claim_id)}/event'>{fields}"
                    f"<button class='{cls}'>{esc(label)}</button></form>")

        if not waiting:
            return "<section><h2>Waiting for</h2><p class='muted'>Nothing: the Claim Agent has finished.</p></section>"
        out = [f"<section><h2>Waiting for {esc(waiting.get('waiting_for'))}</h2>"]
        if waiting.get("waiting_for") == "photos":
            boxes = photo_picker(self.photos())
            out.append(f"<form method='post' action='/claims/{esc(claim_id)}/event'><input type='hidden' name='type' "
                       f"value='photos'><div class='picker'>{boxes}</div>"
                       f"<button class='go'>Send more photos (as the policyholder)</button></form>")
        elif waiting.get("waiting_for") == "replies":
            offer, tender = state.get("offer") or {}, state.get("tender") or {}
            if not offer.get("response"):
                out.append("<p><b>Policyholder</b>: offer of SGD " + esc(offer.get("insurer_pays")) + " after excess<br>"
                           + button("Accept offer", "go", type="ph_response", decision="accept")
                           + button("Reject: I'll use my own workshop", "no", type="ph_response", decision="reject") + "</p>")
            sent = [w for r in tender.get("sent", []) for w in r["workshop_ids"]]
            names = {w["workshop_id"]: w["name"] for w in tender.get("panel", [])}
            rows = []
            for w in sent:
                answer = tender.get("responses", {}).get(w)
                rows.append(f"<tr><td>{esc(w)} {esc(names.get(w, ''))} <a class='muted' href='/workshop/{esc(w)}#"
                            f"{esc(claim_id)}'>portal</a></td><td>" + (
                    esc(answer) if answer else button("Accept", "go", type="workshop_response", workshop_id=w,
                                                      decision="accept")
                    + button("Decline", "no", type="workshop_response", workshop_id=w, decision="decline")) + "</td></tr>")
            out.append(f"<p><b>Workshops</b> (round {esc(tender.get('round'))}, accept or decline only; answer here "
                       f"or in each workshop's <a href='/workshop'>portal</a>)</p>"
                       f"<table>{''.join(rows)}</table><p class='muted'>Timers:</p>"
                       + button("Offer window closed", type="offer_window_closed")
                       + button("Tender window closed", type="tender_window_closed"))
        elif waiting.get("waiting_for") in ("workshop_choice", "choice"):   # the Claim Agent says workshop_choice
            names = {w["workshop_id"]: w["name"] for w in (state.get("tender") or {}).get("panel", [])}
            out.append("<p><b>Policyholder</b> chooses a workshop:</p>"
                       + "".join(button(f"{w} {names.get(w, '')}", "go", type="ph_choice", workshop_id=w)
                                 for w in waiting.get("options", []))
                       + "<p class='muted'>Choosing books the repair and hands the claim to the Finance Agent.</p>"
                       + "<p class='muted'>Timer:</p>" + button("Choice window closed", type="choice_window_closed"))
        else:   # never leave the user without a way forward if the Claim Agent waits for something new
            out.append(f"<p class='err'>The desk has no controls for this wait. The Claim Agent expects: "
                       f"{esc(', '.join(waiting.get('events') or []))}</p>")
        out.append("</section>")
        return "".join(out)

    async def finance_panel(self, claim_id: str, state: dict[str, Any]) -> str:
        if state.get("status") not in ("booked", "self_repair", "closed"):
            return ""
        opened_as = self.claims[claim_id].get("closed_from") or state.get("status")
        note = self.claims[claim_id].get("finance_note")
        try:
            fin = await self.finance.request(action="get_claim", claim_id=claim_id)
        except ServiceError as exc:
            return f"<section id='finance'><h2>Finance</h2><p class='err'>Finance Agent unavailable: {esc(exc)}</p></section>"
        payable = fin.get("payable") or {}
        kind = (payable.get("kind") or ("panel_repair" if opened_as == "booked" else "reimbursement"))
        out = [f"<section id='finance'><h2>Finance: {esc(kind.replace('_', ' '))} · "
               f"<span class='pill'>{esc(payable.get('status', 'not handed over'))}</span></h2>"]
        if note:
            out.append(f"<p><b>Last action:</b> {esc(note)}</p>")
        for d in fin.get("decisions", []):
            pay = d.get("payment") or {}
            out.append(f"<p><b>{esc(d.get('invoice_id'))}: {esc(d.get('decision'))}</b> · total SGD {esc(d.get('invoice_total'))}"
                       f" · payable SGD {esc(d.get('amount_payable'))}"
                       + (f" · {esc(pay.get('payment_id'))} scheduled {esc(pay.get('scheduled_for'))}" if pay else "")
                       + f"<br><span class='muted'>{esc('; '.join(d.get('reasons') or []))} · cited "
                       f"{esc(', '.join(c['section'] for c in d.get('citations') or []))}</span></p>")
        if payable.get("status") in ("on_hold", "awaiting_approval", "referred"):
            codes = {c.get("code") for c in (payable.get("payable") or {}).get("conditions") or []}
            holds = "".join(f"<option>{c}</option>" for c in codes if c and c.startswith("hold_"))
            payee = (payable.get("payable") or {}).get("workshop", {}) or {}
            payee_id = payee.get("workshop_id") or (payable.get("payable") or {}).get("policyholder_id")
            form = lambda action, extra: (  # noqa: E731
                f"<form class='inline' method='post' action='/claims/{esc(claim_id)}/officer'>"
                f"<input type='hidden' name='action' value='{action}'>{extra}"
                f"<input name='officer' placeholder='officer name' size='12'><button>{'pay manually' if action == 'officer_payment' else action.replace('_', ' ')}</button></form> ")
            out.append("<p><b>Finance officer:</b> "
                       + (form("release_hold", f"<select name='code'>{holds}</select>") if holds else "")
                       + form("approve_payment", f"<input type='hidden' name='invoice_id' value='{esc(payable.get('last_invoice_id'))}'>")
                       + form("verify_payee", f"<input type='hidden' name='payee_id' value='{esc(payee_id)}'>") + "</p>"
                       + "<p><b>Or pay it manually</b> <span class='muted'>(section 9.3: clears referrals, section 8 holds "
                       "and the SGD limit; an unverified account or a rejected invoice still stops it)</span>: "
                       + form("officer_payment", f"<input type='hidden' name='invoice_id' value='{esc(payable.get('last_invoice_id'))}'>"
                              "<input name='reason' placeholder='reason' size='24' required>") + "</p>")
        if payable.get("status") in ("awaiting_invoice", None):
            draft, submitter = self.draft_invoice(claim_id, state, kind, len(fin.get('decisions') or []) + 1)
            out.append(f"<form method='post' action='/claims/{esc(claim_id)}/invoice'>"
                       f"<p>Submit an invoice as <input name='submitted_by' value='{esc(submitter)}' size='22'> "
                       f"<span class='muted'>(draft billed at the middle of each range; edit it to test the checks)</span></p>"
                       f"<textarea name='invoice' rows='12'>{esc(json.dumps(draft, indent=1))}</textarea>"
                       f"<button class='go'>Submit invoice to Finance</button></form>")
        out.append("</section>")
        return "".join(out)

    @staticmethod
    def draft_invoice(claim_id: str, state: dict[str, Any], kind: str, n: int = 1) -> tuple[dict[str, Any], str]:
        cent = Decimal("0.01")
        lines = [{"part": l["part"], "operation": l["operation"],
                  "amount": str(((Decimal(l["range"][0]) + Decimal(l["range"][1])) / 2).quantize(cent, ROUND_HALF_UP))}
                 for l in (state.get("estimate") or {}).get("lines", []) if l.get("range")]
        subtotal = sum(Decimal(l["amount"]) for l in lines)
        gst = (subtotal * Decimal("0.09")).quantize(cent, ROUND_HALF_UP)
        panel = kind == "panel_repair" and state.get("chosen_workshop")
        issuer = ({"type": "workshop", "id": state["chosen_workshop"]["workshop_id"], "name": state["chosen_workshop"]["name"],
                   "gst_registered": True} if panel else
                  {"type": "workshop", "id": None, "name": "Own Choice Garage", "gst_registered": True})
        draft = {"invoice_number": f"INV-{claim_id.removeprefix('CB-')}-{n}", "invoice_date": datetime.now(SGT).date().isoformat(),
                 "claim_id": claim_id, "currency": "SGD", "issuer": issuer, "lines": lines, "subtotal": str(subtotal),
                 "gst": str(gst), "total": str(subtotal + gst), "paid": not panel}
        submitter = (f"workshop:{issuer['id']}" if panel
                     else f"policyholder:{((state.get('policy') or {}).get('policyholder') or {}).get('id', '')}")
        return draft, submitter

    @staticmethod
    def message_table(messages: list[dict[str, Any]]) -> str:
        rows = "".join(f"<tr><td class='muted'>{esc(m.get('sent_at', '')[11:19])}</td><td>{esc(m.get('recipient'))}</td>"
                       f"<td>{esc(m.get('kind'))}<div class='muted'>{esc(m.get('sender'))} · {esc(m.get('source'))}</div></td>"
                       f"<td><pre>{esc(m.get('text'))}</pre></td></tr>" for m in messages)
        return (f"<section><h2>Messages sent ({len(messages)})</h2><table><tr><th>Time</th><th>To</th><th>Kind</th>"
                f"<th>Text</th></tr>{rows}</table></section>")

    @staticmethod
    def audit_table(state: dict[str, Any]) -> str:
        rows = "".join(f"<tr><td class='muted'>{esc(a.get('at', '')[11:19])}</td><td>{esc(a.get('node'))}</td>"
                       f"<td>{esc(a.get('event'))}</td><td class='muted'>"
                       f"{esc(json.dumps({k: v for k, v in a.items() if k not in ('at', 'node', 'event')}, default=str)[:300])}"
                       f"</td></tr>" for a in state.get("audit") or [])
        return f"<section><h2>Claim Agent audit trail</h2><table>{rows}</table></section>"


def create_app(services=None) -> Starlette:
    desk = Desk(services)
    portal = WorkshopPortal(desk)
    return Starlette(routes=[
        Route("/workshop", portal.choose), Route("/workshop/{workshop_id}", portal.jobs),
        Route("/workshop/{workshop_id}/jobs/{claim_id}", portal.respond, methods=["POST"]),
        Route("/", desk.home), Route("/claims", desk.create, methods=["POST"]),
        Route("/claims/{claim_id}", desk.claim), Route("/claims/{claim_id}/event", desk.event, methods=["POST"]),
        Route("/claims/{claim_id}/invoice", desk.invoice, methods=["POST"]),
        Route("/claims/{claim_id}/officer", desk.officer, methods=["POST"]),
        Route("/photos/{name:path}", desk.photo), Route("/all", all_agents),
    ])


if __name__ == "__main__":
    host, port = os.getenv("DESK_HOST", "127.0.0.1"), int(os.getenv("DESK_PORT", "8400"))
    print(f"Claim Buddy demo desk at http://{host}:{port}/")
    uvicorn.run(create_app(), host=host, port=port)
