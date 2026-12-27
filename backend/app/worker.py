# Runs the durable single-machine outbox worker for parsing, chunking and dual indexing.

import asyncio
import logging
from dataclasses import dataclass
from uuid import UUID, uuid4, uuid5

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import Scope
from .auth import now
from .chunk_profile import read_chunk_settings
from .chunk_plan import build_chunk_plan
from .db import Database
from .errors import DependencyError
from .indexes import Projection, SearchIndexes
from .model_runtime import ModelRuntime
from .knowledge_bases import ensure_default_library
from .models import Chunk, Document, IngestJob, KnowledgeBase
from .parsing import InvalidDocument, Section
from .rebuild import ShadowWorker, read_original_sections
from .settings import Settings, get_settings

logger = logging.getLogger("kb.worker")


class LeaseLost(RuntimeError):
    """The worker no longer owns the job's fencing token."""


@dataclass(frozen=True, slots=True)
class Lease:
    document_id: str
    fence: str


class Worker:
    """Advance durable ingest jobs, publishing documents after both projections are ready."""

    def __init__(self, settings: Settings, db: Database, indexes: SearchIndexes, models: ModelRuntime) -> None:
        self.settings, self.db, self.indexes, self.models = settings, db, indexes, models
        self.shadow = ShadowWorker(settings, db, indexes, models)

    async def claim(self) -> Lease | None:
        """Atomically claim a due job or recover one whose lease expired."""
        timestamp, fence = now(), str(uuid4())
        available = or_(
            and_(IngestJob.status == "pending", IngestJob.next_at <= timestamp),
            and_(IngestJob.status == "running", IngestJob.lease_until <= timestamp),
        )
        candidate = (
            select(IngestJob.document_id)
            .join(Document, Document.id == IngestJob.document_id)
            .join(KnowledgeBase, and_(
                KnowledgeBase.tenant_id == Document.tenant_id, KnowledgeBase.id == Document.kb_id,
            ))
            .where(
                available, Document.tenant_id == self.settings.tenant_id,
                KnowledgeBase.deleted_at.is_(None), Document.generation == KnowledgeBase.active_generation,
                Document.deleted_at.is_(None),
            )
            .order_by(IngestJob.next_at, IngestJob.document_id)
            .limit(1)
            .scalar_subquery()
        )
        async with self.db.sessions.begin() as session:
            doc_id = await session.scalar(
                update(IngestJob)
                .where(IngestJob.document_id == candidate, available)
                .values(
                    status="running", fence=fence, attempts=IngestJob.attempts + 1,
                    lease_until=timestamp + self.settings.job_lease_seconds,
                )
                .returning(IngestJob.document_id)
            )
        return Lease(doc_id, fence) if doc_id else None

    async def renew(self, session: AsyncSession, lease: Lease) -> None:
        """Fence each SQL write and extend the lease before external work."""
        timestamp = now()
        doc_id = await session.scalar(
            update(IngestJob)
            .where(
                IngestJob.document_id == lease.document_id, IngestJob.fence == lease.fence,
                IngestJob.status == "running", IngestJob.lease_until > timestamp,
            )
            .values(lease_until=timestamp + self.settings.job_lease_seconds)
            .returning(IngestJob.document_id)
        )
        if doc_id is None:
            raise LeaseLost

    async def update_document(self, lease: Lease, **values) -> None:
        """Commit one visible stage transition under the current job lease."""
        async with self.db.sessions.begin() as session:
            await self.renew(session, lease)
            if values:
                await session.execute(update(Document).where(Document.id == lease.document_id).values(**values))

    async def parse_original(self, doc: Document, lease: Lease) -> list[Section]:
        """Keep ownership while a multi-page scan is recognized off the event loop."""
        return await read_original_sections(doc, self.settings, lambda: self.update_document(lease))

    async def finish(self, lease: Lease, stage: str, code: str | None, retry: bool = False) -> None:
        """Atomically publish completion or record a terminal or retriable stage error."""
        async with self.db.sessions.begin() as session:
            await self.renew(session, lease)
            await session.execute(
                update(Document).where(Document.id == lease.document_id)
                .values({stage: "failed" if code else "succeeded", "error_code": code})
            )
            await session.execute(
                update(IngestJob).where(IngestJob.document_id == lease.document_id).values(
                    status="pending" if retry else ("failed" if code else "succeeded"),
                    next_at=now() + self.settings.job_retry_seconds if retry else 0,
                    fence=None, lease_until=0,
                )
            )

    async def process(self, lease: Lease) -> None:
        """Parse the original and reuse durable chunks when indexing needs to retry."""
        stage = "parse_status"
        try:
            async with self.db.sessions() as session:
                doc = await session.get(Document, lease.document_id)
            if doc is None:
                raise LeaseLost
            if doc.chunk_status != "succeeded":
                async with self.db.sessions() as session:
                    profile = await read_chunk_settings(session, self.settings.model_copy(update={"kb_id": doc.kb_id}))
                await self.update_document(lease, parse_status="running", error_code=None)
                sections = await self.parse_original(doc, lease)
                stage = "chunk_status"
                await self.update_document(lease, parse_status="succeeded", chunk_status="running")
                plan = await build_chunk_plan(sections, profile, self.settings, self.models,
                                              heartbeat=lambda: self.update_document(lease))
                rows = plan.rows
                async with self.db.sessions.begin() as session:
                    await self.renew(session, lease)
                    for ordinal, row in enumerate(rows):
                        session.add(
                            Chunk(
                                id=str(uuid5(UUID(doc.id), str(ordinal))), document_id=doc.id, ordinal=ordinal,
                                text=row.text, heading=row.heading, line_start=row.line_start, line_end=row.line_end,
                                locator=row.locator, generation=doc.generation,
                            )
                        )
                    await session.execute(
                        update(Document).where(Document.id == doc.id)
                        .values(chunk_status="succeeded", chunk_count=len(rows), profile_revision=profile.revision,
                                chunk_warning=plan.warning)
                    )

            stage = "vector_status"
            await self.update_document(lease, vector_status="running", error_code=None)
            await self.indexes.ensure_indexes(Scope(doc.tenant_id, doc.kb_id, doc.department_id, doc.generation))
            async with self.db.sessions() as session:
                chunks = (await session.scalars(
                    select(Chunk).where(Chunk.document_id == doc.id, Chunk.generation == doc.generation).order_by(Chunk.ordinal)
                )).all()
            for start in range(0, len(chunks), self.settings.embed_batch):
                await self.update_document(lease)
                batch = chunks[start:start + self.settings.embed_batch]
                vectors = await self.models.embed([chunk.text for chunk in batch])
                await self.update_document(lease)
                await self.indexes.write([
                    Projection.from_chunk(doc, chunk, vector)
                    for chunk, vector in zip(batch, vectors, strict=True)
                ])
            await self.finish(lease, stage, None)
        except InvalidDocument as exc:
            await self.finish(lease, stage, str(exc))
        except OSError:
            await self.finish(lease, stage, "original_storage_unavailable", retry=True)
        except DependencyError as exc:
            await self.finish(lease, stage, exc.code, retry=True)

    async def run_once(self) -> bool:
        """Process one queued job and leave lost leases to their current worker."""
        lease = await self.claim()
        if lease is None:
            return await self.shadow.run_once()
        try:
            await self.process(lease)
        except LeaseLost:
            logger.info("Ingest lease expired for %s", lease.document_id)
        return True


async def main() -> None:
    """Poll the SQL outbox until the operator stops the worker."""
    settings = get_settings()
    db = Database(settings)
    indexes, models = SearchIndexes(settings), ModelRuntime(settings)
    worker = Worker(settings, db, indexes, models)
    try:
        await ensure_default_library(db, settings)
        logger.info("Document ingest worker started")
        while True:
            try:
                if await worker.run_once():
                    continue
            except Exception as exc:
                logger.error("Ingest iteration failed (%s); abandoned leases can be reclaimed.", type(exc).__name__)
            await asyncio.sleep(settings.worker_poll_seconds)
    finally:
        try:
            await indexes.close()
        finally:
            await models.close()
            await db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
