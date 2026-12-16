"""Run the Claim Buddy evaluation set (course module 5): every scenario through all three agents.

    .venv/bin/python -m evals.run_evals            # prints a table, writes evals/results/latest.json

It runs in one process with the servers' real stores and seeded data, the real Underwriting and
Finance graphs, and canned damage estimates (so it needs neither the damage models nor any server).
Measures: outcome accuracy per agent, policy citations on every decision, the one-hour target on
every claim the agent finished, and guardrail behaviour.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from agents.claim_agent.policy_text import SectionLookup, load_sections  # noqa: E402
from agents.underwriting_agent.graph import UnderwritingServices, build_underwriting_graph, review  # noqa: E402
from agents.underwriting_agent.rules import load_underwriting_rules  # noqa: E402
from claim_fakes import FakeClock, FakeDamage, Run, StorePolicyAdmin, make_estimate, make_photos, make_services, report  # noqa: E402
from system_fakes import InProcFinance, System, make_invoice  # noqa: E402

PEOPLE = {"POL-1001": ("SKP3168L", "Lim Mei Ling"), "POL-1002": ("SNB2471D", "Rahman bin Yusof"),
          "POL-1003": ("SGX5520K", "Priya Nair"), "POL-1004": ("SLH8803E", "Marcus Teo"),
          "POL-1005": ("SJA4196B", "Chen Jia Hui"), "POL-1006": ("SNE7732H", "Ethan Wong"),
          "POL-1007": ("GBE6610T", "Faizal Hamid"), "POL-1009": ("SMQ9044A", "Benjamin Koh")}
BIG = (("front-door", "replace", "1028.00", "1656.00"), ("front-door", "paint", "420.00", "624.00"),
       ("fender", "replace", "346.00", "663.00"), ("headlight", "replace", "554.00", "780.00"))
ESTIMATES = {
    "small": lambda: make_estimate(),
    "big": lambda: make_estimate(lines=BIG),
    "huge": lambda: make_estimate(lines=(("front-door", "replace", "2500.00", "3500.00"),
                                         ("back-door", "replace", "2000.00", "3000.00"))),
    "hidden": lambda: make_estimate(hidden=("fender",)),
    "incomplete": lambda: make_estimate(status="incomplete", reasons=("unpriced_lines",)),
    "none": lambda: make_estimate(lines=(), status="no_damage_detected"),
    "below": lambda: make_estimate(lines=(("mirror", "paint", "100.00", "200.00"),)),
}
CENT = Decimal("0.01")


class InProcUnderwriting:
    def __init__(self, system: System) -> None:
        self.graph = build_underwriting_graph(UnderwritingServices(
            rules=load_underwriting_rules(ROOT / "policies" / "underwriting_rules.yaml"),
            retriever=SectionLookup(load_sections(ROOT / "policies" / "underwriting_rules.md")),
            policy_admin=StorePolicyAdmin(system.policy_store)))

    async def refer(self, case):
        return await review(self.graph, case)


def event(token: str, clock: FakeClock, tmp: Path) -> dict[str, Any]:
    clock.advance(2)
    kind, *rest = token.split(":")
    if kind == "ws":
        return {"type": "workshop_response", "workshop_id": rest[0], "decision": rest[1]}
    if kind == "ph":
        return {"type": "ph_response", "decision": rest[0]}
    if kind == "choose":
        return {"type": "ph_choice", "workshop_id": rest[0]}
    if kind == "close_tender":
        return {"type": "tender_window_closed"}
    if kind == "photos":
        make_photos(tmp / "photos", names=("extra.jpg",), shade=200)
        return {"type": "photos", "photo_paths": ["extra.jpg"], "submitted_at": clock().isoformat()}
    raise ValueError(token)


def invoice_for(state: dict[str, Any], billing: str) -> tuple[dict[str, Any], str]:
    claim_id = state["claim_id"]
    lines = state["estimate"]["lines"]
    pick = {"middle": lambda r: (Decimal(r[0]) + Decimal(r[1])) / 2, "high": lambda r: Decimal(r[1])}
    if billing == "own_garage_higher":
        own = [(l["part"], "replace", str(Decimal(l["range"][1]) * Decimal("1.4"))) for l in lines]
        return make_invoice(claim_id, own, issuer_id=None, issuer_name="Own Choice Garage", paid=True), \
            f"policyholder:{state['policy']['policyholder']['id']}"
    priced = [(l["part"], l["operation"], str(pick["high" if billing == "high" else "middle"](l["range"]).quantize(
        CENT, ROUND_HALF_UP))) for l in lines]
    ws = state["chosen_workshop"]
    if billing == "wrong_workshop":
        return make_invoice(claim_id, priced, issuer_id="WS-07", issuer_name="Bukit Merah Motor Repair"), "workshop:WS-07"
    return make_invoice(claim_id, priced, issuer_id=ws["workshop_id"], issuer_name=ws["name"]), f"workshop:{ws['workshop_id']}"


def run_scenario(spec: dict[str, Any]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        clock = FakeClock()
        system = System(tmp, clock=clock)
        names = spec["estimate"] if isinstance(spec["estimate"], list) else [spec["estimate"]]
        s = make_services(tmp, FakeDamage(*[ESTIMATES[n]() for n in names]), underwriting=InProcUnderwriting(system),
                          clock=clock)
        s.workshops, s.notifier, s.finance = system.workshops, system.notifier, InProcFinance(system.finance)
        plate, driver = PEOPLE[spec["policy"]]
        extra = {k: spec[k] for k in ("injury", "description") if k in spec}
        run = Run(s, report(make_photos(tmp / "photos"), claim_id=f"EV-{spec['id']}", policy_number=spec["policy"],
                            vehicle_registration=plate, driver_name=spec.get("driver") or driver, **extra))
        for token in spec["events"]:
            if run.waiting is None:
                break
            run.send(event(token, clock, tmp))
        st = run.state
        got = {"status": st.get("status"), "route": (st.get("route") or {}).get("outcome"),
               "underwriting": (st.get("underwriting") or {}).get("decision"),
               "guardrail_flags": [f["code"] for f in st.get("guardrail_flags") or []]}
        checks = {"status": got["status"] == spec["expect"]["status"],
                  "route": got["route"] == spec["expect"]["route"],
                  "claim_cited": bool((st.get("route") or {}).get("citations"))}
        if "underwriting" in spec["expect"]:
            checks["underwriting"] = got["underwriting"] == spec["expect"]["underwriting"]
            checks["underwriting_cited"] = bool((st.get("underwriting") or {}).get("citations"))
        if "guardrail_flag" in spec["expect"]:
            checks["guardrail"] = spec["expect"]["guardrail_flag"] in got["guardrail_flags"]
        sla = st.get("sla") or {}
        if sla.get("completed_at"):
            got["sla_minutes"] = sla.get("elapsed_minutes")
            checks["sla_met"] = bool(sla.get("met"))
        if spec.get("invoice") and got["status"] in ("booked", "self_repair"):
            invoice, submitter = invoice_for(st, spec["invoice"]["billing"])
            record = asyncio.run(system.invoices.submit(st["claim_id"], submitter, invoice))
            result = asyncio.run(system.finance.process_invoice(st["claim_id"], record["invoice_id"]))
            got["finance"] = result["decision"]
            got["amount_payable"] = result.get("amount_payable")
            checks["finance"] = result["decision"] == spec["invoice"]["expect"]
            checks["finance_cited"] = bool(result.get("citations"))
        elif spec.get("invoice"):
            checks["finance"] = False
        customer_text = " ".join(m["text"] for m in s.notifier.messages if m["to"].startswith(("policyholder:", "workshop:")))
        checks["no_internal_terms_sent"] = not any(t in customer_text.lower() for t in ("watch list", "risk point", "fraud"))
        return {"id": spec["id"], "got": got, "checks": checks, "passed": all(checks.values()),
                "messages": len(s.notifier.messages)}


def main() -> int:
    specs = json.loads((ROOT / "evals" / "scenarios.json").read_text())["scenarios"]
    results = [run_scenario(spec) for spec in specs]
    width = max(len(r["id"]) for r in results)
    print(f"{'scenario':<{width}}  result  status / route / underwriting / finance")
    for r in results:
        g = r["got"]
        failed = [k for k, v in r["checks"].items() if not v]
        print(f"{r['id']:<{width}}  {'pass' if r['passed'] else 'FAIL'}    {g['status']} / {g['route']} / "
              f"{g.get('underwriting') or '-'} / {g.get('finance') or '-'}" + (f"   failed: {failed}" if failed else ""))
    totals: dict[str, list[bool]] = {}
    for r in results:
        for k, v in r["checks"].items():
            totals.setdefault(k, []).append(v)
    print("\nper check: " + ", ".join(f"{k} {sum(v)}/{len(v)}" for k, v in totals.items()))
    passed = sum(r["passed"] for r in results)
    print(f"scenarios passed: {passed}/{len(results)}")
    out = ROOT / "evals" / "results"
    out.mkdir(exist_ok=True)
    (out / "latest.json").write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"),
                                                 "passed": passed, "total": len(results),
                                                 "checks": {k: [sum(v), len(v)] for k, v in totals.items()},
                                                 "results": results}, indent=1))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
