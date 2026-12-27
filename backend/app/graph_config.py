# Stores a versioned GraphRAG preference and reports the deferred graph provider state.

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .audit import audit_actor
from .evaluation_access import evaluation_admin
from .graph import GraphContext
from .models import GraphSetting


class GraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    revision: int = Field(ge=0)


class GraphView(GraphInput):
    ready: bool = False
    status: str
    effective_path: str = "text_retrieval"


def graph_view(enabled: bool, revision: int) -> GraphView:
    """Report the saved preference and the actual text retrieval path."""
    return GraphView(enabled=enabled, revision=revision, status="not_ready" if enabled else "disabled")


async def graph_settings(ctx: GraphContext, payload: GraphInput | None = None) -> GraphView:
    """Read or update the requested flag under a live administrator and revision check."""
    identity = {"tenant_id": ctx.scope.tenant_id, "kb_id": ctx.scope.kb_id}
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE" if payload else "BEGIN"))
        library = await evaluation_admin(session, ctx)
        if payload and library.department_id not in (None, ctx.scope.department_id):
            raise HTTPException(404, "kb_not_found")
        row = await session.get(GraphSetting, identity)
        enabled, revision = (row.enabled, row.revision) if row else (ctx.settings.graphrag_enabled, 0)
        if payload is None:
            return graph_view(enabled, revision)
        if payload.revision != revision:
            raise HTTPException(409, "admin_config_conflict")
        if row is None:
            row = GraphSetting(**identity)
            session.add(row)
        row.enabled, row.revision = payload.enabled, revision + 1
        audit_actor(session, ctx.principal, "graphrag_config_update", "knowledge_base", ctx.scope.kb_id,
                    kb_id=ctx.scope.kb_id)
        return graph_view(row.enabled, row.revision)
