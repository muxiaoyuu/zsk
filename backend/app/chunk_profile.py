# Resolves persistent chunk settings shared by preview and the ingestion worker.

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ChunkProfile, ChunkProfileRevision
from .settings import Settings


class ChunkParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size_tokens: int = Field(ge=64, le=2048, strict=True)
    overlap_tokens: int = Field(ge=0, strict=True)
    rule: Literal["recursive", "headings", "paragraphs", "semantic", "heading_paragraph"] = "recursive"
    tokenizer: Literal["legacy_bytes", "cl100k_base_v1"] = "legacy_bytes"
    semantic_threshold: float = Field(default=0.25, ge=0, le=1)

    @model_validator(mode="after")
    def check_overlap(self) -> Self:
        """Ensure the splitter can advance at every cut."""
        if self.overlap_tokens >= self.size_tokens:
            raise ValueError("overlap_must_be_smaller_than_size")
        if self.rule in ("headings", "paragraphs", "semantic") and self.tokenizer != "cl100k_base_v1":
            raise ValueError("chunk_rule_requires_tokenizer")
        return self


class ChunkSettings(ChunkParameters):
    revision: int = Field(ge=0, strict=True)


class ChunkVersion(ChunkSettings):
    """Immutable saved settings and their rollback origin."""

    restored_from: int | None = None
    created_at: int = 0


async def read_chunk_settings(session: AsyncSession, settings: Settings) -> ChunkSettings:
    """Load the saved profile or use environment defaults until the first save."""
    profile = await session.get(ChunkProfile, (settings.tenant_id, settings.kb_id))
    if profile:
        return ChunkSettings(
            size_tokens=profile.size_tokens, overlap_tokens=profile.overlap_tokens, revision=profile.revision, rule=profile.rule,
            tokenizer=profile.tokenizer, semantic_threshold=profile.semantic_threshold,
        )
    return ChunkSettings(size_tokens=settings.chunk_size_tokens, overlap_tokens=settings.chunk_overlap_tokens, revision=0)


def version_view(row: ChunkProfileRevision) -> ChunkVersion:
    """Serialize one immutable profile version."""
    return ChunkVersion(
        size_tokens=row.size_tokens, overlap_tokens=row.overlap_tokens, rule=row.rule,
        tokenizer=row.tokenizer, semantic_threshold=row.semantic_threshold,
        revision=row.revision, restored_from=row.restored_from, created_at=row.created_at,
    )
