# Shares legacy, token and local semantic chunk planning across previews and indexing paths.

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from math import sqrt

from .chunk_profile import ChunkParameters
from .chunking import BOUNDARY, TextChunk, split_sections
from .errors import DependencyError
from .model_runtime import ModelRuntime
from .parsing import Section
from .reranking import truncate_utf8
from .settings import Settings
from .source_locations import join_page_lines
from .token_chunking import split_token_sections


@dataclass(frozen=True, slots=True)
class ChunkPlan:
    rows: list[TextChunk]
    warning: str | None = None


def sentence_spans(sections: list[Section], limit: int) -> list[tuple[int, int, str]]:
    """Bound embedding work and keep each sentence's original start for anchoring."""
    sentences = []
    for section_number, section in enumerate(sections):
        start = 0
        for end in [*(match.end() for match in BOUNDARY.finditer(section.text)), len(section.text)]:
            sample = section.text[start:end].strip()
            if sample:
                sentences.append((section_number, start, truncate_utf8(sample, 2048)))
                if len(sentences) > limit:
                    raise DependencyError("chunk_semantic_sample_limit")
            start = end
    return sentences


async def semantic_boundaries(
    sections: list[Section], threshold: float, settings: Settings, models: ModelRuntime,
    heartbeat: Callable[[], Awaitable[None]] | None,
) -> dict[int, list[int]]:
    """Mark boundaries whose neighboring local embeddings exceed the cosine-distance threshold."""
    sentences = await asyncio.to_thread(sentence_spans, sections, settings.max_chunks * 8)
    if len(sentences) < 2:
        return {}
    cut_points: dict[int, list[int]] = {}
    previous_section = -1
    previous_vector: list[float] = []
    previous_norm = 1.0
    for offset in range(0, len(sentences), settings.embed_batch):
        batch = sentences[offset:offset + settings.embed_batch]
        if heartbeat:
            await heartbeat()
        vectors = await models.embed([sample for _, _, sample in batch])
        for (section, start, _), vector in zip(batch, vectors, strict=True):
            norm = sqrt(sum(item * item for item in vector))
            if not norm:
                raise DependencyError("embedding_response_invalid")
            if section == previous_section:
                similarity = sum(left * right for left, right in zip(previous_vector, vector, strict=True))
                if (1 - similarity / (previous_norm * norm)) / 2 >= threshold:
                    cut_points.setdefault(section, []).append(start)
            previous_section, previous_vector, previous_norm = section, vector, norm
    return cut_points


async def build_chunk_plan(
    sections: list[Section], params: ChunkParameters, settings: Settings, models: ModelRuntime,
    *, heartbeat: Callable[[], Awaitable[None]] | None = None, allow_fallback: bool = True,
) -> ChunkPlan:
    """Use one plan for preview and indexing, warning when semantic splitting falls back."""
    if params.tokenizer == "legacy_bytes":
        rows = await asyncio.to_thread(
            split_sections, sections, params.size_tokens, params.overlap_tokens, settings.max_chunks, rule=params.rule,
        )
        return ChunkPlan(rows)
    sections = list(join_page_lines(sections))
    breaks: dict[int, list[int]] = {}
    warning = None
    if params.rule == "semantic":
        try:
            breaks = await semantic_boundaries(sections, params.semantic_threshold, settings, models, heartbeat)
        except DependencyError as exc:
            if not allow_fallback:
                raise
            warning = "chunk_semantic_sample_limit" if exc.code == "chunk_semantic_sample_limit" else "chunk_semantic_unavailable"
    rows = await asyncio.to_thread(split_token_sections, sections, params, settings.max_chunks, breaks)
    return ChunkPlan(rows, warning)
