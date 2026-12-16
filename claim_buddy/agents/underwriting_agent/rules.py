"""The Underwriting Rules as code: one function that turns facts into a decision.

Every threshold comes from policies/underwriting_rules.yaml; every rule names the section of
underwriting_rules.md it applies, so the decision can be cited. No language model is involved.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from agents.claim_agent.rules import _mean_confidence

DECISIONS = ("decline", "refer_to_human", "approve_with_conditions", "approve")   # strongest first


@dataclass(frozen=True)
class UnderwritingRules:
    policy_id: str
    policy_version: str
    grace_period_days: int
    refer_new_policy_days_under: int
    refer_claims_at_least: int
    refer_report_delay_hours_over: float
    min_mean_damage_confidence: float
    refer_risk_points_at_least: int
    rf: dict[str, Any]
    response_minutes: int

    @property
    def version_tag(self) -> str:
        return f"{self.policy_id}@{self.policy_version}"


def load_underwriting_rules(path: Path) -> UnderwritingRules:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    ref = raw["referral"]
    return UnderwritingRules(
        policy_id=raw["policy_id"], policy_version=str(raw["policy_version"]),
        grace_period_days=int(raw["premium"]["grace_period_days"]),
        refer_new_policy_days_under=int(ref["new_policy_days_under"]),
        refer_claims_at_least=int(ref["claims_in_12_months_at_least"]),
        refer_report_delay_hours_over=float(ref["report_delay_hours_over"]),
        min_mean_damage_confidence=float(ref["min_mean_damage_confidence"]),
        refer_risk_points_at_least=int(ref["risk_points_at_least"]),
        rf=dict(raw["risk_factors"]),
        response_minutes=int(raw["service_level"]["response_minutes"]),
    )


@dataclass(frozen=True)
class Finding:
    rule: str
    effect: str          # decline | refer_to_human | condition | risk_factor
    section: str
    reason: str          # for the underwriter and the audit trail
    points: int = 0
    customer_reason: str | None = None   # for a decline only; written for the policyholder (8.3)
    condition: dict[str, str] | None = None


def _hours_between(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 3600


def assess(facts: Mapping[str, Any], rules: UnderwritingRules) -> dict[str, Any]:
    """``facts`` holds report, estimate (from the Claim Agent) and cover, excess, history, watch
    (read by the Underwriting Agent itself, section 3.1). Returns the decision record of 8.1."""
    findings: list[Finding] = []
    add = lambda *a, **k: findings.append(Finding(*a, **k))  # noqa: E731
    cover, excess, history, watch = facts["cover"], facts["excess"], facts["history"], facts["watch"]
    report, estimate = facts["report"], facts.get("estimate") or {}
    rf = rules.rf

    # Section 3.2 and 3.3: the estimate must be complete.
    totals = (estimate.get("estimate") or {}).get("with_gst") if estimate.get("status") == "complete" else None
    if not totals:
        add("estimate_incomplete", "refer_to_human", "3.3",
            f"damage estimate is {estimate.get('status', 'missing')}; underwriting needs a complete estimate")
    high = Decimal(totals["high"]) if totals else None

    # Section 4.1: cover re-check.
    if not cover["in_force"]:
        add("policy_not_in_force", "decline", "4.1", f"policy not in force on the accident date ({cover['in_force_basis']})",
            customer_reason="your policy was not in force on the date of the accident")
    if not cover["own_damage_cover"]:
        add("no_own_damage_cover", "decline", "4.1", f"product {cover['product_code']} has no own-damage cover",
            customer_reason="your policy does not cover damage to your own vehicle")
    if not cover["vehicle"]["matches"]:
        add("vehicle_mismatch", "refer_to_human", "4.1",
            f"reported {cover['vehicle']['reported_registration']}, insured {cover['vehicle']['insured_registration']}")

    # Sections 4.2 and 7.2: premium.
    overdue = max((i["days_overdue"] for i in cover.get("overdue_instalments") or []), default=0)
    if overdue > rules.grace_period_days:
        add("premium_beyond_grace", "decline", "4.2",
            f"premium overdue {overdue} days on the accident date, grace period {rules.grace_period_days} days",
            customer_reason=f"a premium was unpaid for more than {rules.grace_period_days} days on the date of the accident")
    elif overdue > 0:
        add("premium_overdue", "risk_factor", "6.1", f"premium overdue {overdue} days", points=rf["premium_overdue_points"])
        add("premium_within_grace", "condition", "7.2", f"premium overdue {overdue} days, within the grace period",
            condition={"code": "hold_until_premium_paid", "owner": "finance",
                       "text": "Hold payment until the overdue premium is received."})

    # Section 5.1: watch list (never shown to the policyholder, 8.3).
    if watch["matched"]:
        add("watch_list", "refer_to_human", "5.1",
            "watch list: " + ", ".join(f"{m['entity_type']} {m['reason_code']}" for m in watch["matches"]))

    # Sections 5.2 and 6.1: policy age.
    age_days = cover["policy_age_days"]
    if age_days < rules.refer_new_policy_days_under:
        add("very_new_policy", "refer_to_human", "5.2", f"policy incepted {age_days} days before the accident")
    elif age_days < rf["new_policy_days_under"]:
        add("new_policy", "risk_factor", "6.1", f"policy incepted {age_days} days before the accident",
            points=rf["new_policy_points"])

    # Sections 5.3, 6.1 and 7.4: claims history.
    claims = history["claim_count_excluding_declined_or_withdrawn"]
    if claims >= rules.refer_claims_at_least:
        add("frequent_claims", "refer_to_human", "5.3", f"{claims} claims in the last 12 months")
    elif claims >= rf["claims_in_12_months_at_least"]:
        add("claim_frequency", "risk_factor", "6.1", f"{claims} claims in the last 12 months",
            points=rf["claim_frequency_points"])
        add("renewal_review", "condition", "7.4", f"{claims} claims in the last 12 months",
            condition={"code": "flag_renewal_review", "owner": "underwriting",
                       "text": "Flag the policy for review at renewal."})

    # Sections 5.4 and 6.1: report delay.
    delay = _hours_between(report["accident_at"], report["reported_at"])
    if delay > rules.refer_report_delay_hours_over:
        add("very_late_report", "refer_to_human", "5.4", f"reported {delay:.0f} hours after the accident")
    elif delay > rf["report_delay_hours_over"]:
        add("late_report", "risk_factor", "6.1", f"reported {delay:.0f} hours after the accident",
            points=rf["late_report_points"])

    # Section 5.5: damage evidence.
    confidence = _mean_confidence(estimate) if estimate.get("parts") else None
    if confidence is not None and confidence < rules.min_mean_damage_confidence:
        add("weak_damage_evidence", "refer_to_human", "5.5", f"average damage confidence {confidence:.2f}")

    # Sections 6.1, 7.1 and 7.3: driver.
    driver = cover["driver"]
    driver_excess = False
    if not driver["named"]:
        driver_excess = True
        add("unnamed_driver", "risk_factor", "6.1", f"{driver['driver_name']} is not a named driver",
            points=rf["unnamed_driver_points"])
        add("unnamed_driver_licence", "condition", "7.3", "driver not named on the policy",
            condition={"code": "hold_until_licence_checked", "owner": "finance",
                       "text": "Hold payment until the driver's licence has been checked."})
    if driver.get("age") is not None and driver["age"] < rf["young_driver_age_under"]:
        driver_excess = True
        add("young_driver", "risk_factor", "6.1", f"driver aged {driver['age']}", points=rf["young_driver_points"])
    if driver.get("licence_years") is not None and driver["licence_years"] < rf["inexperienced_licence_years_under"]:
        driver_excess = True
        add("inexperienced_driver", "risk_factor", "6.1", f"driver licensed {driver['licence_years']} years",
            points=rf["inexperienced_driver_points"])
    if driver_excess:
        add("driver_excess", "condition", "7.1", f"driver excess applies: total SGD {excess['total_excess']}",
            condition={"code": "driver_excess", "owner": "claims",
                       "text": f"The excess for this driver is SGD {excess['total_excess']}."})

    # Section 6.1: estimate size.
    if high is not None and high > Decimal(rf["estimate_high_over"]):
        add("estimate_above_stp_limit", "risk_factor", "6.1", f"high estimate SGD {high}", points=rf["estimate_points"])
    if high is not None and high > Decimal(rf["large_estimate_high_over"]):
        add("large_estimate", "risk_factor", "6.1", f"high estimate SGD {high}", points=rf["large_estimate_points"])

    # Section 5.6: accumulated risk.
    points = sum(f.points for f in findings)
    if points >= rules.refer_risk_points_at_least:
        add("too_many_risk_factors", "refer_to_human", "5.6",
            f"{points} risk points, referral at {rules.refer_risk_points_at_least}")

    effects = {f.effect for f in findings}
    if "decline" in effects:
        decision = "decline"
    elif "refer_to_human" in effects:
        decision = "refer_to_human"
    elif "condition" in effects:
        decision = "approve_with_conditions"
    else:
        decision = "approve"
    deciding = {"decline": "decline", "refer_to_human": "refer_to_human",
                "approve_with_conditions": "condition"}.get(decision)
    deciding_findings = [f for f in findings if f.effect == deciding] if deciding else []
    sections = sorted({f.section for f in deciding_findings} | ({"7.5"} if decision.startswith("approve") else set()),
                      key=lambda s: tuple(int(p) for p in s.split(".")))
    return {
        "decision": decision,
        "reasons": [f.reason for f in deciding_findings] or ["no referral or decline rule applied (7.5)"],
        "customer_reasons": [f.customer_reason for f in deciding_findings if f.customer_reason],
        "conditions": [f.condition for f in findings if f.condition] if decision.startswith("approve") else [],
        "excess_total": excess["total_excess"],
        "risk_points": points,
        "findings": [asdict(f) for f in findings],
        "required_sections": sections,
        "rules_version": rules.version_tag,
    }
