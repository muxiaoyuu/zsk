# Builds permission-checked export tickets and renders fresh Markdown, JSON or local PDF downloads.

import asyncio
import json
import re
from html import escape
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import now
from .audit import audit_actor
from .conversations import authorized_session, history_in_snapshot
from .errors import DependencyError
from .graph import GraphContext
from .models import Conversation, ConversationExport, ExportAudit, Message
from .pdf_export import render_pdf

ExportFormat = Literal["markdown", "json", "pdf"]
EXTENSION = {"markdown": "md", "json": "json", "pdf": "pdf"}
MEDIA = {"markdown": "text/markdown", "json": "application/json", "pdf": "application/pdf"}


class ExportInput(BaseModel):
    format: ExportFormat


class ExportTicket(BaseModel):
    id: str
    format: ExportFormat
    status: Literal["ready", "expired"]
    expires_at: int
    download_url: str


def ticket_view(ctx: GraphContext, row: ConversationExport) -> ExportTicket:
    """Publish ticket metadata without returning cached answers or credentials."""
    expires = row.created_at + ctx.settings.export_ttl_seconds
    return ExportTicket(
        id=row.id, format=row.format, status="ready" if now() < expires else "expired",
        expires_at=expires, download_url=f"/api/v1/exports/{row.id}/file",
    )


def audit(session: AsyncSession, ctx: GraphContext, export_id: str, action: str) -> None:
    """Record request and download actions without logging conversation content."""
    session.add(ExportAudit(
        export_id=export_id, tenant_id=ctx.scope.tenant_id, kb_id=ctx.scope.kb_id,
        actor_id=ctx.principal.user_id, action=action, created_at=now(),
    ))
    audit_actor(session, ctx.principal, f"conversation_export_{action}", "conversation_export", export_id,
                kb_id=ctx.scope.kb_id)


async def export_snapshot(
    session: AsyncSession, ctx: GraphContext, conversation: Conversation, row: ConversationExport,
) -> dict:
    """Build a bounded export with currently authorized references and a fixed message boundary."""
    count = await session.scalar(select(func.count()).select_from(Message).where(
        Message.session_id == conversation.id, Message.role == "user", Message.created_at <= row.through_us,
    ))
    if count > ctx.settings.export_max_turns:
        raise HTTPException(413, "export_too_large")
    history = await history_in_snapshot(session, ctx, conversation, row.through_us)
    return {
        "title": history.session.title, "export_id": row.id, "session_id": history.session.id,
        "turns": [
            {
                "question": turn.question, "regenerated": turn.regenerated_from is not None,
                "answer": [item.model_dump(exclude={"citation_ids"}) for item in turn.answer.segments] if turn.answer else [],
                "citations": [
                    {key: item[key] for key in ("filename", "heading", "quote", "line_start", "line_end", "locator")}
                    for item in turn.answer.citations
                ] if turn.answer else [],
            }
            for turn in history.turns
        ],
    }


async def create_export(ctx: GraphContext, session_id: str, format: ExportFormat) -> ExportTicket:
    """Authorize and register a short-lived export without staging sensitive files."""
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        conversation = await authorized_session(session, ctx, session_id)
        through = await session.scalar(select(func.max(Message.created_at)).where(Message.session_id == session_id))
        row = ConversationExport(id=str(uuid4()), session_id=session_id, format=format, created_at=now(),
                                 through_us=through or 0)
        await export_snapshot(session, ctx, conversation, row)
        session.add(row)
        audit(session, ctx, row.id, "create")
    return ticket_view(ctx, row)


async def authorized_export(session: AsyncSession, ctx: GraphContext, export_id: str) -> tuple[ConversationExport, Conversation]:
    """Mask ticket existence outside the caller's own current department and conversation."""
    row = await session.get(ConversationExport, export_id)
    if row is None:
        raise HTTPException(404, "export_not_found")
    try:
        conversation = await authorized_session(session, ctx, row.session_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "export_not_found") from None
        raise
    return row, conversation


async def inspect_export(ctx: GraphContext, export_id: str) -> ExportTicket:
    """Retrieve ticket readiness for its current authenticated owner."""
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        row, _ = await authorized_export(session, ctx, export_id)
        return ticket_view(ctx, row)


def location(citation: dict) -> str:
    """Describe the same physical PDF page or Word/TXT anchor shown in the answer UI."""
    locator = citation["locator"] or {}
    labels = [citation["filename"]]
    if citation["heading"]:
        labels.append(citation["heading"])
    if "page_no" in locator:
        labels.append(f"第 {locator['page_no']} 页")
    elif locator.get("source_type") == "docx_cell":
        labels.append(f"表 {locator['table']} 第 {locator['row']} 行第 {locator['column']} 列")
    elif "paragraph_id" in locator:
        labels.append(f"段落 {locator['paragraph_id']}")
    elif locator.get("source_type") == "xlsx_row":
        labels.append(f"工作表 {locator['sheet']} 第 {locator['row']} 行 {locator['column_start']}-{locator['column_end']} 列")
    elif locator.get("source_type") == "pptx_text":
        labels.append(f"幻灯片 {locator['slide_no']} 形状 {locator['shape_id']}")
    elif locator.get("source_type") == "image_ocr":
        labels.append(f"图片 OCR {locator['block_id']}")
    labels.append(f"第 {citation['line_start']}-{citation['line_end']} 行")
    return " · ".join(labels)


def markdown_text(value: str) -> str:
    """Escape user text so a Markdown reader cannot interpret it as HTML, links or images."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|~])", r"\\\1", escape(value, quote=False))


def render_markdown(snapshot: dict) -> bytes:
    """Render UTF-8 Markdown with explicit source locations and an audit identifier."""
    parts = [f"# {markdown_text(snapshot['title'])}", f"审计 ID `{snapshot['export_id']}`"]
    for turn in snapshot["turns"]:
        parts.extend(("## 重新生成" if turn["regenerated"] else "## 问题", markdown_text(turn["question"]), "### 回答"))
        parts.extend([markdown_text(segment["text"]) for segment in turn["answer"]] or ["暂无已校验回答。"])
        if turn["citations"]:
            parts.append("### 引用")
            parts.extend(f"- {markdown_text(location(item))}" for item in turn["citations"])
    return ("\n\n".join(parts) + "\n").encode("utf-8")


def export_html(snapshot: dict) -> str:
    """Render inert printable HTML using only escaped input and inline print styling."""
    blocks = []
    for turn in snapshot["turns"]:
        title = "重新生成" if turn["regenerated"] else "问题"
        answers = "".join(f"<p>{escape(segment['text'])}</p>" for segment in turn["answer"]) or "<p>暂无已校验回答。</p>"
        sources = "".join(f"<li>{escape(location(item))}</li>" for item in turn["citations"])
        blocks.append(f"<section><h2>{title}</h2><p>{escape(turn['question'])}</p><h3>回答</h3>{answers}"
                      f"{'<h3>引用</h3><ul>' + sources + '</ul>' if sources else ''}</section>")
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
        '<title>知识库对话</title><style>@page{size:A4;margin:17mm 18mm}'
        'body{font:10.5pt/1.55 "Microsoft YaHei","Noto Sans CJK SC",sans-serif;color:#223041;overflow-wrap:anywhere}'
        'h1{font-size:19pt;margin:0 0 5pt}h2{font-size:13pt}h3{font-size:10.5pt}'
        'h2,h3{break-after:avoid-page}p{white-space:pre-wrap;margin:0 0 7pt}'
        'section{border-top:1px solid #ccd5db;margin-top:14pt}.meta{color:#546273;font-size:9pt}</style>'
        f'<h1>{escape(snapshot["title"])}</h1><p class="meta">审计 ID {snapshot["export_id"]}</p>{"".join(blocks)}</html>'
    )


async def download_export(ctx: GraphContext, export_id: str, pdf_slot: asyncio.Semaphore) -> tuple[bytes, str, str]:
    """Generate from an ACL snapshot and recheck it after rendering and before sending bytes."""
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        row, conversation = await authorized_export(session, ctx, export_id)
        if ticket_view(ctx, row).status == "expired":
            raise HTTPException(410, "export_expired")
        snapshot = await export_snapshot(session, ctx, conversation, row)
    if row.format == "pdf":
        async def print_local():
            async with pdf_slot:
                return await asyncio.to_thread(render_pdf, ctx.settings, export_html(snapshot))

        render = asyncio.create_task(print_local())
        try:
            content = await asyncio.shield(render)
        except DependencyError as exc:
            raise HTTPException(503, exc.code) from None
        except asyncio.CancelledError:
            # The renderer owns its concurrency slot and temp files until the child process exits.
            render.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
            raise
    elif row.format == "markdown":
        content = render_markdown(snapshot)
    else:
        content = json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        current, conversation = await authorized_export(session, ctx, export_id)
        if ticket_view(ctx, current).status == "expired":
            raise HTTPException(410, "export_expired")
        if await export_snapshot(session, ctx, conversation, current) != snapshot:
            raise HTTPException(409, "access_changed")
        audit(session, ctx, export_id, "download")
    return content, MEDIA[row.format], f"conversation-{export_id}.{EXTENSION[row.format]}"
