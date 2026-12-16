"""The Claims Handler Policy as code: photo checks, routing rules and the offer.

Pure functions over recorded facts, with no LangGraph, network or model. Every rule names
the policy section it implements, and every rule that applies is recorded. The outcome
follows the order of precedence in section 6.4.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import yaml

CENT = Decimal("0.01")
PRECEDENCE = ("decline", "human", "more_photos", "underwriting", "stp")
PHOTO_TYPES = {".jpg", ".jpeg", ".png"}


def money(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class ClaimsPolicy:
    policy_id: str
    policy_version: str
    min_photos: int
    max_photos: int
    max_photo_requests: int
    stp_max_estimate_high: Decimal
    underwriting_max_estimate_high: Decimal
    total_loss_share: Decimal
    min_mean_damage_confidence: float
    max_report_delay_hours: float
    new_policy_days: int
    claims_for_referral: int
    young_driver_age_under: int
    inexperienced_licence_years_under: int
    offer_window_minutes: int
    tender_first_round_size: int
    tender_max_rounds: int
    tender_window_minutes: int
    choice_window_minutes: int
    sla_minutes: int

    @property
    def label(self) -> str:
        return f"{self.policy_id}@{self.policy_version}"


def load_claims_policy(path: Path) -> ClaimsPolicy:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    r, i = raw["routing"], raw["intake"]
    return ClaimsPolicy(
        policy_id=raw["policy_id"], policy_version=str(raw["policy_version"]),
        min_photos=int(i["min_photos"]), max_photos=int(i["max_photos"]),
        max_photo_requests=int(i["max_photo_requests"]),
        stp_max_estimate_high=Decimal(str(r["stp_max_estimate_high"])),
        underwriting_max_estimate_high=Decimal(str(r["underwriting_max_estimate_high"])),
        total_loss_share=Decimal(str(r["total_loss_share_of_sum_insured"])),
        min_mean_damage_confidence=float(r["min_mean_damage_confidence"]),
        max_report_delay_hours=float(r["max_report_delay_hours"]), new_policy_days=int(r["new_policy_days"]),
        claims_for_referral=int(r["claims_in_12_months_for_referral"]),
        young_driver_age_under=int(r["young_driver_age_under"]),
        inexperienced_licence_years_under=int(r["inexperienced_licence_years_under"]),
        offer_window_minutes=int(raw["offer"]["acceptance_window_minutes"]),
        tender_first_round_size=int(raw["tender"]["first_round_size"]),
        tender_max_rounds=int(raw["tender"]["max_rounds"]),
        tender_window_minutes=int(raw["tender"]["window_minutes"]),
        choice_window_minutes=int(raw["choice"]["window_minutes"]),
        sla_minutes=int(raw["service_level"]["target_minutes"]),
    )


# ---------------------------------------------------------------- section 3.2: photos

def _photo_time(path: Path) -> datetime | None:
    """When the photo was taken, from EXIF, if it says so."""
    try:
        from PIL import Image
        with Image.open(path) as image:
            exif = image.getexif()
            value = exif.get_ifd(0x8769).get(36867) or exif.get(306)  # DateTimeOriginal, else DateTime
        return datetime.strptime(str(value).strip(), "%Y:%m:%d %H:%M:%S") if value else None
    except Exception:  # noqa: BLE001 - an unreadable timestamp is simply absent
        return None


def check_photos(photo_paths: Sequence[str], photo_root: Path, accident_date: date,
                 submitted_at: datetime, policy: ClaimsPolicy) -> dict[str, Any]:
    """Photo facts for section 3.2. Problems are listed; routing decides what they mean."""
    root = Path(photo_root).resolve()
    problems: list[dict[str, str]] = []
    hashes: dict[str, str] = {}
    times: dict[str, str | None] = {}
    usable = 0
    for raw in photo_paths:
        path = (root / raw).resolve()
        if not path.is_relative_to(root) or path.suffix.lower() not in PHOTO_TYPES or not path.is_file():
            problems.append({"code": "unreadable_or_not_a_photo", "photo": raw})
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in hashes:
            problems.append({"code": "duplicate_photo", "photo": raw, "same_as": hashes[digest]})
            continue
        hashes[digest] = raw
        usable += 1
        taken = _photo_time(path)
        times[raw] = taken.isoformat() if taken else None
        if taken and taken.date() < accident_date:
            problems.append({"code": "photo_predates_accident", "photo": raw})
        elif taken and taken.date() > submitted_at.date():  # EXIF has no time zone: compare dates only
            problems.append({"code": "photo_after_submission", "photo": raw})
    if usable < policy.min_photos:
        problems.append({"code": "too_few_photos", "photo": f"{usable} usable, {policy.min_photos} needed"})
    if len(photo_paths) > policy.max_photos:
        problems.append({"code": "too_many_photos", "photo": f"{len(photo_paths)} sent, {policy.max_photos} allowed"})
    codes = {p["code"] for p in problems}
    return {
        "photos_sent": len(photo_paths), "usable": usable, "problems": problems, "taken_at": times,
        "predates_accident": bool(codes & {"photo_predates_accident", "photo_after_submission"}),
        "insufficient": bool(codes & {"too_few_photos", "duplicate_photo", "unreadable_or_not_a_photo",
                                      "too_many_photos"}),
    }


# ---------------------------------------------------------------- section 6: routing

@dataclass(frozen=True)
class Hit:
    rule: str
    outcome: str
    section: str
    reason: str


def _mean_confidence(estimate: Mapping[str, Any]) -> float | None:
    values = [v for part in estimate.get("parts", []) for v in part.get("damage_confidence", {}).values()]
    return sum(values) / len(values) if values else None


def route_claim(facts: Mapping[str, Any], policy: ClaimsPolicy) -> dict[str, Any]:
    """Apply sections 3 to 6 to the claim facts.

    ``facts`` holds: cover (policy admin cover facts), policy (policy record), excess,
    history, watch, photos (check_photos), photo_requests, estimate (damage server result,
    or None) and estimate_error, report (injury, third_party, accident_at, reported_at) and
    service_errors.
    """
    hits: list[Hit] = []
    add = lambda rule, outcome, section, reason: hits.append(Hit(rule, outcome, section, reason))  # noqa: E731
    cover, report = facts["cover"], facts["report"]
    photos, estimate = facts.get("photos") or {}, facts.get("estimate")
    requests_left = facts.get("photo_requests", 0) < policy.max_photo_requests

    for service, error in (facts.get("service_errors") or {}).items():
        add("service_unavailable", "human", "6.3", f"{service} unavailable: {error}")

    # Section 4: cover.
    if not cover["in_force"]:
        add("policy_not_in_force", "decline", "4.1", f"policy not in force on the accident date ({cover['in_force_basis']})")
    if not cover["own_damage_cover"]:
        add("no_own_damage_cover", "decline", "4.2", f"product {cover['product_code']} has no own-damage cover")
    if not cover["vehicle"]["matches"]:
        add("vehicle_mismatch", "human", "4.3",
            f"reported {cover['vehicle']['reported_registration']}, insured {cover['vehicle']['insured_registration']}")

    # Section 3: photos.
    if photos.get("predates_accident"):
        add("photo_predates_accident", "human", "3.2", "a photo was taken before the accident or after submission")
    if photos.get("insufficient"):
        if requests_left:
            add("photos_insufficient", "more_photos", "3.3", "; ".join(p["code"] for p in photos["problems"]))
        else:
            add("photos_insufficient_after_requests", "human", "3.3", "photos still insufficient after requests")

    # Section 5: damage.
    if estimate is None and not photos.get("insufficient"):
        add("estimate_unavailable", "human", "5.3", facts.get("estimate_error") or "no estimate")
    high = None
    if estimate is not None:
        status = estimate["status"]
        if estimate.get("hidden_damage_risk"):
            add("hidden_damage_risk", "human", "5.2",
                "; ".join(f"{h['part']}: {h['reason']}" for h in estimate["hidden_damage_risk"]))
        if status == "no_damage_detected":
            if requests_left:
                add("no_damage_detected", "more_photos", "5.3", "no damage detected in the photos")
            else:
                add("photos_insufficient_after_requests", "human", "3.3", "no damage detected after photo requests")
        elif status != "complete":
            add("estimate_incomplete", "human", "5.3", f"estimate {status}: {', '.join(estimate['status_reasons'])}")
        if estimate.get("estimate"):
            high = Decimal(estimate["estimate"]["with_gst"]["high"])

    # Section 6.3: human handler.
    if high is not None:
        sum_insured = Decimal(facts["policy"]["sum_insured"])
        if high > policy.underwriting_max_estimate_high:
            add("estimate_above_underwriting_limit", "human", "6.3",
                f"high estimate SGD {money(high)} above SGD {money(policy.underwriting_max_estimate_high)}")
        if sum_insured > 0 and high > sum_insured * policy.total_loss_share:
            add("possible_total_loss", "human", "6.3",
                f"high estimate SGD {money(high)} is over {policy.total_loss_share:.0%} of sum insured "
                f"SGD {money(sum_insured)}")
    if report.get("injury") or report.get("third_party"):
        add("injury_or_third_party", "human", "6.3", "injury or another party reported")

    # Section 6.2: underwriting referral.
    if high is not None and policy.stp_max_estimate_high < high <= policy.underwriting_max_estimate_high:
        add("estimate_above_stp_limit", "underwriting", "6.2",
            f"high estimate SGD {money(high)} above SGD {money(policy.stp_max_estimate_high)}")
    if cover["policy_age_days"] < policy.new_policy_days:
        add("new_policy", "underwriting", "6.2", f"policy incepted {cover['policy_age_days']} days before the accident")
    claims = facts["history"]["claim_count_excluding_declined_or_withdrawn"]
    if claims >= policy.claims_for_referral:
        add("claim_frequency", "underwriting", "6.2", f"{claims} claims in the last 12 months")
    driver = cover["driver"]
    if not driver["named"]:
        add("driver_not_named", "underwriting", "6.2", f"{driver['driver_name']} is not a named driver")
    else:
        if driver["age"] < policy.young_driver_age_under:
            add("young_driver", "underwriting", "6.2", f"driver aged {driver['age']}")
        if driver["licence_years"] < policy.inexperienced_licence_years_under:
            add("inexperienced_driver", "underwriting", "6.2", f"driver licensed {driver['licence_years']} years")
    if not cover["premium_paid_up"]:
        add("premium_overdue", "underwriting", "6.2", "a premium instalment was unpaid on the accident date")
    delay = (datetime.fromisoformat(report["reported_at"]) - datetime.fromisoformat(report["accident_at"]))
    hours = delay.total_seconds() / 3600
    if hours > policy.max_report_delay_hours:
        add("late_report", "underwriting", "6.2", f"reported {hours:.0f} hours after the accident")
    if facts["watch"]["matched"]:
        add("watch_list", "underwriting", "6.2",
            "on the internal watch list: " + ", ".join(m["reason_code"] for m in facts["watch"]["matches"]))
    confidence = _mean_confidence(estimate) if estimate else None
    if confidence is not None and estimate["status"] == "complete" and confidence < policy.min_mean_damage_confidence:
        add("low_damage_confidence", "underwriting", "6.2", f"average damage confidence {confidence:.2f}")

    outcome = min((h.outcome for h in hits), key=PRECEDENCE.index, default="stp")
    deciding = [h for h in hits if h.outcome == outcome]
    base = {"decline": [], "human": ["6.3"], "more_photos": ["3.3"], "underwriting": ["6.2"], "stp": ["6.1", "7.1"]}
    sections = list(dict.fromkeys([*base[outcome], *(h.section for h in deciding)]))
    return {
        "outcome": outcome,
        "deciding_rules": [h.__dict__ for h in deciding],
        "all_rules": [h.__dict__ for h in hits],
        "required_sections": sections,
        "mean_damage_confidence": round(confidence, 3) if confidence is not None else None,
        "policy_version": policy.label,
    }


# ---------------------------------------------------------------- section 7.1: offer

def compute_offer(estimate: Mapping[str, Any], excess_total: str) -> dict[str, Any]:
    """Repair amount = middle estimate with GST; the insurer pays it less the excess."""
    repair = Decimal(estimate["estimate"]["with_gst"]["middle"])
    excess = Decimal(excess_total)
    insurer = max(Decimal(0), repair - excess)
    return {
        "currency": "SGD", "repair_amount": money(repair), "excess": money(excess),
        "insurer_pays": money(insurer), "policyholder_pays": money(min(repair, excess)),
        "below_excess": repair <= excess, "basis": "middle estimate including GST, less the applicable excess",
        "synthetic_estimate": bool(estimate.get("synthetic_prices", True)),
    }
