# Damage estimation MCP server

Prices a motor claim from its damage photos. It is the Claim Agent's only route to the CLAIM-CMEV models.

1. **Find parts:** CLAIM-CMEV's part model (M1) finds the parts in each photo.
2. **Find damage:** the damage model (M2) finds dents, scratches, cracks, shattered glass, broken lamps and flat tyres, and places each on a part.
3. **Choose operations:** the Claims Handler Policy maps each damage type to repair, replace or paint.
4. **Price each line:** each part and operation is priced from CLAIM-CMEV's pinned synthetic cost table (M7) for the vehicle class.
5. **Flag hidden damage:** a dent or crack covering 30% or more of a bumper, fender, quarter panel or door is flagged, and so is any crack on a bumper.

The server reports facts and flags. It never routes the claim, makes the offer or pays anything; those are the Claim Agent's and Finance Agent's jobs. No language model is involved.

## Set up (once)

From the `claim_buddy` folder, `scripts/setup.sh` builds `.venv-damage` from this folder's
`requirements.txt` and points it at the CLAIM-CMEV code next to `claim_buddy` (or `CLAIM_CMEV_ROOT`)
with a `.pth` file. The synthetic cost table is committed in `artifacts/cost_tables`. To rebuild it
from CLAIM-CMEV's synthetic claims data:

```sh
cd <CLAIM-CMEV> && runtime/dev-venv/bin/python -m claim_cmev.costs.reference.build \
  --seed 20260924 --out <path to>/claim_buddy/artifacts/cost_tables --promote
```

The server has its own environment because it needs torch and the CLAIM-CMEV SegFormer checkpoints. Those checkpoints only load under transformers 5.x, which `requirements.txt` pins. The `.pth` line imports CLAIM-CMEV's code without installing it. The models load from the CLAIM-CMEV checkout's `artifacts/models` unless `CMEV_MODEL_REGISTRY_PATH` says otherwise; they are not in git and must be copied there.

## Run

```sh
.venv-damage/bin/python -m mcp_servers.damage_estimation.server
```

It listens on `http://127.0.0.1:8201/mcp` (Streamable HTTP) and loads the models before accepting requests. Inference takes about 0.6 seconds per photo on a CPU. To browse the tools:

```sh
npx @modelcontextprotocol/inspector --server-url http://127.0.0.1:8201/mcp --transport http
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `CLAIM_BUDDY_PHOTO_ROOT` | `data/photos` | Photos must be inside this folder; paths outside it are refused |
| `CLAIM_BUDDY_COST_TABLES` | `artifacts/cost_tables` | M7 registry; the active table is pinned at start |
| `CLAIM_BUDDY_CLAIMS_POLICY` | `policies/claims_handler_policy.yaml` | Estimation and hidden-damage rules |
| `DAMAGE_MCP_HOST`, `DAMAGE_MCP_PORT` | `127.0.0.1`, `8201` | Bind address |

## Tools

**`estimate_damage(claim_id, vehicle_class, photo_paths)`**: 1–20 JPEG or PNG photos, given as paths relative to the photo folder. `vehicle_class` comes from the policy record: `hatchback_small`, `sedan_standard`, `suv_crossover` or `van_commercial`. It returns JSON:

| Field | Meaning |
| --- | --- |
| `status` | `complete` (every line priced, no confident damage left off a part) · `incomplete` · `no_damage_detected` (never proof of no damage) · `failed` |
| `status_reasons` | Why the status isn't `complete` |
| `parts` | Each damaged part: damage types, confidence, largest share of the part damaged in one photo, operations, hidden-damage reason |
| `lines` | Part × operation with its SGD range, or the reason there is none |
| `estimate` | Low, middle and high totals, before and with 9% GST. Present only when every line is priced. The offer basis is `middle` |
| `unpriced` | Lines with no supported range, and damaged parts with no priced operation (for example a flat tyre) |
| `hidden_damage_risk` | Parts flagged by the 30% rule or a bumper crack |
| `unassigned_damage` | Damage the model could not place on a part; at confidence 0.70 or above it blocks `complete` |
| `versions` | Model, assignment, cost-table and policy versions used, for the audit log |

**`describe_estimator()`**: the versions and rules in force.

## How the Claim Agent should treat the result

| Result | Route (Claims Handler Policy) |
| --- | --- |
| `complete`, no hidden-damage risk | Continue to the routing rules; offer = `estimate.with_gst.middle` minus the policy excess |
| `hidden_damage_risk` not empty | Human reviewer |
| `incomplete`, `no_damage_detected` or `failed` | Human handler, or ask for more photos |

## Tests

```sh
.venv-damage/bin/python -m pytest -q
```

- `tests/test_damage_pricing.py` checks the policy rules and pricing without loading the models.
- `tests/test_damage_server.py` runs real CarDD test photos through the MCP layer. It is skipped when CarDD is absent.

## Known limits

- **Synthetic prices.** Every range comes from a synthetic table: it shows how the method works, not what real repairs cost. The table also withholds sparse keys on purpose; sedan front-bumper repair, for example, has no range. Expect many claims to come back `incomplete` until the claims-trained price model (training plan, step C) replaces it.
- **Narrow cost basis.** Replace prices cover the part only and exclude fitting labour, so replacement-heavy estimates run low.
- **No left or right.** The part model doesn't tell left from right, so damage to both headlights, say, shows as one headlight line.
- **No CLAIM-CMEV photo summary (M3).** M3 marks photo coverage as adequate only after a person confirms it, which can't happen on a straight-through claim. This server keeps the largest single-photo damage share per part instead.
- **Repair or replace by rule.** The choice comes from the policy's damage-to-operation mapping. The trained repair-or-replace classifier (training plan, step B) will replace this mapping.
