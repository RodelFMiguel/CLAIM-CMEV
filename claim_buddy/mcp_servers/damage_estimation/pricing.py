"""Turn per-photo part and damage measurements into a priced repair estimate.

Pure and deterministic: no torch and no model. The vision module supplies the
measurements, the Claims Handler Policy supplies the rules, and CLAIM-CMEV's pinned M7
table supplies the price ranges. No LLM takes part.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import yaml
from claim_cmev.costs.reference.lookup import PinnedCostTable, lookup_range
from claim_cmev.costs.reference.vocabulary import VEHICLE_CLASSES

CENT = Decimal("0.01")
KNOWN_DAMAGE = ("dent", "scratch", "crack", "glass-shatter", "lamp-broken", "tire-flat")
KNOWN_OPERATIONS = ("repair", "replace", "paint")
OPERATION_ORDER = {op: i for i, op in enumerate(KNOWN_OPERATIONS)}


class PolicyError(ValueError):
    """The policy file is missing a value or holds one this server cannot apply."""


@dataclass(frozen=True)
class EstimationPolicy:
    policy_id: str
    policy_version: str
    currency: str
    damage_operations: Mapping[str, tuple[str, ...]]
    replace_supersedes_repair: bool
    painted_parts: frozenset[str]
    paint_after_replace: bool
    offer_basis: str
    gst_rate: Decimal
    unassigned_damage_min_confidence: float
    hidden_threshold_share: float
    hidden_damage_types: frozenset[str]
    hidden_parts: frozenset[str]
    crack_always_parts: frozenset[str]

    def summary(self) -> dict[str, Any]:
        return {
            "policy_id": self.policy_id, "policy_version": self.policy_version,
            "damage_operations": {k: list(v) for k, v in self.damage_operations.items()},
            "painted_parts": sorted(self.painted_parts), "offer_basis": self.offer_basis,
            "gst_rate": str(self.gst_rate),
            "unassigned_damage_min_confidence": self.unassigned_damage_min_confidence,
            "hidden_damage": {"threshold_share": self.hidden_threshold_share,
                              "damage_types": sorted(self.hidden_damage_types),
                              "parts": sorted(self.hidden_parts),
                              "crack_always_parts": sorted(self.crack_always_parts)},
        }


def load_policy(path: Path) -> EstimationPolicy:
    """Read and check the estimation and hidden-damage sections of the claims policy."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        est, hid = raw["estimation"], raw["hidden_damage"]
        ops = {str(k): tuple(v) for k, v in est["damage_operations"].items()}
        policy = EstimationPolicy(
            policy_id=str(raw["policy_id"]), policy_version=str(raw["policy_version"]),
            currency=str(raw["currency"]), damage_operations=ops,
            replace_supersedes_repair=bool(est["replace_supersedes_repair"]),
            painted_parts=frozenset(est["painted_parts"]), paint_after_replace=bool(est["paint_after_replace"]),
            offer_basis=str(est["offer_basis"]), gst_rate=Decimal(str(est["gst_rate"])),
            unassigned_damage_min_confidence=float(est["unassigned_damage_min_confidence"]),
            hidden_threshold_share=float(hid["threshold_share"]),
            hidden_damage_types=frozenset(hid["damage_types"]), hidden_parts=frozenset(hid["parts"]),
            crack_always_parts=frozenset(hid["crack_always_parts"]),
        )
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise PolicyError(f"cannot read the claims policy at {path}: {type(exc).__name__}: {exc}") from exc
    missing = sorted(set(KNOWN_DAMAGE) - set(ops))
    if missing:
        raise PolicyError(f"damage_operations has no entry for {missing}")
    bad = sorted({op for v in ops.values() for op in v} - set(KNOWN_OPERATIONS))
    if bad:
        raise PolicyError(f"damage_operations names unknown operations {bad}")
    if policy.offer_basis not in ("low", "middle", "high"):
        raise PolicyError("offer_basis must be low, middle or high")
    if policy.currency != "SGD":
        raise PolicyError("the M7 cost table holds SGD only")
    if not 0 < policy.hidden_threshold_share <= 1:
        raise PolicyError("hidden_damage.threshold_share must be in (0, 1]")
    return policy


@dataclass(frozen=True)
class PartObservation:
    """One accepted part on one photo, with the surviving damage assigned to it."""

    photo_id: str
    part_code: str
    part_pixels: int
    part_confidence: float
    damage_pixels: Mapping[str, int] = field(default_factory=dict)
    """Pixels of each damage type that lie on this part, from components assigned to it."""
    damage_confidence: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class UnassignedDamage:
    """A damage region that could not be placed on a part."""

    photo_id: str
    damage_code: str
    confidence: float
    area_pixels: int
    reason: str


@dataclass
class PartFinding:
    part_code: str
    photo_ids: list[str] = field(default_factory=list)
    damage_confidence: dict[str, float] = field(default_factory=dict)
    max_damage_share: float = 0.0
    max_hidden_type_share: float = 0.0

    @property
    def damage_types(self) -> list[str]:
        return sorted(self.damage_confidence)


def _money(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def aggregate(observations: Iterable[PartObservation], policy: EstimationPolicy) -> dict[str, PartFinding]:
    """One finding per part code across photos. Only parts with damage on them are kept.

    CLAIM-CMEV's part model does not know left from right, so two photos of a damaged
    headlight may show different headlights. They are reported as one part; the caveats say so.
    """
    findings: dict[str, PartFinding] = {}
    for ob in observations:
        damaged = {code: px for code, px in ob.damage_pixels.items() if px > 0}
        if not damaged or ob.part_pixels <= 0:
            continue
        f = findings.setdefault(ob.part_code, PartFinding(ob.part_code))
        if ob.photo_id not in f.photo_ids:
            f.photo_ids.append(ob.photo_id)
        for code in damaged:
            conf = float(ob.damage_confidence.get(code, 0.0))
            f.damage_confidence[code] = max(f.damage_confidence.get(code, 0.0), conf)
        share = min(1.0, sum(damaged.values()) / ob.part_pixels)
        hidden = min(1.0, sum(px for c, px in damaged.items() if c in policy.hidden_damage_types) / ob.part_pixels)
        f.max_damage_share = max(f.max_damage_share, share)
        f.max_hidden_type_share = max(f.max_hidden_type_share, hidden)
    return dict(sorted(findings.items()))


def operations_for(finding: PartFinding, policy: EstimationPolicy) -> list[str]:
    """Priced operations for one damaged part, by the policy's mapping and precedence."""
    ops: set[str] = set()
    for code in finding.damage_types:
        ops.update(policy.damage_operations.get(code, ()))
    if policy.replace_supersedes_repair and "replace" in ops:
        ops.discard("repair")
    painted = finding.part_code in policy.painted_parts
    if not painted:
        ops.discard("paint")
    elif policy.paint_after_replace and "replace" in ops:
        ops.add("paint")
    return sorted(ops, key=OPERATION_ORDER.__getitem__)


def hidden_damage_risk(finding: PartFinding, policy: EstimationPolicy) -> str | None:
    """The reason this part may hide damage behind it, or None."""
    if "crack" in finding.damage_confidence and finding.part_code in policy.crack_always_parts:
        return f"crack on {finding.part_code}"
    if finding.part_code in policy.hidden_parts and finding.max_hidden_type_share >= policy.hidden_threshold_share:
        return (f"{'/'.join(sorted(policy.hidden_damage_types))} covers {finding.max_hidden_type_share:.0%} of "
                f"{finding.part_code} (threshold {policy.hidden_threshold_share:.0%})")
    return None


def build_estimate(
    *,
    claim_id: str,
    vehicle_class: str,
    observations: Sequence[PartObservation],
    unassigned: Sequence[UnassignedDamage],
    photo_ids: Sequence[str],
    photo_errors: Sequence[Mapping[str, str]],
    table: PinnedCostTable,
    policy: EstimationPolicy,
    model_versions: Mapping[str, str],
) -> dict[str, Any]:
    """The estimate the Claim Agent routes on. Facts and flags only; no routing decision."""
    if vehicle_class not in VEHICLE_CLASSES:
        raise ValueError(f"vehicle_class must be one of {sorted(VEHICLE_CLASSES)}")

    findings = aggregate(observations, policy)
    lines: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    unpriced: list[dict[str, str]] = []
    hidden: list[dict[str, str]] = []
    low = high = Decimal(0)

    for code, f in findings.items():
        ops = operations_for(f, policy)
        risk = hidden_damage_risk(f, policy)
        if risk:
            hidden.append({"part": code, "reason": risk})
        parts.append({"part": code, "side": "unknown", "damage": f.damage_types,
                      "damage_confidence": {k: round(v, 3) for k, v in sorted(f.damage_confidence.items())},
                      "max_damage_share": round(f.max_damage_share, 3), "photos": f.photo_ids,
                      "operations": ops, "hidden_damage_risk": risk})
        if not ops:
            unpriced.append({"part": code, "operation": None, "reason": "no_priced_operation"})
            continue
        for op in ops:
            result = lookup_range(table, {"part_code": code, "operation": op, "vehicle_class": vehicle_class,
                                          "currency": policy.currency})
            line = {"part": code, "operation": op, "damage": f.damage_types, "photos": f.photo_ids,
                    "support_status": result.support_status, "reason": result.reason_code,
                    "range": None, "range_id": result.range_id}
            if result.supported:
                # Totals add the rounded line amounts, so they reconcile with the lines people see.
                line_low = result.lower_amount.quantize(CENT, rounding=ROUND_HALF_UP)
                line_high = result.upper_amount.quantize(CENT, rounding=ROUND_HALF_UP)
                line["range"] = [str(line_low), str(line_high)]
                low += line_low
                high += line_high
            else:
                unpriced.append({"part": code, "operation": op, "reason": result.reason_code or "absent"})
            lines.append(line)

    significant_unassigned = [u for u in unassigned if u.confidence >= policy.unassigned_damage_min_confidence]
    reasons: list[str] = []
    if photo_errors and len(photo_errors) == len(photo_ids):
        status = "failed"
        reasons.append("no_photo_could_be_analysed")
    elif not findings and not significant_unassigned:
        status = "no_damage_detected"
        reasons.append("no_damage_detected_is_not_proof_of_no_damage")
    else:
        if unpriced:
            reasons.append("unpriced_lines")
        if significant_unassigned:
            reasons.append("damage_not_placed_on_a_part")
        if photo_errors:
            reasons.append("some_photos_failed")
        status = "incomplete" if reasons else "complete"

    middle = (low + high) / 2
    gst = Decimal(1) + policy.gst_rate
    totals = None
    if lines and not unpriced:
        totals = {
            "before_gst": {"low": _money(low), "middle": _money(middle), "high": _money(high)},
            "with_gst": {"low": _money(low * gst), "middle": _money(middle * gst), "high": _money(high * gst)},
            "offer_basis": policy.offer_basis,
        }

    return {
        "claim_id": claim_id,
        "status": status,
        "status_reasons": reasons,
        "vehicle_class": vehicle_class,
        "currency": policy.currency,
        "parts": parts,
        "lines": lines,
        "estimate": totals,
        "priced_subtotal_before_gst": {"low": _money(low), "high": _money(high)} if lines else None,
        "unpriced": unpriced,
        "hidden_damage_risk": hidden,
        "unassigned_damage": [
            {"photo_id": u.photo_id, "damage": u.damage_code, "confidence": round(u.confidence, 3),
             "area_pixels": u.area_pixels, "reason": u.reason,
             "counts_against_estimate": u.confidence >= policy.unassigned_damage_min_confidence}
            for u in unassigned],
        "photos": {"analysed": [p for p in photo_ids if p not in {e["photo_id"] for e in photo_errors}],
                   "failed": list(photo_errors)},
        "versions": {**dict(model_versions), "cost_table": table.table_version, "cost_basis": table.cost_basis,
                     "policy": f"{policy.policy_id}@{policy.policy_version}"},
        "synthetic_prices": True,
        "caveats": [
            "Prices come from a synthetic reference table, not real Singapore repair prices.",
            "Cost basis: replace is part supply only, repair is labour only, paint is materials and labour; "
            "fitting labour for replaced parts is not included.",
            "The part model does not tell left from right; damage to both sides of the same part type "
            "appears as one part.",
        ],
    }
