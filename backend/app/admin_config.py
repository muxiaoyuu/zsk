# Manages knowledge-base chunk profiles, encrypted model connection settings and safe probes.

import asyncio
from time import perf_counter
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, StringConstraints, model_validator
from sqlalchemy import select, text, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import Scope, visible_documents, visible_library
from .audit import audit_actor
from .auth import Principal, now, require_admin, resolve_principal, unauthorized
from .chunk_profile import ChunkParameters, ChunkSettings, ChunkVersion, read_chunk_settings, version_view
from .chunk_plan import build_chunk_plan
from .db import Database
from .errors import DependencyError
from .model_connections import approved_url, key_cipher, normalize_url, saved_target
from .model_runtime import ModelProtocol, ModelPurpose, ModelRuntime, default_target
from .models import ChunkProfile, ChunkProfileRevision, ConfigAudit, Document, IndexRebuild, ModelConnection
from .parsing import InvalidDocument, Section, parse_document
from .rebuild import RebuildView, queue_rebuild, read_original_sections
from .reranking import truncate_utf8
from .settings import Settings

PURPOSES: tuple[ModelPurpose, ...] = ("chat", "embed", "rerank")
KEY_MASK = "••••••••"


class ChunkPreviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, min_length=1, max_length=262_144)
    format: Literal["txt", "markdown"] | None = None
    document_id: UUID | None = None
    start: int = Field(default=1, ge=1)
    end: int | None = Field(default=None, ge=1)
    parameters: ChunkParameters | None = None

    @model_validator(mode="after")
    def check_source(self) -> Self:
        """Accept exactly one pasted sample or an authorized saved document range."""
        if self.document_id is None:
            if self.text is None or self.format is None or self.start != 1 or self.end is not None:
                raise ValueError("chunk_preview_source_required")
        elif self.text is not None or self.format is not None or (self.end is not None and self.end < self.start):
            raise ValueError("chunk_preview_invalid_range")
        return self


class ChunkRollback(BaseModel):
    revision: int = Field(ge=0, strict=True)
    target_revision: int = Field(ge=0, strict=True)


class PreviewChunk(BaseModel):
    ordinal: int
    excerpt: str
    byte_size: int
    heading: str | None
    line_start: int
    line_end: int
    token_count: int | None = None
    locator: dict | None = None


class ChunkPreview(BaseModel):
    parameters: ChunkParameters
    chunk_count: int
    items: list[PreviewChunk]
    warning_code: str | None = None


class ModelSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: HttpUrl
    protocol: ModelProtocol = "ollama"
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    revision: int = Field(ge=0, strict=True)
    key_action: Literal["keep", "replace", "clear"] = "keep"
    api_key: SecretStr | None = None

    @model_validator(mode="after")
    def validate_key(self) -> Self:
        """Accept only explicit key changes and HTTP-header-safe input."""
        if self.key_action != "replace":
            if self.api_key is not None:
                raise ValueError("api_key_requires_replace")
            return self
        value = self.api_key.get_secret_value() if self.api_key else ""
        if not (1 <= len(value) <= 2048 and all(33 <= ord(char) <= 126 for char in value)):
            raise ValueError("invalid_api_key")
        return self


class ModelView(BaseModel):
    purpose: ModelPurpose
    protocol: ModelProtocol
    base_url: str
    model: str
    revision: int
    key_configured: bool
    key_mask: str | None
    key_updated_at: int | None


class ProbeResult(BaseModel):
    ok: bool
    code: str | None
    elapsed_ms: int
    revision: int


async def write_revision(session: AsyncSession, table, identity: dict, revision: int, values: dict) -> None:
    """Write exactly one configuration revision, protecting concurrent editors."""
    values = {**values, "revision": revision + 1}
    if revision == 0:
        stmt = insert(table).values(**identity, **values).on_conflict_do_nothing(index_elements=list(identity))
    else:
        stmt = update(table).filter_by(**identity, revision=revision).values(**values)
    if await session.scalar(stmt.returning(table.revision)) is None:
        raise HTTPException(409, "admin_config_conflict")


class AdminConfig:
    """Access the server-selected knowledge base on behalf of a live administrator."""

    def __init__(self, db: Database, settings: Settings, principal: Principal, models: ModelRuntime):
        self.db, self.settings, self.principal, self.runtime = db, settings, principal, models
        self.identity = {"tenant_id": principal.tenant_id, "kb_id": settings.kb_id}

    async def check_admin(self, session: AsyncSession) -> None:
        """Recheck the bearer and administrator role before accessing configuration."""
        current = await resolve_principal(session, self.principal.token_hash, self.settings.tenant_id)
        if current is None or current != self.principal:
            raise unauthorized()
        require_admin(current)
        library = await visible_library(session, self.principal, self.settings.kb_id)
        if library is None or library.department_id not in (None, self.principal.department_id):
            raise HTTPException(404, "kb_not_found")

    def audit(self, session: AsyncSession, action: str, target: str, outcome: str = "ok") -> None:
        """Append configuration activity without storing prompts, URLs or keys."""
        session.add(ConfigAudit(
            **self.identity, actor_id=self.principal.user_id, action=action,
            target=target, outcome=outcome, created_at=now(),
        ))
        audit_actor(session, self.principal, action, "configuration", target, kb_id=self.settings.kb_id, result=outcome)

    async def chunks(self) -> ChunkSettings:
        """Get the current parameters and their revision for editing."""
        async with self.db.sessions() as session:
            await self.check_admin(session)
            return await read_chunk_settings(session, self.settings)

    async def save_chunks(self, payload: ChunkSettings) -> ChunkSettings:
        """Commit settings seen by subsequent worker jobs and append an audit entry."""
        async with self.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await self.check_admin(session)
            return await self.publish_chunk_profile(session, payload)

    async def publish_chunk_profile(
        self, session: AsyncSession, payload: ChunkSettings, restored_from: int | None = None,
    ) -> ChunkSettings:
        """Write a mutable head and immutable version under the same writer lock."""
        if await session.scalar(select(IndexRebuild.id).filter_by(**self.identity).where(
            IndexRebuild.status.in_(("queued", "running")),
        ).limit(1)):
            raise HTTPException(409, "rebuild_in_progress")
        current = await read_chunk_settings(session, self.settings)
        if await session.get(ChunkProfileRevision, (*self.identity.values(), current.revision)) is None:
            session.add(ChunkProfileRevision(**self.identity, **current.model_dump(), created_at=now()))
        params = payload.model_dump(exclude={"revision"})
        await write_revision(session, ChunkProfile, self.identity, payload.revision, params)
        updated = ChunkSettings(**params, revision=payload.revision + 1)
        session.add(ChunkProfileRevision(
            **self.identity, **updated.model_dump(), created_at=now(), restored_from=restored_from,
        ))
        self.audit(session, "chunk_rollback" if restored_from is not None else "chunk_save", "chunk")
        return updated

    async def chunk_versions(self) -> list[ChunkVersion]:
        """List the current and saved versions of the selected library."""
        async with self.db.sessions() as session:
            await self.check_admin(session)
            current = await read_chunk_settings(session, self.settings)
            rows = (await session.scalars(select(ChunkProfileRevision).filter_by(**self.identity)
                                          .order_by(ChunkProfileRevision.revision.desc()))).all()
        return [version_view(row) for row in rows] or [ChunkVersion(**current.model_dump())]

    async def rollback_chunks(self, payload: ChunkRollback) -> ChunkSettings:
        """Create a new head with values copied from a previous immutable version."""
        async with self.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await self.check_admin(session)
            current = await read_chunk_settings(session, self.settings)
            if payload.revision != current.revision:
                raise HTTPException(409, "admin_config_conflict")
            target = await session.get(ChunkProfileRevision, (*self.identity.values(), payload.target_revision))
            if target is None or target.revision >= current.revision:
                raise HTTPException(404, "chunk_version_not_found")
            original = version_view(target)
            new = ChunkSettings(**original.model_dump(exclude={"revision", "restored_from", "created_at"}),
                                revision=current.revision)
            return await self.publish_chunk_profile(session, new, target.revision)

    async def queue_rebuild(self) -> RebuildView:
        """Stage a shadow generation using the currently saved chunk settings."""
        async with self.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await self.check_admin(session)
            job = await queue_rebuild(session, self.settings)
            self.audit(session, "index_rebuild", "chunk")
            return job

    async def rebuilds(self) -> list[RebuildView]:
        """Read recent shadow rebuilds for this administrator's selected library."""
        async with self.db.sessions() as session:
            await self.check_admin(session)
            jobs = (await session.scalars(select(IndexRebuild).filter_by(**self.identity)
                                          .order_by(IndexRebuild.generation.desc()).limit(20))).all()
        return [RebuildView.model_validate(job) for job in jobs]

    async def preview_document(self, document_id: UUID) -> Document:
        """Authorize original-byte reads and recheck visibility before returning excerpts."""
        scope = Scope.from_principal(self.principal, self.settings)
        async with self.db.sessions() as session:
            await self.check_admin(session)
            row = await session.scalar(select(Document).where(Document.id == str(document_id), *visible_documents(scope)))
            if row is None:
                raise HTTPException(404, "document_not_found")
            return row

    async def preview_sections(self, payload: ChunkPreviewQuery) -> list[Section]:
        """Select up to twenty PDF pages or one hundred logical lines from the source."""
        if payload.document_id is None:
            sample = (payload.text or "").encode("utf-8")
            if len(sample) > self.settings.chunk_preview_limit_bytes:
                raise HTTPException(413, "chunk_preview_sample_too_large")
            return await asyncio.to_thread(parse_document, sample, payload.format, self.settings)
        doc = await self.preview_document(payload.document_id)
        span = 20 if doc.format == "pdf" else 100
        upper = payload.end if payload.end is not None else payload.start + span - 1
        if upper - payload.start >= span:
            raise HTTPException(422, "chunk_preview_invalid_range")

        async def heartbeat() -> None:
            await self.preview_document(payload.document_id)

        sections = await read_original_sections(doc, self.settings, heartbeat)
        if doc.format == "pdf":
            selected = [section for section in sections
                        if section.locator and payload.start <= section.locator["page_no"] <= upper]
        else:
            selected = []
            for section in sections:
                lines = section.text.splitlines(keepends=True)
                start = max(payload.start - section.line_start, 0)
                stop = upper - section.line_start + 1
                if 0 <= start < min(stop, len(lines)):
                    selected.append(Section("".join(lines[start:stop]), section.heading, section.line_start + start,
                                            section.locator))
        if not selected:
            raise HTTPException(422, "chunk_preview_invalid_range")
        if sum(len(section.text.encode()) for section in selected) > self.settings.chunk_preview_limit_bytes:
            raise HTTPException(413, "chunk_preview_sample_too_large")
        return selected

    async def preview(self, payload: ChunkPreviewQuery) -> ChunkPreview:
        """Preview the same chunk plan used by ingestion and the shadow rebuild."""
        current = await self.chunks()
        params = payload.parameters or ChunkParameters(**current.model_dump(exclude={"revision"}))
        try:
            sections = await self.preview_sections(payload)
            plan = await build_chunk_plan(sections, params, self.settings, self.runtime)
        except UnicodeError:
            raise HTTPException(422, "invalid_or_empty_text") from None
        except InvalidDocument as exc:
            raise HTTPException(422, str(exc)) from None
        except OSError:
            raise HTTPException(503, "original_storage_unavailable") from None
        if payload.document_id:
            await self.preview_document(payload.document_id)
        return ChunkPreview(parameters=params, chunk_count=len(plan.rows), warning_code=plan.warning, items=[
            PreviewChunk(ordinal=index, excerpt=truncate_utf8(row.text, 240), byte_size=len(row.text.encode("utf-8")),
                         heading=row.heading, line_start=row.line_start, line_end=row.line_end,
                         token_count=row.token_count, locator=row.locator)
            for index, row in enumerate(plan.rows, 1)
        ])

    def model_view(self, purpose: ModelPurpose, row: ModelConnection | None) -> ModelView:
        """Return connection metadata and a fixed mask independent of the secret length."""
        fallback = default_target(self.settings, purpose)
        return ModelView(
            purpose=purpose, base_url=row.base_url if row else normalize_url(fallback.base_url),
            protocol=row.protocol if row else fallback.protocol,
            model=row.model if row else fallback.model, revision=row.revision if row else 0,
            key_configured=bool(row and row.key_ciphertext), key_mask=KEY_MASK if row and row.key_ciphertext else None,
            key_updated_at=row.key_updated_at if row else None,
        )

    async def models(self) -> list[ModelView]:
        """List metadata for the three configured model purposes."""
        async with self.db.sessions() as session:
            await self.check_admin(session)
            return [
                self.model_view(purpose, await session.get(ModelConnection, {**self.identity, "purpose": purpose}))
                for purpose in PURPOSES
            ]

    async def save_model(self, purpose: ModelPurpose, payload: ModelSave) -> ModelView:
        """Apply explicit key changes and prevent an existing key from following a changed URL."""
        local = approved_url(payload.base_url, self.settings, purpose, payload.protocol)
        identity = {**self.identity, "purpose": purpose}
        base_url = normalize_url(payload.base_url)
        async with self.db.sessions.begin() as session:
            await self.check_admin(session)
            row = await session.get(ModelConnection, identity)
            if payload.revision != (row.revision if row else 0):
                raise HTTPException(409, "admin_config_conflict")
            encrypted = row.key_ciphertext if row else None
            version = row.key_version if row else None
            changed = row.key_updated_at if row else None
            if payload.key_action == "replace":
                version = self.settings.model_fernet_active_version
                try:
                    cipher = key_cipher(self.settings, version)
                except DependencyError as exc:
                    raise HTTPException(503, exc.code) from None
                encrypted = cipher.encrypt(payload.api_key.get_secret_value().encode()).decode()
                changed = now()
            elif payload.key_action == "clear":
                encrypted, version, changed = None, None, now()
            elif row and encrypted and (row.base_url != base_url or row.protocol != payload.protocol):
                raise HTTPException(422, "model_key_action_required")
            if not local and not encrypted:
                raise HTTPException(422, "model_key_required")
            values = {
                "base_url": base_url, "model": payload.model, "protocol": payload.protocol, "key_ciphertext": encrypted,
                "key_version": version, "key_updated_at": changed,
            }
            await write_revision(session, ModelConnection, identity, payload.revision, values)
            self.audit(session, "model_save", purpose, f"{payload.key_action}:{payload.protocol}")
        return self.model_view(purpose, ModelConnection(**identity, **values, revision=payload.revision + 1))

    async def test_model(self, purpose: ModelPurpose, runtime: ModelRuntime) -> ProbeResult:
        """Probe a saved revision with synthetic data and return only a safe code and timing."""
        async with self.db.sessions() as session:
            await self.check_admin(session)
            row = await session.get(ModelConnection, {**self.identity, "purpose": purpose})
        start = perf_counter()
        code = None
        view = self.model_view(purpose, row)
        try:
            await runtime.probe(purpose, saved_target(self.settings, purpose, row))
        except DependencyError as exc:
            code = exc.code
        async with self.db.sessions.begin() as session:
            await self.check_admin(session)
            self.audit(session, "model_test", purpose, code or "ok")
        return ProbeResult(ok=code is None, code=code, elapsed_ms=round((perf_counter() - start) * 1000),
                           revision=view.revision)
