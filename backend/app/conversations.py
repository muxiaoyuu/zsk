# Manages user-owned conversations and constructs reauthorized answer segments for history and exports.

from collections import defaultdict
from collections.abc import Callable
from typing import Annotated, Literal, Self
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .acl import current_principal, load_evidence, owned_sessions
from .audit import audit_actor
from .auth import now, unauthorized
from .graph import GraphContext, UNANSWERED_TEXT
from .models import ChatRun, Citation, Conversation, Feedback, Message
from .source_locations import source_location

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\r\n]+$")]
Vote = Literal["up", "down"]
Reason = Literal["incorrect", "irrelevant_citation", "incomplete"]
HIDDEN = "该段引用已失效或无权查看。"


class NewSession(BaseModel):
    title: Title | None = None


class RenameSession(BaseModel):
    title: Title


class SessionView(BaseModel):
    id: str
    title: str
    updated_at: int


class SessionPage(BaseModel):
    items: list[SessionView]
    next_offset: int | None


class AnswerSegment(BaseModel):
    text: str
    citation_ids: list[str]
    redacted: bool = False


class AnswerView(BaseModel):
    message_id: str
    segments: list[AnswerSegment]
    citations: list[dict]


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vote: Vote | None
    reason_code: Reason | None = None

    @model_validator(mode="after")
    def validate_reason(self) -> Self:
        """Accept negative feedback reasons only with a negative vote."""
        if self.reason_code is not None and self.vote != "down":
            raise ValueError("feedback_reason_requires_downvote")
        return self


class HistoryTurn(BaseModel):
    run_id: str
    question: str
    status: str
    regenerated_from: str | None
    answer: AnswerView | None
    feedback: FeedbackInput | None = None


class SessionHistory(BaseModel):
    session: SessionView
    turns: list[HistoryTurn]


async def authorized_session(session: AsyncSession, ctx: GraphContext, session_id: str) -> Conversation:
    """Resolve a live account, private conversation ownership and the original department context."""
    if not await current_principal(session, ctx.principal, ctx.scope):
        raise unauthorized()
    row = await session.scalar(select(Conversation).where(
        Conversation.id == session_id, *owned_sessions(ctx.principal, ctx.scope),
    ))
    if row is None:
        raise HTTPException(404, "session_not_found")
    return row


def session_view(row: Conversation, question: str | None = None, latest_us: int | None = None) -> SessionView:
    """Derive a title for older conversations without requiring a database backfill."""
    title = row.title or (" ".join(question.split())[:48] if question else "新会话")
    return SessionView(id=row.id, title=title, updated_at=latest_us // 1_000_000 if latest_us else row.created_at)


async def list_sessions(ctx: GraphContext, offset: int, limit: int) -> SessionPage:
    """List the current account's conversations, with recently active sessions first."""
    first = select(Message.text).where(Message.session_id == Conversation.id, Message.role == "user").order_by(
        Message.created_at, Message.id,
    ).limit(1).scalar_subquery()
    updated = select(func.max(Message.created_at)).where(Message.session_id == Conversation.id).scalar_subquery()
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        if not await current_principal(session, ctx.principal, ctx.scope):
            raise unauthorized()
        rows = (await session.execute(select(Conversation, first, updated).where(
            *owned_sessions(ctx.principal, ctx.scope),
        ).order_by(func.coalesce(updated, Conversation.created_at * 1_000_000).desc(), Conversation.id)
            .offset(offset).limit(limit + 1))).all()
    return SessionPage(items=[session_view(*row) for row in rows[:limit]],
                       next_offset=offset + limit if len(rows) > limit else None)


async def create_session(ctx: GraphContext, title: str | None) -> SessionView:
    """Create an empty session for the authenticated account."""
    row = Conversation(id=str(uuid4()), tenant_id=ctx.scope.tenant_id, kb_id=ctx.scope.kb_id,
                       owner_id=ctx.principal.user_id, department_id=ctx.scope.department_id,
                       title=title, created_at=now())
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        if not await current_principal(session, ctx.principal, ctx.scope):
            raise unauthorized()
        session.add(row)
    return session_view(row)


async def rename_session(ctx: GraphContext, session_id: str, title: str) -> SessionView:
    """Rename an owned conversation after rechecking the account at the write boundary."""
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await authorized_session(session, ctx, session_id)
        row.title = title
        latest = await session.scalar(select(func.max(Message.created_at)).where(Message.session_id == row.id))
        return session_view(row, latest_us=latest)


async def delete_session(ctx: GraphContext, session_id: str, checkpointer, is_running: Callable[[str], bool]) -> None:
    """Delete completed history and its checkpoint threads with ownership and run-state checks."""
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await authorized_session(session, ctx, session_id)
        active = await session.scalar(select(ChatRun.id).where(ChatRun.session_id == row.id, ChatRun.status == "running").limit(1))
        runs = (await session.scalars(select(Message.run_id).where(Message.session_id == row.id).distinct())).all()
        if active or any(is_running(run_id) for run_id in runs):
            raise HTTPException(409, "session_run_active")
        for run_id in runs:
            await checkpointer.adelete_thread(run_id)
        await session.delete(row)
        audit_actor(session, ctx.principal, "session_delete", "session", session_id, kb_id=ctx.scope.kb_id)


async def answer_views(session: AsyncSession, ctx: GraphContext, messages: list[Message]) -> dict[str, AnswerView]:
    """Rebuild answer segments from authorized citations, never from unverified stored prose."""
    if not messages:
        return {}
    answer_ids = [message.id for message in messages]
    citations = (await session.scalars(select(Citation).where(Citation.message_id.in_(answer_ids))
                                       .order_by(Citation.message_id, Citation.ordinal))).all()
    evidence = await load_evidence(session, ctx.scope, list({row.chunk_id for row in citations}))
    by_message: dict[str, list[Citation]] = defaultdict(list)
    for citation in citations:
        by_message[citation.message_id].append(citation)
    answers = {}
    for message in messages:
        answer = AnswerView(message_id=message.id, segments=[], citations=[])
        for ref in by_message[message.id]:
            source = evidence.get(ref.chunk_id)
            if source is None:
                answer.segments.append(AnswerSegment(text=HIDDEN, citation_ids=[], redacted=True))
                continue
            answer.segments.append(AnswerSegment(text=ref.quote, citation_ids=[ref.id]))
            answer.citations.append({
                "id": ref.id, "filename": source.filename, "heading": source.chunk.heading, "quote": ref.quote,
                "line_start": ref.line_start, "line_end": ref.line_end,
                "locator": source_location(source.chunk.locator, ref.line_start, ref.line_end),
                "source_url": f"/api/v1/citations/{ref.id}/source",
            })
        if not answer.segments:
            if message.outcome in UNANSWERED_TEXT:
                answer.segments.append(AnswerSegment(text=UNANSWERED_TEXT[message.outcome], citation_ids=[]))
            else:
                answer.segments.append(AnswerSegment(text=HIDDEN, citation_ids=[], redacted=True))
        answers[message.id] = answer
    return answers


async def history_in_snapshot(
    session: AsyncSession, ctx: GraphContext, row: Conversation, through_us: int | None = None,
) -> SessionHistory:
    """Load saved turns and their currently permitted answer segments from the caller's snapshot."""
    statement = select(Message).where(Message.session_id == row.id)
    if through_us is not None:
        statement = statement.where(Message.created_at <= through_us)
    messages = (await session.scalars(statement.order_by(Message.created_at, Message.id))).all()
    assistants = {message.run_id: message for message in messages if message.role == "assistant"}
    answers = await answer_views(session, ctx, list(assistants.values()))
    statuses = dict((await session.execute(
        select(ChatRun.id, ChatRun.status).where(ChatRun.session_id == row.id)
    )).all())
    votes = {record.message_id: FeedbackInput(vote=record.vote, reason_code=record.reason_code)
             for record in (await session.scalars(
                 select(Feedback).where(Feedback.user_id == ctx.principal.user_id, Feedback.message_id.in_(answers))
             )).all()} if answers else {}
    turns = []
    for message in messages:
        if message.role != "user":
            continue
        reply = assistants.get(message.run_id)
        turns.append(HistoryTurn(
            run_id=message.run_id, question=message.text, regenerated_from=message.regenerated_from,
            status="done" if reply else statuses.get(message.run_id, "error"),
            answer=answers[reply.id] if reply else None, feedback=votes.get(reply.id) if reply else None,
        ))
    return SessionHistory(session=session_view(row, turns[0].question if turns else None,
                                               messages[-1].created_at if messages else None), turns=turns)


async def read_history(ctx: GraphContext, session_id: str) -> SessionHistory:
    """Read an owned history with a consistent ACL snapshot."""
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        row = await authorized_session(session, ctx, session_id)
        return await history_in_snapshot(session, ctx, row)


async def authorized_answer(session: AsyncSession, ctx: GraphContext, message_id: str) -> AnswerView:
    """Resolve an assistant message only in its owner's currently authorized department."""
    if not await current_principal(session, ctx.principal, ctx.scope):
        raise unauthorized()
    row = await session.scalar(select(Message).join(Conversation).where(
        Message.id == message_id, Message.role == "assistant", *owned_sessions(ctx.principal, ctx.scope),
    ))
    if row is None:
        raise HTTPException(404, "message_not_found")
    return (await answer_views(session, ctx, [row]))[message_id]


async def copy_answer(ctx: GraphContext, message_id: str) -> str:
    """Return only visible answer text for the clipboard after a fresh permission check."""
    async with ctx.db.sessions() as session:
        await session.execute(text("BEGIN"))
        answer = await authorized_answer(session, ctx, message_id)
    content = "\n\n".join(segment.text for segment in answer.segments if not segment.redacted)
    if not content:
        raise HTTPException(409, "access_changed")
    return content


async def set_feedback(ctx: GraphContext, message_id: str, payload: FeedbackInput) -> FeedbackInput:
    """Set or clear the current user's one vote on an authorized answer."""
    async with ctx.db.sessions.begin() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        answer = await authorized_answer(session, ctx, message_id)
        if all(segment.redacted for segment in answer.segments):
            raise HTTPException(409, "access_changed")
        identity = {"message_id": message_id, "user_id": ctx.principal.user_id}
        if payload.vote is None:
            await session.execute(delete(Feedback).filter_by(**identity))
        else:
            changes = {**payload.model_dump(), "updated_at": now()}
            await session.execute(insert(Feedback).values(**identity, **changes).on_conflict_do_update(
                index_elements=list(identity), set_=changes,
            ))
    return payload
