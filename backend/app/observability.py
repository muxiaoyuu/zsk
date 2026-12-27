# Reads scoped, metadata-only audit and measured chat usage and exports the same views.

import json
from math import ceil
from time import time_ns
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import department_subtree
from .audit import audit_actor
from .evaluation_access import evaluation_admin
from .graph import GraphContext
from .models import AuditLog, RunUsage

ReportKind = Literal["audit", "usage"]
ReportFormat = Literal["json", "markdown"]


class AuditItem(BaseModel):
    id: int
    department_id: str | None
    kb_id: str | None
    actor_id: str | None
    action: str
    target_type: str
    target_id: str | None
    result: str
    request_id: str
    occurred_at: int


class AuditPage(BaseModel):
    items: list[AuditItem]
    next_offset: int | None
    days: int


class UsageView(BaseModel):
    kb_id: str
    days: int
    runs: int
    status_counts: dict[str, int]
    errors: dict[str, int]
    token_in: int | None
    token_out: int | None
    token_in_runs: int
    token_out_runs: int
    timed_runs: int
    mean_ms: float | None
    p50_ms: int | None
    p95_ms: int | None


def managed_departments(ctx: GraphContext):
    """Return current audit and usage authority without expanding document access."""
    return select(department_subtree(ctx.scope.tenant_id, ctx.scope.department_id).c.id)


async def read_audit(session: AsyncSession, ctx: GraphContext, days: int, offset: int, limit: int) -> AuditPage:
    """Read a page of scoped events, including redacted unmatched local-login failures."""
    cutoff = time_ns() // 1_000_000_000 - days * 86400
    rows = (await session.scalars(select(AuditLog).where(
        AuditLog.tenant_id == ctx.scope.tenant_id, AuditLog.occurred_at >= cutoff,
        or_(AuditLog.department_id.in_(managed_departments(ctx)), AuditLog.department_id.is_(None)),
        or_(AuditLog.kb_id == ctx.scope.kb_id, AuditLog.kb_id.is_(None)),
    ).order_by(AuditLog.id.desc()).offset(offset).limit(limit + 1))).all()
    return AuditPage(items=[AuditItem.model_validate(row, from_attributes=True) for row in rows[:limit]],
                     next_offset=offset + limit if len(rows) > limit else None, days=days)


async def read_usage(session: AsyncSession, ctx: GraphContext, days: int) -> UsageView:
    """Count unique chat runs and compute nearest-rank latencies and observed token sums."""
    cutoff = time_ns() // 1_000_000 - days * 86_400_000
    filters = (
        RunUsage.tenant_id == ctx.scope.tenant_id, RunUsage.kb_id == ctx.scope.kb_id,
        RunUsage.department_id.in_(managed_departments(ctx)), RunUsage.started_at >= cutoff,
    )
    runs, timed, mean, tokens_in, tokens_out, counted_in, counted_out = (await session.execute(select(
        func.count(RunUsage.run_id), func.count(RunUsage.elapsed_ms), func.avg(RunUsage.elapsed_ms),
        func.sum(RunUsage.token_in), func.sum(RunUsage.token_out), func.count(RunUsage.token_in), func.count(RunUsage.token_out),
    ).where(*filters))).one()
    counts = dict((await session.execute(select(RunUsage.status, func.count()).where(*filters)
                                         .group_by(RunUsage.status))).all())
    errors = dict((await session.execute(select(RunUsage.error_code, func.count())
                                         .where(*filters, RunUsage.error_code.is_not(None))
                                         .group_by(RunUsage.error_code))).all())
    latency = select(RunUsage.elapsed_ms).where(*filters, RunUsage.elapsed_ms.is_not(None)).order_by(RunUsage.elapsed_ms)
    p50, p95 = [await session.scalar(latency.offset(ceil(timed * quantile) - 1).limit(1)) if timed else None
                for quantile in (0.50, 0.95)]
    return UsageView(kb_id=ctx.scope.kb_id, days=days, runs=runs, status_counts=counts, errors=errors,
                     token_in=tokens_in, token_out=tokens_out, token_in_runs=counted_in, token_out_runs=counted_out,
                     timed_runs=timed, mean_ms=round(mean, 1) if mean is not None else None, p50_ms=p50, p95_ms=p95)


class Observability:
    """Authorize administrative reads and record exports before returning bytes."""

    def __init__(self, ctx: GraphContext):
        self.ctx = ctx

    async def audit(self, days: int, offset: int, limit: int) -> AuditPage:
        async with self.ctx.db.sessions() as session:
            await session.execute(text("BEGIN"))
            await evaluation_admin(session, self.ctx)
            return await read_audit(session, self.ctx, days, offset, limit)

    async def usage(self, days: int) -> UsageView:
        async with self.ctx.db.sessions() as session:
            await session.execute(text("BEGIN"))
            await evaluation_admin(session, self.ctx)
            return await read_usage(session, self.ctx, days)

    async def export(self, kind: ReportKind, format: ReportFormat, days: int, offset: int, limit: int) -> tuple[bytes, str, str]:
        """Export the audited page or aggregate, with no raw prompt, answer or key payloads."""
        async with self.ctx.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await evaluation_admin(session, self.ctx)
            if kind == "audit":
                report = await read_audit(session, self.ctx, days, offset, limit)
            else:
                report = await read_usage(session, self.ctx, days)
            audit_actor(session, self.ctx.principal, "observability_export", "report", kind, kb_id=self.ctx.scope.kb_id)
        body = report.model_dump_json(indent=2)
        if format == "json":
            return body.encode(), "application/json", f"kb-{kind}.json"
        if isinstance(report, AuditPage):
            lines = ["# 审计日志", "", f"最近 {days} 天", ""]
            for row in report.items:
                lines.append(f"- {row.occurred_at} · `{row.action}` · `{row.target_type}` "
                             f"`{row.target_id or '-'}` · `{row.result}` · 操作者 `{row.actor_id or '-'}` "
                             f"· 记录 `{row.request_id}`")
            if report.next_offset is not None:
                lines.extend(("", f"下一页偏移量 {report.next_offset}"))
            return ("\n".join(lines) + "\n").encode(), "text/markdown", "kb-audit.md"
        fields = report.model_dump()
        readable = json.dumps(fields, ensure_ascii=False, indent=2)
        return (f"# 问答用量\n\n最近 {days} 天\n\n```json\n{readable}\n```\n".encode(),
                "text/markdown", "kb-usage.md")
