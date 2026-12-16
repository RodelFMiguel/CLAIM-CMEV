"""Underwriting Agent: reviews a referred claim under the Underwriting Rules and returns a decision.

    check_case ─ gather_facts ─ assess ─ cite ─ write_note ─ END

It reads its own facts from the policy admin MCP server (rules 3.1), applies the rules in Python
(rules.py), cites the sections the decision rests on, and writes an underwriter's note. The note's
explanation is generated with RAG (rag.py): the rules are searched in ChromaDB, the retrieved text
goes into the prompt, a local model writes the explanation, and a guard checks it against what was
retrieved. It never waits for a person, so it needs no interrupts: one referral in, one decision out.
"""

from __future__ import annotations

import asyncio
import operator
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.claim_agent.policy_text import PolicyRetriever, Section, make_retriever
from agents.claim_agent.services import McpPolicyService, PolicyService, SafeRetriever, ServiceError

from .rag import explain
from .rules import UnderwritingRules, assess, load_underwriting_rules

BUDDY_ROOT = Path(__file__).resolve().parents[2]
SGT = timezone(timedelta(hours=8))
REQUIRED_REPORT = ("policy_number", "vehicle_registration", "driver_name", "accident_at", "reported_at")


class UnderwritingState(TypedDict, total=False):
    case: dict[str, Any]            # the Claim Agent's referral
    facts: dict[str, Any]           # read by this agent (rules 3.1)
    errors: list[str]
    decision: dict[str, Any]
    citations: list[dict[str, str]]
    cited_sections: list[dict[str, str]]   # full text of the cited sections, for the RAG prompt
    note: dict[str, str]
    verdict: dict[str, Any]         # what goes back to the Claim Agent
    audit: Annotated[list[dict[str, Any]], operator.add]


@dataclass
class UnderwritingServices:
    rules: UnderwritingRules
    retriever: PolicyRetriever
    policy_admin: PolicyService
    llm: Any = None        # a chat model with ainvoke(prompt); None means template notes only
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(SGT).replace(microsecond=0))


def default_underwriting_services() -> UnderwritingServices:
    md = BUDDY_ROOT / "policies" / "underwriting_rules.md"
    mode = os.getenv("CLAIM_BUDDY_POLICY_RETRIEVER", "chroma")
    persist = Path(os.getenv("CLAIM_BUDDY_CHROMA_DIR", BUDDY_ROOT / "data" / "chroma_claims_policy"))
    return UnderwritingServices(
        rules=load_underwriting_rules(BUDDY_ROOT / "policies" / "underwriting_rules.yaml"),
        retriever=SafeRetriever(lambda: make_retriever(md, mode, persist, collection="underwriting_rules"), mode),
        policy_admin=McpPolicyService(os.getenv("POLICY_MCP_URL", "http://127.0.0.1:8202/mcp")),
        llm=_ollama() if os.getenv("CLAIM_BUDDY_LLM", "ollama") == "ollama" else None,
    )


def _ollama():
    from langchain_ollama import ChatOllama
    return ChatOllama(model=os.getenv("OLLAMA_CHAT_MODEL", "llama3.1:8b"), temperature=0,
                      base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))


def note_template(claim_id: str, decision: dict[str, Any], citations: list[dict[str, str]]) -> str:
    lines = [f"Underwriting decision for claim {claim_id}: {decision['decision'].replace('_', ' ')}.",
             f"Risk points: {decision['risk_points']}. Excess: SGD {decision['excess_total']}."]
    lines += [f"Reason: {r}" for r in decision["reasons"]]
    lines += [f"Condition ({c['owner']}): {c['text']}" for c in decision["conditions"]]
    lines.append("Rules applied: " + ", ".join(f"{c['section']} {c['title']}" for c in citations) + ".")
    return "\n".join(lines)


def build_underwriting_graph(s: UnderwritingServices, checkpointer=None):
    def audit(node: str, event: str, /, **detail: Any) -> list[dict[str, Any]]:
        return [{"at": s.clock().isoformat(), "node": node, "event": event, **detail}]

    def refer(reason: str, section: str) -> dict[str, Any]:
        """A decision of 'refer to a human underwriter' made before or instead of the rules (3.3, 8.2)."""
        return {"decision": "refer_to_human", "reasons": [reason], "customer_reasons": [], "conditions": [],
                "excess_total": None, "risk_points": None, "findings": [], "required_sections": [section],
                "rules_version": s.rules.version_tag}

    async def check_case(state: UnderwritingState) -> dict[str, Any]:
        case = state.get("case") or {}
        report = case.get("report") or {}
        missing = [k for k in REQUIRED_REPORT if not report.get(k)]
        if not case.get("claim_id"):
            missing.insert(0, "claim_id")
        if missing:
            return {"errors": [f"referral is missing {', '.join(missing)}"],
                    "audit": audit("check_case", "case_incomplete", missing=missing)}
        return {"errors": [], "audit": audit("check_case", "case_received", claim_id=case["claim_id"])}

    async def gather_facts(state: UnderwritingState) -> dict[str, Any]:
        report = state["case"]["report"]
        number, day = report["policy_number"], report["accident_at"][:10]
        calls = {
            "cover": s.policy_admin.get_cover_facts(number, day, report["vehicle_registration"], report["driver_name"]),
            "excess": s.policy_admin.get_applicable_excess(number, day, report["driver_name"]),
            "history": s.policy_admin.get_claims_history(number, day),
            "watch": s.policy_admin.check_watch_list(number),
        }
        results = await asyncio.gather(*calls.values(), return_exceptions=True)
        facts, errors = {}, []
        for name, result in zip(calls, results):
            if isinstance(result, ServiceError):
                errors.append(f"{name}: {result}")
            elif isinstance(result, Exception):
                raise result
            else:
                facts[name] = result
        return {"facts": facts, "errors": errors,
                "audit": audit("gather_facts", "facts_read" if not errors else "facts_unavailable", errors=errors)}

    async def decide(state: UnderwritingState) -> dict[str, Any]:
        if state.get("errors"):
            decision = refer("; ".join(state["errors"]), "3.3")
        else:
            decision = assess({**state["facts"], "report": state["case"]["report"],
                               "estimate": state["case"].get("estimate")}, s.rules)
        return {"decision": decision,
                "audit": audit("assess", "decided", decision=decision["decision"], risk_points=decision["risk_points"],
                               rules=[f["rule"] for f in decision["findings"]])}

    async def cite(state: UnderwritingState) -> dict[str, Any]:
        decision = state["decision"]
        citations, missing, full = [], [], []
        for section_id in decision["required_sections"]:
            query = f"underwriting rule {section_id}: " + "; ".join(decision["reasons"])
            found = s.retriever.find(section_id, query)
            if found:
                citations.append(found.citation())
                full.append(asdict(found))
            else:
                missing.append(section_id)
        if missing:   # rules 8.2: never act on a rule that could not be retrieved
            decision = {**refer(f"rules section(s) {', '.join(missing)} could not be retrieved", "8.2"),
                        "superseded": decision}
            citations = [c for c in citations if c["section"] not in missing]
        return {"decision": decision, "citations": citations,
                "cited_sections": [f for f in full if f["section_id"] not in missing],
                "audit": audit("cite", "cited", sections=[c["section"] for c in citations], missing=missing)}

    async def write_note(state: UnderwritingState) -> dict[str, Any]:
        decision, citations = state["decision"], state.get("citations") or []
        claim_id = (state.get("case") or {}).get("claim_id", "unknown")
        base = note_template(claim_id, decision, citations)
        note = {"text": base, "source": "template"}
        # RAG: retrieve the rules, put them in the prompt, generate an explanation, guard it (rag.py).
        rag = await explain(s.llm, s.retriever, decision,
                            [Section(**d) for d in state.get("cited_sections") or []])
        verdict = {**{k: v for k, v in decision.items() if k != "required_sections"},
                   "claim_id": claim_id, "citations": citations, "note": note["text"], "note_source": note["source"],
                   "explanation": rag["explanation"], "explanation_source": rag["source"], "rag": rag["rag"],
                   "decided_at": s.clock().isoformat(), "agent": "underwriting_agent"}
        return {"note": note, "verdict": verdict,
                "audit": audit("write_note", "verdict_ready", decision=verdict["decision"],
                               explanation=rag["source"], retrieved=[r["section"] for r in rag["rag"]["retrieved"]])}

    g = StateGraph(UnderwritingState)
    for name, fn in (("check_case", check_case), ("gather_facts", gather_facts), ("assess", decide),
                     ("cite", cite), ("write_note", write_note)):
        g.add_node(name, fn)
    g.add_edge(START, "check_case")
    g.add_conditional_edges("check_case", lambda st: "assess" if st.get("errors") else "gather_facts",
                            ["gather_facts", "assess"])
    g.add_edge("gather_facts", "assess")
    g.add_edge("assess", "cite")
    g.add_edge("cite", "write_note")
    g.add_edge("write_note", END)
    return g.compile(checkpointer=checkpointer)


async def review(graph, case: dict[str, Any]) -> dict[str, Any]:
    """One referral in, one verdict out."""
    state = await graph.ainvoke({"case": case})
    return state["verdict"]


# Module-level graph for Aegra (aegra.json).
graph = build_underwriting_graph(default_underwriting_services())
