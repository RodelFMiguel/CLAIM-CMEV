"""Damage estimation MCP server for Claim Buddy.

Exposes two read-only tools over Streamable HTTP, as in the course's FastMCP examples:

  estimate_damage(claim_id, vehicle_class, photo_paths)
      Runs CLAIM-CMEV's part and damage models on the claim photos, maps damage to repair
      operations by the Claims Handler Policy, prices each line from the pinned M7 cost
      table, and flags hidden damage risk. Returns facts and flags; the Claim Agent routes.
  describe_estimator()
      Model, cost-table and policy versions, and the rules in force.

Run from the claim_buddy directory, in the server's own environment:

    .venv-damage/bin/python -m mcp_servers.damage_estimation.server

Settings (environment variables, all optional):
  CLAIM_BUDDY_PHOTO_ROOT      photos must be inside this folder (default data/photos)
  CLAIM_BUDDY_COST_TABLES     M7 table registry (default artifacts/cost_tables)
  CLAIM_BUDDY_CLAIMS_POLICY   policy rules (default policies/claims_handler_policy.yaml)
  CMEV_MODEL_REGISTRY_PATH    CLAIM-CMEV model registry (default ~/CLAIM-CMEV/artifacts/models)
  DAMAGE_MCP_HOST / DAMAGE_MCP_PORT   bind address (default 127.0.0.1:8201)
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from claim_cmev.costs.reference.lookup import PinnedCostTable, active_table_version, load_table
from claim_cmev.costs.reference.vocabulary import VEHICLE_CLASSES

from .pricing import EstimationPolicy, build_estimate, load_policy

log = logging.getLogger("claim_buddy.damage_mcp")

BUDDY_ROOT = Path(__file__).resolve().parents[2]
MAX_PHOTOS = 20
MAX_PHOTO_BYTES = 25 * 1024 * 1024
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
CLAIM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


def _setting(name: str, default: Path) -> Path:
    value = os.getenv(name)
    path = Path(value).expanduser() if value else default
    return path if path.is_absolute() else BUDDY_ROOT / path


class Estimator:
    """Loads the cost table and policy at start, and the models on first use."""

    def __init__(self) -> None:
        self.photo_root = _setting("CLAIM_BUDDY_PHOTO_ROOT", BUDDY_ROOT / "data" / "photos").resolve()
        tables = _setting("CLAIM_BUDDY_COST_TABLES", BUDDY_ROOT / "artifacts" / "cost_tables")
        version = active_table_version(tables)
        if not version:
            raise RuntimeError(f"no active cost table in {tables}; build one first (see README.md)")
        self.table: PinnedCostTable = load_table(tables, version)
        self.policy: EstimationPolicy = load_policy(
            _setting("CLAIM_BUDDY_CLAIMS_POLICY", BUDDY_ROOT / "policies" / "claims_handler_policy.yaml"))
        self._vision_lock = threading.Lock()
        self._vision = None

    @property
    def vision(self):
        """The loaded models. Imported and loaded on first use, so describe_estimator answers before torch loads."""
        if self._vision is None:
            with self._vision_lock:
                if self._vision is None:
                    from .vision import DamageVision
                    self._vision = DamageVision()
        return self._vision

    def resolve_photos(self, photo_paths: list[str]):
        from .vision import Photo
        if not 1 <= len(photo_paths) <= MAX_PHOTOS:
            raise ToolError(f"send between 1 and {MAX_PHOTOS} photos")
        photos, seen = [], set()
        for index, raw in enumerate(photo_paths, start=1):
            candidate = Path(raw)
            path = (candidate if candidate.is_absolute() else self.photo_root / candidate).resolve()
            if not path.is_relative_to(self.photo_root):
                raise ToolError(f"photo {raw!r} is outside the photo folder")
            if path in seen:
                raise ToolError(f"photo {raw!r} is listed twice")
            seen.add(path)
            media_type = MEDIA_TYPES.get(path.suffix.lower())
            if media_type is None:
                raise ToolError(f"photo {raw!r} must be JPEG or PNG")
            if not path.is_file():
                raise ToolError(f"photo {raw!r} does not exist")
            if path.stat().st_size > MAX_PHOTO_BYTES:
                raise ToolError(f"photo {raw!r} is larger than 25 MB")
            stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", path.stem).strip("-.") or "photo"
            photos.append(Photo(photo_id=f"p{index:02d}-{stem}"[:100], data=path.read_bytes(), media_type=media_type))
        return photos

    def estimate(self, claim_id: str, vehicle_class: str, photo_paths: list[str]) -> dict:
        if not CLAIM_ID.fullmatch(claim_id or ""):
            raise ToolError("claim_id must be 1-64 letters, digits, '-', '_', '.' or ':'")
        if vehicle_class not in VEHICLE_CLASSES:
            raise ToolError(f"vehicle_class must be one of {sorted(VEHICLE_CLASSES)}")
        photos = self.resolve_photos(photo_paths)
        analysis = self.vision.analyse(claim_id, photos)
        return build_estimate(
            claim_id=claim_id, vehicle_class=vehicle_class, observations=analysis.observations,
            unassigned=analysis.unassigned, photo_ids=[p.photo_id for p in photos], photo_errors=analysis.errors,
            table=self.table, policy=self.policy, model_versions=self.vision.versions)

    def describe(self) -> dict:
        loaded = self._vision is not None
        return {
            "service": "claim-buddy damage estimation",
            "models_loaded": loaded,
            "model_versions": self.vision.versions if loaded else "loaded on first estimate",
            "cost_table": {"version": self.table.table_version, "cost_basis": self.table.cost_basis,
                           "currency": self.table.currency, "synthetic": True},
            "vehicle_classes": sorted(VEHICLE_CLASSES),
            "policy": self.policy.summary(),
            "limits": {"max_photos": MAX_PHOTOS, "max_photo_bytes": MAX_PHOTO_BYTES,
                       "photo_types": sorted(set(MEDIA_TYPES.values()))},
        }


estimator = Estimator()
mcp = FastMCP("Claim Buddy damage estimation")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


@mcp.tool(annotations=READ_ONLY)
def estimate_damage(claim_id: str, vehicle_class: str, photo_paths: list[str]) -> str:
    """Estimate the repair cost of a motor claim from its damage photos.

    Args:
        claim_id: The Claim Buddy claim id, for example "CB-0001".
        vehicle_class: One of hatchback_small, sedan_standard, suv_crossover, van_commercial,
            taken from the policy record.
        photo_paths: 1 to 20 JPEG or PNG photos, as paths relative to the photo folder.

    Returns:
        JSON with: status (complete, incomplete, no_damage_detected or failed) and its
        reasons; the damaged parts with damage types and the share of each part damaged;
        priced lines (part, operation, SGD range); estimate totals (low, middle, high,
        before and with GST) only when every line is priced; unpriced lines; hidden damage
        risk flags; damage not placed on a part; versions; synthetic-price caveats. It
        never decides whether the claim is paid or how it is routed.
    """
    try:
        result = estimator.estimate(claim_id, vehicle_class, photo_paths)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - a model failure is reported, never hidden
        log.exception("estimate failed for %s", claim_id)
        raise ToolError(f"estimation failed: {type(exc).__name__}: {exc}") from exc
    return json.dumps(result, ensure_ascii=False)


@mcp.tool(annotations=READ_ONLY)
def describe_estimator() -> str:
    """Return the model, cost-table and policy versions and the estimation rules in force, as JSON."""
    return json.dumps(estimator.describe(), ensure_ascii=False)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log.info("Loading models before accepting requests...")
    _ = estimator.vision
    host = os.getenv("DAMAGE_MCP_HOST", "127.0.0.1")
    port = int(os.getenv("DAMAGE_MCP_PORT", "8201"))
    log.info("Cost table %s, policy %s; photo folder %s", estimator.table.table_version,
             estimator.policy.policy_version, estimator.photo_root)
    mcp.run(transport="http", host=host, port=port)


if __name__ == "__main__":
    main()
