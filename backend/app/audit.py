# Appends structured, metadata-only audit records inside the operation's SQL transaction.

from time import time
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from .models import AuditLog

if TYPE_CHECKING:
    from .auth import Principal


def append_audit(
    session: AsyncSession, *, tenant_id: str, department_id: str | None, actor_id: str | None,
    action: str, target_type: str, target_id: str | None, kb_id: str | None = None, result: str = "ok",
) -> None:
    """Write a structured action without accepting request bodies, prompts or credentials."""
    session.add(AuditLog(
        tenant_id=tenant_id, department_id=department_id, kb_id=kb_id, actor_id=actor_id,
        action=action, target_type=target_type, target_id=target_id, result=result,
        request_id=str(uuid4()), occurred_at=int(time()),
    ))


def audit_actor(
    session: AsyncSession, principal: "Principal", action: str, target_type: str, target_id: str | None,
    *, kb_id: str | None = None, result: str = "ok",
) -> None:
    """Scope a business audit event to the authenticated actor and selected library."""
    append_audit(session, tenant_id=principal.tenant_id, department_id=principal.department_id,
                 actor_id=principal.user_id, action=action, target_type=target_type, target_id=target_id,
                 kb_id=kb_id, result=result)
