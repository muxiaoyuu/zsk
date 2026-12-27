# Owns single-process chat execution and replay of durable, authorized SSE events.

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from time import time_ns

from anyio import CancelScope
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Send

from .acl import current_principal, load_evidence, owned_sessions
from .auth import now, unauthorized
from .chat import MODEL_MESSAGE, RETRIEVAL_MESSAGE, Run, execute_graph, save_answer, start_run
from .db import Database
from .errors import AccessChanged, DependencyError
from .graph import GraphContext, NO_EVIDENCE, RagState, UNANSWERED_TEXT
from .model_connections import saved_target
from .models import ChatRun, Citation, Conversation, Message, ModelConnection, RunEvent, RunUsage
from .settings import Settings

logger = logging.getLogger("kb.runs")
TERMINAL = {"done", "error", "cancelled"}


class RunView(BaseModel):
    run_id: str
    session_id: str
    status: str
    last_event_id: int
    replay_available: bool


class RunStreamResponse(StreamingResponse):
    async def stream_response(self, send: Send) -> None:
        """Release the subscriber if the HTTP send itself is interrupted."""
        try:
            await super().stream_response(send)
        finally:
            with CancelScope(shield=True):
                await self.body_iterator.aclose()


@dataclass(slots=True)
class Execution:
    session_id: str
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    idle: asyncio.Task | None = None
    subscribers: int = 0

    def notify(self) -> None:
        """Wake subscribers without losing notifications across their SQL reads."""
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()


def sse(kind: str, payload: dict, seq: int | None = None) -> str:
    """Encode one complete SSE frame, with IDs only for persisted events."""
    prefix = "" if seq is None else f"id: {seq}\n"
    return f"{prefix}event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def append_event(session: AsyncSession, run_id: str, kind: str, payload: dict) -> bool:
    """Allocate the next event ID and publish a terminal state at most once."""
    changes = {"last_seq": ChatRun.last_seq + 1}
    if kind in TERMINAL:
        changes.update(status=kind, finished_at=now())
    seq = await session.scalar(update(ChatRun).where(
        ChatRun.id == run_id, ChatRun.status == "running",
    ).values(**changes).returning(ChatRun.last_seq))
    if seq is None:
        return False
    session.add(RunEvent(run_id=run_id, seq=seq, kind=kind, payload=payload))
    if kind in TERMINAL:
        outcome = payload.get("outcome", kind)
        await session.execute(update(RunUsage).where(RunUsage.run_id == run_id).values(
            status=outcome, error_code=payload.get("code"),
            elapsed_ms=func.max(0, time_ns() // 1_000_000 - RunUsage.started_at),
        ))
    return True


async def authorized_run(
    session: AsyncSession, ctx: GraphContext, run_id: str, session_id: str | None, *, check_evidence: bool,
) -> ChatRun:
    """Recheck the bearer, conversation owner, department and any committed evidence."""
    if not await current_principal(session, ctx.principal, ctx.scope):
        raise unauthorized()
    run = await session.scalar(
        select(ChatRun).join(Conversation, Conversation.id == ChatRun.session_id).where(
            ChatRun.id == run_id, *owned_sessions(ctx.principal, ctx.scope),
        )
    )
    if run is None or (session_id is not None and run.session_id != session_id):
        raise HTTPException(404, "run_not_found")
    if check_evidence:
        cited = set(await session.scalars(
            select(Citation.chunk_id).join(Message, Message.id == Citation.message_id).where(
                Message.session_id == run.session_id, Message.run_id == run_id, Message.role == "assistant",
            )
        ))
        if cited and set(await load_evidence(session, ctx.scope, list(cited))) != cited:
            raise HTTPException(409, "access_changed")
    return run


class RunHub:
    """Run each graph once and let HTTP streams independently follow its event ledger."""

    def __init__(self, settings: Settings, db: Database, graph):
        self.settings, self.db, self.graph = settings, db, graph
        self.active: dict[str, Execution] = {}
        self.launch_lock = asyncio.Lock()

    async def recover(self) -> None:
        """Close interrupted runs after a process restart and prune expired event payloads."""
        async with self.db.sessions.begin() as session:
            interrupted = await session.execute(
                select(ChatRun.id, ChatRun.session_id).join(Conversation).where(
                    ChatRun.status == "running", Conversation.tenant_id == self.settings.tenant_id,
                )
            )
            for run_id, session_id in interrupted.all():
                await append_event(session, run_id, "error", {
                    "run_id": run_id, "session_id": session_id, "code": "run_process_interrupted",
                    "message": "服务进程已重启，本次生成已中断。",
                })
            expired = select(ChatRun.id).join(Conversation).where(
                ChatRun.finished_at <= now() - self.settings.run_event_retention_seconds,
                Conversation.tenant_id == self.settings.tenant_id,
            )
            await session.execute(delete(RunEvent).where(RunEvent.run_id.in_(expired)))

    async def close(self) -> None:
        """Stop local tasks before disposing the graph checkpoint and model connections."""
        executions = list(self.active.values())
        tasks = [task for execution in executions for task in (execution.idle, execution.task) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.recover()

    async def start(
        self, ctx: GraphContext, question: str, session_id: str | None, *, regenerate: str | None = None,
    ) -> Run:
        """Reserve a slot and launch a graph task independently of HTTP request cancellation."""
        async with self.launch_lock:
            if len(self.active) >= 1 + self.settings.chat_queue_size:
                raise HTTPException(429, "chat_queue_full", headers={"Retry-After": "2"})
            ctx = await self.chat_context(ctx)
            run = await start_run(ctx, question, session_id, regenerate=regenerate)
            execution = Execution(run.session_id)
            self.active[run.id] = execution
            execution.task = asyncio.create_task(self.execute(ctx, run, execution))
            self.start_idle_timer(run.id, execution)
            return run

    async def chat_context(self, ctx: GraphContext) -> GraphContext:
        """Pin the current library's chat connection for a single new run, without checkpointing its key."""
        async with self.db.sessions() as session:
            row = await session.get(ModelConnection, (ctx.scope.tenant_id, ctx.scope.kb_id, "chat"))
        if row is None:
            return ctx
        try:
            return replace(ctx, chat_target=saved_target(ctx.settings, "chat", row))
        except DependencyError as exc:
            return replace(ctx, chat_target_error=exc.code)
        except HTTPException as exc:
            return replace(ctx, chat_target_error=exc.detail)

    async def record(self, run_id: str, kind: str, payload: dict) -> bool:
        """Commit a progress or terminal event and wake any waiting stream."""
        async with self.db.sessions.begin() as session:
            written = await append_event(session, run_id, kind, payload)
        if execution := self.active.get(run_id):
            execution.notify()
        return written

    async def complete(self, ctx: GraphContext, run: Run, state: RagState) -> None:
        """Atomically publish the answer, citations, verified deltas and final event."""
        async with self.db.sessions.begin() as session:
            # Take the SQLite writer lock before reading ACL or publishing evidence.
            active = await session.scalar(update(ChatRun).where(
                ChatRun.id == run.id, ChatRun.status == "running",
            ).values(last_seq=ChatRun.last_seq).returning(ChatRun.id))
            if active is None:
                return
            message_id, citations = await save_answer(session, ctx, run, state)
            usage = state.get("usage", {})
            if usage:
                await session.execute(update(RunUsage).where(RunUsage.run_id == run.id).values(
                    token_in=usage.get("token_in"), token_out=usage.get("token_out"),
                ))
            if citations:
                await append_event(session, run.id, "citations", {"items": citations})
                for citation in citations:
                    await append_event(session, run.id, "delta", {"text": citation["quote"], "citation_ids": [citation["id"]]})
            else:
                await append_event(session, run.id, "delta", {
                    "text": UNANSWERED_TEXT.get(state["outcome"], NO_EVIDENCE), "citation_ids": [],
                })
            await append_event(session, run.id, "done", {
                "run_id": run.id, "session_id": run.session_id, "outcome": state["outcome"],
                "message_id": message_id,
                "degraded": state.get("degraded", False),
            })

    async def execute(self, ctx: GraphContext, run: Run, execution: Execution) -> None:
        """Consume one checkpointed graph and persist its verified output."""
        identity = {"run_id": run.id, "session_id": run.session_id}

        async def on_status(status: dict) -> None:
            await self.record(run.id, "status", status)

        try:
            state = await execute_graph(self.graph, ctx, run, on_status)
            outcome = state["outcome"]
            if outcome in ("retrieval_unavailable", "generation_error"):
                await self.record(run.id, "error", {
                    **identity, "outcome": outcome, "code": state["error_class"],
                    "message": RETRIEVAL_MESSAGE if outcome == "retrieval_unavailable" else MODEL_MESSAGE,
                })
            else:
                await self.complete(ctx, run, state)
        except AccessChanged:
            await self.record(run.id, "error", {
                **identity, "code": "access_changed", "message": "会话或资料权限已变化",
            })
        except Exception as exc:
            logger.error("Chat run %s failed (%s)", run.id, type(exc).__name__)
            await self.record(run.id, "error", {
                **identity, "code": "chat_unavailable", "message": MODEL_MESSAGE,
            })
        finally:
            self.active.pop(run.id, None)
            if execution.idle:
                execution.idle.cancel()
            execution.notify()

    def start_idle_timer(self, run_id: str, execution: Execution) -> None:
        """Cancel unfinished work only after all subscribers have left for the grace period."""
        async def expire() -> None:
            await asyncio.sleep(self.settings.run_reconnect_grace_seconds)
            if not execution.subscribers and self.active.get(run_id) is execution:
                await self.terminate(run_id, execution.session_id, "run_idle_timeout")

        execution.idle = asyncio.create_task(expire())

    async def terminate(self, run_id: str, session_id: str, code: str) -> None:
        """Persist cancellation before stopping upstream generation or retrieval."""
        if await self.record(run_id, "cancelled", {"run_id": run_id, "session_id": session_id, "code": code}):
            execution = self.active.get(run_id)
            if execution and execution.task:
                execution.task.cancel()

    async def cancel(self, ctx: GraphContext, run_id: str) -> RunView:
        """Stop a caller-owned run and return its committed state."""
        async with self.db.sessions() as session:
            run = await authorized_run(session, ctx, run_id, None, check_evidence=False)
        execution = self.active.get(run_id)
        await self.terminate(run_id, run.session_id, "user_cancelled")
        if execution and execution.task and execution.task.cancelling():
            await asyncio.shield(asyncio.gather(execution.task, return_exceptions=True))
        async with self.db.sessions() as session:
            return self.view(await authorized_run(session, ctx, run_id, run.session_id, check_evidence=False))

    def view(self, run: ChatRun) -> RunView:
        """Expose the high-water cursor without returning stale evidence or text."""
        return RunView(
            run_id=run.id, session_id=run.session_id, status=run.status, last_event_id=run.last_seq,
            replay_available=run.finished_at is None or run.finished_at > now() - self.settings.run_event_retention_seconds,
        )

    async def inspect(self, ctx: GraphContext, run_id: str, session_id: str | None = None) -> RunView:
        """Reauthorize a reconnect and inspect the event cursor in one SQLite snapshot."""
        async with self.db.sessions() as session:
            await session.execute(text("BEGIN"))
            return self.view(await authorized_run(session, ctx, run_id, session_id, check_evidence=True))

    async def stream(self, ctx: GraphContext, run_id: str, cursor: int) -> AsyncIterator[str]:
        """Deliver only events after the acknowledged cursor and recheck ACL before each frame."""
        execution = self.active.get(run_id)
        if execution:
            execution.subscribers += 1
            if execution.idle:
                execution.idle.cancel()
                execution.idle = None
        try:
            while True:
                changed = execution.changed if execution and self.active.get(run_id) is execution else None
                async with self.db.sessions() as session:
                    await session.execute(text("BEGIN"))
                    run = await authorized_run(session, ctx, run_id, None, check_evidence=True)
                    if not self.view(run).replay_available:
                        raise HTTPException(410, "run_cursor_expired")
                    row = await session.get(RunEvent, (run_id, cursor + 1))
                if row is not None:
                    cursor = row.seq
                    yield sse(row.kind, row.payload, row.seq)
                    if row.kind in TERMINAL:
                        break
                elif run.status in TERMINAL:
                    break
                elif changed is None:
                    yield sse("error", {"code": "run_process_interrupted", "message": MODEL_MESSAGE})
                    break
                else:
                    try:
                        await asyncio.wait_for(changed.wait(), timeout=self.settings.heartbeat_seconds)
                    except TimeoutError:
                        yield ": keepalive\n\n"
        except HTTPException as exc:
            code = "access_changed" if exc.status_code in (401, 404) else exc.detail
            yield sse("error", {"code": code, "message": "会话续接已停止。"})
        finally:
            if execution:
                execution.subscribers -= 1
                if not execution.subscribers and self.active.get(run_id) is execution:
                    self.start_idle_timer(run_id, execution)
