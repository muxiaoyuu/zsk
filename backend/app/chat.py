# Persists authorized chat turns and executes the existing checkpointed question graph.

from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from time import time_ns
from uuid import uuid4

from fastapi import HTTPException
from langsmith import tracing_context
from sqlalchemy import select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import active_documents, current_principal, load_evidence, owned_sessions, permission_revision
from .auth import now, unauthorized
from .errors import AccessChanged
from .graph import GraphContext, RagState, UNANSWERED_TEXT
from .models import ChatRun, Chunk, Citation, Conversation, Document, Message, RunEvent, RunUsage
from .source_locations import source_location

RETRIEVAL_MESSAGE = "检索服务暂不可用，请稍后重试"
MODEL_MESSAGE = "本地模型服务暂不可用，请稍后重试"


@dataclass(frozen=True, slots=True)
class Run:
    id: str
    session_id: str
    question: str
    history_refs: list[str]


async def start_run(
    ctx: GraphContext, question: str, session_id: str | None, *, regenerate: str | None = None,
) -> Run:
    """Create a turn or a new version of an owned question using its original preceding history."""
    run_id = str(uuid4())
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        if not await current_principal(session, ctx.principal, ctx.scope):
            raise unauthorized()
        preceding = []
        root_run = None
        if regenerate:
            original = await session.scalar(select(Message).join(Conversation).where(
                Message.run_id == regenerate, Message.role == "user", *owned_sessions(ctx.principal, ctx.scope),
            ))
            if original is None:
                raise HTTPException(404, "run_not_found")
            existing = await session.get(ChatRun, regenerate)
            if existing and existing.status == "running":
                raise HTTPException(409, "session_run_active")
            root_run = original.regenerated_from or original.run_id
            first = original
            if root_run != original.run_id:
                first = await session.scalar(select(Message).where(
                    Message.session_id == original.session_id, Message.run_id == root_run, Message.role == "user",
                )) or original
            session_id, question = original.session_id, original.text
            preceding.append(tuple_(Message.created_at, Message.id) < (first.created_at, first.id))
        history: list[str] = []
        if session_id:
            conversation = await session.scalar(select(Conversation).where(
                Conversation.id == session_id, *owned_sessions(ctx.principal, ctx.scope)
            ))
            if conversation is None:
                raise HTTPException(404, "session_not_found")
            previous = await session.scalars(
                select(Message.id).where(
                    Message.session_id == session_id, Message.role == "user", Message.regenerated_from.is_(None), *preceding,
                )
                .order_by(Message.created_at.desc(), Message.id.desc()).limit(3)
            )
            history = list(reversed(previous.all()))
        else:
            session_id = str(uuid4())
            session.add(Conversation(
                id=session_id, tenant_id=ctx.scope.tenant_id, kb_id=ctx.scope.kb_id,
                owner_id=ctx.principal.user_id, department_id=ctx.scope.department_id, created_at=now(),
            ))
            await session.flush()
        session.add(Message(
            id=str(uuid4()), session_id=session_id, run_id=run_id,
            role="user", text=question, created_at=time_ns() // 1000, regenerated_from=root_run,
        ))
        session.add(ChatRun(id=run_id, session_id=session_id, status="running", last_seq=1))
        session.add(RunUsage(run_id=run_id, tenant_id=ctx.scope.tenant_id, kb_id=ctx.scope.kb_id,
                             department_id=ctx.scope.department_id, started_at=time_ns() // 1_000_000, status="running"))
        await session.flush()
        session.add(RunEvent(run_id=run_id, seq=1, kind="status", payload={
            "stage": "queued", "label": "排队中", "run_id": run_id, "session_id": session_id,
        }))
    return Run(run_id, session_id, question, history)


async def save_answer(session: AsyncSession, ctx: GraphContext, run: Run, state: RagState) -> tuple[str, list[dict]]:
    """Write the verified answer and citations in the same transaction as their SSE events."""
    refs = state.get("citation_refs", [])
    ids = [ref["chunk_id"] for ref in refs]
    if not await current_principal(session, ctx.principal, ctx.scope):
        raise AccessChanged
    if await permission_revision(session, ctx.scope.tenant_id) != ctx.scope.permission_epoch:
        raise AccessChanged
    conversation = await session.scalar(select(Conversation.id).where(
        Conversation.id == run.session_id, *owned_sessions(ctx.principal, ctx.scope)
    ))
    if conversation is None:
        raise AccessChanged
    evidence = await load_evidence(session, ctx.scope, ids, current_chunks=True)
    if set(ids) != set(evidence):
        raise AccessChanged
    message_id = str(uuid4())
    answer_text = UNANSWERED_TEXT.get(state["outcome"], "\n\n".join(ref["quote"] for ref in refs))
    session.add(Message(
        id=message_id, session_id=run.session_id, run_id=run.id,
        role="assistant", text=answer_text, outcome=state["outcome"], created_at=time_ns() // 1000,
    ))
    await session.flush()
    citations = []
    for ordinal, ref in enumerate(refs, 1):
        citation_id = str(uuid4())
        session.add(Citation(id=citation_id, message_id=message_id, ordinal=ordinal, **ref))
        source = evidence[ref["chunk_id"]]
        citations.append({
            **ref, "id": citation_id, "filename": source.filename, "heading": source.chunk.heading,
            "locator": source_location(source.chunk.locator, ref["line_start"], ref["line_end"]),
            "source_url": f"/api/v1/citations/{citation_id}/source",
        })
    return message_id, citations


async def citation_source(ctx: GraphContext, citation_id: str) -> dict:
    """Resolve a citation only for its conversation owner and current document department."""
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        if not await current_principal(session, ctx.principal, ctx.scope):
            raise unauthorized()
        row = (await session.execute(
            select(Citation, Document.filename, Chunk.heading, Chunk.locator)
            .join(Chunk, Chunk.id == Citation.chunk_id)
            .join(Document, Document.id == Chunk.document_id)
            .join(Message, Message.id == Citation.message_id)
            .join(Conversation, Conversation.id == Message.session_id)
            .where(Citation.id == citation_id, *owned_sessions(ctx.principal, ctx.scope), *active_documents(ctx.scope))
        )).one_or_none()
        if row is None:
            raise HTTPException(404, "citation_not_found")
        citation, filename, heading, locator = row
        return {
            "id": citation.id, "filename": filename, "heading": heading, "quote": citation.quote,
            "line_start": citation.line_start, "line_end": citation.line_end,
            "locator": source_location(locator, citation.line_start, citation.line_end),
        }


async def execute_graph(
    graph, ctx: GraphContext, run: Run, on_status: Callable[[dict], Awaitable[None]],
) -> RagState:
    """Drive one checkpoint thread and record only public events from its graph."""
    state: RagState = {}
    with tracing_context(enabled=False):
        async with aclosing(graph.astream(
            {"run_id": run.id, "session_id": run.session_id, "question": run.question, "history_refs": run.history_refs},
            config={"configurable": {"thread_id": run.id}}, context=ctx, stream_mode=["custom", "values"],
        )) as events:
            async for mode, value in events:
                if mode == "custom":
                    await on_status(value)
                else:
                    state = value
    return state
