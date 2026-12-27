# Manages a department subtree and applies library-scoped document tag policies.

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import bump_permissions, department_subtree, visible_documents, visible_library
from .audit import audit_actor
from .evaluation_access import evaluation_admin
from .graph import GraphContext
from .models import (AccessTag, AuthSession, Conversation, Department, Document, DocumentTag, KnowledgeBase,
                     TagPolicy, User)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\r\n]+$")]
TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\r\n]+$")]


class DepartmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    parent_id: UUID | None = None
    inherits_parent: bool = True


class DepartmentView(BaseModel):
    id: str
    name: str
    parent_id: str | None
    inherits_parent: bool


class MemberInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department_id: UUID
    active: bool


class MemberView(BaseModel):
    id: str
    username: str
    department_id: str
    is_admin: bool
    active: bool


class TagInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: TagName
    department_id: UUID | None = None


class TagRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department_id: UUID
    effect: Literal["allow", "deny"]
    inherit_to_children: bool = False


class RulesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: list[TagRule] = Field(max_length=200)


class TagView(BaseModel):
    id: str
    name: str
    department_id: str
    rules: list[TagRule]


class AssignedTags(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag_ids: list[UUID] = Field(max_length=30)


class TaggedDocumentView(BaseModel):
    id: str
    filename: str
    department_id: str
    tag_ids: list[str]


class AccessView(BaseModel):
    root_id: str
    departments: list[DepartmentView]
    members: list[MemberView]
    tags: list[TagView]
    documents: list[TaggedDocumentView]
    next_offset: int | None


class AccessPreview(BaseModel):
    library_visible: bool
    document_visible: bool
    index_ready: bool


class AccessAdmin:
    """Limit changes to the caller's current tenant, library and structural subtree."""

    def __init__(self, ctx: GraphContext):
        self.ctx = ctx
        self.scope = ctx.scope

    @property
    def subtree(self):
        tree = department_subtree(self.scope.tenant_id, self.scope.department_id)
        return select(tree.c.id)

    @asynccontextmanager
    async def transaction(self, *, write: bool = False) -> AsyncIterator[AsyncSession]:
        """Pin reads and serialize policy writes before checking live administrative scope."""
        async with self.ctx.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))
            await evaluation_admin(session, self.ctx)
            yield session

    async def change(self, session: AsyncSession, action: str, kind: str, identifier: str, *, global_scope=False) -> None:
        """Commit a policy epoch change and its audit entry with the affected rows."""
        await bump_permissions(session, self.scope.tenant_id)
        audit_actor(session, self.ctx.principal, action, kind, identifier,
                    kb_id=None if global_scope else self.scope.kb_id)

    async def department(self, session: AsyncSession, department_id: str) -> Department:
        """Resolve a node within the administrator's structural subtree."""
        row = await session.scalar(select(Department).where(Department.id == department_id, Department.id.in_(self.subtree)))
        if row is None:
            raise HTTPException(404, "department_not_found")
        return row

    def department_view(self, row: Department) -> DepartmentView:
        return DepartmentView(id=row.id, name=row.name, parent_id=None if row.id == self.scope.department_id else row.parent_id,
                              inherits_parent=row.inherits_parent)

    async def snapshot(self, offset: int, limit: int) -> AccessView:
        """Return administration metadata for managed nodes and the current library only."""
        async with self.transaction() as session:
            depts = (await session.scalars(select(Department).where(Department.id.in_(self.subtree))
                                          .order_by(Department.name))).all()
            members = (await session.scalars(select(User).where(
                User.tenant_id == self.scope.tenant_id, User.department_id.in_(self.subtree),
            ).order_by(User.username))).all()
            tags = (await session.scalars(select(AccessTag).where(
                AccessTag.tenant_id == self.scope.tenant_id, AccessTag.kb_id == self.scope.kb_id,
                AccessTag.department_id.in_(self.subtree),
            ).order_by(AccessTag.name))).all()
            docs = (await session.scalars(select(Document).where(
                Document.tenant_id == self.scope.tenant_id, Document.kb_id == self.scope.kb_id,
                Document.department_id.in_(self.subtree), Document.deleted_at.is_(None),
            ).order_by(Document.created_at.desc(), Document.id).offset(offset).limit(limit + 1))).all()
            rules_by_tag = {tag.id: [] for tag in tags}
            doc_tags = {doc.id: [] for doc in docs[:limit]}
            for rule in await session.scalars(select(TagPolicy).join(AccessTag).where(
                AccessTag.tenant_id == self.scope.tenant_id, AccessTag.kb_id == self.scope.kb_id,
                AccessTag.department_id.in_(self.subtree),
            ).order_by(TagPolicy.department_id)):
                rules_by_tag[rule.tag_id].append(TagRule.model_validate(rule, from_attributes=True))
            for doc_id, tag_id in await session.execute(select(DocumentTag.document_id, DocumentTag.tag_id)
                                                       .where(DocumentTag.document_id.in_(doc_tags))):
                doc_tags[doc_id].append(tag_id)
            return AccessView(
                root_id=self.scope.department_id, departments=[self.department_view(row) for row in depts],
                members=[MemberView.model_validate(row, from_attributes=True) for row in members],
                tags=[TagView(id=tag.id, name=tag.name, department_id=tag.department_id, rules=rules_by_tag[tag.id]) for tag in tags],
                documents=[TaggedDocumentView(id=doc.id, filename=doc.filename, department_id=doc.department_id,
                                              tag_ids=doc_tags[doc.id]) for doc in docs[:limit]],
                next_offset=offset + limit if len(docs) > limit else None,
            )

    async def save_department(self, payload: DepartmentInput, department_id: str | None = None) -> DepartmentView:
        """Create, rename or move a managed node while preventing cycles and cross-branch moves."""
        async with self.transaction(write=True) as session:
            row = await self.department(session, department_id) if department_id else None
            if row and row.id == self.scope.department_id:
                if payload.parent_id or payload.inherits_parent != row.inherits_parent:
                    raise HTTPException(409, "department_root_move")
                parent_id = row.parent_id
            else:
                parent_id = str(payload.parent_id) if payload.parent_id else self.scope.department_id
                await self.department(session, parent_id)
                if row:
                    own = department_subtree(self.scope.tenant_id, row.id)
                    if await session.scalar(select(own.c.id).where(own.c.id == parent_id)):
                        raise HTTPException(409, "department_cycle")
            duplicate = await session.scalar(select(Department.id).where(
                Department.tenant_id == self.scope.tenant_id, Department.name == payload.name,
                Department.id != (department_id or ""),
            ))
            if duplicate:
                raise HTTPException(409, "department_name_taken")
            if row is None:
                row = Department(id=str(uuid4()), tenant_id=self.scope.tenant_id)
                session.add(row)
            row.name, row.parent_id, row.inherits_parent = payload.name, parent_id, payload.inherits_parent
            await self.change(session, "department_update" if department_id else "department_create", "department",
                              row.id, global_scope=True)
            return self.department_view(row)

    async def delete_department(self, department_id: str) -> None:
        """Remove an empty managed leaf without deleting accounts, documents or policies."""
        async with self.transaction(write=True) as session:
            row = await self.department(session, department_id)
            if row.id == self.scope.department_id:
                raise HTTPException(409, "department_in_use")
            for column in (Department.parent_id, User.department_id, Document.department_id, Conversation.department_id,
                           KnowledgeBase.department_id, AccessTag.department_id, TagPolicy.department_id):
                if await session.scalar(select(column).where(column == row.id).limit(1)):
                    raise HTTPException(409, "department_in_use")
            await session.delete(row)
            await self.change(session, "department_delete", "department", row.id, global_scope=True)

    async def update_member(self, user_id: str, payload: MemberInput) -> MemberView:
        """Move or deactivate a managed ordinary member and revoke every issued bearer token."""
        async with self.transaction(write=True) as session:
            row = await session.scalar(select(User).where(
                User.id == user_id, User.tenant_id == self.scope.tenant_id, User.department_id.in_(self.subtree),
                User.is_admin.is_(False),
            ))
            if row is None:
                raise HTTPException(404, "member_not_found")
            target = await self.department(session, str(payload.department_id))
            if row.department_id != target.id or row.active != payload.active:
                row.department_id, row.active = target.id, payload.active
                await session.execute(delete(AuthSession).where(AuthSession.user_id == row.id))
                await self.change(session, "member_access_update", "user", row.id, global_scope=True)
            return MemberView.model_validate(row, from_attributes=True)

    async def tag(self, session: AsyncSession, tag_id: str) -> AccessTag:
        """Load only tags whose library and owning department are in the current scope."""
        row = await session.scalar(select(AccessTag).where(
            AccessTag.id == tag_id, AccessTag.tenant_id == self.scope.tenant_id,
            AccessTag.kb_id == self.scope.kb_id, AccessTag.department_id.in_(self.subtree),
        ))
        if row is None:
            raise HTTPException(404, "access_tag_not_found")
        return row

    async def save_tag(self, payload: TagInput, tag_id: str | None = None) -> TagView:
        """Create or rename a library tag under one managed department."""
        async with self.transaction(write=True) as session:
            row = await self.tag(session, tag_id) if tag_id else None
            owner = str(payload.department_id) if payload.department_id else (row.department_id if row else self.scope.department_id)
            await self.department(session, owner)
            if row and row.department_id != owner:
                raise HTTPException(409, "access_tag_owner_fixed")
            duplicate = await session.scalar(select(AccessTag.id).where(
                AccessTag.tenant_id == self.scope.tenant_id, AccessTag.kb_id == self.scope.kb_id,
                AccessTag.department_id == owner, AccessTag.name == payload.name, AccessTag.id != (tag_id or ""),
            ))
            if duplicate:
                raise HTTPException(409, "access_tag_name_taken")
            if row is None:
                row = AccessTag(id=str(uuid4()), tenant_id=self.scope.tenant_id, kb_id=self.scope.kb_id, department_id=owner)
                session.add(row)
            row.name = payload.name
            rules = (await session.scalars(select(TagPolicy).filter_by(tag_id=row.id))).all()
            await self.change(session, "tag_update" if tag_id else "tag_create", "access_tag", row.id)
            return TagView(id=row.id, name=row.name, department_id=owner,
                           rules=[TagRule.model_validate(rule, from_attributes=True) for rule in rules])

    async def delete_tag(self, tag_id: str) -> None:
        """Require explicit detachment before deleting a tag, avoiding accidental grants."""
        async with self.transaction(write=True) as session:
            row = await self.tag(session, tag_id)
            if await session.scalar(select(DocumentTag.tag_id).filter_by(tag_id=tag_id).limit(1)):
                raise HTTPException(409, "access_tag_in_use")
            await session.delete(row)
            await self.change(session, "tag_delete", "access_tag", tag_id)

    async def save_rules(self, tag_id: str, payload: RulesInput) -> TagView:
        """Replace tag policies atomically with explicit allow, deny and child inheritance flags."""
        async with self.transaction(write=True) as session:
            tag = await self.tag(session, tag_id)
            ids = {str(rule.department_id) for rule in payload.rules}
            if len(ids) != len(payload.rules):
                raise HTTPException(422, "access_rule_duplicate")
            tree = department_subtree(self.scope.tenant_id, tag.department_id)
            allowed = set(await session.scalars(select(tree.c.id).where(tree.c.id.in_(ids))))
            if ids != allowed:
                raise HTTPException(404, "department_not_found")
            await session.execute(delete(TagPolicy).where(TagPolicy.tag_id == tag_id))
            session.add_all(TagPolicy(tag_id=tag_id, department_id=str(rule.department_id), effect=rule.effect,
                                       inherit_to_children=rule.inherit_to_children) for rule in payload.rules)
            await self.change(session, "tag_policy_update", "access_tag", tag_id)
            return TagView(id=tag.id, name=tag.name, department_id=tag.department_id, rules=payload.rules)

    async def assign_tags(self, doc_id: str, payload: AssignedTags) -> TaggedDocumentView:
        """Restrict a managed document to tags owned by the same department and library."""
        async with self.transaction(write=True) as session:
            doc = await session.scalar(select(Document).where(
                Document.id == doc_id, Document.tenant_id == self.scope.tenant_id,
                Document.kb_id == self.scope.kb_id, Document.department_id.in_(self.subtree),
                Document.deleted_at.is_(None),
            ))
            if doc is None:
                raise HTTPException(404, "document_not_found")
            ids = set(map(str, payload.tag_ids))
            allowed = set(await session.scalars(select(AccessTag.id).where(
                AccessTag.id.in_(ids), AccessTag.tenant_id == self.scope.tenant_id,
                AccessTag.kb_id == self.scope.kb_id, AccessTag.department_id == doc.department_id,
            )))
            if ids != allowed:
                raise HTTPException(404, "access_tag_not_found")
            await session.execute(delete(DocumentTag).where(DocumentTag.document_id == doc_id))
            session.add_all(DocumentTag(document_id=doc_id, tag_id=tag_id) for tag_id in ids)
            await self.change(session, "document_tags_update", "document", doc_id)
            return TaggedDocumentView(id=doc.id, filename=doc.filename, department_id=doc.department_id, tag_ids=sorted(ids))

    async def preview(self, doc_id: str, department_id: str) -> AccessPreview:
        """Apply the production ACL to one managed document and department without returning content."""
        async with self.transaction() as session:
            await self.department(session, department_id)
            doc = await session.scalar(select(Document).where(
                Document.id == doc_id, Document.tenant_id == self.scope.tenant_id,
                Document.kb_id == self.scope.kb_id, Document.department_id.in_(self.subtree),
                Document.deleted_at.is_(None),
            ))
            if doc is None:
                raise HTTPException(404, "document_not_found")
            principal = replace(self.ctx.principal, department_id=department_id)
            library = await visible_library(session, principal, self.scope.kb_id)
            scope = replace(self.scope, department_id=department_id)
            visible = library is not None and await session.scalar(select(Document.id).where(
                Document.id == doc.id, *visible_documents(scope),
            )) is not None
            return AccessPreview(library_visible=library is not None, document_visible=visible,
                                 index_ready=bool(visible and doc.vector_status == "succeeded"
                                                  and doc.generation == library.active_generation))
