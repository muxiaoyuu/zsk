# Prepares evidence for the model and verifies extractive claims against original chunks.

from dataclasses import dataclass
from typing import TypedDict

from .acl import Evidence
from .model_runtime import Claim
from .reranking import truncate_utf8


class CitationRef(TypedDict):
    chunk_id: str
    quote: str
    line_start: int
    line_end: int


@dataclass(frozen=True, slots=True)
class Passage:
    evidence_id: str
    filename: str
    text: str


def pack_evidence(
    ids: list[str], evidence: dict[str, Evidence], limit: int, byte_budget: int,
) -> list[Passage]:
    """Fit authorized source excerpts into the model context budget in rank order."""
    passages: list[Passage] = []
    for key in ids[:limit]:
        if key not in evidence:
            continue
        source = evidence[key]
        title = truncate_utf8(source.filename, 100)
        remaining = byte_budget - len(title.encode("utf-8")) - 80
        if remaining <= 0:
            break
        text = truncate_utf8(source.chunk.text, remaining)
        if text.strip():
            passages.append(Passage(key, title, text))
        byte_budget = remaining - len(text.encode("utf-8"))
    return passages


def verify_claims(
    claims: list[Claim], passages: list[Passage], evidence: dict[str, Evidence],
) -> list[CitationRef]:
    """Accept only unique, verbatim passages traced to a visible chunk and source lines."""
    packed = {passage.evidence_id: passage.text for passage in passages}
    validated: list[CitationRef] = []
    seen: set[str] = set()
    for claim in claims:
        key, quote = claim.evidence_id, claim.short_quote.strip()
        if not quote or quote in seen or key not in packed or key not in evidence:
            continue
        offset = packed[key].find(quote)
        if offset < 0 or packed[key].find(quote, offset + 1) >= 0:
            continue
        chunk = evidence[key].chunk
        if chunk.text.find(quote, offset + 1) >= 0:
            continue
        line = chunk.line_start + chunk.text.count("\n", 0, offset)
        validated.append({
            "chunk_id": key, "quote": quote, "line_start": line, "line_end": line + quote.count("\n"),
        })
        seen.add(quote)
    return validated
