"""Defaults shared by the agents, the MCP servers and the demo, so a fresh clone runs with no settings.

Each value can still be set in the environment; these are only what is used when it is not:

  CLAIM_CMEV_ROOT               the CLAIM-CMEV checkout: the folder above claim_buddy when claim_buddy
                                sits inside one (the claim-buddy branch), else ~/CLAIM-CMEV
  CLAIM_BUDDY_PHOTO_ROOT        CarDD test2017 inside that checkout if present, else claim_buddy/data/photos
  CLAIM_BUDDY_POLICY_RETRIEVER  "chroma" when Ollama answers, else "lookup" (sections fetched by number)
  CLAIM_BUDDY_LLM               "ollama" when Ollama answers, else "none" (templates only)
"""

from __future__ import annotations

import logging
import os
import urllib.request
from functools import cache
from pathlib import Path

BUDDY_ROOT = Path(__file__).resolve().parent
CARDD_TEST = Path("data/raw/CarDD_release/CarDD_COCO/test2017")
log = logging.getLogger("claim_buddy")


def _path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path


def cmev_root() -> Path:
    if value := os.getenv("CLAIM_CMEV_ROOT"):
        return _path(value, BUDDY_ROOT)
    if (BUDDY_ROOT.parent / "src" / "claim_cmev").is_dir():
        return BUDDY_ROOT.parent
    return Path.home() / "CLAIM-CMEV"


def photo_root() -> Path:
    if value := os.getenv("CLAIM_BUDDY_PHOTO_ROOT"):
        return _path(value, BUDDY_ROOT)
    cardd = cmev_root() / CARDD_TEST
    return cardd if cardd.is_dir() else BUDDY_ROOT / "data" / "photos"


@cache
def ollama_running() -> bool:
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    host = host if "://" in host else f"http://{host}"
    try:
        with urllib.request.urlopen(f"{host.rstrip('/')}/api/tags", timeout=1.5) as response:
            return response.status == 200
    except OSError:
        return False


def _ollama_or(name: str, with_ollama: str, without: str) -> str:
    if value := os.getenv(name):
        return value
    if ollama_running():
        return with_ollama
    log.warning("Ollama is not running: %s=%s", name, without)
    return without


def retriever_mode() -> str:
    return _ollama_or("CLAIM_BUDDY_POLICY_RETRIEVER", "chroma", "lookup")


def llm_mode() -> str:
    return _ollama_or("CLAIM_BUDDY_LLM", "ollama", "none")
