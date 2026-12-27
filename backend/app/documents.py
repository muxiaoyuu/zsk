# Accepts supported uploads and lists documents visible to the authenticated department.

import hashlib
from pathlib import Path, PurePosixPath
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from .acl import Scope, bump_permissions, current_principal, visible_documents, visible_library
from .audit import audit_actor
from .auth import Principal, now, require_admin, resolve_principal, unauthorized
from .db import Database
from .models import Document, IndexRebuild, IngestJob
from .parsing import FORMATS, LEGACY_FORMATS
from .settings import Settings


class DocumentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    kb_id: str
    format: str
    byte_size: int
    parse_status: str
    chunk_status: str
    vector_status: str
    error_code: str | None
    chunk_warning: str | None = None
    chunk_count: int
    created_at: int
    can_manage: bool = False


class DocumentPage(BaseModel):
    items: list[DocumentView]
    next_cursor: str | None


class DocumentName(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


def document_view(row: Document, principal: Principal) -> DocumentView:
    """Expose management affordances only for eligible documents."""
    view = DocumentView.model_validate(row)
    view.can_manage = principal.is_admin and row.department_id == principal.department_id
    return view


def original_path(settings: Settings, document_id: str) -> Path:
    """Use a server-assigned UUID as the only filename component on disk."""
    return settings.originals_dir / f"{UUID(document_id)}.bin"


async def upload_document(
    db: Database, settings: Settings, principal: Principal, file: UploadFile, idempotency_key: str | None,
    scope: Scope | None = None,
) -> Document:
    """Store a bounded original file and atomically enqueue it with its SQL metadata."""
    scope = scope or Scope.from_principal(principal, settings)
    if idempotency_key and scope.kb_id != settings.kb_id:
        idempotency_key = hashlib.sha256(f"{scope.kb_id}:{idempotency_key}".encode()).hexdigest()
    filename = PurePosixPath((file.filename or "").replace("\\", "/")).name
    extension = PurePosixPath(filename).suffix.lower()
    if extension in LEGACY_FORMATS:
        raise HTTPException(415, "legacy_format_unsupported")
    kind = FORMATS.get(extension)
    if not kind:
        raise HTTPException(415, "unsupported_format")
    if len(filename) > 255 or any(ord(char) < 32 for char in filename):
        raise HTTPException(422, "invalid_filename")
    binary = kind not in ("txt", "markdown")
    limit = settings.binary_upload_limit_bytes if binary else settings.upload_limit_bytes
    try:
        data = await file.read(limit + 1)
    finally:
        await file.close()
    if len(data) > limit:
        raise HTTPException(413, "file_too_large")
    if not data:
        raise HTTPException(422, "empty_file" if binary else "invalid_text_file")
    if kind == "pdf" and not data.startswith(b"%PDF-"):
        raise HTTPException(422, "invalid_pdf_file")
    if kind == "docx" and not data.startswith(b"PK\x03\x04"):
        raise HTTPException(422, "invalid_docx_file")
    if kind in ("xlsx", "pptx") and not data.startswith(b"PK\x03\x04"):
        raise HTTPException(422, "invalid_office_file")
    if kind == "image":
        magic = b"\x89PNG\r\n\x1a\n" if extension == ".png" else b"\xff\xd8\xff"
        if not data.startswith(magic):
            raise HTTPException(422, "invalid_image")
    if kind in ("txt", "markdown") and data.startswith(b"%PDF-"):
        raise HTTPException(422, "invalid_text_file")
    digest = hashlib.sha256(data).hexdigest()

    async def existing_document() -> Document | None:
        async with db.sessions() as session:
            if not await current_principal(session, principal, scope):
                raise unauthorized()
            if idempotency_key is None:
                return None
            existing = await session.scalar(
                select(Document).where(
                    Document.uploader_id == principal.user_id, Document.idempotency_key == idempotency_key,
                    *visible_documents(scope),
                )
            )
            if existing and (existing.sha256, existing.upload_filename or existing.filename) != (digest, filename):
                raise HTTPException(409, "idempotency_key_body_mismatch")
            return existing

    existing = await existing_document()
    if existing:
        return existing
    doc = Document(
        id=str(uuid4()), tenant_id=scope.tenant_id, kb_id=scope.kb_id, department_id=scope.department_id,
        uploader_id=principal.user_id, filename=filename, upload_filename=filename, format=kind, sha256=digest, byte_size=len(data),
        idempotency_key=idempotency_key, generation=scope.generation, parse_status="pending",
        chunk_status="pending", vector_status="pending", chunk_count=0, created_at=now(),
    )
    path = original_path(settings, doc.id)
    written = False
    try:
        with path.open("xb") as original:
            written = True
            original.write(data)
        async with db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            if not await current_principal(session, principal):
                raise unauthorized()
            library = await visible_library(session, principal, scope.kb_id)
            if library is None:
                raise HTTPException(404, "kb_not_found")
            if await session.scalar(select(IndexRebuild.id).where(
                IndexRebuild.tenant_id == scope.tenant_id, IndexRebuild.kb_id == scope.kb_id,
                IndexRebuild.status.in_(("queued", "running")),
            ).limit(1)):
                raise HTTPException(409, "rebuild_in_progress")
            doc.generation = library.active_generation
            session.add(doc)
            await session.flush()
            session.add(
                IngestJob(document_id=doc.id, status="pending", attempts=0, lease_until=0, next_at=now())
            )
    except Exception as exc:
        if written:
            path.unlink(missing_ok=True)
        if isinstance(exc, IntegrityError) and idempotency_key:
            existing = await existing_document()
            if existing:
                return existing
            raise HTTPException(409, "idempotency_key_conflict") from exc
        if isinstance(exc, OSError):
            raise HTTPException(503, "original_storage_unavailable") from exc
        raise
    return doc


async def list_documents(
    db: Database, settings: Settings, principal: Principal, cursor: str | None, limit: int,
    scope: Scope | None = None,
) -> DocumentPage:
    """Read a department-scoped document page with durable processing states."""
    scope = scope or Scope.from_principal(principal, settings)
    statement = select(Document).where(*visible_documents(scope))
    if cursor:
        statement = statement.where(Document.id > cursor)
    async with db.sessions() as session:
        if not await current_principal(session, principal, scope):
            raise unauthorized()
        rows = (await session.scalars(statement.order_by(Document.id).limit(limit + 1))).all()
    return DocumentPage(
        items=[document_view(row, principal) for row in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


async def read_document(db: Database, principal: Principal, scope: Scope, document_id: str) -> DocumentView:
    """Read one document's metadata under the same current ACL as search."""
    async with db.sessions() as session:
        await session.execute(text("BEGIN"))
        if not await current_principal(session, principal, scope):
            raise unauthorized()
        row = await session.scalar(select(Document).where(Document.id == document_id, *visible_documents(scope)))
        if row is None:
            raise HTTPException(404, "document_not_found")
        return document_view(row, principal)


async def manage_document(
    db: Database, principal: Principal, scope: Scope, document_id: str, *, filename: str | None = None,
) -> DocumentView | None:
    """Rename or retire a managed document and revoke its evidence in the same transaction."""
    async with db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        current = await resolve_principal(session, principal.token_hash, scope.tenant_id)
        if current is None or current != principal:
            raise unauthorized()
        require_admin(current)
        if not await visible_library(session, current, scope.kb_id):
            raise HTTPException(404, "kb_not_found")
        row = await session.scalar(select(Document).where(
            Document.id == document_id, Document.department_id == scope.department_id, *visible_documents(scope),
        ))
        if row is None:
            raise HTTPException(404, "document_not_found")
        if await session.scalar(select(IndexRebuild.id).where(
            IndexRebuild.tenant_id == scope.tenant_id, IndexRebuild.kb_id == scope.kb_id,
            IndexRebuild.status.in_(("queued", "running")),
        ).limit(1)):
            raise HTTPException(409, "rebuild_in_progress")
        if filename is not None:
            if any(char in filename for char in "/\\") or any(ord(char) < 32 or ord(char) == 127 for char in filename):
                raise HTTPException(422, "invalid_filename")
            if PurePosixPath(filename).suffix.lower() != PurePosixPath(row.filename).suffix.lower():
                raise HTTPException(422, "document_extension_changed")
            if filename != row.filename:
                row.filename = filename
                audit_actor(session, current, "document_rename", "document", row.id, kb_id=scope.kb_id)
            return document_view(row, current)
        row.deleted_at = now()
        await session.execute(delete(IngestJob).where(IngestJob.document_id == row.id))
        await bump_permissions(session, scope.tenant_id)
        audit_actor(session, current, "document_delete", "document", row.id, kb_id=scope.kb_id)
        return None
