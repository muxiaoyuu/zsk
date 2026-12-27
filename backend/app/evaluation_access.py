# Applies live administrator, knowledge-base and department checks to diagnostics and evaluation.

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import visible_library
from .auth import require_admin, resolve_principal, unauthorized
from .graph import GraphContext
from .models import KnowledgeBase


def eval_scope(ctx: GraphContext) -> dict[str, str]:
    """Return the authoritative tenant, library and department keys for stored evaluation records."""
    return {
        "tenant_id": ctx.scope.tenant_id, "kb_id": ctx.scope.kb_id, "department_id": ctx.scope.department_id,
    }


async def evaluation_admin(session: AsyncSession, ctx: GraphContext) -> KnowledgeBase:
    """Recheck the live bearer and role before reading or mutating evaluation data."""
    current = await resolve_principal(session, ctx.principal.token_hash, ctx.scope.tenant_id)
    if current is None:
        raise unauthorized()
    require_admin(current)
    if current != ctx.principal:
        raise HTTPException(404, "evaluation_scope_changed")
    library = await visible_library(session, current, ctx.scope.kb_id)
    if library is None:
        raise HTTPException(404, "kb_not_found")
    return library
