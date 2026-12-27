# Applies the department ACL to documents, citations, and user-owned sessions.

from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import Principal, resolve_principal
from .models import Chunk, Conversation, Department, Document, DocumentTag, KnowledgeBase, PermissionEpoch, TagPolicy
from .settings import Settings


@dataclass(frozen=True, slots=True)
class Scope:
    tenant_id: str
    kb_id: str
    department_id: str
    generation: int
    owner_departments: tuple[str, ...] = ()
    permission_epoch: int = 0
    graph_enabled: bool = False

    @classmethod
    def from_principal(cls, principal: Principal, settings: Settings) -> "Scope":
        """Build all index filters from the validated identity and server configuration."""
        return cls(principal.tenant_id, settings.kb_id, principal.department_id, settings.index_generation)


@dataclass(frozen=True, slots=True)
class Evidence:
    chunk: Chunk
    filename: str


def department_ancestors(tenant_id: str, department_id: str):
    """Traverse only explicitly inheritable edges, with UNION for defensive cycle termination."""
    tree = select(Department.id, Department.parent_id, Department.inherits_parent).where(
        Department.id == department_id, Department.tenant_id == tenant_id,
    ).cte(recursive=True)
    return tree.union(select(Department.id, Department.parent_id, Department.inherits_parent)
                      .join(tree, Department.id == tree.c.parent_id)
                      .where(Department.tenant_id == tenant_id, tree.c.inherits_parent.is_(True)))


def department_subtree(tenant_id: str, department_id: str):
    """Select the structural administration scope regardless of content inheritance."""
    tree = select(Department.id).where(Department.id == department_id, Department.tenant_id == tenant_id).cte(recursive=True)
    return tree.union(select(Department.id).join(tree, Department.parent_id == tree.c.id)
                      .where(Department.tenant_id == tenant_id))


async def permission_revision(session: AsyncSession, tenant_id: str) -> int:
    """Return the current authorization version, including databases with no edited policy."""
    return await session.scalar(select(PermissionEpoch.revision).filter_by(tenant_id=tenant_id)) or 0


async def bump_permissions(session: AsyncSession, tenant_id: str) -> None:
    """Advance the authorization version in the same transaction as the change."""
    await session.execute(insert(PermissionEpoch).values(tenant_id=tenant_id, revision=1)
                          .on_conflict_do_update(index_elements=["tenant_id"],
                                                 set_={"revision": PermissionEpoch.revision + 1}))


def visible_documents(scope: Scope) -> tuple[ColumnElement[bool], ...]:
    """Require department inheritance and an allow on each tag, with deny taking precedence."""
    lineage = department_ancestors(scope.tenant_id, scope.department_id)
    departments = select(lineage.c.id)
    applicable = or_(TagPolicy.department_id == scope.department_id,
                     and_(TagPolicy.inherit_to_children.is_(True), TagPolicy.department_id.in_(departments)))

    def policy(effect: str):
        return select(TagPolicy.tag_id).where(
            TagPolicy.tag_id == DocumentTag.tag_id, applicable, TagPolicy.effect == effect,
        ).correlate(DocumentTag).exists()

    blocked = select(DocumentTag.tag_id).where(
        DocumentTag.document_id == Document.id, or_(policy("deny"), ~policy("allow")),
    ).correlate(Document).exists()
    return (
        Document.tenant_id == scope.tenant_id,
        Document.kb_id == scope.kb_id,
        Document.deleted_at.is_(None),
        Document.department_id.in_(departments),
        ~blocked,
    )


def active_documents(scope: Scope) -> tuple[ColumnElement[bool], ...]:
    """Limit evidence to documents published into the current index generation."""
    return (*visible_documents(scope), Document.generation == scope.generation, Document.vector_status == "succeeded")


def owned_sessions(principal: Principal, scope: Scope) -> tuple[ColumnElement[bool], ...]:
    """Prevent session reads across accounts or previous department memberships."""
    return (
        Conversation.owner_id == principal.user_id,
        Conversation.tenant_id == scope.tenant_id,
        Conversation.department_id == scope.department_id,
        Conversation.kb_id == scope.kb_id,
    )


def visible_libraries(principal: Principal) -> tuple[ColumnElement[bool], ...]:
    """Allow shared libraries and libraries owned by departments in the effective lineage."""
    lineage = department_ancestors(principal.tenant_id, principal.department_id)
    return (
        KnowledgeBase.tenant_id == principal.tenant_id, KnowledgeBase.deleted_at.is_(None),
        or_(KnowledgeBase.department_id.is_(None), KnowledgeBase.department_id.in_(select(lineage.c.id))),
    )


async def visible_library(session: AsyncSession, principal: Principal, kb_id: str) -> KnowledgeBase | None:
    """Read an active library row after applying the authenticated department's membership rule."""
    return await session.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id, *visible_libraries(principal)))


async def current_principal(session: AsyncSession, principal: Principal, scope: Scope | None = None) -> bool:
    """Recheck bearer validity, account status, and the original department scope."""
    if await resolve_principal(session, principal.token_hash, principal.tenant_id) != principal:
        return False
    return scope is None or await visible_library(session, principal, scope.kb_id) is not None


async def load_evidence(
    session: AsyncSession, scope: Scope, chunk_ids: list[str], *, current_chunks: bool = False,
) -> dict[str, Evidence]:
    """Fetch only currently visible and published evidence referenced by retrieval."""
    if not chunk_ids:
        return {}
    # Already admitted runs keep their generation snapshot across an atomic cutover.
    # SQL still rechecks whether the source document is published and visible now.
    published = (*visible_documents(scope), Document.vector_status == "succeeded")
    generation_filter = (or_(Chunk.generation == scope.generation, Chunk.generation.is_(None)),) if current_chunks else ()
    rows = await session.execute(
        select(Chunk, Document.filename)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_(chunk_ids), *published, *generation_filter)
    )
    return {chunk.id: Evidence(chunk, filename) for chunk, filename in rows}
