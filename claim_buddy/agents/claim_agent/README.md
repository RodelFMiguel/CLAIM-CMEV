# Claim Agent

The Claim Agent takes a motor accident claim from "photos are in" to "repair booked" under the
[Claims Handler Policy](../../policies/claims_handler_policy.md). It is a LangGraph graph that pauses
(`interrupt`) whenever it waits for a person: the policyholder, the workshops or more photos.

Python rules decide every outcome. The policy text is retrieved and cited for each decision, and a
language model may only reword customer messages (amounts are checked and must not change).

## Flow

```
intake ─ check_photos ─ estimate_damage ─ route_claim ─┬─ decline ──────────────── notify_decline
                                                        ├─ human ────────────────── handoff_human
                                                        ├─ more_photos ─ request_photos ─ await_photos ─ apply_photos ─┐
                                                        │                                       (back to check_photos)┘
                                                        ├─ underwriting ─ refer_underwriting ─ (approve) ─┐
                                                        └─ stp ─────────────────────────────────────── make_offer
make_offer ─ offer to policyholder + tender round 1 to up to 5 panel workshops
  └ await_event ⇄ apply_event   (ph_response, workshop_response, *_window_closed; round 2 if nobody accepts)
      ├─ policyholder rejects ─ self_repair (tenders withdrawn, reimbursement handover to Finance)
      └─ accepted + round closed ─ present_workshops ─ await_choice ─ book_repair ─ handover_finance
```

Routing precedence (policy 6.4): decline > human > more photos > underwriting > straight-through.
If a policy section a decision rests on cannot be retrieved, the claim goes to a human.

## Files

| File | What it holds |
|---|---|
| `rules.py` | Policy rule file loader, photo checks, `route_claim`, `compute_offer` |
| `policy_text.py` | Splits the policy into numbered sections; Chroma retriever or plain lookup |
| `messages.py` | Message templates, the amount guard, optional Ollama rewording |
| `services.py` | MCP clients for the two servers, the A2A client for underwriting, stand-ins for the rest |
| `state.py` | `ClaimState`; `messages` and `audit` are append-only |
| `graph.py` | The graph; `graph` at module level is what Aegra loads (`aegra.json`) |
| `demo.py` | Runs one claim against the live servers with scripted replies |

## Run the demo

Start every service with `scripts/start_all.sh` (see the [top-level README](../../README.md)); the
demo desk at http://127.0.0.1:8400/ is the easiest way to drive a claim. For a scripted run instead:

```sh
.venv/bin/python -m agents.claim_agent.demo --photos 000023.jpg 000015.jpg
```

Options: `--policy POL-1005` (any seeded policy), `--policyholder reject`, `--claim-id`.
With POL-1001 and those two photos the estimate is SGD 1,736.15 (middle, with GST), the offer is
SGD 1,236.15 after the SGD 500 excess, and the claim is booked. `--policy POL-1002 --photos 000023.jpg
000106.jpg` goes through underwriting (new policy), is approved and booked.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CLAIM_BUDDY_POLICY_RETRIEVER` | `chroma` | `chroma` (needs Ollama `nomic-embed-text`) or `lookup` (by section number) |
| `CLAIM_BUDDY_CHROMA_DIR` | `data/chroma_claims_policy` | Chroma store for the policy |
| `CLAIM_BUDDY_LLM` | `ollama` | `ollama` rewords messages with `llama3.1:8b`; `none` uses templates only |
| `DAMAGE_MCP_URL` | `http://127.0.0.1:8201/mcp` | Damage estimation server |
| `POLICY_MCP_URL` | `http://127.0.0.1:8202/mcp` | Policy admin server |
| `UNDERWRITING_A2A_URL` | `http://127.0.0.1:8301` | Underwriting Agent (A2A) |
| `CLAIM_BUDDY_UNDERWRITING` | `a2a` | `none` switches underwriting off: referrals go to a person |
| `FINANCE_A2A_URL`, `WORKSHOP_MCP_URL`, `NOTIFY_MCP_URL` | ports 8302, 8203, 8204 | Finance Agent, workshop network, notifications |
| `CLAIM_BUDDY_STAND_INS` | empty | Comma list of `workshops`, `notifications`, `finance` to use the in-memory stand-ins |
| `CLAIM_BUDDY_PHOTO_ROOT` | `data/photos` | Folder photo paths are relative to |
| `CLAIM_BUDDY_OUTBOX` | unset | With the notifications stand-in, also append every message to this JSONL file |

If Ollama is not running, retrieval finds nothing and every claim goes to a human (by design), so use
`lookup` and `none` on a machine without it.

## Events

Resume a waiting claim with `Command(resume=event)`:

| Waiting for | Events |
|---|---|
| photos | `{"type": "photos", "photo_paths": [...], "submitted_at": iso}`; the one-hour clock restarts |
| replies | `{"type": "ph_response", "decision": "accept" \| "reject"}`, `{"type": "workshop_response", "workshop_id": "WS-03", "decision": "accept" \| "decline"}`, `{"type": "offer_window_closed"}`, `{"type": "tender_window_closed"}` |
| choice | `{"type": "ph_choice", "workshop_id": "WS-03"}`, `{"type": "choice_window_closed"}` |

Window timers are not built in: whoever runs the agent (Aegra cron, a scheduler) sends the
`*_window_closed` events.

## Services and stand-ins

By default the agent uses the real services: the six MCP servers and the Underwriting and Finance
Agents over A2A. `CLAIM_BUDDY_STAND_INS=workshops,notifications,finance` swaps any of those three for
the in-memory stand-ins in `services.py` (`DemoWorkshopNetwork`, `OutboxNotifier`, `OutboxFinance`),
which the tests also use. Every outgoing message passes the output guardrail
(`agents/guardrails.py`), and every report passes the input guardrail at intake.

## Tests

```sh
.venv/bin/python -m pytest -q tests/test_claim_agent.py
```

They cover every route: straight-through to booking, rejection to self-repair, a second tender round,
declines under 4.1 and 4.2, hidden damage, missing policy text, services down, underwriting approve and
decline, photo requests, and that the policy text states the same numbers as the rule file.
