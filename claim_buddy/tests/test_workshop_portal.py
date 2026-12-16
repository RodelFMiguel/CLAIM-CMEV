"""The fictitious workshop portal: each workshop sees its own tendered jobs and can only answer open ones."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("langgraph", reason="the desk runs in the course environment (.venv)")

from starlette.testclient import TestClient

from claim_fakes import FakeDamage, make_estimate, make_photos, make_services, report
from ui.desk import Desk, create_app
from ui.workshop_portal import job_status


@pytest.fixture
def portal(tmp_path):
    services = make_services(tmp_path, FakeDamage(make_estimate()))
    photos = make_photos(tmp_path / "photos")
    app = create_app(services)
    desk: Desk = next(r.endpoint.__self__ for r in app.routes if getattr(r, "path", "") == "/")
    claim_id = "CB-0001"
    desk.claims[claim_id] = {"policy": "POL-1001", "created": "09:00:00", "status": "assessing"}
    state = asyncio.run(desk.graph.ainvoke({"report": report(photos)}, desk.config(claim_id)))
    desk.claims[claim_id]["status"] = state["status"]
    return TestClient(app), desk, claim_id


def snapshot(desk, claim_id):
    return asyncio.run(desk.snapshot(claim_id))


def test_workshop_sees_only_its_own_jobs_without_owner_details(portal):
    client, desk, claim_id = portal
    page = client.get("/workshop/WS-01").text
    assert claim_id in page and "Awaiting your answer" in page and "Accept job" in page
    assert "Lim Mei Ling" not in page and "SKP 3168 L" not in page      # owner details only once booked
    assert claim_id not in client.get("/workshop/WS-07").text            # not tendered in round 1
    assert "1 new" in client.get("/workshop").text


def test_accept_and_decline_from_the_portal_drive_the_claim_agent(portal):
    client, desk, claim_id = portal
    for wid, decision in [("WS-01", "accept"), ("WS-02", "decline"), ("WS-03", "decline"),
                          ("WS-04", "decline"), ("WS-05", "decline")]:
        assert client.post(f"/workshop/{wid}/jobs/{claim_id}", data={"decision": decision}).status_code == 200
    state, waiting = snapshot(desk, claim_id)
    assert state["tender"]["responses"] == {"WS-01": "accept", "WS-02": "decline", "WS-03": "decline",
                                            "WS-04": "decline", "WS-05": "decline"}
    assert job_status("WS-01", state, waiting) == "accepted"
    from agents import conversation_log as log
    answers = [e for e in log.entries(claim_id) if e["channel"] == "portal"]
    assert [e["sender"] for e in answers][:2] == ["Workshop WS-01 (portal)", "Workshop WS-02 (portal)"]
    assert not any(e["sender"].startswith("Workshop") for e in log.entries(claim_id) if e["channel"] != "portal")
    assert "You declined" in client.get("/workshop/WS-02").text

    # A second answer is refused: the job is no longer open for that workshop.
    page = client.post(f"/workshop/WS-02/jobs/{claim_id}", data={"decision": "accept"}).text
    assert "no longer open" in page
    assert snapshot(desk, claim_id)[0]["tender"]["responses"]["WS-02"] == "decline"

    # The policyholder accepts and chooses WS-01: WS-01 now sees the booking with the owner's details.
    asyncio.run(desk.graph.ainvoke(_resume({"type": "ph_response", "decision": "accept"}), desk.config(claim_id)))
    asyncio.run(desk.graph.ainvoke(_resume({"type": "ph_choice", "workshop_id": "WS-01"}), desk.config(claim_id)))
    page = client.get("/workshop/WS-01").text
    assert "Booked with you" in page and "Lim Mei Ling" in page and "SGD 500.00" in page


def test_unknown_decision_and_unknown_claim_are_refused(portal):
    client, desk, claim_id = portal
    assert "no longer open" in client.post(f"/workshop/WS-01/jobs/{claim_id}", data={"decision": "counter"}).text
    assert "no longer open" in client.post("/workshop/WS-01/jobs/CB-9999", data={"decision": "accept"}).text
    assert snapshot(desk, claim_id)[0]["tender"]["responses"] == {}


def test_job_status_after_the_window_and_after_self_repair():
    tender = {"sent": [{"round": 1, "workshop_ids": ["WS-01"]}], "responses": {}, "window_closed": True}
    assert job_status("WS-01", {"tender": tender, "status": "offered"}, {"waiting_for": "replies"}) == "expired"
    open_tender = {**tender, "window_closed": False}
    assert job_status("WS-01", {"tender": open_tender, "status": "self_repair"}, None) == "withdrawn"
    assert job_status("WS-01", None, None) == "unknown"


def _resume(event):
    from langgraph.types import Command
    return Command(resume=event)
