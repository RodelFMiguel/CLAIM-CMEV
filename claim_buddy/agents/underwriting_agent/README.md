# Underwriting Agent

The Underwriting Agent reviews claims the Claim Agent refers under Claims Handler Policy 6.2 and
returns a decision under the [Underwriting Rules](../../policies/underwriting_rules.md). It is a
LangGraph graph served as an A2A service (course module 6), so the Claim Agent calls it like any
other specialist.

```
check_case ─ gather_facts ─ assess ─ cite ─ write_note ─ END
```

- **check_case:** the referral must carry the claim id and the report fields the rules need.
- **gather_facts:** reads cover, excess, claims history and watch list from the policy admin MCP
  server itself (rules 3.1), not from the Claim Agent's copies.
- **assess:** `rules.assess()` applies the rules in Python. No language model decides anything.
- **cite:** retrieves every section the decision rests on. If one can't be found, the decision
  becomes "refer to a human underwriter" (rules 8.2); the original is kept as `superseded`.
- **write_note:** the underwriter's note, plus an explanation generated with RAG (below).

## RAG: the explanation of each decision

The rules decide; RAG explains the decision to the claims handler ([rag.py](rag.py)):

1. **Retrieve.** The sections the decision is cited under (already verified by `cite`), plus a
   ChromaDB vector search of the Underwriting Rules with a query built from the decision and its
   findings, up to 5 sections.
2. **Augment.** The full text of those sections goes into the prompt as CONTEXT, with the decision,
   its reasons, findings, conditions and excess as DECISION.
3. **Generate.** A local model (Ollama `llama3.1:8b`) writes 3 to 5 sentences citing rules as `[7.1]`.
4. **Guard.** The draft is used only if every rule it cites was retrieved, it cites a rule the
   decision rests on, every number in it is in the prompt, and it states the decision without
   contradicting it. Otherwise the template note stands, and the verdict records why.

The verdict carries `explanation`, `explanation_source` and `rag` (the query, the retrieved
sections and any guard findings); the demo desk shows them. Settings:

| Variable | Default | Meaning |
|---|---|---|
| `CLAIM_BUDDY_POLICY_RETRIEVER` | `chroma` | `chroma` for vector search; `lookup` uses keyword overlap |
| `CLAIM_BUDDY_EMBEDDINGS` | `ollama` | `ollama` (`nomic-embed-text`) or `hashing` (offline, lexical, for tests) |
| `CLAIM_BUDDY_LLM` | `ollama` | `ollama` generates the explanation; `none` skips it |

`tests/test_underwriting_rag.py` runs the whole path with real ChromaDB search over offline
embeddings and a scripted model: it checks the retrieved rule text reaches the prompt and that the
guard rejects drafts citing unretrieved rules, adding numbers or contradicting the decision.

## Decisions

| Decision | When | What the Claim Agent does |
|---|---|---|
| `decline` | not in force, no own-damage cover, premium overdue more than 30 days | Tells the policyholder the `customer_reasons` only |
| `refer_to_human` | watch list, policy under 14 days old, 3+ claims, report over 72 h, weak photos, 4+ risk points, missing facts | Hands the claim to a human handler |
| `approve_with_conditions` | approved, and a driver excess, premium hold, licence check or renewal flag applies | Sends the offer using the decision's `excess_total` |
| `approve` | none of the above | Sends the offer |

Risk points (rules 6.1): new policy under 60 days 2, two claims in 12 months 2, report over 24 h 1,
unnamed driver 1, under 25 1, licensed under 2 years 1, premium overdue 1, high estimate over
SGD 3,000 1 and over SGD 6,000 1 more.

On the seeded policies: POL-1002 (new policy) is approved; POL-1003 (two claims) is approved with
a renewal flag; POL-1006 (Ethan, 22) is approved with the SGD 6,000 driver excess, or referred if
the estimate is over SGD 6,000; POL-1007 (watch list) is referred.

Conditions carry an `owner`. Finance must meet `hold_until_premium_paid` and
`hold_until_licence_checked` before paying; the Claim Agent passes them on in the finance handover.

## Run

```sh
.venv/bin/python -m mcp_servers.policy_admin.server &                # port 8202, needed for facts
.venv/bin/python -m agents.underwriting_agent.a2a_server              # http://127.0.0.1:8301/
```

It uses Ollama for policy search and the RAG explanation when Ollama is running, and the lookup
retriever with the template note otherwise ([defaults.py](../../defaults.py)). The Agent Card is at `http://127.0.0.1:8301/.well-known/agent-card.json`. The Claim Agent finds it
through `UNDERWRITING_A2A_URL` (default `http://127.0.0.1:8301`). Set `CLAIM_BUDDY_UNDERWRITING=none`
on the Claim Agent to switch underwriting off, which sends every referral to a person.

| Variable | Default | Meaning |
|---|---|---|
| `POLICY_MCP_URL` | `http://127.0.0.1:8202/mcp` | Policy admin server |
| `CLAIM_BUDDY_POLICY_RETRIEVER` | `chroma` | `chroma` (Ollama embeddings) or `lookup` |
| `CLAIM_BUDDY_LLM` | `ollama` | `ollama` rewords the note; `none` keeps the template |
| `UNDERWRITING_A2A_HOST`, `UNDERWRITING_A2A_PORT` | `127.0.0.1`, `8301` | Where the service listens |

## Tests

```sh
.venv/bin/python -m pytest -q tests/test_underwriting_agent.py
```

They cover each rule on the seeded policies, the graph's fallbacks (policy admin down, a rule not
retrieved, an incomplete referral), a real A2A round trip, the Claim Agent calling it over A2A, and
that the rules document states the same numbers as the rule file.
