"""RAG in the Underwriting Agent: an explanation of each decision, written from the retrieved rules.

The decision is already made by the Python rules (rules.py). RAG explains it to the claims handler:

  1. Retrieve  search the Underwriting Rules (ChromaDB vector search) with a query built from the
               decision and its findings, and add the sections the decision is cited under.
  2. Augment   put the full text of those sections into the prompt, with the decision's facts.
  3. Generate  a local model (Ollama llama3.1:8b) writes 3 to 5 sentences, citing sections as [5.6].
  4. Guard     the draft is used only if every section it cites was retrieved, it cites at least one
               section the decision rests on, every number in it appears in the decision or the
               retrieved text, and it states the decision without contradicting it. Otherwise the
               template note stands in, and the reason is recorded.

The model never sees the claim's personal details beyond the decision's own reasons, and nothing it
writes changes the decision, the excess or the conditions.
"""

from __future__ import annotations

import re
from typing import Any

from agents.claim_agent.policy_text import PolicyRetriever, Section

MAX_SECTIONS = 5
CITE = re.compile(r"\[(\d+\.\d+)\]")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
STEMS = {"approve": "approv", "approve_with_conditions": "approv", "decline": "declin", "refer_to_human": "refer"}

SYSTEM = (
    "You explain underwriting decisions to an insurance claims handler. The decision has already been made "
    "by a rules engine; you must not change it. Use only the rules in CONTEXT and the facts in DECISION. "
    "Cite every rule you rely on by its number in square brackets, for example [5.6]. Do not add numbers, "
    "conditions or rules that are not given. Write 3 to 5 plain sentences and nothing else.")


def retrieval_query(decision: dict[str, Any]) -> str:
    findings = "; ".join(f["reason"] for f in decision.get("findings") or [])
    return f"Underwriting decision {decision['decision'].replace('_', ' ')}. " + "; ".join(decision["reasons"]) + \
        (f". Findings: {findings}" if findings else "")


def retrieve(retriever: PolicyRetriever, decision: dict[str, Any], cited: list[Section]) -> tuple[str, list[Section]]:
    """The cited sections first (already retrieved and verified by the cite step: they are what the
    decision rests on), then the sections closest to the query in a vector search."""
    query = retrieval_query(decision)
    sections: list[Section] = list(cited)[:MAX_SECTIONS]
    for found in retriever.search(query, k=MAX_SECTIONS):
        if len(sections) >= MAX_SECTIONS:
            break
        if found.section_id not in {s.section_id for s in sections}:
            sections.append(found)
    return query, sections


def build_prompt(decision: dict[str, Any], sections: list[Section]) -> str:
    context = "\n\n".join(f"[{s.section_id}] {s.title}\n{' '.join(s.text.split())}" for s in sections)
    facts = [f"Decision: {decision['decision'].replace('_', ' ')}",
             f"Risk points: {decision.get('risk_points')}",
             f"Excess: SGD {decision.get('excess_total')}"]
    facts += [f"Reason: {r}" for r in decision["reasons"]]
    facts += [f"Finding: {f['reason']}" for f in decision.get("findings") or [] if f["reason"] not in decision["reasons"]]
    facts += [f"Condition: {c['text']}" for c in decision.get("conditions") or []]
    return f"{SYSTEM}\n\nCONTEXT\n{context}\n\nDECISION\n" + "\n".join(facts) + "\n\nExplanation:"


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER.findall(text)}


def check_draft(draft: str, decision: dict[str, Any], sections: list[Section], required: list[str],
                prompt: str) -> list[str]:
    """Why the draft cannot be used; empty if it can."""
    problems = []
    if not draft or len(draft) > 1500:
        problems.append("empty or too long")
    cited = set(CITE.findall(draft))
    retrieved = {s.section_id for s in sections}
    if not cited:
        problems.append("cites no rule")
    if cited - retrieved:
        problems.append(f"cites rules that were not retrieved: {sorted(cited - retrieved)}")
    if required and not cited & set(required):
        problems.append(f"does not cite the deciding rule(s) {required}")
    unknown = _numbers(CITE.sub(" ", draft)) - _numbers(prompt)
    if unknown:
        problems.append(f"numbers not in the decision or the rules: {sorted(unknown)}")
    lower = draft.lower()
    stem = STEMS.get(decision["decision"], "")
    if stem and stem not in lower:
        problems.append(f"does not state the decision ({decision['decision']})")
    if stem == "approv" and re.search(r"\b(is|was|be|been) declined\b|\bdecline (the|this) claim\b", lower):
        problems.append("contradicts the decision")
    if stem == "declin" and re.search(r"\b(is|was|be|been) approved\b", lower):
        problems.append("contradicts the decision")
    return problems


async def explain(llm: Any, retriever: PolicyRetriever, decision: dict[str, Any], cited: list[Section]) -> dict[str, Any]:
    """Run the four steps. Returns the explanation (or None), where it came from, and the RAG trace."""
    query, sections = retrieve(retriever, decision, cited)
    trace = {"query": query, "retrieved": [{"section": s.section_id, "title": s.title} for s in sections],
             "retriever": getattr(retriever, "mode", "unknown")}
    if llm is None:
        return {"explanation": None, "source": "no model configured", "rag": trace}
    if not sections:
        return {"explanation": None, "source": "nothing retrieved", "rag": trace}
    prompt = build_prompt(decision, sections)
    try:
        reply = await llm.ainvoke(prompt)
    except Exception as exc:  # noqa: BLE001 - the template note always stands in
        return {"explanation": None, "source": f"model unavailable ({type(exc).__name__})", "rag": trace}
    draft = (getattr(reply, "content", reply) or "").strip()
    problems = check_draft(draft, decision, sections, [c.section_id for c in cited], prompt)
    if problems:
        return {"explanation": None, "source": "draft rejected by the guard", "rag": {**trace, "rejected": problems,
                                                                                       "draft": draft[:500]}}
    return {"explanation": draft, "source": "llm (RAG)", "rag": trace}
