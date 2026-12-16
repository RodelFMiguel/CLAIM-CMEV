# Claim Buddy

A team project for the Agentic AI Enterprise course. It automates a motor claim from accident photos to workshop payment, aiming to settle within one hour (the Ping An concept). Three LangGraph agents work over MCP tool servers and A2A:

- **Claim Agent** ([agents/claim_agent/](agents/claim_agent/)): the orchestrator. It follows [policies/claims_handler_policy.md](policies/claims_handler_policy.md).
- **Underwriting Agent** ([agents/underwriting_agent/](agents/underwriting_agent/)): A2A service on port 8301, following [policies/underwriting_rules.md](policies/underwriting_rules.md). It is the project's RAG showcase ([rag.py](agents/underwriting_agent/rag.py)).
- **Finance Agent** ([agents/finance_agent/](agents/finance_agent/)): A2A service on port 8302, following [policies/financial_payment_policy.md](policies/financial_payment_policy.md). It matches invoices and schedules payments.

The design is in [docs/architecture.html](docs/architecture.html). [README.md](README.md) covers setup and running. Keep the design document in step when the design changes.

## Decisions already made

These were settled by the team. Build to them, and don't reopen them without being asked:

- **Offer:** the middle of the repair-cost range including GST, less the policy excess.
- **Workshops:** can only accept or decline. There are no counter-offers.
- **Rejected offers:** the policyholder repairs at a workshop of their choice and claims reimbursement later. Reimbursement has no cap: the full invoice less the deductible in their policy. The invoice's parts must still match the assessed damage; that limits what is covered, not the amount.
- **One-hour clock:** starts once all photos are in. Payment happens after the repair, outside the hour.
- **Hidden damage:** no allowance. A large dent or a crack covering more than 30% of a bumper, fender, quarter panel or door goes to a human reviewer.
- **Repair-or-replace labels:** produced by AI (a vision model labelling each crop twice, keeping agreed high-confidence labels). A human spot-check of about 100 labels is recommended but not yet agreed.
- **RAG:** only the Underwriting Agent generates text from retrieved policy sections. The other two agents use retrieval to verify and cite.

## How the system is built

- **Python rules decide; the LLM never does.** Routes, amounts and reasons come from deterministic code. An LLM only rewords messages or writes explanations, and a guard rejects any draft that changes a number, cites a section that wasn't retrieved, or contradicts the decision. When rejected, the template text is used.
- **Every policy is a pair:** `.md` prose with numbered sections (searched and cited) and `.yaml` with the numbers the code applies. Tests check they agree, so change both together. All figures are placeholders until the team agrees real ones.
- **When in doubt, hand off to a person.** A missing policy section, missing evidence, an incomplete estimate or a service that is down sends the claim to a human. Never guess past these.
- **Facts come from tools.** Agents read policy facts from the policy admin server themselves rather than trusting what another agent passed them.
- **Guardrails** ([agents/guardrails.py](agents/guardrails.py)): incoming reports are checked for bad photo paths and instruction-like text. Outgoing messages containing internal terms (watch list, fraud, risk points), NRIC or card numbers are replaced with a neutral message. Never let watch-list or risk-point reasons reach a policyholder.
- **Waiting is built in:** the Claim Agent pauses with `interrupt()` for policyholder replies, workshop replies and window timeouts, and resumes with `Command(resume=...)`.

## Layout and ports

| Part | Where | Port |
|---|---|---|
| Damage estimation MCP | [mcp_servers/damage_estimation/](mcp_servers/damage_estimation/) | 8201 |
| Policy admin MCP (POL-1001 to 1009, one per route) | [mcp_servers/policy_admin/](mcp_servers/policy_admin/) | 8202 |
| Workshops MCP | [mcp_servers/workshops/](mcp_servers/workshops/) | 8203 |
| Notifications MCP | [mcp_servers/notifications/](mcp_servers/notifications/) | 8204 |
| Invoices MCP | [mcp_servers/invoices/](mcp_servers/invoices/) | 8205 |
| Payments MCP | [mcp_servers/payments/](mcp_servers/payments/) | 8206 |
| Underwriting Agent (A2A) | [agents/underwriting_agent/](agents/underwriting_agent/) | 8301 |
| Finance Agent (A2A) | [agents/finance_agent/](agents/finance_agent/) | 8302 |
| Demo desk (runs the Claim Agent in-process) | [ui/desk.py](ui/desk.py) | 8400 |
| Workshop portal (fictitious; part of the desk) | [ui/workshop_portal.py](ui/workshop_portal.py) | 8400, `/workshop` |

Shared defaults (CLAIM-CMEV location, photo folder, whether to use Ollama) are in [defaults.py](defaults.py). Every one can be overridden in the environment.

## Environments and commands

Two Python 3.12 environments, built by `scripts/setup.sh`:

- **`.venv`:** the course packages. Runs everything except the damage server.
- **`.venv-damage`:** torch and the vision libraries. Runs only the damage server. It imports CLAIM-CMEV's code from the checkout above `claim_buddy/` through a `.pth` file. Don't change CLAIM-CMEV's own code.

```sh
scripts/setup.sh                          # build environments, then list what's missing
scripts/start_all.sh                      # start all services; open http://127.0.0.1:8400/
scripts/stop_all.sh
.venv/bin/python -m pytest -q             # agent and server tests
.venv-damage/bin/python -m pytest -q      # damage server tests (others skip themselves)
.venv/bin/python evals/run_evals.py       # 20 end-to-end scenarios; all should pass
.venv/bin/python -m agents.claim_agent.demo --photos 000023.jpg 000015.jpg
```

Run the tests in both environments and the evals after any change to rules, policies or graphs.

## Not in git

- **CLAIM-CMEV models** (`../artifacts/models/parts` and `damage-cardd`, 284 MB): copy them by hand. Without them the damage server is skipped and claims stop at the estimate.
- **CarDD photos** (`../data/raw/CarDD_release/CarDD_COCO/test2017`): licensed by their publisher. Never commit them, and check the licence before sending any to a cloud model.
- **Data:** environments, `data/` (databases, logs, Chroma) and `evals/results/` are rebuilt locally.

The synthetic cost table in `artifacts/cost_tables/` *is* committed.

## Known gaps

- **All prices are synthetic.** Every offer carries a synthetic-estimate label. The cost table has ranges for only 85 of 216 part, operation and car-size combinations, so many estimates come back incomplete and go to a person.
- **Replacement prices cover the part only**, with no fitting labour.
- **The part model can't tell left from right**, so paired parts merge into one line.
- **Ollama features haven't run with a real model:** policy search, the RAG explanation, message rewording and reading invoices from photos. Tests use an offline embedder (`CLAIM_BUDDY_EMBEDDINGS=hashing`) and scripted model replies.
- **Window timeouts are desk buttons.** Production needs a scheduler.
- **Waiting claims live in memory** (`InMemorySaver`). Aegra with PostgreSQL ([aegra.json](aegra.json)) is the durable option.
- **Nothing is really sent or paid.** Messages are stored and payments are scheduled records.
- **Workshops billing at the top of the range** usually exceed the invoice tolerance and get referred, because the offer is based on the middle estimate.
- **Not yet built:** the trained repair-or-replace and pricing models (the AI-labelling plan is in the design document).
