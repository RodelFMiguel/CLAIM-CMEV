"""Messages to policyholders, workshops and handlers (policy section 11).

Every message starts as a template filled from decided facts. For policyholder messages a
local LLM (Ollama, as in the course) may reword the template in friendlier language, but
its draft is used only if it keeps every amount exactly and adds no other amount. Anything
else falls back to the template. The LLM never sees routing reasons it should not repeat,
such as a watch-list match, because those are not in the template either.
"""

from __future__ import annotations

import os
import re
from decimal import Decimal
from typing import Any, Mapping

AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{2}")
LLM_KINDS = {"offer", "decline", "below_excess", "workshop_list", "booking_ph", "self_repair", "more_photos"}


def sgd(value: str | Decimal) -> str:
    return f"SGD {Decimal(value):,.2f}"


def _lines(parts: list[Mapping[str, Any]]) -> str:
    return "\n".join(f"- {p['part']}: {', '.join(p['operations']) or 'to be assessed'}" for p in parts)


def template(kind: str, f: Mapping[str, Any]) -> str:
    claim = f["claim_id"]
    if kind == "offer":
        o = f["offer"]
        note = "\nThe estimate uses demonstration (synthetic) repair prices." if o.get("synthetic_estimate") else ""
        return (f"Claim {claim}: we have assessed your photos.\n{_lines(f['parts'])}\n"
                f"Repair amount: {sgd(o['repair_amount'])}. Your excess: {sgd(o['excess'])}, paid by you to the "
                f"workshop. We pay {sgd(o['insurer_pays'])}.\nPlease accept or reject this offer within "
                f"{f['window_minutes']} minutes. If you reject it, you may repair the car at a workshop of your "
                f"choice and claim the invoice amount less your excess later.{note}")
    if kind == "tender":
        return (f"Repair tender for claim {claim}: {f['vehicle']}.\n{_lines(f['parts'])}\n"
                f"Job value {sgd(f['repair_amount'])} including GST. Accept or decline within "
                f"{f['window_minutes']} minutes. Counter-offers cannot be accepted.")
    if kind == "decline":
        reasons = "; ".join(f["reasons"])
        return (f"Claim {claim}: we are sorry, we cannot accept this claim for own damage. Reason: {reasons}. "
                f"If you think this is wrong, reply and a claims handler will review it.")
    if kind == "below_excess":
        return (f"Claim {claim}: the repair amount, {sgd(f['repair_amount'])}, does not exceed your excess of "
                f"{sgd(f['excess'])}, so nothing is payable under your policy. We have closed the claim.")
    if kind == "more_photos":
        return (f"Claim {claim}: we need more photos to assess the damage. Please send an overview of the damaged "
                f"side and a close-up of each damaged area (at least {f['min_photos']} photos in total).")
    if kind == "underwriting_in_progress":
        return f"Claim {claim}: we are completing a few extra checks on your claim and will update you shortly."
    if kind == "underwriting_approved":
        return f"Claim {claim}: our checks are complete and your claim can go ahead. Your repair offer follows."
    if kind == "human_review":
        return f"Claim {claim}: a claims handler will review your claim and contact you."
    if kind == "workshop_list":
        names = "\n".join(f"- {w['name']} ({w['area']})" for w in f["workshops"])
        return (f"Claim {claim}: these workshops have accepted your repair:\n{names}\n"
                f"Please choose one within {f['window_minutes']} minutes.")
    if kind == "booking_ph":
        return (f"Claim {claim}: your repair is booked with {f['workshop']['name']} ({f['workshop']['area']}). "
                f"Please pay your excess of {sgd(f['excess'])} to the workshop; we pay {sgd(f['insurer_pays'])}.")
    if kind == "booking_workshop":
        return (f"Claim {claim}: you have been selected for this repair at {sgd(f['repair_amount'])} including GST. "
                f"The policyholder pays the {sgd(f['excess'])} excess to you; invoice us for the rest.")
    if kind == "not_selected":
        return f"Claim {claim}: thank you for accepting; the policyholder chose another workshop."
    if kind == "tender_withdrawn":
        return f"Claim {claim}: this tender has been withdrawn. No action is needed."
    if kind == "self_repair":
        return (f"Claim {claim}: you chose your own workshop. After the repair, send us the invoice. We will "
                f"reimburse the invoice amount less your excess of {sgd(f['excess'])}. The invoice must cover the "
                f"damage assessed for this claim.")
    if kind == "handler_case":
        return f"Case {claim} needs a claims handler. Reasons: {'; '.join(f['reasons'])}."
    if kind == "sla_breach":
        return f"Claim {claim} took {f['elapsed_minutes']} minutes, over the {f['target_minutes']}-minute target."
    raise ValueError(f"unknown message kind {kind!r}")


def guard(draft: str, base: str) -> bool:
    """A reworded draft keeps every amount in the template and adds none."""
    if not draft or len(draft) > 1500:
        return False
    wanted = AMOUNT.findall(base)
    found = AMOUNT.findall(draft)
    return sorted(wanted) == sorted(found) and all(f"SGD {a}" in draft for a in wanted)


class MessageWriter:
    """Templates, optionally reworded by a local LLM behind the guard."""

    def __init__(self, use_llm: bool) -> None:
        self.use_llm = use_llm
        self._chain = None

    def _llm(self):
        if self._chain is None:
            from langchain_core.output_parsers import StrOutputParser
            from langchain_core.prompts import ChatPromptTemplate
            from langchain_ollama import ChatOllama
            prompt = ChatPromptTemplate.from_messages([
                ("system", "You rewrite insurance claim messages for a policyholder in warm, plain English. "
                           "Keep every amount exactly as written, with 'SGD' before it. Do not add amounts, "
                           "promises, reasons or steps that are not in the message. Reply with the message only."),
                ("human", "{message}"),
            ])
            model = ChatOllama(model=os.getenv("OLLAMA_CHAT_MODEL", "llama3.1:8b"),
                               base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"), temperature=0)
            self._chain = prompt | model | StrOutputParser()
        return self._chain

    async def write(self, kind: str, facts: Mapping[str, Any]) -> dict[str, str]:
        base = template(kind, facts)
        if not (self.use_llm and kind in LLM_KINDS):
            return {"text": base, "source": "template"}
        try:
            draft = (await self._llm().ainvoke({"message": base})).strip()
        except Exception as exc:  # noqa: BLE001 - the template is always a safe answer
            return {"text": base, "source": f"template (LLM unavailable: {type(exc).__name__})"}
        if guard(draft, base):
            return {"text": draft, "source": "llm"}
        return {"text": base, "source": "template (LLM draft failed the amount check)"}
