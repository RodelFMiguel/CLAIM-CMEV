"""The Financial Payment Policy as code: invoice checks, matching, holds and the payable amount.

Every threshold comes from policies/financial_payment_policy.yaml, and every finding names the
section of financial_payment_policy.md it applies. No language model is involved.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

# Strongest first: a rejected invoice is rejected whatever else is true; nothing payable beats a hold.
DECISIONS = ("reject", "refer_to_human", "nothing_payable", "hold", "awaiting_approval", "pay")
EFFECT_TO_DECISION = {"reject": "reject", "refer": "refer_to_human", "hold": "hold", "approval": "awaiting_approval"}
CENT = Decimal("0.01")


@dataclass(frozen=True)
class PaymentPolicy:
    policy_id: str
    policy_version: str
    arithmetic_tolerance: Decimal
    gst_rate: Decimal
    gst_tolerance: Decimal
    tolerance_percent: Decimal
    tolerance_cap: Decimal
    auto_pay_limit: Decimal

    @property
    def version_tag(self) -> str:
        return f"{self.policy_id}@{self.policy_version}"

    def tolerance(self, approved: Decimal) -> Decimal:
        return min((approved * self.tolerance_percent / 100).quantize(CENT, ROUND_HALF_UP), self.tolerance_cap)


def load_payment_policy(path: Path) -> PaymentPolicy:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    d = lambda v: Decimal(str(v))  # noqa: E731
    return PaymentPolicy(raw["policy_id"], str(raw["policy_version"]), d(raw["arithmetic_tolerance"]),
                         d(raw["gst_rate"]), d(raw["gst_tolerance"]), d(raw["tolerance"]["percent"]),
                         d(raw["tolerance"]["cap"]), d(raw["authority"]["auto_pay_limit"]))


OFFICER_CAN_AUTHORISE = frozenset({"unapproved_lines", "over_tolerance", "unassessed_parts", "premium_unpaid",
                                   "premium_unknown", "licence_not_checked", "above_authority"})


@dataclass(frozen=True)
class Finding:
    rule: str
    effect: str        # reject | refer | hold | approval | authorised | info
    section: str
    reason: str


def _money(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount.is_finite() else None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


REQUIRED_PAYABLE = ("claim_id", "kind", "policy_number", "policyholder_id", "approved_lines", "repair_amount",
                    "excess", "accident_date")


def check_payable(payable: Mapping[str, Any]) -> list[str]:
    """Section 3.1: what a handover must state. Returns what is missing."""
    missing = [k for k in REQUIRED_PAYABLE if payable.get(k) in (None, "", [])]
    if payable.get("kind") not in ("panel_repair", "reimbursement"):
        missing.append("kind (panel_repair or reimbursement)")
    if payable.get("kind") == "panel_repair" and not (payable.get("workshop") or {}).get("workshop_id"):
        missing.append("workshop")
    return missing


def assess_invoice(ctx: Mapping[str, Any], policy: PaymentPolicy) -> dict[str, Any]:
    """``ctx`` holds payable, record (from the invoice server), workshop_gst_registered (panel only),
    payee (payments server), premium (cover facts today, or None), released (condition codes),
    approved_invoices (invoice ids with a recorded approval), payments (already made on the claim)
    and today. Returns the decision record of section 11.1."""
    findings: list[Finding] = []
    add = lambda *a: findings.append(Finding(*a))  # noqa: E731
    payable, record = ctx["payable"], ctx["record"]
    invoice = record.get("invoice") or {}
    panel = payable["kind"] == "panel_repair"

    # Section 4.5 and 4.3.
    if record.get("claim_id") != payable["claim_id"] or invoice.get("claim_id") != payable["claim_id"]:
        add("wrong_claim", "reject", "4.5", f"invoice is for claim {invoice.get('claim_id')}, not {payable['claim_id']}")
    if record.get("duplicate_of"):
        add("duplicate", "reject", "4.3", f"repeats invoice {record['duplicate_of']}")

    # Section 4.1: required fields.
    lines = invoice.get("lines") if isinstance(invoice.get("lines"), list) else []
    missing = [k for k in ("invoice_number", "invoice_date", "claim_id") if not invoice.get(k)]
    if invoice.get("currency") != "SGD":
        missing.append("currency SGD")
    issuer = invoice.get("issuer") if isinstance(invoice.get("issuer"), dict) else {}
    if not (issuer.get("id") or issuer.get("name")):
        missing.append("issuer")
    if not lines:
        missing.append("lines")
    bad_lines = [i + 1 for i, line in enumerate(lines) if not (isinstance(line, dict) and line.get("part")
                                                               and line.get("operation") and _money(line.get("amount")) is not None)]
    if bad_lines:
        missing.append(f"part, operation and amount on line(s) {', '.join(map(str, bad_lines))}")
    subtotal, gst, total = (_money(invoice.get(k)) for k in ("subtotal", "gst", "total"))
    missing += [k for k, v in (("subtotal", subtotal), ("gst", gst), ("total", total)) if v is None]
    if missing:
        add("missing_fields", "reject", "4.1", "missing or unreadable: " + ", ".join(missing))

    # Section 4.2: arithmetic, only when the figures are there to check.
    if not missing:
        tol = policy.arithmetic_tolerance
        line_sum = sum(_money(line["amount"]) for line in lines)
        if abs(line_sum - subtotal) > tol:
            add("lines_do_not_add_up", "reject", "4.2", f"lines add up to {line_sum}, subtotal says {subtotal}")
        if abs(subtotal + gst - total) > tol:
            add("total_does_not_add_up", "reject", "4.2", f"subtotal {subtotal} + GST {gst} is not total {total}")
        registered = ctx.get("workshop_gst_registered") if panel else bool(issuer.get("gst_registered"))
        if registered:
            expected = (subtotal * policy.gst_rate).quantize(CENT, ROUND_HALF_UP)
            if abs(gst - expected) > policy.gst_tolerance:
                add("gst_wrong", "reject", "4.2", f"GST {gst}, expected {expected} at {policy.gst_rate * 100:.0f}%")
        elif gst != 0:
            add("gst_not_registered", "reject", "4.2", f"issuer is not GST-registered but charged GST {gst}")

    # Section 4.4: dates.
    invoice_date, accident = _date(invoice.get("invoice_date")), _date(payable["accident_date"])
    received = _date(record.get("received_at")) or ctx["today"]
    if invoice.get("invoice_date") and invoice_date is None:
        add("bad_date", "reject", "4.4", f"invoice date {invoice.get('invoice_date')} is not a date")
    elif invoice_date and accident and invoice_date < accident:
        add("dated_before_accident", "reject", "4.4", f"invoice dated {invoice_date}, accident {accident}")
    elif invoice_date and invoice_date > received:
        add("dated_after_submission", "reject", "4.4", f"invoice dated {invoice_date}, submitted {received}")

    approved = Decimal(payable["repair_amount"])
    if panel:
        booked = payable["workshop"]["workshop_id"]
        if issuer.get("id") != booked:                                                   # 5.1
            add("not_booked_workshop", "reject", "5.1", f"issued by {issuer.get('id') or issuer.get('name')}, booked {booked}")
        allowed = {(l["part"], l["operation"]) for l in payable["approved_lines"]}
        extra = sorted({(l.get("part"), l.get("operation")) for l in lines if isinstance(l, dict)} - allowed,
                       key=str)
        if extra:                                                                          # 5.2
            add("unapproved_lines", "refer", "5.2", "lines not approved: " + ", ".join(f"{p} {o}" for p, o in extra))
        if total is not None and total > approved + policy.tolerance(approved):            # 5.3
            add("over_tolerance", "refer", "5.3",
                f"total {total} exceeds approved {approved} by more than {policy.tolerance(approved)}")
    else:
        if invoice.get("paid") is not True:                                                # 6.1
            add("not_marked_paid", "reject", "6.1", "a reimbursement needs the workshop's invoice marked as paid")
        assessed = {l["part"] for l in payable["approved_lines"]}
        extra_parts = sorted({l.get("part") for l in lines if isinstance(l, dict)} - assessed, key=str)
        if extra_parts:                                                                    # 6.2
            add("unassessed_parts", "refer", "6.2", "parts not in the assessment: " + ", ".join(map(str, extra_parts)))

    earlier = [p for p in ctx.get("payments") or [] if p["invoice_id"] != record.get("invoice_id")]
    if earlier:                                                                            # 9.2
        add("already_paid", "refer", "9.2", f"claim already paid by {earlier[0]['payment_id']}")

    excess = Decimal(payable["excess"])
    amount = (total - excess).quantize(CENT) if total is not None else None
    payee_id = payable["workshop"]["workshop_id"] if panel else payable["policyholder_id"]

    # Section 7.1: payee account.
    payee = ctx.get("payee") or {}
    if not payee.get("on_record"):
        add("no_account", "hold", "7.1", f"no account on record for {payee_id}")
    elif not payee.get("verified"):
        add("account_not_verified", "hold", "7.1", f"account for {payee_id} not verified")

    # Section 8: underwriting conditions.
    codes = {c.get("code") for c in payable.get("conditions") or []}
    released = set(ctx.get("released") or ())
    if "hold_until_premium_paid" in codes and "hold_until_premium_paid" not in released:
        premium = ctx.get("premium")
        if premium is None:
            add("premium_unknown", "hold", "8.1", "premium status could not be read")
        elif not premium.get("premium_paid_up"):
            add("premium_unpaid", "hold", "8.1", "an overdue premium is still unpaid")
    if "hold_until_licence_checked" in codes and "hold_until_licence_checked" not in released:
        add("licence_not_checked", "hold", "8.2", "the driver's licence check has not been recorded")

    # Section 9.1: authority.
    if amount is not None and amount > policy.auto_pay_limit and record.get("invoice_id") not in set(
            ctx.get("approved_invoices") or ()):
        add("above_authority", "approval", "9.1", f"payment {amount} above the SGD {policy.auto_pay_limit} limit")

    # Section 9.3: a named officer's payment authorisation clears referrals, holds under section 8 and the
    # approval under 9.1. It never clears a rejection, a payee account problem (7.1) or a second payment (9.2).
    officer = (ctx.get("authorised_invoices") or {}).get(record.get("invoice_id"))
    if officer:
        findings = [Finding(f.rule, "authorised", f.section, f"{f.reason} (authorised by {officer['by']}: "
                            f"{officer['reason']})") if f.rule in OFFICER_CAN_AUTHORISE else f for f in findings]

    effects = {f.effect for f in findings}
    nothing = amount is not None and amount <= 0
    if "reject" in effects:
        decision = "reject"
    elif "refer" in effects:
        decision = "refer_to_human"
    elif nothing:
        decision = "nothing_payable"
    elif "hold" in effects:
        decision = "hold"
    elif "approval" in effects:
        decision = "awaiting_approval"
    else:
        decision = "pay"
    effect = {"reject": "reject", "refer_to_human": "refer", "hold": "hold", "awaiting_approval": "approval"}.get(decision)
    deciding = [f for f in findings if f.effect == effect] if effect else []
    amount_section = "5.4" if panel else "6.3"
    sections = {f.section for f in deciding} | ({amount_section} if decision in ("pay", "nothing_payable") else set())
    if decision == "pay":
        sections.add("10.1")
        if officer and any(f.effect == "authorised" for f in findings):
            sections.add("9.3")
    return {
        "decision": decision,
        "reasons": [f.reason for f in deciding] or (
            [f"invoice total {total} less excess {excess} is {amount}"] if amount is not None else []),
        "invoice_id": record.get("invoice_id"),
        "invoice_number": invoice.get("invoice_number"),
        "invoice_total": str(total) if total is not None else None,
        "excess": str(excess),
        "amount_payable": str(max(amount, Decimal(0))) if amount is not None else None,
        "payee_id": payee_id,
        "findings": [asdict(f) for f in findings],
        "required_sections": sorted(sections, key=lambda s: tuple(int(p) for p in s.split("."))),
        "policy_version": policy.version_tag,
    }
