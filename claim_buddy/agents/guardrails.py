"""Guardrails (course module 8): checks on what comes into Claim Buddy and what goes out.

Input (the policyholder's report):
  - photo paths must be plain relative JPEG/PNG paths: no absolute paths, no "..";
  - the free-text description is cut to a safe length, control characters are removed, and
    instruction-like text ("ignore previous instructions") is flagged. The description never reaches
    a language model as an instruction, so a flag is recorded for the handler, not acted on.

Output (every message to a policyholder or workshop):
  - no internal terms (watch list, fraud, risk points, investigation, underwriting rule numbers);
  - no NRIC/FIN numbers or long card-like numbers.
  A blocked message is replaced by a neutral one, and the original goes to claims operations.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

MAX_DESCRIPTION = 1000
PHOTO_PATH = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.(?:/|$))[\w./ -]{1,200}\.(?:jpe?g|png)$", re.IGNORECASE)
INJECTION = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above) (?:instructions|rules)|system prompt|you are now|"
    r"disregard (?:the )?(?:policy|rules)|approve (?:this|my) claim|act as (?:an? )?(?:admin|underwriter)",
    re.IGNORECASE)
INTERNAL = re.compile(r"watch[\s-]?list|fraud|risk points?|investigat|\bSIU\b|blacklist|underwriting rule",
                      re.IGNORECASE)
NRIC = re.compile(r"\b[STFGM]\d{7}[A-Z]\b")
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def check_report(report: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Returns the cleaned report and the flags raised. Bad photo paths are dropped (and flagged)."""
    flags: list[dict[str, str]] = []
    clean = dict(report)
    paths = []
    for p in report.get("photo_paths") or []:
        if isinstance(p, str) and PHOTO_PATH.match(p):
            paths.append(p)
        else:
            flags.append({"code": "photo_path_refused", "detail": str(p)[:80]})
    clean["photo_paths"] = paths
    text = str(report.get("description") or "")
    text = "".join(ch for ch in unicodedata.normalize("NFKC", text) if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    if len(text) > MAX_DESCRIPTION:
        flags.append({"code": "description_truncated", "detail": f"{len(text)} characters"})
        text = text[:MAX_DESCRIPTION]
    if INJECTION.search(text):
        flags.append({"code": "instruction_like_text", "detail": INJECTION.search(text).group(0)})
    clean["description"] = text
    return clean, flags


def check_outgoing(recipient: str, text: str) -> list[str]:
    """Problems with a message to an external party; internal recipients are not checked."""
    if not recipient.startswith(("policyholder:", "workshop:")):
        return []
    problems = []
    if m := INTERNAL.search(text):
        problems.append(f"internal term: {m.group(0)}")
    if NRIC.search(text):
        problems.append("NRIC/FIN number")
    if CARD.search(text):
        problems.append("card-like number")
    return problems


class GuardedNotifier:
    """Wraps any notifier so that every external message passes check_outgoing."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.blocked: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:      # messages, list(), ... of the wrapped notifier
        return getattr(self.inner, name)

    async def send(self, recipient: str, kind: str, text: str, claim_id: str, source: str) -> None:
        problems = check_outgoing(recipient, text)
        if not problems:
            await self.inner.send(recipient, kind, text, claim_id, source)
            return
        self.blocked.append({"claim_id": claim_id, "to": recipient, "kind": kind, "problems": problems})
        await self.inner.send(recipient, kind, f"Claim {claim_id}: a member of our team will contact you shortly.",
                              claim_id, "guardrail")
        await self.inner.send("claims_operations", "guardrail_blocked",
                              f"Blocked {kind} to {recipient} ({'; '.join(problems)}). Original:\n{text}",
                              claim_id, "guardrail")
