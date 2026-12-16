# Claim Buddy

A multi-agent motor claims system built on the Agentic AI Enterprise course patterns. It follows
Ping An's idea of going from accident to settled claim in an hour: photos in, damage priced, policy
checked, offer made, workshops matched, repair booked, invoice matched and paid.

All policies, people, vehicles, workshops, accounts and repair prices are synthetic. It is a course
project, not a real insurer's system. Design: [docs/architecture.html](docs/architecture.html).

## What is in it

| Part | Where | Port | Rulebook |
|---|---|---|---|
| Claim Agent (LangGraph orchestrator) | [agents/claim_agent](agents/claim_agent/README.md) | in the desk, or Aegra | [Claims Handler Policy](policies/claims_handler_policy.md) |
| Underwriting Agent (A2A) | [agents/underwriting_agent](agents/underwriting_agent/README.md) | 8301 | [Underwriting Rules](policies/underwriting_rules.md) |
| Finance Agent (A2A) | [agents/finance_agent](agents/finance_agent/README.md) | 8302 | [Financial Payment Policy](policies/financial_payment_policy.md) |
| Damage estimation MCP (CLAIM-CMEV models) | [mcp_servers/damage_estimation](mcp_servers/damage_estimation/README.md) | 8201 | |
| Policy administration MCP | [mcp_servers/policy_admin](mcp_servers/policy_admin/README.md) | 8202 | |
| Workshop network MCP | `mcp_servers/workshops` | 8203 | |
| Notifications MCP | `mcp_servers/notifications` | 8204 | |
| Invoices MCP | `mcp_servers/invoices` | 8205 | |
| Payments MCP | `mcp_servers/payments` | 8206 | |
| Demo desk (web) | `ui/desk.py` | 8400 | |
| Guardrails | `agents/guardrails.py` | | |
| Evaluation set | `evals/` | | |

Every policy is a prose document that agents retrieve and cite, plus a YAML file of the numbers the
Python rules apply; tests check the two agree. Language models only reword messages and notes, behind
a guard that rejects any change to an amount. If a policy section cannot be retrieved, a service does
not answer, or the evidence is incomplete, the claim goes to a person.

## Run it

Two Python environments, both under `claim_buddy/`: `.venv-damage` for the damage server (torch and
CLAIM-CMEV) and `.venv` for everything else (`requirements.txt` here, which includes the course's
pinned packages in `requirements-course.txt`). See the damage server's README to build `.venv-damage`.

```sh
cd claim_buddy
scripts/start_all.sh          # all nine processes; logs in data/logs/
open http://127.0.0.1:8400/   # report a claim, play policyholder, workshops and finance officer
scripts/stop_all.sh
scripts/reset_demo_data.sh    # optional: fresh synthetic data on the next start
```

The start script uses CarDD test photos from `~/CLAIM-CMEV/data/raw/CarDD_release/CarDD_COCO/test2017`
(override with `CLAIM_BUDDY_PHOTO_ROOT`); `000023.jpg` with `000015.jpg` gives a complete estimate for
a sedan. Without Ollama it runs with `CLAIM_BUDDY_POLICY_RETRIEVER=lookup` and `CLAIM_BUDDY_LLM=none`
(the script's defaults). With Ollama (`nomic-embed-text`, `llama3.1:8b`, `qwen2.5vl:7b`) set them to
`chroma` and `ollama`. Set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` to trace the graphs as in
module 5.

In the desk, try:

| Policy | What happens |
|---|---|
| POL-1001 | Straight-through: offer, five workshops tendered, booking, invoice, payment |
| POL-1001, reject the offer | Self-sourced repair: tenders withdrawn, reimbursement with no cap |
| POL-1001, choose WS-05 | Payment held: WS-05's bank account is unverified until an officer verifies it |
| POL-1001, driver "Jane Doe" | Unnamed driver: underwriting approves with SGD 3,000 excess and a licence-check hold |
| POL-1002 | New policy: underwriting approves, then the normal flow |
| POL-1005 / POL-1009 | Declined: no own-damage cover / expired |
| POL-1007 | Watch list: referred to a person (never mentioned to the customer) |

Edit the invoice draft on a booked claim to see Finance reject wrong sums, refer extra lines, or
ask for approval above SGD 5,000.

## Test and evaluate

```sh
.venv/bin/python -m pytest -q                 # 100 tests: rules, graphs, servers, A2A, guardrails, end to end
.venv-damage/bin/python -m pytest -q          # damage server tests
.venv/bin/python -m evals.run_evals           # 20 scenarios through all three agents; evals/results/latest.json
```

The evaluation set checks each agent's outcome, that every decision cites its policy, the one-hour
target, the guardrails, and that no internal term reaches a customer. Its expected outcomes were
written from the policies, so it shows the system follows them; it cannot show the policies are right.

## Deploy with Aegra (module 9)

`aegra.json` registers the three graphs. Under Aegra the Claim Agent's waits (offer, tender, choice,
photos) survive restarts in PostgreSQL, and a scheduler sends the `*_window_closed` events. The desk
keeps claims in memory, so a claim waiting for a reply is lost if the desk restarts.

## Known limits

- **Prices are synthetic.** The cost table prices 85 of 216 part, operation and vehicle-class keys,
  so many real photos give an incomplete estimate and go to a person. Replacement prices cover the
  part only.
- **The damage model can't tell left from right**, and it can't see hidden parts; large dents and
  cracks go to a person instead.
- **Every threshold is a placeholder** for the team to confirm in the three policy documents.
- **Nothing is delivered or paid**: messages are stored and payments are scheduled records.
- **Window timers are buttons** in the desk; production needs a scheduler.
