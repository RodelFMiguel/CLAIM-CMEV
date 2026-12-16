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

### On a new machine

You need Python 3.12 ([python.org](https://www.python.org/downloads/) installer, or
`brew install python@3.12`) and git. Clone CLAIM-CMEV and switch to this branch; Claim Buddy uses
the CLAIM-CMEV code next to it:

```sh
git clone git@github.com:RodelFMiguel/CLAIM-CMEV.git
cd CLAIM-CMEV && git checkout claim-buddy && cd claim_buddy
scripts/setup.sh              # builds .venv and .venv-damage, then lists anything still missing
```

Three things are not in git, so the check will list them until you add them:

| What | Where it goes | Why it is not in git |
|---|---|---|
| CLAIM-CMEV part and damage models, about 284 MB: `artifacts/models/parts` and `artifacts/models/damage-cardd` | the same folders in your CLAIM-CMEV clone | Too large; CLAIM-CMEV keeps models out of git. Copy them from a machine that has them (AirDrop, USB). |
| Damage photos | `data/raw/CarDD_release/CarDD_COCO/test2017` in the CLAIM-CMEV clone, or any folder set as `CLAIM_BUDDY_PHOTO_ROOT` | CarDD is licensed by its publisher. Your own photos work too. |
| Ollama (optional) | [ollama.com](https://ollama.com), then `ollama pull nomic-embed-text` and `ollama pull llama3.1:8b` | Needed only for RAG generation and message rewording. |

Run `scripts/setup.sh --check` after adding them. The synthetic cost table is in git.
`scripts/setup.sh --skip-damage` sets up everything except the damage estimator.

### Start and stop

```sh
scripts/start_all.sh          # all nine processes; logs in data/logs/
open http://127.0.0.1:8400/   # report a claim, play policyholder, workshops and finance officer
open http://127.0.0.1:8400/workshop   # workshop portal: each workshop's jobs, accept or decline
scripts/stop_all.sh
scripts/reset_demo_data.sh    # optional: fresh synthetic data on the next start
```

If the models or the damage environment are missing, `start_all.sh` starts everything else and says
so; claims then stop at the estimate and go to a person. Photos default to CarDD test photos in the
CLAIM-CMEV clone (`000023.jpg` with `000015.jpg` gives a complete estimate for a sedan). Ollama is
used only if it is running: then policy search, RAG explanations and message rewording are on;
otherwise policy sections are fetched by number and messages use templates. The start script says
which. The defaults are in [defaults.py](defaults.py); any of them can be overridden in the environment. Set `LANGSMITH_TRACING=true` and
`LANGSMITH_API_KEY` to trace the graphs as in module 5; `start_all.sh` loads these (and anything else)
from a `.env` file in `claim_buddy/` if one exists, so put your key there instead of exporting it every
time (`.env` is git-ignored). `LANGSMITH_PROJECT` names the project traces land in (default: whatever
LangSmith uses when unset). Each node the Claim Agent, Underwriting Agent and Finance Agent graphs run
shows up as a traced step, including the Ollama calls for RAG and message rewording.

Ollama being on also switches the policy retriever to semantic search (ChromaDB) instead of lookup by
section number; put `CLAIM_BUDDY_POLICY_RETRIEVER=lookup` in `.env` too if you want the deterministic
behaviour regardless of whether Ollama is running (see Known limits).

On a MacBook Air the damage estimator runs on the CPU, about a second per photo. All nine processes
need a few GB of memory; Ollama's `llama3.1:8b` needs about 8 GB more, so use it on a 16 GB machine.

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

Workshops can answer from their own page instead of the claim page: open the **Workshop portal**
(`/workshop`), pick a workshop and accept or decline its new jobs. Each workshop sees only the jobs
tendered to it (photos, parts, job value); the owner's name and registration appear once the job is
booked with that workshop. The portal is fictitious: no sign-in, synthetic workshops.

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
- **The Chroma policy retriever (on when Ollama is running) can miss a required section that no
  rule's reason text mentions** &mdash; for example, the straight-through offer's own basis (section
  7.1), queried only as "Claims handler policy section 7.1." with no extra context. That sends an
  otherwise-clean claim to a person. Pin `CLAIM_BUDDY_POLICY_RETRIEVER=lookup` (see Run it) until the
  query for a required-but-undecided section carries enough content to retrieve it reliably.
