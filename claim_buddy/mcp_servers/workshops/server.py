"""Workshop network MCP server: the approved panel and the repair tenders sent to it.

    .venv/bin/python -m mcp_servers.workshops.server        # http://127.0.0.1:8203/mcp

Settings: CLAIM_BUDDY_WORKSHOP_DB (default data/workshops.db), WORKSHOP_MCP_HOST / _PORT.
Workshops answer tenders through the demo desk (ui/), which resumes the Claim Agent.
"""

from __future__ import annotations

import json
import os


from fastmcp import FastMCP

from ..common import cache, APPEND, READ_ONLY, answer, db_path
from .store import WorkshopStore


@cache
def store() -> WorkshopStore:
    return WorkshopStore(db_path("CLAIM_BUDDY_WORKSHOP_DB", "workshops.db"))

mcp = FastMCP("Claim Buddy workshop network")


@mcp.tool(annotations=READ_ONLY)
def list_panel(vehicle_class: str) -> str:
    """Active panel workshops that repair this vehicle class, in tender order."""
    return answer(lambda: store().list_panel(vehicle_class))


@mcp.tool(annotations=READ_ONLY)
def list_workshops() -> str:
    """Every workshop in the network, including suspended ones, with its panel status."""
    return answer(lambda: store().list_workshops())


@mcp.tool(annotations=READ_ONLY)
def get_workshop(workshop_id: str) -> str:
    """One workshop: name, area, vehicle classes, GST registration and panel status."""
    return answer(lambda: store().get_workshop(workshop_id))


@mcp.tool(annotations=APPEND)
def send_tender(claim_id: str, workshop_id: str, round: int, job_json: str) -> str:  # noqa: A002
    """Send a repair tender (photos, approved lines and job value as JSON) to a panel workshop.
    Sending the same claim, workshop and round again returns the first tender."""
    return answer(lambda: store().send_tender(claim_id, workshop_id, round, json.loads(job_json)))


@mcp.tool(annotations=READ_ONLY)
def list_tenders(claim_id: str = "", workshop_id: str = "") -> str:
    """Tenders for a claim, or the tenders a workshop has received."""
    return answer(lambda: store().list_tenders(claim_id or None, workshop_id or None))


if __name__ == "__main__":
    mcp.run(transport="http", host=os.getenv("WORKSHOP_MCP_HOST", "127.0.0.1"),
            port=int(os.getenv("WORKSHOP_MCP_PORT", "8203")))
