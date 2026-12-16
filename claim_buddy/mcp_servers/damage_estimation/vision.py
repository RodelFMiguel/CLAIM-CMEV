"""Run CLAIM-CMEV's M1 part and M2 damage models on photos held in memory.

Calls CLAIM-CMEV's adapter entry points directly, not its Kafka workers, so no database,
broker or object store is needed. Nothing is written to disk. The models load once and
inference is serialised with a lock, because one process serves concurrent MCP calls.
"""

from __future__ import annotations

import hashlib
import io
import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

from claim_cmev.orchestration.plan import real_stage_versions
from claim_cmev.vision.damage.adapter import (
    DamageInputError, DamageSegmenter, DamageSegmentRequest, load_damage_segmenter, run_damage_segmentation,
)
from claim_cmev.vision.parts.adapter import (
    PartsSegmenter, PartsSegmentRequest, PhotoFileInput, load_parts_segmenter, run_parts_segmentation,
)

from .pricing import PartObservation, UnassignedDamage

log = logging.getLogger(__name__)

PROVENANCE = {"source_kind": "synthetic", "runtime_profile": "lean", "producer_service": "claim-buddy-damage-mcp"}
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def internal_claim_id(claim_id: str) -> str:
    """A stable ULID-shaped id for CLAIM-CMEV, which only accepts ULIDs as claim ids."""
    number = int.from_bytes(hashlib.sha256(claim_id.encode()).digest()[:17], "big") >> 6  # 130 bits
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[number & 31])
        number >>= 5
    return "".join(reversed(chars))


@dataclass(frozen=True)
class Photo:
    photo_id: str
    data: bytes
    media_type: str


@dataclass(frozen=True)
class PhotoAnalysis:
    observations: list[PartObservation]
    unassigned: list[UnassignedDamage]
    errors: list[dict[str, str]]


class DamageVision:
    """Loaded M1 and M2 models plus the stage versions they are recorded under."""

    def __init__(self) -> None:
        self.parts: PartsSegmenter = load_parts_segmenter()
        self.damage: DamageSegmenter = load_damage_segmenter()
        self.parts_versions = real_stage_versions("parts")
        self.damage_versions = real_stage_versions("damage")
        self._lock = threading.Lock()
        log.info("Damage vision ready on %s", self.parts.device)

    @property
    def versions(self) -> dict[str, str]:
        return {"parts_model": self.parts_versions["parts_model"],
                "damage_model": self.damage_versions["damage_model"],
                "assignment_config": self.damage_versions["assignment_config"],
                "damage_taxonomy": self.damage_versions["taxonomy"]}

    def analyse(self, claim_id: str, photos: Sequence[Photo]) -> PhotoAnalysis:
        with self._lock:
            return self._analyse(claim_id, photos)

    def _analyse(self, claim_id: str, photos: Sequence[Photo]) -> PhotoAnalysis:
        cid = internal_claim_id(claim_id)
        job_key = f"claim-buddy:{claim_id}"
        inputs = tuple(PhotoFileInput(file_id=p.photo_id, media_type=p.media_type,
                                      sha256=hashlib.sha256(p.data).hexdigest(), data=p.data) for p in photos)
        parts_result = run_parts_segmentation(
            PartsSegmentRequest(claim_id=cid, input_revision=1, job_key=job_key, photos=inputs,
                                versions=self.parts_versions, provenance=PROVENANCE),
            self.parts)

        by_id = {p.photo_id: p for p in photos}
        observations: list[PartObservation] = []
        unassigned: list[UnassignedDamage] = []
        errors: list[dict[str, str]] = []
        for outcome in parts_result.photo_outcomes:
            if outcome.status != "succeeded":
                reason = outcome.reasons[0].code if outcome.reasons else "parts_segmentation_failed"
                errors.append({"photo_id": outcome.photo_id, "reason": reason})
                continue
            accepted = [p for p in outcome.predictions if p.accepted]
            mask_artifact = next(a for a in outcome.artifacts if a.key.endswith("/mask.png"))
            photo = by_id[outcome.photo_id]
            try:
                damage_result = run_damage_segmentation(
                    DamageSegmentRequest(
                        claim_id=cid, input_revision=1, job_key=job_key, photo_id=outcome.photo_id,
                        photo=photo.data, photo_sha256=hashlib.sha256(photo.data).hexdigest(),
                        part_mask=mask_artifact.data, part_mask_ref=outcome.mask_ref, transform=outcome.transform,
                        accepted_parts=tuple(p.part_code for p in accepted), versions=self.damage_versions,
                        provenance=PROVENANCE),
                    self.damage)
            except DamageInputError as exc:
                errors.append({"photo_id": outcome.photo_id, "reason": exc.args[0] if exc.args else "damage_failed"})
                continue

            part_mask = np.array(Image.open(io.BytesIO(mask_artifact.data)))
            components = damage_result.assignment.component_labels
            id_of = {code: class_id for class_id, code in self.parts.id_to_part_code.items()}
            for pred in accepted:
                on_part = part_mask == id_of[pred.part_code]
                pixels: dict[str, int] = {}
                confidence: dict[str, float] = {}
                for ob in damage_result.observations:
                    if ob.part_code != pred.part_code:
                        continue
                    region = components == ob.damage_mask_ref.component_index
                    count = int(np.count_nonzero(region & on_part))
                    pixels[ob.damage_code] = pixels.get(ob.damage_code, 0) + count
                    confidence[ob.damage_code] = max(confidence.get(ob.damage_code, 0.0), ob.damage_confidence)
                observations.append(PartObservation(
                    photo_id=outcome.photo_id, part_code=pred.part_code, part_pixels=int(np.count_nonzero(on_part)),
                    part_confidence=pred.mean_confidence, damage_pixels=pixels, damage_confidence=confidence))
            for ob in damage_result.observations:
                if ob.assignment_status != "assigned":
                    unassigned.append(UnassignedDamage(
                        photo_id=outcome.photo_id, damage_code=ob.damage_code, confidence=ob.damage_confidence,
                        area_pixels=ob.area_pixels, reason=ob.part_reason or "unresolved"))
        return PhotoAnalysis(observations, unassigned, errors)

