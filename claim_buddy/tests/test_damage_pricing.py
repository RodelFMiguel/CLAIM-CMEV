"""Rules that turn measured damage into priced lines. No models are loaded."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

pytest.importorskip("claim_cmev", reason="runs in the damage server environment (.venv-damage)")
from claim_cmev.costs.reference.lookup import active_table_version, load_table

from mcp_servers.damage_estimation.pricing import (
    PartObservation, PolicyError, UnassignedDamage, aggregate, build_estimate, hidden_damage_risk, load_policy,
    operations_for,
)

ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "artifacts" / "cost_tables"
POLICY_FILE = ROOT / "policies" / "claims_handler_policy.yaml"
VERSIONS = {"parts_model": "test", "damage_model": "test"}


@pytest.fixture(scope="module")
def policy():
    return load_policy(POLICY_FILE)


@pytest.fixture(scope="module")
def table():
    return load_table(TABLES, active_table_version(TABLES))


def obs(part, damage, part_px=10_000, photo="p01", conf=0.9):
    return PartObservation(photo_id=photo, part_code=part, part_pixels=part_px, part_confidence=0.9,
                           damage_pixels=damage, damage_confidence={k: conf for k in damage})


def finding(policy, part, damage, part_px=10_000):
    return aggregate([obs(part, damage, part_px)], policy)[part]


@pytest.mark.parametrize("part, damage, expected", [
    ("front-bumper", {"dent": 500}, ["repair", "paint"]),
    ("front-bumper", {"crack": 500}, ["replace", "paint"]),
    ("front-bumper", {"dent": 500, "crack": 100}, ["replace", "paint"]),   # replace supersedes repair
    ("headlight", {"lamp-broken": 500}, ["replace"]),
    ("headlight", {"scratch": 500}, []),                                    # headlights are not painted
    ("front-wheel", {"tire-flat": 500}, []),
    ("windshield", {"glass-shatter": 500}, ["replace"]),
])
def test_operations_follow_policy(policy, part, damage, expected):
    assert operations_for(finding(policy, part, damage), policy) == expected


def test_hidden_damage_threshold_is_30_percent(policy):
    assert policy.hidden_threshold_share == 0.30
    assert hidden_damage_risk(finding(policy, "fender", {"dent": 3_000}), policy)          # 30%
    assert hidden_damage_risk(finding(policy, "fender", {"dent": 2_999}), policy) is None  # just under
    assert hidden_damage_risk(finding(policy, "fender", {"scratch": 9_000}), policy) is None  # scratches don't count
    assert hidden_damage_risk(finding(policy, "hood", {"dent": 9_000}), policy) is None    # hood not listed
    assert hidden_damage_risk(finding(policy, "front-bumper", {"crack": 10}), policy)     # any bumper crack


def test_share_is_the_largest_single_photo(policy):
    f = aggregate([obs("fender", {"dent": 1_000}, photo="p01"), obs("fender", {"dent": 4_000}, photo="p02")],
                  policy)["fender"]
    assert f.photo_ids == ["p01", "p02"]
    assert f.max_hidden_type_share == pytest.approx(0.40)


def test_complete_estimate_sums_ranges_and_offers_middle(policy, table):
    result = build_estimate(claim_id="CB-T1", vehicle_class="suv_crossover",
                            observations=[obs("fender", {"dent": 1_000})], unassigned=[], photo_ids=["p01"],
                            photo_errors=[], table=table, policy=policy, model_versions=VERSIONS)
    assert result["status"] == "complete"
    assert [(l["operation"], l["support_status"]) for l in result["lines"]] == [
        ("repair", "supported"), ("paint", "supported")]
    low = sum(Decimal(l["range"][0]) for l in result["lines"])
    high = sum(Decimal(l["range"][1]) for l in result["lines"])
    est = result["estimate"]
    assert est["offer_basis"] == "middle"
    assert Decimal(est["before_gst"]["low"]) == low and Decimal(est["before_gst"]["high"]) == high
    assert Decimal(est["before_gst"]["middle"]) == ((low + high) / 2).quantize(Decimal("0.01"), ROUND_HALF_UP)
    assert Decimal(est["with_gst"]["middle"]) == ((low + high) / 2 * Decimal("1.09")).quantize(Decimal("0.01"), ROUND_HALF_UP)
    assert result["synthetic_prices"] is True
    assert result["versions"]["cost_table"] == table.table_version


def test_withheld_range_makes_estimate_incomplete(policy, table):
    # front-bumper repair for a sedan is withheld in the synthetic table (insufficient support)
    result = build_estimate(claim_id="CB-T2", vehicle_class="sedan_standard",
                            observations=[obs("front-bumper", {"dent": 1_000})], unassigned=[], photo_ids=["p01"],
                            photo_errors=[], table=table, policy=policy, model_versions=VERSIONS)
    assert result["status"] == "incomplete"
    assert "unpriced_lines" in result["status_reasons"]
    assert result["estimate"] is None
    assert {"part": "front-bumper", "operation": "repair", "reason": "insufficient_support"} in result["unpriced"]


def test_part_without_priced_operation_is_unpriced(policy, table):
    result = build_estimate(claim_id="CB-T3", vehicle_class="suv_crossover",
                            observations=[obs("front-wheel", {"tire-flat": 1_000})], unassigned=[],
                            photo_ids=["p01"], photo_errors=[], table=table, policy=policy, model_versions=VERSIONS)
    assert result["status"] == "incomplete"
    assert result["unpriced"] == [{"part": "front-wheel", "operation": None, "reason": "no_priced_operation"}]


def test_confident_unplaced_damage_blocks_completion(policy, table):
    base = dict(claim_id="CB-T4", vehicle_class="suv_crossover", observations=[obs("fender", {"dent": 1_000})],
                photo_ids=["p01"], photo_errors=[], table=table, policy=policy, model_versions=VERSIONS)
    weak = build_estimate(unassigned=[UnassignedDamage("p01", "crack", 0.5, 400, "mostly_background")], **base)
    strong = build_estimate(unassigned=[UnassignedDamage("p01", "crack", 0.8, 400, "mostly_background")], **base)
    assert weak["status"] == "complete"
    assert strong["status"] == "incomplete" and "damage_not_placed_on_a_part" in strong["status_reasons"]


def test_no_damage_is_not_reported_as_complete(policy, table):
    result = build_estimate(claim_id="CB-T5", vehicle_class="suv_crossover", observations=[obs("hood", {})],
                            unassigned=[], photo_ids=["p01"], photo_errors=[], table=table, policy=policy,
                            model_versions=VERSIONS)
    assert result["status"] == "no_damage_detected"
    assert result["estimate"] is None


def test_all_photos_failing_is_failed(policy, table):
    result = build_estimate(claim_id="CB-T6", vehicle_class="suv_crossover", observations=[], unassigned=[],
                            photo_ids=["p01"], photo_errors=[{"photo_id": "p01", "reason": "corrupt_photo"}],
                            table=table, policy=policy, model_versions=VERSIONS)
    assert result["status"] == "failed"


def test_unknown_vehicle_class_is_refused(policy, table):
    with pytest.raises(ValueError):
        build_estimate(claim_id="CB-T7", vehicle_class="limousine", observations=[], unassigned=[], photo_ids=[],
                       photo_errors=[], table=table, policy=policy, model_versions=VERSIONS)


def test_policy_must_map_every_damage_type(tmp_path):
    text = POLICY_FILE.read_text().replace("    tire-flat: []\n", "")
    bad = tmp_path / "policy.yaml"
    bad.write_text(text)
    with pytest.raises(PolicyError, match="tire-flat"):
        load_policy(bad)
