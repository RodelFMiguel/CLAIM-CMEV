"""End-to-end through the MCP layer with the real CLAIM-CMEV models on CarDD test photos.

Loads the SegFormer models (a few seconds on CPU). Skipped when CarDD is not present.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("claim_cmev", reason="runs in the damage server environment (.venv-damage)")

CARDD_TEST = Path.home() / "CLAIM-CMEV/data/raw/CarDD_release/CarDD_COCO/test2017"
pytestmark = pytest.mark.skipif(not (CARDD_TEST / "000023.jpg").exists(), reason="CarDD test photos not present")
os.environ.setdefault("CLAIM_BUDDY_PHOTO_ROOT", str(CARDD_TEST))

from fastmcp import Client  # noqa: E402
from fastmcp.exceptions import ToolError  # noqa: E402

from mcp_servers.damage_estimation.server import mcp  # noqa: E402


def call(tool: str, **arguments):
    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool(tool, arguments)
            return json.loads(result.content[0].text)
    return asyncio.run(run())


def test_tools_are_listed_read_only():
    async def run():
        async with Client(mcp) as client:
            return await client.list_tools()
    tools = {t.name: t for t in asyncio.run(run())}
    assert set(tools) == {"estimate_damage", "describe_estimator"}
    assert all(t.annotations.read_only_hint for t in tools.values())


def test_estimate_on_real_photo_finds_damage_on_parts():
    # CarDD 000023 is labelled dent + scratch.
    result = call("estimate_damage", claim_id="CB-E2E-1", vehicle_class="suv_crossover", photo_paths=["000023.jpg"])
    assert result["status"] in {"complete", "incomplete"}
    damage = {d for p in result["parts"] for d in p["damage"]}
    assert "dent" in damage
    assert result["versions"]["parts_model"].startswith("parts/")
    assert result["synthetic_prices"] is True
    for line in result["lines"]:
        if line["support_status"] == "supported":
            low, high = map(float, line["range"])
            assert 0 <= low <= high


def test_flat_tyre_is_left_for_a_human():
    result = call("estimate_damage", claim_id="CB-E2E-2", vehicle_class="sedan_standard", photo_paths=["000012.jpg"])
    assert result["status"] == "incomplete"
    assert any(u["reason"] == "no_priced_operation" for u in result["unpriced"])


def test_photo_outside_the_folder_is_refused():
    with pytest.raises(ToolError, match="outside the photo folder"):
        call("estimate_damage", claim_id="CB-E2E-3", vehicle_class="sedan_standard",
             photo_paths=["../../../../README.md"])


def test_describe_reports_versions_and_threshold():
    info = call("describe_estimator")
    assert info["policy"]["hidden_damage"]["threshold_share"] == 0.30
    assert info["policy"]["offer_basis"] == "middle"
    assert info["cost_table"]["synthetic"] is True
