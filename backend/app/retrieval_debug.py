# Compares the existing retrieval lanes for one authorized administrator request.

import asyncio
from collections.abc import Awaitable
from math import isfinite
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import Evidence, load_evidence, visible_library
from .auth import now, require_admin, resolve_principal, unauthorized
from .errors import DependencyError
from .evaluation_access import eval_scope, evaluation_admin
from .fusion import weighted_rrf
from .graph import GraphContext
from .indexes import Hit
from .models import RetrievalHistory
from .reranking import rerank_candidates, truncate_utf8
from .retrieval import NodeOutcome, keyword_recall, vector_recall

SearchMode = Literal["hybrid", "keyword", "vector"]


class DebugQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    search_mode: SearchMode | None = None
    top_k: int | None = Field(default=None, ge=1, le=100)
    rrf_k: int | None = Field(default=None, ge=1, le=1000)
    rerank_enabled: bool | None = None


class DebugOptions(BaseModel):
    search_mode: SearchMode
    top_k: int
    rrf_k: int
    rerank_enabled: bool
    rerank_limit: int


class DebugHit(BaseModel):
    chunk_id: str
    document_id: str
    document: str
    text: str
    score: float
    rank: int


class DebugLane(BaseModel):
    status: Literal["ok", "failed", "skipped", "degraded"]
    error_code: str | None = None
    elapsed_ms: int
    items: list[DebugHit]


class DebugLanes(BaseModel):
    keyword: DebugLane
    vector: DebugLane
    hybrid: DebugLane
    rerank: DebugLane


class RankChange(BaseModel):
    chunk_id: str
    before_rank: int
    after_rank: int | None
    delta: int | None
    status: Literal["ranked", "below_threshold", "outside_rerank_window"]


class DebugReport(BaseModel):
    question: str
    options: DebugOptions
    lanes: DebugLanes
    rank_changes: list[RankChange]
    degraded: bool
    code: str | None = None
    history_id: str | None = None


class DebugHistoryItem(BaseModel):
    id: str
    question: str
    generation: int
    created_at: int
    degraded: bool


class DebugHistoryDetail(DebugHistoryItem):
    report: DebugReport


def elapsed_ms(start: float) -> int:
    """Report elapsed time for an individual lane or ranking step."""
    return round((perf_counter() - start) * 1000)


async def timed_recall(call: Awaitable[tuple[list[Hit], NodeOutcome]]) -> tuple[list[Hit], NodeOutcome, int]:
    """Measure each recall independently while both use the same request snapshot."""
    start = perf_counter()
    hits, outcome = await call
    return hits, outcome, elapsed_ms(start)


async def debug_evidence(ctx: GraphContext, ids: list[str]) -> dict[str, Evidence]:
    """Read publishable evidence and confirm the bearer still grants admin access in this scope."""
    async with ctx.db.sessions() as session:
        principal = await resolve_principal(session, ctx.principal.token_hash, ctx.scope.tenant_id)
        if principal is None:
            raise unauthorized()
        require_admin(principal)
        if principal != ctx.principal or await visible_library(session, principal, ctx.scope.kb_id) is None:
            raise HTTPException(409, "retrieval_scope_changed")
        return await load_evidence(session, ctx.scope, ids, current_chunks=True)


def visible_hits(raw: list[Hit], evidence: dict[str, Evidence], limit: int) -> list[Hit]:
    """Rank and display unique eligible hits only, even if an index returns stale IDs."""
    hits: dict[str, Hit] = {}
    for hit in raw:
        key = hit["chunk_id"]
        if key in evidence and isfinite(hit["score"]):
            hits.setdefault(key, hit)
    return list(hits.values())[:limit]


def display_hits(raw: list[Hit], evidence: dict[str, Evidence]) -> list[DebugHit]:
    """Build display excerpts from the authoritative SQL rows."""
    items = []
    for rank, hit in enumerate(raw, 1):
        key = hit["chunk_id"]
        source = evidence[key]
        items.append(DebugHit(chunk_id=key, document_id=source.chunk.document_id,
                              document=source.filename, text=truncate_utf8(source.chunk.text, 480),
                              score=hit["score"], rank=rank))
    return items


def compare_ranks(fused: list[Hit], ranked: list[Hit], window: int) -> list[RankChange]:
    """Distinguish movements, threshold exclusions and hits outside the scored window."""
    positions = {hit["chunk_id"]: rank for rank, hit in enumerate(ranked, 1)}
    changes = []
    for before, hit in enumerate(fused, 1):
        key = hit["chunk_id"]
        after = positions.get(key)
        if after is not None:
            changes.append(RankChange(chunk_id=key, before_rank=before, after_rank=after,
                                      delta=before - after, status="ranked"))
        else:
            changes.append(RankChange(
                chunk_id=key, before_rank=before, after_rank=None, delta=None,
                status="outside_rerank_window" if before > window else "below_threshold",
            ))
    return changes


async def run_debug(ctx: GraphContext, query: DebugQuery) -> DebugReport:
    """Run a scoped four-lane comparison using the same retrieval and scoring functions as chat."""
    require_admin(ctx.principal)
    settings = ctx.settings
    options = DebugOptions(
        search_mode=query.search_mode or settings.search_mode,
        top_k=query.top_k or settings.recall_top_k,
        rrf_k=query.rrf_k or settings.rrf_k,
        rerank_enabled=settings.rerank_enabled if query.rerank_enabled is None else query.rerank_enabled,
        rerank_limit=settings.rerank_top_n,
    )
    keyword, vector = await asyncio.gather(
        timed_recall(keyword_recall(ctx.indexes, ctx.scope, query.question, top_k=query.top_k)),
        timed_recall(vector_recall(ctx.indexes, ctx.models, ctx.scope, query.question, top_k=query.top_k)),
    )
    ids = list(dict.fromkeys(hit["chunk_id"] for hits, _, _ in (keyword, vector) for hit in hits))
    evidence = await debug_evidence(ctx, ids)
    keyword_hits = visible_hits(keyword[0], evidence, options.top_k)
    vector_hits = visible_hits(vector[0], evidence, options.top_k)
    lanes = [
        (hits, outcome, weight)
        for name, hits, outcome, weight in (
            ("keyword", keyword_hits, keyword[1], settings.bm25_weight),
            ("vector", vector_hits, vector[1], settings.dense_weight),
        )
        if options.search_mode in ("hybrid", name)
    ]
    start = perf_counter()
    channels = [(hits, weight) for hits, outcome, weight in lanes if outcome["status"] == "ok"]
    selected_failed = any(outcome["status"] == "failed" for _, outcome, _ in lanes)
    fused = weighted_rrf(channels, options.rrf_k)[:options.top_k]
    fusion_ms = elapsed_ms(start)
    hybrid_status = ("degraded" if selected_failed else "ok") if channels else "failed"
    hybrid_code = ("partial_recall" if channels else "retrieval_unavailable") if selected_failed else None

    start = perf_counter()
    ranked: list[Hit] = []
    changes: list[RankChange] = []
    rerank_status: Literal["ok", "failed", "skipped"] = "skipped"
    rerank_code = None
    if options.rerank_enabled and fused:
        try:
            ranked = await rerank_candidates(ctx.models, settings, query.question, fused, evidence)
        except DependencyError as exc:
            rerank_status, rerank_code = "failed", exc.code
        else:
            rerank_status = "ok"
            changes = compare_ranks(fused, ranked, options.rerank_limit)
    rerank_ms = elapsed_ms(start)

    # Permissions or document publication may have changed during the remote calls.
    current = await debug_evidence(ctx, list(evidence))
    if set(current) != set(evidence):
        raise HTTPException(409, "retrieval_scope_changed")
    both_failed = keyword[1]["status"] == vector[1]["status"] == "failed"
    return DebugReport(
        question=query.question, options=options, rank_changes=changes,
        degraded=rerank_status == "failed" or any(lane[1]["status"] == "failed" for lane in (keyword, vector)),
        code="retrieval_unavailable" if both_failed else None,
        lanes=DebugLanes(
            keyword=DebugLane(status=keyword[1]["status"], error_code=keyword[1]["error"],
                              elapsed_ms=keyword[2], items=display_hits(keyword_hits, current)),
            vector=DebugLane(status=vector[1]["status"], error_code=vector[1]["error"],
                             elapsed_ms=vector[2], items=display_hits(vector_hits, current)),
            hybrid=DebugLane(status=hybrid_status, error_code=hybrid_code,
                             elapsed_ms=fusion_ms, items=display_hits(fused, current)),
            rerank=DebugLane(status=rerank_status, error_code=rerank_code,
                             elapsed_ms=rerank_ms, items=display_hits(ranked, current)),
        ),
    )


def history_item(row: RetrievalHistory) -> DebugHistoryItem:
    """Summarize a saved run without returning historical excerpts."""
    return DebugHistoryItem(id=row.id, question=row.report["question"], generation=row.generation,
                            created_at=row.created_at, degraded=row.report["degraded"])


async def save_debug(ctx: GraphContext, report: DebugReport) -> DebugReport:
    """Persist only server-generated diagnostics and recheck every excerpt before committing."""
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        await evaluation_admin(session, ctx)
        await verify_debug_sources(session, ctx, report)
        saved = report.model_copy(update={"history_id": str(uuid4())})
        session.add(RetrievalHistory(
            **eval_scope(ctx), id=saved.history_id, actor_id=ctx.principal.user_id,
            generation=ctx.scope.generation, created_at=now(), report=saved.model_dump(),
        ))
        return saved


async def verify_debug_sources(session: AsyncSession, ctx: GraphContext, report: DebugReport) -> None:
    """Prevent old snapshots from disclosing an excerpt after document permission is withdrawn."""
    ids = {item.chunk_id for _, lane in report.lanes for item in lane.items}
    if ids and set(await load_evidence(session, ctx.scope, list(ids))) != ids:
        raise HTTPException(409, "evaluation_evidence_changed")


async def debug_record(session: AsyncSession, ctx: GraphContext, history_id: str) -> RetrievalHistory:
    """Resolve a saved comparison only within this administrator's current library and department."""
    row = await session.scalar(select(RetrievalHistory).filter_by(**eval_scope(ctx), id=history_id))
    if row is None:
        raise HTTPException(404, "retrieval_history_not_found")
    return row


async def debug_history(ctx: GraphContext, limit: int, offset: int) -> list[DebugHistoryItem]:
    """List recent diagnostic metadata for the current evaluation scope."""
    async with ctx.db.sessions() as session:
        await evaluation_admin(session, ctx)
        rows = (await session.scalars(select(RetrievalHistory).filter_by(**eval_scope(ctx))
                                      .order_by(RetrievalHistory.created_at.desc(), RetrievalHistory.id)
                                      .offset(offset).limit(limit))).all()
    return [history_item(row) for row in rows]


async def debug_detail(ctx: GraphContext, history_id: str) -> DebugHistoryDetail:
    """Return all four saved lanes only while their source documents remain authorized."""
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        await evaluation_admin(session, ctx)
        row = await debug_record(session, ctx, history_id)
        report = DebugReport.model_validate(row.report)
        await verify_debug_sources(session, ctx, report)
    return DebugHistoryDetail(**history_item(row).model_dump(), report=report)
