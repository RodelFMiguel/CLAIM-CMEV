"""The claim case: the one record the Claim Agent owns (the course's blackboard pattern)."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class ClaimState(TypedDict, total=False):
    claim_id: str
    report: dict[str, Any]
    guardrail_flags: list[dict[str, str]]   # input guardrail findings (agents/guardrails.py)
    """policy_number, vehicle_registration, driver_name, accident_at, reported_at,
    photos_completed_at (ISO 8601 with offset), location, description, injury, third_party,
    photo_paths (relative to the shared photo folder)."""
    status: str
    """received → assessing → routed → (awaiting_photos | underwriting) → offered → awaiting_choice → booked,
    or one of: self_repair, declined, human_review, closed_below_excess.
    booked and self_repair become closed once the Finance Agent reports the payable paid (set by the desk)."""

    # Facts from policy administration
    policy: dict[str, Any]
    cover: dict[str, Any]
    excess: dict[str, Any]
    history: dict[str, Any]
    watch: dict[str, Any]
    service_errors: dict[str, str]

    # Assessment
    photos: dict[str, Any]
    photo_requests: int
    estimate: dict[str, Any] | None
    estimate_error: str | None
    route: dict[str, Any]
    underwriting: dict[str, Any]

    # Settlement
    offer: dict[str, Any]
    tender: dict[str, Any]
    chosen_workshop: dict[str, Any]
    finance: dict[str, Any]

    # Control
    next: str
    pending_event: dict[str, Any]
    handoff_reasons: list[str]
    decline_reasons: list[str]
    sla: dict[str, Any]
    messages: Annotated[list[dict[str, Any]], operator.add]
    audit: Annotated[list[dict[str, Any]], operator.add]
