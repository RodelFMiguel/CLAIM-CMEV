# Policy administration MCP server

The policy administration system behind Claim Buddy. It has six read-only tools that return facts about a motor policy. The Claim Agent uses them at intake, the Underwriting Agent to check cover, and the Finance Agent for the excess. None of the tools decides anything: the agents apply their rulebooks to the facts. It follows the course's SQLite and FastMCP pattern (m3_src2): fixed SQL with bound parameters, on a read-only connection.

## Run

From the `claim_buddy` folder, in the course environment (`.venv`, built from the course `requirements.txt`):

```sh
.venv/bin/python -m mcp_servers.policy_admin.server
```

It listens on `http://127.0.0.1:8202/mcp`. On first start it creates `data/policy_admin.db` and seeds it with synthetic records. An existing database is never reset; delete the file to reseed it.

| Setting | Default |
| --- | --- |
| `CLAIM_BUDDY_POLICY_DB` | `data/policy_admin.db` |
| `POLICY_MCP_HOST`, `POLICY_MCP_PORT` | `127.0.0.1`, `8202` |

## Tools

| Tool | Returns | Used by |
| --- | --- | --- |
| `get_policy(policy_number)` | Status, product and own-damage cover, period, policyholder, vehicle with `vehicle_class`, sum insured, excess schedule, NCD, named drivers | Claim Agent intake (the vehicle class feeds the damage estimate) |
| `find_policies_by_vehicle(vehicle_registration)` | Policies for a plate, newest first | Intake when the policyholder gives only a plate |
| `get_cover_facts(policy_number, accident_date, vehicle_registration, driver_name)` | In force and why, own-damage cover, policy age since first inception, unpaid instalments, vehicle match, driver named, age and years licensed | Claim Agent routing, Underwriting Agent |
| `get_applicable_excess(policy_number, accident_date, driver_name)` | The deductible in the purchased policy, item by item: standard, plus young, inexperienced or unnamed driver | Offer (middle estimate minus excess), reimbursement (invoice minus excess) |
| `get_claims_history(policy_number, as_of_date, months=12)` | Earlier claims on the policy or its vehicle in the window, with counts including and excluding declined claims | Claims policy (2+ in 12 months), underwriting (3+) |
| `check_watch_list(policy_number)` | Watch-list match on the vehicle or policyholder, with reason codes | Underwriting: a match means refer to a human, never an automatic decline |

Money comes back as decimal strings in SGD, for example `"500.00"`. Dates are `YYYY-MM-DD`. Plates are normalised, so `"skp 3168 l"` finds `SKP3168L`. Malformed input is refused with a tool error, never guessed at.

## Seeded scenarios (all fictional)

One policy per route the design needs. Facts below are as of an accident on 2026-12-15.

| Policy | Vehicle (class) | What the facts show | Expected route |
| --- | --- | --- | --- |
| POL-1001 | SKP3168L Toyota Corolla Altis (sedan) | In force, clean for 12 months, excess 500 | Straight-through candidate. The plate matches CLAIM-CMEV's demo photos in `data/photos/demo` |
| POL-1002 | SNB2471D Honda CR-V (SUV) | First incepted 44 days ago | Underwriting: new policy |
| POL-1003 | SGX5520K Mazda 3 (hatchback) | 2 claims in the last 12 months | Underwriting: claim frequency |
| POL-1004 | SLH8803E Kia Cerato (sedan) | Lapsed 2026-12-01. On 2026-11-20 it was in force with the November instalment unpaid | Decline after the lapse; underwriting before it |
| POL-1005 | SJA4196B Nissan Sylphy (sedan) | Third party only | Decline: no own-damage cover |
| POL-1006 | SNE7732H Hyundai Ioniq 5 (SUV) | Ethan Wong, 22, licensed 1 year: excess 6,000; unnamed driver: 4,000 | Approve with the higher excess |
| POL-1007 | GBE6610T Toyota Hiace (van) | Vehicle on the watch list; one earlier claim declined | Human underwriter |
| POL-1008 | SFT1185C Honda Jazz 2014 (hatchback) | Sum insured 9,000 | Possible total loss: human handler |
| POL-1009 | SMQ9044A BMW 320i (sedan) | Expired 2026-10-31 | Decline: not in force |

## Tests

```sh
.venv/bin/python -m pytest -q tests/test_policy_admin.py
```

These cover every scenario above, input refusal, the read-only connection, repeat seeding and the MCP layer.
