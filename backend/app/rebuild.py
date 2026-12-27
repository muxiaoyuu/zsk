# Applies a frozen chunk profile to a shadow generation and atomically publishes it after dual writes.

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import Scope
from .audit import append_audit
from .auth import now
from .chunk_profile import read_chunk_settings, version_view
from .chunk_plan import build_chunk_plan
from .db import Database
from .documents import original_path
from .errors import DependencyError
from .indexes import Projection, SearchIndexes
from .model_runtime import ModelRuntime
from .models import Chunk, ChunkProfileRevision, Document, IndexRebuild, IngestJob, KnowledgeBase
from .parsing import InvalidDocument, Section, parse_document
from .settings import Settings

logger = logging.getLogger("kb.rebuild")


class RebuildView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source_generation: int
    generation: int
    profile_revision: int
    status: str
    total: int
    completed: int
    error_code: str | None


class RebuildLeaseLost(RuntimeError):
    """A worker no longer owns the rebuild fence."""


async def read_original_sections(
    doc: Document, settings: Settings, heartbeat: Callable[[], Awaitable[None]],
) -> list[Section]:
    """Verify immutable original bytes and renew the owning lease during CPU parsing."""
    def parse() -> list[Section]:
        data = original_path(settings, doc.id).read_bytes()
        if hashlib.sha256(data).hexdigest() != doc.sha256:
            raise InvalidDocument("original_integrity_error")
        return parse_document(data, doc.format, settings)

    task = asyncio.create_task(asyncio.to_thread(parse))
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=settings.job_lease_seconds / 3)
            if not done:
                await heartbeat()
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def rebuild_documents(job: IndexRebuild):
    """Select the published originals covered by a generation rebuild."""
    return (
        Document.tenant_id == job.tenant_id, Document.kb_id == job.kb_id,
        Document.generation == job.source_generation, Document.vector_status == "succeeded",
        Document.deleted_at.is_(None),
    )


async def queue_rebuild(session: AsyncSession, settings: Settings) -> RebuildView:
    """Freeze the profile and published document set while regular uploads are paused for this library."""
    library = await session.get(KnowledgeBase, (settings.tenant_id, settings.kb_id))
    identity = {"tenant_id": settings.tenant_id, "kb_id": settings.kb_id}
    if await session.scalar(select(IndexRebuild.id).filter_by(**identity).where(
        IndexRebuild.status.in_(("queued", "running")),
    ).limit(1)):
        raise HTTPException(409, "rebuild_in_progress")
    if await session.scalar(select(IngestJob.document_id).join(Document).filter(
        Document.tenant_id == settings.tenant_id, Document.kb_id == settings.kb_id,
        IngestJob.status.in_(("pending", "running")),
    ).limit(1)):
        raise HTTPException(409, "rebuild_ingest_pending")
    profile = await read_chunk_settings(session, settings)
    if await session.get(ChunkProfileRevision, (settings.tenant_id, settings.kb_id, profile.revision)) is None:
        session.add(ChunkProfileRevision(**identity, **profile.model_dump(), created_at=now()))
    job = IndexRebuild(
        **identity, id=str(uuid4()), source_generation=library.active_generation, generation=library.next_generation,
        profile_revision=profile.revision, status="queued", completed=0, lease_until=0, created_at=now(),
    )
    job.total = await session.scalar(select(func.count()).select_from(Document).where(*rebuild_documents(job)))
    library.next_generation += 1
    session.add(job)
    return RebuildView.model_validate(job)


class ShadowWorker:
    """Process one shadow document at a time while retaining the active generation."""

    def __init__(self, settings: Settings, db: Database, indexes: SearchIndexes, models: ModelRuntime):
        self.settings, self.db, self.indexes, self.models = settings, db, indexes, models

    async def claim(self) -> IndexRebuild | None:
        """Claim the oldest available rebuild with an expiring fence."""
        timestamp = now()
        available = or_(IndexRebuild.status == "queued", and_(
            IndexRebuild.status == "running", IndexRebuild.lease_until <= timestamp,
        ))
        candidate = select(IndexRebuild.id).where(
            IndexRebuild.tenant_id == self.settings.tenant_id, available,
        ).order_by(IndexRebuild.created_at, IndexRebuild.id).limit(1).scalar_subquery()
        async with self.db.sessions.begin() as session:
            return await session.scalar(update(IndexRebuild).where(IndexRebuild.id == candidate, available).values(
                status="running", fence=str(uuid4()), lease_until=timestamp + self.settings.job_lease_seconds,
            ).returning(IndexRebuild))

    async def renew(self, session: AsyncSession, job: IndexRebuild) -> None:
        """Fence SQL changes before projecting or advancing a claimed document."""
        timestamp = now()
        held = await session.scalar(update(IndexRebuild).where(
            IndexRebuild.id == job.id, IndexRebuild.fence == job.fence, IndexRebuild.lease_until > timestamp,
        ).values(lease_until=timestamp + self.settings.job_lease_seconds).returning(IndexRebuild.id))
        if held is None:
            raise RebuildLeaseLost()

    async def heartbeat(self, job: IndexRebuild) -> None:
        """Keep the shadow lease alive without changing published documents."""
        async with self.db.sessions.begin() as session:
            await self.renew(session, job)

    async def process(self, job: IndexRebuild) -> None:
        """Write one surviving original to both indexes or atomically switch a complete target."""
        async with self.db.sessions() as session:
            statement = select(Document).where(*rebuild_documents(job)).order_by(Document.id).limit(1)
            if job.cursor:
                statement = statement.where(Document.id > job.cursor)
            document = await session.scalar(statement)
            profile = await session.get(ChunkProfileRevision, (job.tenant_id, job.kb_id, job.profile_revision))
            last_ordinal = None
            if document:
                last_ordinal = await session.scalar(select(func.max(Chunk.ordinal)).where(Chunk.document_id == document.id))
        if document is None:
            if job.total == 0:
                await self.indexes.ensure_indexes(Scope(job.tenant_id, job.kb_id, "", job.generation))
            await self.publish(job)
            return
        if profile is None:
            raise InvalidDocument("chunk_version_not_found")
        config = version_view(profile)
        sections = await read_original_sections(document, self.settings, lambda: self.heartbeat(job))
        plan = await build_chunk_plan(sections, config, self.settings, self.models,
                                      heartbeat=lambda: self.heartbeat(job), allow_fallback=False)
        parts = plan.rows
        start = last_ordinal + 1 if last_ordinal is not None else 0
        rows = [
            Chunk(id=str(uuid5(UUID(document.id), f"{job.generation}:{ordinal}")), document_id=document.id,
                  generation=job.generation, ordinal=start + ordinal, text=part.text, heading=part.heading,
                  line_start=part.line_start, line_end=part.line_end, locator=part.locator)
            for ordinal, part in enumerate(parts)
        ]
        await self.heartbeat(job)
        await self.indexes.ensure_indexes(Scope(job.tenant_id, job.kb_id, document.department_id, job.generation))
        for offset in range(0, len(rows), self.settings.embed_batch):
            batch = rows[offset:offset + self.settings.embed_batch]
            await self.heartbeat(job)
            vectors = await self.models.embed([row.text for row in batch])
            await self.heartbeat(job)
            await self.indexes.write([Projection.from_chunk(document, row, vector)
                                      for row, vector in zip(batch, vectors, strict=True)])
        async with self.db.sessions.begin() as session:
            await self.renew(session, job)
            session.add_all(rows)
            await session.execute(update(IndexRebuild).where(IndexRebuild.id == job.id).values(
                completed=job.completed + 1, cursor=document.id, status="queued", fence=None, lease_until=0,
            ))

    async def publish(self, job: IndexRebuild) -> None:
        """Switch library and document generations only after every planned document was verified."""
        async with self.db.sessions.begin() as session:
            await self.renew(session, job)
            library = await session.get(KnowledgeBase, (job.tenant_id, job.kb_id))
            count = await session.scalar(select(func.count()).select_from(Document).where(*rebuild_documents(job)))
            if library is None or library.deleted_at or library.active_generation != job.source_generation or count != job.total or job.completed != job.total:
                raise InvalidDocument("rebuild_snapshot_changed")
            chunk_count = select(func.count()).select_from(Chunk).where(
                Chunk.document_id == Document.id, Chunk.generation == job.generation,
            ).scalar_subquery()
            await session.execute(update(Document).where(*rebuild_documents(job)).values(
                generation=job.generation, profile_revision=job.profile_revision, chunk_count=chunk_count, chunk_warning=None,
            ))
            library.active_generation = job.generation
            await session.execute(update(IndexRebuild).where(IndexRebuild.id == job.id).values(
                status="succeeded", fence=None, lease_until=0,
            ))
            append_audit(session, tenant_id=job.tenant_id, department_id=library.department_id, actor_id=None,
                         action="index_publish", target_type="rebuild", target_id=job.id, kb_id=job.kb_id)

    async def run_once(self) -> bool:
        """Advance one rebuild and expose a failure without switching away from the live generation."""
        job = await self.claim()
        if job is None:
            return False
        try:
            try:
                await self.process(job)
            except (DependencyError, InvalidDocument, OSError) as exc:
                code = exc.code if isinstance(exc, DependencyError) else (
                    "original_storage_unavailable" if isinstance(exc, OSError) else str(exc)
                )
                async with self.db.sessions.begin() as session:
                    await self.renew(session, job)
                    await session.execute(update(IndexRebuild).where(IndexRebuild.id == job.id).values(
                        status="failed", error_code=code, fence=None, lease_until=0,
                    ))
                    library = await session.get(KnowledgeBase, (job.tenant_id, job.kb_id))
                    if library:
                        append_audit(session, tenant_id=job.tenant_id, department_id=library.department_id, actor_id=None,
                                     action="index_publish", target_type="rebuild", target_id=job.id,
                                     kb_id=job.kb_id, result=code)
        except RebuildLeaseLost:
            logger.info("Shadow rebuild lease expired for %s", job.id)
        return True
