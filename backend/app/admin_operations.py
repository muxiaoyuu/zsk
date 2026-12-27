# Exposes the authenticated department, audit, usage and GraphRAG administration APIs.

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from .admin_access import (AccessAdmin, AccessPreview, AccessView, AssignedTags, DepartmentInput, DepartmentView, MemberInput,
                           MemberView, RulesInput, TaggedDocumentView, TagInput, TagView)
from .graph import GraphContext
from .graph_config import GraphInput, GraphView, graph_settings
from .observability import AuditPage, Observability, ReportFormat, ReportKind, UsageView


def operations_router(admin_context) -> APIRouter:
    """Use the application's authenticated admin context for every management route."""
    router = APIRouter(prefix="/admin")
    Admin = Annotated[GraphContext, Depends(admin_context)]
    Days = Annotated[int, Query(ge=1, le=90)]
    Offset = Annotated[int, Query(ge=0)]
    Limit = Annotated[int, Query(ge=1, le=100)]

    @router.get("/access", response_model=AccessView)
    async def access(ctx: Admin, offset: Offset = 0, limit: Limit = 50) -> AccessView:
        """List managed departments, members and tag assignments."""
        return await AccessAdmin(ctx).snapshot(offset, limit)

    @router.post("/departments", status_code=201, response_model=DepartmentView)
    async def create_department(ctx: Admin, payload: DepartmentInput) -> DepartmentView:
        """Create a node under a managed parent."""
        return await AccessAdmin(ctx).save_department(payload)

    @router.put("/departments/{department_id}", response_model=DepartmentView)
    async def update_department(ctx: Admin, department_id: UUID, payload: DepartmentInput) -> DepartmentView:
        """Rename, reparent or update the inheritance edge of a managed department."""
        return await AccessAdmin(ctx).save_department(payload, str(department_id))

    @router.delete("/departments/{department_id}", status_code=204)
    async def remove_department(ctx: Admin, department_id: UUID) -> Response:
        """Delete a managed department with no active references."""
        await AccessAdmin(ctx).delete_department(str(department_id))
        return Response(status_code=204)

    @router.put("/users/{user_id}/access", response_model=MemberView)
    async def user_access(ctx: Admin, user_id: UUID, payload: MemberInput) -> MemberView:
        """Reassign or deactivate a managed ordinary account."""
        return await AccessAdmin(ctx).update_member(str(user_id), payload)

    @router.post("/access-tags", status_code=201, response_model=TagView)
    async def create_tag(ctx: Admin, payload: TagInput) -> TagView:
        """Define a tag in the selected library and department."""
        return await AccessAdmin(ctx).save_tag(payload)

    @router.put("/access-tags/{tag_id}", response_model=TagView)
    async def update_tag(ctx: Admin, tag_id: UUID, payload: TagInput) -> TagView:
        """Rename a managed tag."""
        return await AccessAdmin(ctx).save_tag(payload, str(tag_id))

    @router.delete("/access-tags/{tag_id}", status_code=204)
    async def remove_tag(ctx: Admin, tag_id: UUID) -> Response:
        """Delete a tag whose document assignments have been removed."""
        await AccessAdmin(ctx).delete_tag(str(tag_id))
        return Response(status_code=204)

    @router.put("/access-tags/{tag_id}/rules", response_model=TagView)
    async def tag_rules(ctx: Admin, tag_id: UUID, payload: RulesInput) -> TagView:
        """Replace the tag's scoped allow and deny rules."""
        return await AccessAdmin(ctx).save_rules(str(tag_id), payload)

    @router.put("/documents/{doc_id}/tags", response_model=TaggedDocumentView)
    async def document_tags(ctx: Admin, doc_id: UUID, payload: AssignedTags) -> TaggedDocumentView:
        """Save tags on one managed document in the current library."""
        return await AccessAdmin(ctx).assign_tags(str(doc_id), payload)

    @router.get("/documents/{doc_id}/access-preview", response_model=AccessPreview)
    async def access_preview(ctx: Admin, doc_id: UUID, department_id: UUID) -> AccessPreview:
        """Preview effective access for one managed department and document."""
        return await AccessAdmin(ctx).preview(str(doc_id), str(department_id))

    @router.get("/audit-logs", response_model=AuditPage)
    async def audit(ctx: Admin, days: Days = 7, offset: Offset = 0, limit: Limit = 50) -> AuditPage:
        """Read the current admin's audit page without content payloads."""
        return await Observability(ctx).audit(days, offset, limit)

    @router.get("/metrics", response_model=UsageView)
    async def usage(ctx: Admin, days: Days = 7) -> UsageView:
        """Read scoped chat volume, latency and observed provider counters."""
        return await Observability(ctx).usage(days)

    @router.get("/exports/{kind}")
    async def export_observability(
        ctx: Admin, kind: ReportKind, format: ReportFormat = "json", days: Days = 7,
        offset: Offset = 0, limit: Limit = 50,
    ) -> Response:
        """Export one scoped audit page or usage aggregate and audit the action."""
        body, media, filename = await Observability(ctx).export(kind, format, days, offset, limit)
        return Response(body, media_type=media, headers={
            "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        })

    @router.get("/kb/graphrag", response_model=GraphView)
    async def graph_state(ctx: Admin) -> GraphView:
        """Show the saved preference and whether graph candidates can be served."""
        return await graph_settings(ctx)

    @router.put("/kb/graphrag", response_model=GraphView)
    async def configure_graph(ctx: Admin, payload: GraphInput) -> GraphView:
        """Save the future graph lane preference and its revision."""
        return await graph_settings(ctx, payload)

    @router.post("/kb/graphrag/test", response_model=GraphView)
    async def probe_graph(ctx: Admin) -> GraphView:
        """Expose the graph provider readiness contract while text retrieval remains active."""
        return await graph_settings(ctx)

    return router
