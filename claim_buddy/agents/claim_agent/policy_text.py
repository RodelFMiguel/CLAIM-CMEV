"""The prose Claims Handler Policy, split into numbered sections and retrieved for citation.

A routing decision is only acted on when the policy sections that govern it are retrieved
(section 6.3: otherwise the claim goes to a human handler). Two retrievers share one interface:

  ChromaPolicyRetriever   the course pattern (m2, m9): ChromaDB + Ollama nomic-embed-text.
                          A section counts as retrieved only if a similarity search for it
                          returns it in the top k.
  SectionLookup           direct lookup by section number, for development and tests when
                          Ollama is not running. Choose it explicitly; it is never a silent fallback.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

HEADING = re.compile(r"^## (\d+)\. (.+)$")
PARAGRAPH = re.compile(r"^(\d+\.\d+) (?:\*\*(.+?)\*\*)?")
VERSION = re.compile(r"Version (\S+)")


@dataclass(frozen=True)
class Section:
    section_id: str
    title: str
    text: str
    policy_version: str

    def citation(self, excerpt_chars: int = 400) -> dict[str, str]:
        text = " ".join(self.text.split())
        return {"section": self.section_id, "title": self.title, "policy_version": self.policy_version,
                "excerpt": text if len(text) <= excerpt_chars else text[:excerpt_chars].rsplit(" ", 1)[0] + " …"}


def load_sections(path: Path) -> list[Section]:
    """One section per numbered paragraph (for example 6.1), titled by its heading."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    version = next((m.group(1) for line in lines[:5] if (m := VERSION.search(line))), "unknown")
    sections: list[Section] = []
    heading = ""
    current: tuple[str, str, list[str]] | None = None

    def close() -> None:
        if current:
            sections.append(Section(current[0], current[1], "\n".join(current[2]).strip(), version))

    for line in lines:
        if m := HEADING.match(line):
            close()
            current, heading = None, m.group(2)
            continue
        if m := PARAGRAPH.match(line):
            close()
            title = (m.group(2) or heading).rstrip(".")
            current = (m.group(1), f"{heading}: {title}" if m.group(2) else heading, [line])
            continue
        if current is not None:
            current[2].append(line)
    close()
    return sections


class PolicyRetriever(Protocol):
    mode: str

    def find(self, section_id: str, query: str) -> Section | None: ...

    def search(self, query: str, k: int = 4) -> list[Section]: ...


TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
STOP = frozenset("a an and are as at be by for from has have if in is it its of on or that the this to was were "
                 "which with any all not no".split())


def tokens(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in STOP]


class HashingEmbeddings:
    """Offline embeddings for Chroma: words and word pairs hashed into a fixed vector, L2-normalised.

    Lexical, not semantic, but deterministic and dependency-free, so the vector-search path of RAG can
    run where Ollama is not installed (tests, CI). Choose it with CLAIM_BUDDY_EMBEDDINGS=hashing;
    the course setting, nomic-embed-text through Ollama, is the default.
    """

    def __init__(self, dimensions: int = 1024) -> None:
        self.dimensions = dimensions

    def _embed(self, text: str) -> list[float]:
        words = tokens(text)
        vector = [0.0] * self.dimensions
        for feature in words + [f"{a} {b}" for a, b in zip(words, words[1:])]:
            digest = hashlib.md5(feature.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % self.dimensions] += -1.0 if digest[4] & 1 else 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def make_embeddings(kind: str | None = None):
    kind = kind or os.getenv("CLAIM_BUDDY_EMBEDDINGS", "ollama")
    if kind == "hashing":
        return HashingEmbeddings()
    if kind == "ollama":
        from langchain_ollama import OllamaEmbeddings
        return OllamaEmbeddings(model=os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text"),
                                base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
    raise ValueError("CLAIM_BUDDY_EMBEDDINGS must be 'ollama' or 'hashing'")


class SectionLookup:
    mode = "lookup"

    def __init__(self, sections: list[Section]) -> None:
        self._by_id = {s.section_id: s for s in sections}

    def find(self, section_id: str, query: str) -> Section | None:
        return self._by_id.get(section_id)

    def search(self, query: str, k: int = 4) -> list[Section]:
        """Keyword overlap, for development without embeddings. Not semantic."""
        wanted = set(tokens(query))
        scored = [(len(wanted & set(tokens(f"{s.title} {s.text}"))), s) for s in self._by_id.values()]
        return [s for score, s in sorted(scored, key=lambda x: -x[0]) if score > 0][:k]


class ChromaPolicyRetriever:
    """Course RAG: the policy's sections embedded with Ollama into a local Chroma collection."""

    mode = "chroma"

    def __init__(self, sections: list[Section], persist_directory: Path, k: int = 4,
                 collection: str = "claims_handler_policy", embeddings=None) -> None:
        from langchain_chroma import Chroma
        from langchain_core.documents import Document

        self._by_id = {s.section_id: s for s in sections}
        version = sections[0].policy_version if sections else "unknown"
        self._store = Chroma(
            collection_name=f"{collection}_{version.replace('.', '_')}",
            embedding_function=embeddings or make_embeddings(),
            persist_directory=str(persist_directory))
        ids = [f"{collection}-{s.policy_version}-{s.section_id}" for s in sections]
        existing = set(self._store.get(ids=ids).get("ids", []))
        missing = [(s, i) for s, i in zip(sections, ids) if i not in existing]
        if missing:
            self._store.add_documents(
                [Document(page_content=f"{s.section_id} {s.title}\n{s.text}",
                          metadata={"section": s.section_id, "title": s.title, "policy_version": s.policy_version})
                 for s, _ in missing], ids=[i for _, i in missing])
        self._k = k

    def find(self, section_id: str, query: str) -> Section | None:
        for doc in self._store.similarity_search(query, k=self._k):
            if doc.metadata.get("section") == section_id:
                return self._by_id.get(section_id)
        return None

    def search(self, query: str, k: int = 4) -> list[Section]:
        """Vector similarity search: the sections whose embeddings are closest to the query."""
        found = [self._by_id.get(doc.metadata.get("section")) for doc in self._store.similarity_search(query, k=k)]
        return [s for s in found if s is not None]


def make_retriever(policy_md: Path, mode: str, persist_directory: Path,
                   collection: str = "claims_handler_policy", embeddings=None) -> PolicyRetriever:
    sections = load_sections(policy_md)
    if mode == "lookup":
        return SectionLookup(sections)
    if mode == "chroma":
        return ChromaPolicyRetriever(sections, persist_directory, collection=collection, embeddings=embeddings)
    raise ValueError("CLAIM_BUDDY_POLICY_RETRIEVER must be 'chroma' or 'lookup'")
