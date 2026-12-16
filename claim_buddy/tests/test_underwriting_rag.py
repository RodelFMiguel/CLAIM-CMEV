"""RAG in the Underwriting Agent: real ChromaDB vector search, the augmented prompt, and the guard.

The embeddings are the offline HashingEmbeddings and the model is a scripted stand-in, so the whole
retrieve-augment-generate path runs without Ollama. With Ollama, the same code uses nomic-embed-text
and llama3.1:8b (CLAIM_BUDDY_EMBEDDINGS=ollama, CLAIM_BUDDY_LLM=ollama).
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("langchain_chroma", reason="the agents run in the course environment (.venv)")

from agents.claim_agent.policy_text import ChromaPolicyRetriever, HashingEmbeddings, load_sections
from agents.underwriting_agent.graph import UnderwritingServices, build_underwriting_graph, review
from agents.underwriting_agent.rag import check_draft
from agents.underwriting_agent.rules import load_underwriting_rules
from claim_fakes import ROOT, StorePolicyAdmin, make_estimate, report
from mcp_servers.policy_admin.data import initialise_database
from mcp_servers.policy_admin.store import PolicyStore

UW_MD = ROOT / "policies" / "underwriting_rules.md"
BIG = make_estimate(lines=(("front-door", "replace", "1028.00", "1656.00"), ("front-door", "paint", "420.00", "624.00"),
                           ("fender", "replace", "346.00", "663.00"), ("headlight", "replace", "554.00", "780.00")))


class ScriptedModel:
    """Stands in for the chat model: records the prompt it was given and returns a set reply."""

    def __init__(self, reply: str | Exception) -> None:
        self.reply, self.prompts = reply, []

    async def ainvoke(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture(scope="module")
def chroma(tmp_path_factory):
    return ChromaPolicyRetriever(load_sections(UW_MD), tmp_path_factory.mktemp("chroma"),
                                 collection="underwriting_rules_test", embeddings=HashingEmbeddings())


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    db = tmp_path_factory.mktemp("uw") / "policy.db"
    initialise_database(db)
    return PolicyStore(db)


def young_driver_case():
    return {"claim_id": "CB-RAG-1", "estimate": BIG, "route": {"outcome": "underwriting"},
            "report": report([], policy_number="POL-1006", vehicle_registration="SNE7732H", driver_name="Ethan Wong")}


def run(store, chroma, model):
    services = UnderwritingServices(rules=load_underwriting_rules(ROOT / "policies" / "underwriting_rules.yaml"),
                                    retriever=chroma, policy_admin=StorePolicyAdmin(store), llm=model)
    return asyncio.run(review(build_underwriting_graph(services), young_driver_case()))


GOOD = ("The claim is approved with conditions under [7.5]. The driver is 22 and has been licensed for 1 year, "
        "which adds risk points under [6.1], 3 in total. Under [7.1] the excess is the total the policy schedule "
        "sets for this driver, SGD 6000.00.")


def test_vector_search_finds_the_rules_about_the_question(chroma):
    hits = [s.section_id for s in chroma.search("driver under 25 licensed less than 2 years excess", k=4)]
    assert "7.1" in hits[:2]
    assert chroma.find("5.1", "watch list vehicle policyholder referred") is not None


def test_retrieved_rule_text_goes_into_the_prompt_and_the_explanation_is_used(store, chroma):
    model = ScriptedModel(GOOD)
    verdict = run(store, chroma, model)
    assert verdict["decision"] == "approve_with_conditions"
    assert verdict["explanation"] == GOOD and verdict["explanation_source"] == "llm (RAG)"
    retrieved = [r["section"] for r in verdict["rag"]["retrieved"]]
    assert retrieved[:2] == ["7.1", "7.5"] and len(retrieved) <= 5        # cited sections first, then search hits
    prompt = model.prompts[0]
    assert "the excess is the total that the policy's excess schedule sets for that driver" in prompt
    assert "CONTEXT" in prompt and "Decision: approve with conditions" in prompt
    assert verdict["rag"]["retriever"] == "chroma"


@pytest.mark.parametrize("reply, problem", [
    (GOOD.replace("[6.1]", "[4.2]"), "not retrieved"),
    (GOOD.replace("SGD 6000.00", "SGD 9000.00"), "numbers not in"),
    ("The claim is approved with conditions.", "cites no rule"),
    (GOOD.replace("is approved with conditions", "is declined"), "does not state the decision"),
])
def test_guard_rejects_drafts_that_go_beyond_the_retrieved_rules(store, chroma, reply, problem):
    verdict = run(store, chroma, ScriptedModel(reply))
    assert verdict["explanation"] is None and verdict["explanation_source"] == "draft rejected by the guard"
    assert any(problem in p for p in verdict["rag"]["rejected"])
    assert verdict["decision"] == "approve_with_conditions"            # the decision never depends on the model
    assert verdict["note"].startswith("Underwriting decision for claim CB-RAG-1")


def test_model_down_leaves_the_template_note(store, chroma):
    verdict = run(store, chroma, ScriptedModel(ConnectionError("ollama not running")))
    assert verdict["explanation"] is None and verdict["explanation_source"] == "model unavailable (ConnectionError)"
    assert verdict["decision"] == "approve_with_conditions" and verdict["note"]


def test_no_model_configured_still_records_what_was_retrieved(store, chroma):
    verdict = run(store, chroma, None)
    assert verdict["explanation_source"] == "no model configured" and verdict["rag"]["retrieved"]


def test_guard_contradiction_check():
    decision = {"decision": "approve", "reasons": []}
    sections = load_sections(UW_MD)
    problems = check_draft("The claim is approved under [7.5], but the claim is declined.", decision, sections,
                           ["7.5"], "prompt 7.5")
    assert "contradicts the decision" in problems
