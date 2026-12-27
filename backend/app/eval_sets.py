# Manages versioned evaluation datasets, gold references and imports in the administrator's scope.

from __future__ import annotations

from collections.abc import Iterable
from itertools import batched
from typing import Annotated, Self
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import active_documents, load_evidence, visible_documents
from .audit import audit_actor
from .auth import now
from .evaluation_access import eval_scope, evaluation_admin
from .graph import GraphContext
from .models import Document, EvalCase, EvalSet
from .retrieval_debug import DebugReport, debug_record, verify_debug_sources

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class SetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name


class GoldInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_doc_ids: list[UUID] = Field(default_factory=list, max_length=50)
    expected_chunk_ids: list[UUID] = Field(default_factory=list, max_length=50)
    expected_abstain: bool = False
    category: Label | None = None
    tags: list[Label] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def validate_gold(self) -> Self:
        """Require either annotated evidence or an explicitly unanswerable question."""
        if self.expected_abstain == bool(self.expected_doc_ids or self.expected_chunk_ids):
            raise ValueError("eval_gold_or_abstain")
        self.expected_doc_ids = list(dict.fromkeys(self.expected_doc_ids))
        self.expected_chunk_ids = list(dict.fromkeys(self.expected_chunk_ids))
        self.tags = list(dict.fromkeys(self.tags))
        return self


class CaseInput(GoldInput):
    question: Question


class FromDebug(GoldInput):
    history_id: UUID


class SetImport(SetInput):
    cases: list[CaseInput] = Field(min_length=1, max_length=500)


class CaseView(BaseModel):
    id: str
    question: str
    expected_doc_ids: list[str]
    expected_chunk_ids: list[str]
    expected_abstain: bool
    category: str | None
    tags: list[str]
    source_debug_id: str | None
    gold_unavailable: bool = False


class SetView(BaseModel):
    id: str
    name: str
    revision: int
    case_count: int
    created_at: int


class SetDetail(SetView):
    cases: list[CaseView]


def set_view(row: EvalSet, count: int) -> SetView:
    """Expose revision and case count without exposing data from other scopes."""
    return SetView(id=row.id, name=row.name, revision=row.revision, case_count=count, created_at=row.created_at)


async def find_set(session: AsyncSession, ctx: GraphContext, set_id: str) -> EvalSet:
    """Find an editable dataset in the caller's authenticated scope."""
    row = await session.scalar(select(EvalSet).filter_by(**eval_scope(ctx), id=set_id, deleted_at=None))
    if row is None:
        raise HTTPException(404, "eval_set_not_found")
    return row


async def set_cases(session: AsyncSession, set_id: str) -> list[EvalCase]:
    """Load a dataset's cases in stable order after its scope has been checked."""
    return list((await session.scalars(select(EvalCase).filter_by(set_id=set_id)
                                       .order_by(EvalCase.created_at, EvalCase.id))).all())


async def visible_gold(
    session: AsyncSession, ctx: GraphContext, cases: Iterable[dict], *, active: bool,
) -> tuple[set[str], set[str]]:
    """Resolve gold document and chunk IDs against present ACLs and, for a new run, its generation."""
    docs: set[str] = set()
    chunks: set[str] = set()
    for case in cases:
        docs.update(case["expected_doc_ids"])
        chunks.update(case["expected_chunk_ids"])
    doc_filters = active_documents(ctx.scope) if active else (
        *visible_documents(ctx.scope), Document.vector_status == "succeeded",
    )
    allowed_docs: set[str] = set()
    for batch in batched(docs, 500):
        allowed_docs.update((await session.scalars(select(Document.id).where(Document.id.in_(batch), *doc_filters))).all())
    allowed_chunks = await visible_chunk_ids(session, ctx, chunks, active=active)
    return allowed_docs, allowed_chunks


async def visible_chunk_ids(
    session: AsyncSession, ctx: GraphContext, ids: set[str], *, active: bool,
) -> set[str]:
    """Check large reports in bounded SQL batches using the same evidence ACL as retrieval."""
    visible = set()
    for batch in batched(ids, 500):
        visible.update(await load_evidence(session, ctx.scope, list(batch), current_chunks=active))
    return visible


async def validate_cases(
    session: AsyncSession, ctx: GraphContext, cases: list[dict],
) -> None:
    """Reject gold references outside the selected department, library or active generation."""
    docs, chunks = await visible_gold(session, ctx, cases, active=True)
    if any(set(case["expected_doc_ids"]) - docs or set(case["expected_chunk_ids"]) - chunks for case in cases):
        raise HTTPException(422, "eval_gold_unavailable")


class EvaluationSets:
    """Create, edit, import and retire independently versioned gold datasets."""

    def __init__(self, ctx: GraphContext):
        self.ctx = ctx

    async def list(self) -> list[SetView]:
        """List active datasets for the current administrator and department."""
        async with self.ctx.db.sessions() as session:
            await evaluation_admin(session, self.ctx)
            count = select(func.count(EvalCase.id)).where(EvalCase.set_id == EvalSet.id).scalar_subquery()
            rows = (await session.execute(select(EvalSet, count).filter_by(**eval_scope(self.ctx), deleted_at=None)
                                          .order_by(EvalSet.created_at.desc(), EvalSet.id))).all()
        return [set_view(row, total) for row, total in rows]

    async def create(self, name: str, cases: list[CaseInput] | None = None) -> SetView:
        """Create an empty dataset or import one atomically with validated golds."""
        case_data = [case.model_dump(mode="json") for case in cases or []]
        if len(case_data) > self.ctx.settings.eval_max_cases:
            raise HTTPException(413, "eval_case_limit")
        async with self.ctx.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await evaluation_admin(session, self.ctx)
            await validate_cases(session, self.ctx, case_data)
            row = EvalSet(**eval_scope(self.ctx), id=str(uuid4()), name=name, revision=1, created_at=now())
            session.add(row)
            await session.flush()
            session.add_all(EvalCase(id=str(uuid4()), set_id=row.id, data=data, created_at=now()) for data in case_data)
        return set_view(row, len(case_data))

    async def detail(self, set_id: str) -> SetDetail:
        """Return editable cases and redact gold IDs the current administrator can no longer access."""
        async with self.ctx.db.sessions() as session:
            await session.execute(text("BEGIN"))
            await evaluation_admin(session, self.ctx)
            row = await find_set(session, self.ctx, set_id)
            cases = await set_cases(session, row.id)
            docs, chunks = await visible_gold(session, self.ctx, [item.data for item in cases], active=True)
        views = []
        for case in cases:
            data = dict(case.data)
            hidden = False
            for field, allowed in (("expected_doc_ids", docs), ("expected_chunk_ids", chunks)):
                hidden |= bool(set(data[field]) - allowed)
                data[field] = [value for value in data[field] if value in allowed]
            views.append(CaseView(id=case.id, source_debug_id=case.source_debug_id, gold_unavailable=hidden, **data))
        return SetDetail(**set_view(row, len(cases)).model_dump(), cases=views)

    async def update(self, set_id: str, name: str | None = None) -> SetView:
        """Rename or retire a set, preserving the immutable reports from earlier versions."""
        async with self.ctx.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await evaluation_admin(session, self.ctx)
            row = await find_set(session, self.ctx, set_id)
            row.revision += 1
            if name is None:
                row.deleted_at = now()
                audit_actor(session, self.ctx.principal, "eval_set_delete", "eval_set", row.id, kb_id=self.ctx.scope.kb_id)
            else:
                row.name = name
            count = await session.scalar(select(func.count()).select_from(EvalCase).filter_by(set_id=row.id))
            return set_view(row, count)

    async def add_case(self, set_id: str, payload: CaseInput | FromDebug) -> CaseView:
        """Add a manually annotated case or transfer the question and selected golds from a stored diagnostic."""
        async with self.ctx.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await evaluation_admin(session, self.ctx)
            dataset = await find_set(session, self.ctx, set_id)
            count = await session.scalar(select(func.count()).select_from(EvalCase).filter_by(set_id=dataset.id))
            if count >= self.ctx.settings.eval_max_cases:
                raise HTTPException(413, "eval_case_limit")
            source_id = None
            if isinstance(payload, FromDebug):
                record = await debug_record(session, self.ctx, str(payload.history_id))
                report = DebugReport.model_validate(record.report)
                await verify_debug_sources(session, self.ctx, report)
                hits = [hit for _, lane in report.lanes for hit in lane.items]
                if set(map(str, payload.expected_doc_ids)) - {hit.document_id for hit in hits} or (
                    set(map(str, payload.expected_chunk_ids)) - {hit.chunk_id for hit in hits}
                ):
                    raise HTTPException(422, "eval_gold_not_in_debug")
                source_id = record.id
                data = CaseInput(question=report.question, **payload.model_dump(exclude={"history_id"})).model_dump(mode="json")
            else:
                data = payload.model_dump(mode="json")
            await validate_cases(session, self.ctx, [data])
            row = EvalCase(id=str(uuid4()), set_id=dataset.id, data=data, source_debug_id=source_id, created_at=now())
            dataset.revision += 1
            session.add(row)
        return CaseView(id=row.id, source_debug_id=source_id, **data)

    async def edit_case(self, case_id: str, payload: CaseInput | None = None) -> CaseView | None:
        """Update or delete one case under its parent dataset's current scope."""
        async with self.ctx.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await evaluation_admin(session, self.ctx)
            row = await session.scalar(select(EvalCase).join(EvalSet).where(
                EvalCase.id == case_id, EvalSet.deleted_at.is_(None),
                *(getattr(EvalSet, field) == value for field, value in eval_scope(self.ctx).items()),
            ))
            if row is None:
                raise HTTPException(404, "eval_case_not_found")
            dataset = await find_set(session, self.ctx, row.set_id)
            dataset.revision += 1
            if payload is None:
                await session.delete(row)
                audit_actor(session, self.ctx.principal, "eval_case_delete", "eval_case", row.id, kb_id=self.ctx.scope.kb_id)
                return None
            data = payload.model_dump(mode="json")
            await validate_cases(session, self.ctx, [data])
            row.data = data
            return CaseView(id=row.id, source_debug_id=row.source_debug_id, **data)
