# Finance Agent

The Finance Agent pays motor claims under the [Financial Payment Policy](../../policies/financial_payment_policy.md).
The Claim Agent hands it a payable when a repair is booked (pay the workshop) or the policyholder
chooses their own workshop (reimburse them). When the invoice arrives, the agent matches it to the
payable and pays, holds, rejects or refers it, citing the policy. It runs as an A2A service.

```
load ─ gather ─ assess ─ cite ─ execute ─ advise ─ END
```

- **load:** the payable from Finance's own store, the invoice from the invoice MCP server.
- **gather:** the payee account (payments server), the workshop's GST registration (workshop
  server), today's premium status when a hold depends on it (policy admin), payments already made,
  and any hold releases or approvals by named officers.
- **assess:** `rules.assess_invoice()`. Python decides; no language model.
- **cite:** retrieves each section the decision rests on; if one is missing, the invoice is
  referred (11.2) and nothing is paid.
- **execute:** schedules the payment on the payments server, which also refuses unverified accounts
  and never pays the same claim/invoice reference twice.
- **advise:** a payment advice to the payee, or the reason to the submitter, through the
  notifications server and the output guardrail.

## Decisions

| Decision | When |
|---|---|
| `pay` | valid, matched, within tolerance and authority, no holds |
| `nothing_payable` | invoice total does not exceed the excess |
| `reject` | wrong claim, duplicate, missing fields, sums wrong, GST wrong, bad date, wrong workshop, reimbursement invoice not marked paid; the submitter may correct and resubmit |
| `hold` | payee account missing or unverified; overdue premium still unpaid; unnamed driver's licence not checked |
| `awaiting_approval` | payment above SGD 5,000 until a named approver approves |
| `refer_to_human` | lines or parts outside the assessment, panel invoice above tolerance (lower of 5% or SGD 200), claim already paid, a service down, a policy section not retrieved |

The panel payment is the invoice total less the excess (the policyholder pays the excess to the
workshop). A reimbursement is the invoice total less the excess with no other cap, as decided.

## Actions (A2A, port 8302)

One JSON request per message, `{"action": ...}`: `register_payable`, `process_invoice`
(`claim_id`, `invoice_id`), `release_hold` (`claim_id`, `code`, `released_by`), `approve_payment`
(`claim_id`, `invoice_id`, `approved_by`), `get_claim`, `list_payables`. A release or approval
re-runs the held invoice at once. The demo desk has buttons for all of them.

```sh
.venv/bin/python -m agents.finance_agent.a2a_server        # needs servers 8202-8206
```

| Variable | Default | Meaning |
|---|---|---|
| `CLAIM_BUDDY_FINANCE_DB` | `data/finance.db` | Payables, decisions, releases, approvals |
| `INVOICE_MCP_URL`, `PAYMENTS_MCP_URL`, `WORKSHOP_MCP_URL`, `POLICY_MCP_URL`, `NOTIFY_MCP_URL` | ports 8205, 8206, 8203, 8202, 8204 | The servers it uses |
| `FINANCE_A2A_HOST`, `FINANCE_A2A_PORT` | `127.0.0.1`, `8302` | Where it listens |

Tests: `.venv/bin/python -m pytest -q tests/test_finance_agent.py`.
