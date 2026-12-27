# Executes frozen evaluation datasets via the existing RAG graph and stores auditable per-case results.

import asyncio
import json
import logging
from dataclasses import replace
from hashlib import sha256
from math import isfinite
from time import perf_counter
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import active_documents, permission_revision
from .audit import audit_actor
from .auth import now
from .db import Database
from .errors import AccessChanged
from .eval_metrics import recall_at_10, summarize_results
from .eval_sets import CaseView, find_set, set_cases, validate_cases, visible_chunk_ids, visible_gold
from .evaluation_access import eval_scope, evaluation_admin
from .graph import GraphContext, RagState, build_graph
from .indexes import index_targets
from .models import Document, EvalResult, EvalRun, EvalSet
from .settings import Settings

logger = logging.getLogger("kb.evaluation")
Mode = Literal["retrieval", "qa"]
RANK_LANES = {"keyword": "bm25_hits", "vector": "dense_hits", "hybrid": "fused", "rerank": "ranked"}
SETTINGS_FIELDS = {
    "search_mode", "recall_top_k", "bm25_min_score", "dense_min_score", "rrf_k", "bm25_weight", "dense_weight",
    "rerank_enabled", "allow_rerank_fallback", "rerank_top_n", "rerank_batch", "rerank_pair_bytes", "rerank_min_score",
    "evidence_limit", "evidence_budget_bytes", "embed_dimensions", "embed_timeout", "query_timeout",
    "chat_context", "chat_output", "chat_temperature", "model_timeout", "eval_case_timeout",
}


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode = "retrieval"
    search_mode: Literal["hybrid", "keyword", "vector"] | None = None
    top_k: int | None = Field(default=None, ge=1, le=100)
    rrf_k: int | None = Field(default=None, ge=1, le=1000)
    rerank_enabled: bool | None = None


class EvalSnapshot(BaseModel):
    name: str
    set_revision: int
    kb_id: str
    department_id: str
    permission_epoch: int = 0
    generation: int
    corpus_sha256: str
    config_revision: int
    mode: Mode
    es_index: str
    milvus_collection: str
    models: dict[str, str]
    parameters: dict
    cases: list[CaseView]


class EvalRunSummary(BaseModel):
    id: str
    set_id: str
    name: str
    revision: int
    mode: Mode
    generation: int
    status: str
    created_at: int
    finished_at: int | None
    error_code: str | None
    completed: int
    total: int


class EvalRunReport(BaseModel):
    run: EvalRunSummary
    snapshot: EvalSnapshot
    metrics: dict | None
    results: list[dict]


def run_summary(row: EvalRun, completed: int) -> EvalRunSummary:
    """Expose run progress and data version without returning the stored cases."""
    frozen = row.snapshot
    return EvalRunSummary(
        id=row.id, set_id=row.set_id, name=frozen["name"], revision=frozen["set_revision"],
        mode=frozen["mode"], generation=frozen["generation"], status=row.status, created_at=row.created_at,
        finished_at=row.finished_at, error_code=row.error_code, completed=completed, total=len(frozen["cases"]),
    )


async def corpus_digest(session: AsyncSession, ctx: GraphContext) -> str:
    """Fingerprint ordered, published originals and their chunk revision in the scoped index view."""
    digest = sha256()
    records = await session.stream(select(
        Document.id, Document.sha256, Document.profile_revision, Document.chunk_count,
    ).where(*active_documents(ctx.scope)).order_by(Document.id))
    async for row in records:
        digest.update(json.dumps(list(row), separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


class EvaluationRunner:
    """Execute bounded background evaluation jobs without creating user chat sessions."""

    def __init__(self, db: Database, settings: Settings):
        self.db, self.settings = db, settings
        self.graphs = {"retrieval": build_graph(None, retrieval_only=True), "qa": build_graph(None)}
        self.slot = asyncio.Semaphore(1)
        self.launch_lock = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()

    async def recover(self) -> None:
        """Mark interrupted jobs and retain the already committed case results."""
        async with self.db.sessions.begin() as session:
            await session.execute(update(EvalRun).where(
                EvalRun.status.in_(("queued", "running")),
                EvalRun.set_id.in_(select(EvalSet.id).where(EvalSet.tenant_id == self.settings.tenant_id)),
            ).values(status="interrupted", error_code="eval_process_interrupted", finished_at=now()))

    async def close(self) -> None:
        """Dispose background tasks before the shared model and index clients shut down."""
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.recover()

    async def submit(
        self, ctx: GraphContext, set_id: str, request: RunInput, idempotency_key: str | None = None,
    ) -> EvalRunSummary:
        """Freeze dataset, corpus, settings, models and physical targets before scheduling work."""
        async with self.launch_lock:
            config = request.model_dump(exclude_none=True, exclude={"mode", "top_k"})
            if request.top_k is not None:
                config["recall_top_k"] = request.top_k
            ctx = replace(ctx, settings=ctx.settings.model_copy(update=config))
            request_hash = sha256(request.model_dump_json().encode()).hexdigest() if idempotency_key else None
            async with self.db.sessions.begin() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                library = await evaluation_admin(session, ctx)
                dataset = await find_set(session, ctx, set_id)
                if idempotency_key:
                    previous = await session.scalar(select(EvalRun).filter_by(
                        set_id=dataset.id, actor_id=ctx.principal.user_id, idempotency_key=idempotency_key,
                    ))
                    if previous:
                        if previous.request_hash != request_hash:
                            raise HTTPException(409, "idempotency_key_body_mismatch")
                        completed = await session.scalar(select(func.count()).select_from(EvalResult).filter_by(run_id=previous.id))
                        return run_summary(previous, completed)
                if len(self.tasks) >= 1 + self.settings.eval_max_queued:
                    raise HTTPException(429, "eval_queue_full", headers={"Retry-After": "5"})
                if library.active_generation != ctx.scope.generation:
                    raise HTTPException(409, "eval_corpus_changed")
                if await permission_revision(session, ctx.scope.tenant_id) != ctx.scope.permission_epoch:
                    raise HTTPException(409, "evaluation_scope_changed")
                cases = await set_cases(session, dataset.id)
                if not cases:
                    raise HTTPException(422, "eval_set_empty")
                if len(cases) > self.settings.eval_max_cases:
                    raise HTTPException(413, "eval_case_limit")
                await validate_cases(session, ctx, [case.data for case in cases])
                es, milvus = index_targets(self.settings, ctx.scope)
                snapshot = EvalSnapshot(
                    name=dataset.name, set_revision=dataset.revision, kb_id=ctx.scope.kb_id, department_id=ctx.scope.department_id,
                    generation=ctx.scope.generation, permission_epoch=ctx.scope.permission_epoch,
                    corpus_sha256=await corpus_digest(session, ctx),
                    config_revision=ctx.settings.config_rev, mode=request.mode, es_index=es, milvus_collection=milvus,
                    models={"chat": ctx.settings.chat_model, "embed": ctx.settings.embed_model, "rerank": ctx.settings.rerank_model},
                    parameters={**ctx.settings.model_dump(include=SETTINGS_FIELDS), "graphrag_enabled": ctx.scope.graph_enabled},
                    cases=[CaseView(id=case.id, source_debug_id=case.source_debug_id, **case.data) for case in cases],
                )
                row = EvalRun(id=str(uuid4()), set_id=dataset.id, actor_id=ctx.principal.user_id,
                              idempotency_key=idempotency_key, request_hash=request_hash, status="queued",
                              snapshot=snapshot.model_dump(), created_at=now())
                session.add(row)
            task = asyncio.create_task(self.execute(ctx, row.id, snapshot, request.top_k))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return run_summary(row, 0)

    async def verify_snapshot(self, session: AsyncSession, ctx: GraphContext, snapshot: EvalSnapshot) -> None:
        """Stop an evaluation if its active corpus or administrator permissions change."""
        library = await evaluation_admin(session, ctx)
        if await permission_revision(session, ctx.scope.tenant_id) != snapshot.permission_epoch:
            raise HTTPException(409, "evaluation_scope_changed")
        if library.active_generation != snapshot.generation or await corpus_digest(session, ctx) != snapshot.corpus_sha256:
            raise HTTPException(409, "eval_corpus_changed")

    async def execute(self, ctx: GraphContext, run_id: str, snapshot: EvalSnapshot, top_k: int | None) -> None:
        """Record each result independently and publish aggregate metrics only for a complete snapshot."""
        try:
            async with self.slot:
                async with self.db.sessions.begin() as session:
                    await self.verify_snapshot(session, ctx, snapshot)
                    await session.execute(update(EvalRun).where(EvalRun.id == run_id).values(status="running"))
                results = []
                for ordinal, case in enumerate(snapshot.cases, 1):
                    async with self.db.sessions() as session:
                        await self.verify_snapshot(session, ctx, snapshot)
                    result = await evaluate_case(self.graphs[snapshot.mode], ctx, case, snapshot.mode, top_k)
                    async with self.db.sessions.begin() as session:
                        await session.execute(text("BEGIN IMMEDIATE"))
                        await self.verify_snapshot(session, ctx, snapshot)
                        session.add(EvalResult(run_id=run_id, ordinal=ordinal, result=result))
                    results.append(result)
                metrics = summarize_results(results)
                errors = metrics["unscored_errors"]
                any_score = any(metrics[key] for key in ("recall_cases", "citations_checked", "abstain_cases"))
                status = "failed" if errors == len(results) and not any_score else "partial" if errors else "completed"
                async with self.db.sessions.begin() as session:
                    await session.execute(text("BEGIN IMMEDIATE"))
                    await self.verify_snapshot(session, ctx, snapshot)
                    await session.execute(update(EvalRun).where(EvalRun.id == run_id).values(
                        status=status, metrics=metrics, finished_at=now(),
                        error_code="eval_no_scoreable_cases" if status == "failed" else None,
                    ))
        except (AccessChanged, HTTPException) as exc:
            code = exc.detail if isinstance(exc, HTTPException) else "evaluation_scope_changed"
            await self.fail(run_id, code)
        except Exception as exc:
            logger.error("Evaluation run %s failed (%s)", run_id, type(exc).__name__)
            await self.fail(run_id, "eval_execution_failed")

    async def fail(self, run_id: str, code: str) -> None:
        """Mark an incomplete job while retaining its already committed diagnostics."""
        async with self.db.sessions.begin() as session:
            await session.execute(update(EvalRun).where(EvalRun.id == run_id).values(
                status="failed", finished_at=now(), error_code=code,
            ))


async def evaluate_case(graph, ctx: GraphContext, case: CaseView, mode: Mode, top_k: int | None) -> dict:
    """Run the existing graph once and capture a gold-checked, permission-filtered trace."""
    started = perf_counter()
    trace_id = str(uuid4())
    state: RagState = {}
    error = None
    try:
        async with asyncio.timeout(ctx.settings.eval_case_timeout):
            with tracing_context(enabled=False):
                inputs: RagState = {"run_id": trace_id, "question": case.question, "history_refs": []}
                if top_k is not None:
                    inputs["requested_top_k"] = top_k
                state = await graph.ainvoke(inputs, context=ctx)
    except TimeoutError:
        error = "eval_case_timeout"
    ids = {
        hit["chunk_id"] for field in RANK_LANES.values() for hit in state.get(field, [])
    } | {ref["chunk_id"] for ref in state.get("citation_refs", [])}
    evidence = await ctx.evidence(list(ids))
    rankings = {}
    for lane, field in RANK_LANES.items():
        hits = []
        for rank, hit in enumerate(state.get(field, []), 1):
            key = hit["chunk_id"]
            source = evidence.get(key)
            hits.append({
                "rank": rank, "eligible": source is not None, "chunk_id": key if source else None,
                "document_id": source.chunk.document_id if source else None, "document": source.filename if source else None,
                "score": hit["score"] if source and isfinite(hit["score"]) else None,
            })
        rankings[lane] = hits
    outcome = state.get("outcome", "retrieved" if state else "error")
    retrieval_ok = not error and not state.get("degraded") and outcome != "retrieval_unavailable"
    qa_ok = mode == "qa" and retrieval_ok and outcome in ("answered", "no_evidence")
    if not retrieval_ok or (mode == "qa" and not qa_ok):
        error = error or state.get("error_class") or ("retrieval_unavailable" if not retrieval_ok else "generation_error")
    gold_docs, gold_chunks = set(case.expected_doc_ids), set(case.expected_chunk_ids)
    final = rankings["rerank"]
    ranked_docs = [item["document_id"] or "" for item in final]
    ranked_chunks = [item["chunk_id"] or "" for item in final]
    citations = []
    for ref in state.get("citation_refs", []):
        source = evidence.get(ref["chunk_id"])
        if source:
            citations.append({
                **ref, "document_id": source.chunk.document_id, "document": source.filename,
                "supports_gold": ref["chunk_id"] in gold_chunks if gold_chunks else source.chunk.document_id in gold_docs,
            })
    chunk_recall = recall_at_10(ranked_chunks, gold_chunks) if retrieval_ok else None
    raw = {hit["chunk_id"] for lane in ("bm25_hits", "dense_hits") for hit in state.get(lane, [])}
    return {
        "case_id": case.id, "question": case.question, "expected_abstain": case.expected_abstain,
        "trace_id": trace_id, "elapsed_ms": round((perf_counter() - started) * 1000), "outcome": outcome, "error_code": error,
        "rankings": rankings, "node_outcomes": state.get("node_outcomes", {}), "citations": citations,
        "recall_at_10": (recall_at_10(ranked_docs, gold_docs) if gold_docs else chunk_recall) if retrieval_ok else None,
        "chunk_recall_at_10": chunk_recall, "citations_checked": len(citations) if qa_ok else 0,
        "citations_supported": sum(item["supports_gold"] for item in citations) if qa_ok else 0,
        "correct_abstain": outcome == "no_evidence" if qa_ok and case.expected_abstain else None,
        "unauthorized_hits": len(raw - set(evidence)),
    }


async def eval_runs(ctx: GraphContext, set_id: str | None, limit: int, offset: int) -> list[EvalRunSummary]:
    """List historical jobs, including those whose editable dataset was retired."""
    count = select(func.count(EvalResult.ordinal)).where(EvalResult.run_id == EvalRun.id).scalar_subquery()
    statement = select(EvalRun, count).join(EvalSet).where(
        *(getattr(EvalSet, name) == value for name, value in eval_scope(ctx).items()),
    )
    if set_id:
        statement = statement.where(EvalRun.set_id == set_id)
    async with ctx.db.sessions() as session:
        await evaluation_admin(session, ctx)
        rows = (await session.execute(statement.order_by(EvalRun.created_at.desc(), EvalRun.id)
                                      .offset(offset).limit(limit))).all()
    return [run_summary(row, count) for row, count in rows]


async def eval_report(ctx: GraphContext, run_id: str, *, export: bool = False) -> EvalRunReport:
    """Read immutable results only if recorded golds and cited sources remain within the caller's ACL."""
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE" if export else "BEGIN"))
        await evaluation_admin(session, ctx)
        row = await session.scalar(select(EvalRun).join(EvalSet).where(
            EvalRun.id == run_id, *(getattr(EvalSet, field) == value for field, value in eval_scope(ctx).items()),
        ))
        if row is None:
            raise HTTPException(404, "eval_run_not_found")
        snapshot = EvalSnapshot.model_validate(row.snapshot)
        results = (await session.scalars(select(EvalResult.result).filter_by(run_id=run_id)
                                         .order_by(EvalResult.ordinal))).all()
        docs, chunks = await visible_gold(session, ctx, row.snapshot["cases"], active=False)
        cited = {item["chunk_id"] for result in results for lane in result["rankings"].values()
                 for item in lane if item["chunk_id"]}
        if cited != await visible_chunk_ids(session, ctx, cited, active=False):
            raise HTTPException(409, "evaluation_evidence_changed")
        if any(set(case.expected_doc_ids) - docs or set(case.expected_chunk_ids) - chunks for case in snapshot.cases):
            raise HTTPException(409, "evaluation_evidence_changed")
        if export:
            audit_actor(session, ctx.principal, "eval_report_export", "eval_run", run_id, kb_id=ctx.scope.kb_id)
        return EvalRunReport(run=run_summary(row, len(results)), snapshot=snapshot, metrics=row.metrics, results=list(results))
