# Lists and manages knowledge bases scoped to the current tenant and department.

from typing import Annotated
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.dialects.sqlite import insert

from .acl import current_principal, visible_libraries, visible_library
from .audit import audit_actor
from .auth import Principal, now, require_admin, resolve_principal, unauthorized
from .db import Database
from .models import IndexRebuild, KnowledgeBase
from .settings import Settings


class LibraryName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\r\n]+$")]


class LibraryView(BaseModel):
    id: str
    name: str
    active_generation: int
    is_default: bool
    shared: bool
    can_manage: bool


def library_view(db_row: KnowledgeBase, default_id: str, principal: Principal) -> LibraryView:
    """Expose only library identifiers, display labels and current index-generation metadata."""
    return LibraryView(id=db_row.id, name=db_row.name, active_generation=db_row.active_generation,
                       is_default=db_row.id == default_id, shared=db_row.department_id is None,
                       can_manage=principal.is_admin and db_row.department_id in (None, principal.department_id))


async def ensure_default_library(db: Database, settings: Settings) -> None:
    """Give data from the original single-library installation its existing ID and index generation."""
    async with db.sessions.begin() as session:
        await session.execute(insert(KnowledgeBase).values(
            tenant_id=settings.tenant_id, id=settings.kb_id, name=settings.default_library_name,
            active_generation=settings.index_generation, next_generation=settings.index_generation + 1,
        ).on_conflict_do_nothing(index_elements=["tenant_id", "id"]))


async def list_libraries(db: Database, settings: Settings, principal: Principal) -> list[LibraryView]:
    """Return shared and department-owned libraries visible to the account."""
    async with db.sessions() as session:
        if not await current_principal(session, principal):
            raise unauthorized()
        rows = (await session.scalars(select(KnowledgeBase).where(*visible_libraries(principal)).order_by(
            (KnowledgeBase.id != settings.kb_id), KnowledgeBase.name, KnowledgeBase.id,
        ))).all()
    return [library_view(row, settings.kb_id, principal) for row in rows]


async def manage_library(
    db: Database, settings: Settings, principal: Principal, *, kb_id: str | None = None, name: str | None = None,
) -> LibraryView | None:
    """Create, rename or retire a library while preserving audit history and denying retired access."""
    async with db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        current = await resolve_principal(session, principal.token_hash, principal.tenant_id)
        if current is None or current != principal:
            raise unauthorized()
        require_admin(current)
        if kb_id is None and name is not None:
            row = KnowledgeBase(
                tenant_id=principal.tenant_id, id=str(uuid4()), name=name, department_id=principal.department_id,
                active_generation=1, next_generation=2,
            )
            session.add(row)
            audit_actor(session, principal, "knowledge_base_create", "knowledge_base", row.id, kb_id=row.id)
            return library_view(row, settings.kb_id, current)
        row = await visible_library(session, principal, kb_id)
        if row is None or row.department_id not in (None, principal.department_id):
            raise HTTPException(404, "kb_not_found")
        if name is not None:
            row.name = name
            audit_actor(session, principal, "knowledge_base_rename", "knowledge_base", row.id, kb_id=row.id)
            return library_view(row, settings.kb_id, current)
        if kb_id == settings.kb_id:
            raise HTTPException(409, "default_library_required")
        active = await session.scalar(select(IndexRebuild.id).where(
            IndexRebuild.kb_id == kb_id, IndexRebuild.tenant_id == principal.tenant_id,
            IndexRebuild.status.in_(("queued", "running")),
        ).limit(1))
        if active:
            raise HTTPException(409, "rebuild_in_progress")
        row.deleted_at = now()
        audit_actor(session, principal, "knowledge_base_delete", "knowledge_base", row.id)
        return None
