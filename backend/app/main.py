# Exposes the authenticated M1 API and the locally hosted FastAPI schema console.

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from .acl import Scope, department_ancestors, permission_revision, visible_library
from .admin_config import AdminConfig, ChunkPreview, ChunkPreviewQuery, ChunkRollback, ModelSave, ModelView, ProbeResult
from .admin_operations import operations_router
from .auth import AuthService, Principal, hash_token, require_admin, resolve_principal, unauthorized
from .chat import citation_source
from .chunk_profile import ChunkSettings, ChunkVersion
from .conversation_exports import ExportInput, ExportTicket, create_export, download_export, inspect_export
from .conversations import (
    FeedbackInput, NewSession, RenameSession, SessionHistory, SessionPage, SessionView,
    copy_answer, create_session, delete_session, list_sessions, read_history, rename_session, set_feedback,
)
from .db import Database
from .documents import (DocumentName, DocumentPage, DocumentView, document_view, list_documents, manage_document,
                        read_document, upload_document)
from .eval_report import ReportFormat, render_report
from .eval_runs import EvalRunReport, EvalRunSummary, EvaluationRunner, RunInput, eval_report, eval_runs
from .eval_sets import CaseInput, CaseView, EvaluationSets, FromDebug, SetDetail, SetImport, SetInput, SetView
from .graph import GraphContext, build_graph
from .indexes import SearchIndexes
from .knowledge_bases import LibraryName, LibraryView, ensure_default_library, list_libraries, manage_library
from .model_runtime import ModelPurpose, ModelRuntime
from .models import GraphSetting
from .rebuild import RebuildView
from .retrieval_debug import DebugHistoryDetail, DebugHistoryItem, DebugQuery, DebugReport, debug_detail, debug_history, run_debug, save_debug
from .runs import RunHub, RunStreamResponse, RunView
from .settings import PromptItem, Settings, get_settings

logger = logging.getLogger("kb.api")
bearer = HTTPBearer(auto_error=False)
router = APIRouter()
SWAGGER_ASSETS = {"swagger-ui-bundle.js", "swagger-ui.css", "favicon-32x32.png"}


@dataclass(slots=True)
class Services:
    settings: Settings
    db: Database
    indexes: SearchIndexes
    models: ModelRuntime
    auth: AuthService
    runs: RunHub
    evaluation: EvaluationRunner
    export_pdf_slot: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1))

    def context(self, principal: Principal, scope: Scope | None = None) -> GraphContext:
        """Build a graph context from server configuration and the authenticated account."""
        return GraphContext(
            self.settings, self.db, self.indexes, self.models, principal,
            scope or Scope.from_principal(principal, self.settings),
        )


class LoginPayload(BaseModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    password: SecretStr = Field(min_length=1, max_length=128)


class LoginResult(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class AccountView(BaseModel):
    is_admin: bool


class ChatPayload(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    session_id: UUID | None = None


def services_for(request: Request) -> Services:
    """Get service instances owned by this application lifespan."""
    return request.app.state.services


async def authenticated(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    library_header: Annotated[str | None, Header(alias="X-KB-ID", min_length=1, max_length=64)] = None,
) -> Principal:
    """Reject missing and expired bearer tokens before executing a business endpoint."""
    if credentials is None or len(credentials.credentials) > 128:
        raise unauthorized()
    services = services_for(request)
    try:
        async with services.db.sessions() as session:
            await session.execute(text("BEGIN"))
            principal = await resolve_principal(
                session, hash_token(credentials.credentials), services.settings.tenant_id
            )
            if principal is None:
                raise unauthorized()
            library = await visible_library(session, principal, library_header or services.settings.kb_id)
            if library is None:
                raise HTTPException(404, "kb_not_found")
            ancestry = department_ancestors(principal.tenant_id, principal.department_id)
            departments = tuple(await session.scalars(select(ancestry.c.id)))
            revision = await permission_revision(session, principal.tenant_id)
            graph = await session.get(GraphSetting, (principal.tenant_id, library.id))
            enabled = graph.enabled if graph else services.settings.graphrag_enabled
    except SQLAlchemyError:
        raise HTTPException(503, "database_unavailable") from None
    request.state.kb_scope = Scope(principal.tenant_id, library.id, principal.department_id, library.active_generation,
                                   departments, revision, enabled)
    return principal


Authenticated = Annotated[Principal, Depends(authenticated)]


async def administrator(principal: Authenticated) -> Principal:
    """Require the SQL administrator role before dispatching admin operations."""
    require_admin(principal)
    return principal


Administrator = Annotated[Principal, Depends(administrator)]


def management_context(request: Request, principal: Administrator, response: Response) -> GraphContext:
    """Reuse the authenticated library and bearer scope on the access and observability routes."""
    response.headers["Cache-Control"] = "no-store"
    return services_for(request).context(principal, request.state.kb_scope)


router.include_router(operations_router(management_context))


def admin_configuration(request: Request, principal: Administrator, response: Response) -> AdminConfig:
    """Resolve configuration access using the current administrator and server-selected library."""
    services = services_for(request)
    response.headers["Cache-Control"] = "no-store"
    scope = request.state.kb_scope
    return AdminConfig(services.db, services.settings.model_copy(update={
        "kb_id": scope.kb_id, "index_generation": scope.generation,
    }), principal, services.models)


AdminConfiguration = Annotated[AdminConfig, Depends(admin_configuration)]


@router.get("/admin/kb/chunk-settings", response_model=ChunkSettings, response_model_exclude_defaults=True)
async def chunk_settings(config: AdminConfiguration) -> ChunkSettings:
    """Return the current library's chunk size, overlap and revision."""
    return await config.chunks()


@router.put("/admin/kb/chunk-settings", response_model=ChunkSettings, response_model_exclude_defaults=True)
async def save_chunk_settings(config: AdminConfiguration, payload: ChunkSettings) -> ChunkSettings:
    """Save the next revision for subsequent ingestion jobs."""
    return await config.save_chunks(payload)


@router.get("/admin/kb/chunk-versions", response_model=list[ChunkVersion])
async def chunk_versions(config: AdminConfiguration) -> list[ChunkVersion]:
    """List the saved chunk-parameter history for this library."""
    return await config.chunk_versions()


@router.post("/admin/kb/chunk-rollbacks", response_model=ChunkSettings, response_model_exclude_defaults=True)
async def rollback_chunk_settings(config: AdminConfiguration, payload: ChunkRollback) -> ChunkSettings:
    """Restore an older revision as a new version."""
    return await config.rollback_chunks(payload)


@router.post("/admin/kb/rebuilds", response_model=RebuildView, status_code=202)
async def start_shadow_rebuild(config: AdminConfiguration) -> RebuildView:
    """Queue a worker rebuild without switching the library's active generation."""
    return await config.queue_rebuild()


@router.get("/admin/kb/rebuilds", response_model=list[RebuildView])
async def shadow_rebuilds(config: AdminConfiguration) -> list[RebuildView]:
    """Read recent progress without disclosing originals across libraries."""
    return await config.rebuilds()


@router.post("/admin/kb/chunk-previews", response_model=ChunkPreview, response_model_exclude_defaults=True)
async def chunk_preview(config: AdminConfiguration, payload: ChunkPreviewQuery) -> ChunkPreview:
    """Preview sample chunks without saving the parameters or sample."""
    return await config.preview(payload)


@router.get("/admin/model-connections", response_model=list[ModelView])
async def model_connections(config: AdminConfiguration) -> list[ModelView]:
    """List connection settings with write-only credentials."""
    return await config.models()


@router.put("/admin/model-connections/{purpose}", response_model=ModelView)
async def save_model_connection(config: AdminConfiguration, purpose: ModelPurpose, payload: ModelSave) -> ModelView:
    """Save one model connection for the selected purpose."""
    return await config.save_model(purpose, payload)


@router.post("/admin/model-connections/{purpose}/test", response_model=ProbeResult)
async def test_model_connection(request: Request, config: AdminConfiguration, purpose: ModelPurpose) -> ProbeResult:
    """Test the saved connection using the existing model adapter and synthetic input."""
    return await config.test_model(purpose, services_for(request).models)


@router.post("/auth/login", response_model=LoginResult)
async def login(request: Request, payload: LoginPayload) -> LoginResult:
    """Authenticate an account and issue a bearer token."""
    token, ttl = await services_for(request).auth.login(payload.username, payload.password.get_secret_value())
    return LoginResult(access_token=token, expires_in=ttl)


@router.get("/auth/me", response_model=AccountView)
async def account(principal: Authenticated, response: Response) -> AccountView:
    """Return the current role so the frontend can show its administration entry."""
    response.headers["Cache-Control"] = "no-store"
    return AccountView(is_admin=principal.is_admin)


@router.get("/auth/permission-revision")
async def account_permission_revision(request: Request, _: Authenticated, response: Response) -> dict[str, int]:
    """Expose the current policy version to revalidate already rendered browser history."""
    response.headers["Cache-Control"] = "no-store"
    return {"revision": request.state.kb_scope.permission_epoch}


@router.get("/kbs", response_model=list[LibraryView])
async def knowledge_bases(request: Request, principal: Authenticated, response: Response) -> list[LibraryView]:
    """List libraries visible to the authenticated account's current department."""
    services = services_for(request)
    response.headers["Cache-Control"] = "no-store"
    return await list_libraries(services.db, services.settings, principal)


@router.post("/admin/kbs", response_model=LibraryView, status_code=201)
async def add_knowledge_base(request: Request, principal: Administrator, payload: LibraryName) -> LibraryView:
    """Create a library restricted to the administrator's department."""
    services = services_for(request)
    return await manage_library(services.db, services.settings, principal, name=payload.name)


@router.patch("/admin/kbs/{kb_id}", response_model=LibraryView)
async def edit_knowledge_base(
    request: Request, principal: Administrator, kb_id: str, payload: LibraryName,
) -> LibraryView:
    """Rename an accessible library without changing its identifier."""
    services = services_for(request)
    return await manage_library(services.db, services.settings, principal, kb_id=kb_id, name=payload.name)


@router.delete("/admin/kbs/{kb_id}", status_code=204)
async def retire_knowledge_base(request: Request, principal: Administrator, kb_id: str) -> Response:
    """Retire an accessible non-default library and revoke its API scope."""
    services = services_for(request)
    await manage_library(services.db, services.settings, principal, kb_id=kb_id)
    return Response(status_code=204)


@router.post("/admin/retrieval-tests", response_model=DebugReport, responses={
    403: {"description": "Administrator required"},
    503: {"description": "Both recall lanes unavailable, or the business database is unavailable"},
})
async def retrieval_debug(
    request: Request, principal: Administrator, payload: DebugQuery, response: Response, save: bool = False,
) -> DebugReport:
    """Compare the four retrieval lanes within the authenticated administrator's department."""
    ctx = services_for(request).context(principal, request.state.kb_scope)
    report = await run_debug(ctx, payload)
    if save:
        report = await save_debug(ctx, report)
    response.headers["Cache-Control"] = "no-store"
    if report.code:
        response.status_code = 503
    return report


@router.get("/admin/retrieval-tests", response_model=list[DebugHistoryItem])
async def retrieval_history(
    request: Request, principal: Administrator, response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 30, offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DebugHistoryItem]:
    """List saved four-lane runs in the current library and department."""
    response.headers["Cache-Control"] = "no-store"
    return await debug_history(services_for(request).context(principal, request.state.kb_scope), limit, offset)


@router.get("/admin/retrieval-tests/{history_id}", response_model=DebugHistoryDetail)
async def retrieval_history_detail(
    request: Request, principal: Administrator, history_id: UUID, response: Response,
) -> DebugHistoryDetail:
    """Open one stored comparison after verifying current access to its sources."""
    response.headers["Cache-Control"] = "no-store"
    return await debug_detail(services_for(request).context(principal, request.state.kb_scope), str(history_id))


def evaluation_sets_for(request: Request, principal: Administrator, response: Response) -> EvaluationSets:
    """Inject the current scope for all evaluation dataset operations."""
    response.headers["Cache-Control"] = "no-store"
    return EvaluationSets(services_for(request).context(principal, request.state.kb_scope))


AdminSets = Annotated[EvaluationSets, Depends(evaluation_sets_for)]


@router.get("/admin/eval-sets", response_model=list[SetView])
async def list_evaluation_sets(store: AdminSets) -> list[SetView]:
    """List the visible evaluation datasets."""
    return await store.list()


@router.post("/admin/eval-sets", response_model=SetView, status_code=201)
async def new_evaluation_set(store: AdminSets, payload: SetInput) -> SetView:
    """Create an editable empty evaluation dataset."""
    return await store.create(payload.name)


@router.post("/admin/eval-sets/import", response_model=SetView, status_code=201)
async def import_evaluation_set(store: AdminSets, payload: SetImport) -> SetView:
    """Import a JSON dataset after validating all gold references."""
    return await store.create(payload.name, payload.cases)


@router.get("/admin/eval-sets/{set_id}", response_model=SetDetail)
async def evaluation_set(store: AdminSets, set_id: UUID) -> SetDetail:
    """Read the dataset and its currently visible gold references."""
    return await store.detail(str(set_id))


@router.patch("/admin/eval-sets/{set_id}", response_model=SetView)
async def rename_evaluation_set(store: AdminSets, set_id: UUID, payload: SetInput) -> SetView:
    """Rename a dataset and increment its editable revision."""
    return await store.update(str(set_id), payload.name)


@router.delete("/admin/eval-sets/{set_id}", status_code=204)
async def delete_evaluation_set(store: AdminSets, set_id: UUID) -> Response:
    """Retire an editable dataset while leaving historical run reports immutable."""
    await store.update(str(set_id))
    return Response(status_code=204)


@router.post("/admin/eval-sets/{set_id}/cases", response_model=CaseView, status_code=201)
async def add_evaluation_case(store: AdminSets, set_id: UUID, payload: CaseInput) -> CaseView:
    """Create a gold case in a visible evaluation dataset."""
    return await store.add_case(str(set_id), payload)


@router.post("/admin/eval-sets/{set_id}/cases/from-debug", response_model=CaseView, status_code=201)
async def case_from_debug(store: AdminSets, set_id: UUID, payload: FromDebug) -> CaseView:
    """Convert a saved diagnostic question and administrator-selected evidence to a gold case."""
    return await store.add_case(str(set_id), payload)


@router.patch("/admin/eval-cases/{case_id}", response_model=CaseView)
async def edit_evaluation_case(store: AdminSets, case_id: UUID, payload: CaseInput) -> CaseView:
    """Update a case and publish a new editable dataset revision."""
    return await store.edit_case(str(case_id), payload)


@router.delete("/admin/eval-cases/{case_id}", status_code=204)
async def delete_evaluation_case(store: AdminSets, case_id: UUID) -> Response:
    """Remove a case from the editable dataset."""
    await store.edit_case(str(case_id))
    return Response(status_code=204)


@router.post("/admin/eval-sets/{set_id}/runs", response_model=EvalRunSummary, status_code=202)
async def queue_evaluation(
    request: Request, store: AdminSets, set_id: UUID, payload: RunInput,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)] = None,
) -> EvalRunSummary:
    """Freeze the selected revision and queue retrieval-only or QA evaluation."""
    return await services_for(request).evaluation.submit(store.ctx, str(set_id), payload, idempotency_key)


@router.get("/admin/eval-runs", response_model=list[EvalRunSummary])
async def list_evaluation_runs(
    store: AdminSets, set_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[EvalRunSummary]:
    """List evaluation progress and history under current administrator scope."""
    return await eval_runs(store.ctx, str(set_id) if set_id else None, limit, offset)


@router.get("/admin/eval-runs/{run_id}", response_model=EvalRunReport)
async def evaluation_run(store: AdminSets, run_id: UUID) -> EvalRunReport:
    """Read a scoped, ACL-checked run snapshot and per-case ranks."""
    return await eval_report(store.ctx, str(run_id))


@router.get("/admin/eval-runs/{run_id}/export")
async def export_evaluation(store: AdminSets, run_id: UUID, format: ReportFormat = "json") -> Response:
    """Download Markdown or JSON after reauthorizing the recorded evidence."""
    content, media_type, filename = render_report(await eval_report(store.ctx, str(run_id), export=True), format)
    return Response(content, media_type=media_type, headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/documents", response_model=DocumentView, status_code=202)
async def upload(
    request: Request, principal: Authenticated, file: Annotated[UploadFile, File()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)] = None,
) -> DocumentView:
    """Enqueue a TXT, Markdown, PDF or DOCX upload for the authenticated department."""
    services = services_for(request)
    row = await upload_document(services.db, services.settings, principal, file, idempotency_key, request.state.kb_scope)
    return document_view(row, principal)


@router.get("/documents", response_model=DocumentPage)
async def documents(
    request: Request, principal: Authenticated, cursor: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> DocumentPage:
    """List ACL-scoped uploads and their three processing statuses."""
    services = services_for(request)
    return await list_documents(services.db, services.settings, principal, str(cursor) if cursor else None, limit,
                                request.state.kb_scope)


@router.get("/documents/{doc_id}", response_model=DocumentView)
async def document_details(request: Request, principal: Authenticated, doc_id: UUID, response: Response) -> DocumentView:
    """Read a document in the selected authorized library."""
    response.headers["Cache-Control"] = "no-store"
    return await read_document(services_for(request).db, principal, request.state.kb_scope, str(doc_id))


@router.patch("/admin/documents/{doc_id}", response_model=DocumentView)
async def rename_document(request: Request, principal: Administrator, doc_id: UUID, payload: DocumentName) -> DocumentView:
    """Change one department document's display name."""
    return await manage_document(services_for(request).db, principal, request.state.kb_scope, str(doc_id),
                                 filename=payload.filename)


@router.delete("/admin/documents/{doc_id}", status_code=204)
async def retire_document(request: Request, principal: Administrator, doc_id: UUID) -> Response:
    """Retire a document without retaining access through old evidence."""
    await manage_document(services_for(request).db, principal, request.state.kb_scope, str(doc_id))
    return Response(status_code=204)


@router.post(
    "/chat", response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def chat(request: Request, principal: Authenticated, payload: ChatPayload) -> StreamingResponse:
    """Launch one authorized question and stream its durable events."""
    services = services_for(request)
    ctx = services.context(principal, request.state.kb_scope)
    run = await services.runs.start(ctx, payload.question, str(payload.session_id) if payload.session_id else None)
    return run_stream(services.runs, ctx, run.id, run.session_id, 0)


@router.get("/sessions", response_model=SessionPage)
async def sessions(
    request: Request, principal: Authenticated, response: Response,
    offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> SessionPage:
    """List history for the currently authorized account and department."""
    response.headers["Cache-Control"] = "no-store"
    return await list_sessions(services_for(request).context(principal, request.state.kb_scope), offset, limit)


@router.post("/sessions", response_model=SessionView, status_code=201)
async def new_session(request: Request, principal: Authenticated, payload: NewSession) -> SessionView:
    """Create an owned conversation using a browser-independent session identifier."""
    return await create_session(services_for(request).context(principal, request.state.kb_scope), payload.title)


@router.patch("/sessions/{session_id}", response_model=SessionView)
async def change_session_title(
    request: Request, principal: Authenticated, session_id: UUID, payload: RenameSession,
) -> SessionView:
    """Rename a conversation within the current account's scope."""
    return await rename_session(services_for(request).context(principal, request.state.kb_scope), str(session_id), payload.title)


@router.delete("/sessions/{session_id}", status_code=204)
async def remove_session(request: Request, principal: Authenticated, session_id: UUID) -> Response:
    """Delete a conversation and its associated history."""
    services = services_for(request)
    await delete_session(services.context(principal, request.state.kb_scope), str(session_id), services.runs.graph.checkpointer,
                         services.runs.active.__contains__)
    return Response(status_code=204)


@router.get("/sessions/{session_id}/messages", response_model=SessionHistory)
async def session_messages(request: Request, principal: Authenticated, session_id: UUID, response: Response) -> SessionHistory:
    """Load an owned conversation with revoked evidence redacted."""
    response.headers["Cache-Control"] = "no-store"
    return await read_history(services_for(request).context(principal, request.state.kb_scope), str(session_id))


@router.post("/sessions/{session_id}/exports", response_model=ExportTicket, status_code=202)
async def request_export(
    request: Request, principal: Authenticated, session_id: UUID, payload: ExportInput, response: Response,
) -> ExportTicket:
    """Create a scoped export ticket for a fixed set of messages."""
    response.headers["Cache-Control"] = "no-store"
    return await create_export(services_for(request).context(principal, request.state.kb_scope), str(session_id), payload.format)


@router.get("/exports/{export_id}", response_model=ExportTicket)
async def export_status(request: Request, principal: Authenticated, export_id: UUID, response: Response) -> ExportTicket:
    """Return the current status of the caller's export ticket."""
    response.headers["Cache-Control"] = "no-store"
    return await inspect_export(services_for(request).context(principal, request.state.kb_scope), str(export_id))


@router.get("/exports/{export_id}/file")
async def export_file(request: Request, principal: Authenticated, export_id: UUID) -> Response:
    """Render and download an owned export after checking current document permissions."""
    services = services_for(request)
    content, media_type, filename = await download_export(
        services.context(principal, request.state.kb_scope), str(export_id), services.export_pdf_slot,
    )
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/runs/{run_id}/regenerate", response_class=StreamingResponse)
async def regenerate_run(request: Request, principal: Authenticated, run_id: UUID) -> StreamingResponse:
    """Regenerate an owned original question as a new run and keep the previous answer."""
    services = services_for(request)
    ctx = services.context(principal, request.state.kb_scope)
    run = await services.runs.start(ctx, "", None, regenerate=str(run_id))
    return run_stream(services.runs, ctx, run.id, run.session_id, 0)


@router.get("/messages/{message_id}/answer")
async def answer_text(request: Request, principal: Authenticated, message_id: UUID, response: Response) -> dict[str, str]:
    """Return only currently visible answer text for copying."""
    response.headers["Cache-Control"] = "no-store"
    return {"text": await copy_answer(services_for(request).context(principal, request.state.kb_scope), str(message_id))}


@router.put("/messages/{message_id}/feedback", response_model=FeedbackInput)
async def feedback(
    request: Request, principal: Authenticated, message_id: UUID, payload: FeedbackInput,
) -> FeedbackInput:
    """Set or revoke the current user's feedback on a visible answer."""
    return await set_feedback(services_for(request).context(principal, request.state.kb_scope), str(message_id), payload)


@router.get("/prompt-items", response_model=list[PromptItem])
@router.get("/kbs/{kb_id}/prompt-items", response_model=list[PromptItem])
async def prompt_items(
    request: Request, principal: Authenticated, kb_id: str | None = None,
    type: str | None = None,
) -> list[PromptItem]:
    """List enabled starter prompts for the server-selected knowledge base."""
    ctx = services_for(request).context(principal, request.state.kb_scope)
    if kb_id is not None and kb_id != ctx.scope.kb_id:
        raise HTTPException(404, "kb_not_found")
    return sorted(
        (item for item in ctx.settings.prompt_items if item.enabled and (type is None or item.type == type)),
        key=lambda item: item.rank,
    )


def run_stream(hub: RunHub, ctx: GraphContext, run_id: str, session_id: str, cursor: int) -> StreamingResponse:
    """Serve the same SSE contract for new and resumed subscribers."""
    return RunStreamResponse(
        hub.stream(ctx, run_id, cursor), media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no",
            "X-Run-ID": run_id, "X-Session-ID": session_id,
        },
    )


@router.get("/runs/{run_id}/events", response_class=StreamingResponse)
async def resume_run(
    request: Request, principal: Authenticated, run_id: UUID, session_id: UUID | None = None,
    cursor: Annotated[int, Header(alias="Last-Event-ID", ge=0, le=2**53 - 1)] = 0,
) -> Response:
    """Replay strictly after the client's last applied ID and follow the same live execution."""
    services = services_for(request)
    ctx = services.context(principal, request.state.kb_scope)
    run = await services.runs.inspect(ctx, str(run_id), str(session_id) if session_id else None)
    if not run.replay_available:
        raise HTTPException(410, "run_cursor_expired")
    if cursor > run.last_event_id:
        raise HTTPException(409, "run_cursor_ahead")
    if run.status != "running" and cursor == run.last_event_id:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return run_stream(services.runs, ctx, run.run_id, run.session_id, cursor)


@router.get("/runs/{run_id}", response_model=RunView)
async def inspect_run(request: Request, principal: Authenticated, run_id: UUID, response: Response) -> RunView:
    """Return an authorized run status and cursor, including after replay expiry."""
    services = services_for(request)
    response.headers["Cache-Control"] = "no-store"
    return await services.runs.inspect(services.context(principal, request.state.kb_scope), str(run_id))


@router.post("/runs/{run_id}/cancel", response_model=RunView)
async def cancel_run(request: Request, principal: Authenticated, run_id: UUID, response: Response) -> RunView:
    """Cancel a caller-owned execution without confusing cancellation with disconnect."""
    services = services_for(request)
    response.headers["Cache-Control"] = "no-store"
    return await services.runs.cancel(services.context(principal, request.state.kb_scope), str(run_id))


@router.get("/citations/{citation_id}/source")
async def source(request: Request, principal: Authenticated, citation_id: UUID, response: Response) -> dict:
    """Reauthorize access to the exact cited quotation and its document coordinates."""
    response.headers["Cache-Control"] = "no-store"
    return await citation_source(services_for(request).context(principal, request.state.kb_scope), str(citation_id))


def create_app(settings: Settings | None = None, *, indexes_factory=SearchIndexes, models_factory=ModelRuntime) -> FastAPI:
    """Configure the API with local services and a SQLite-backed StateGraph."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.originals_dir.mkdir(parents=True, exist_ok=True)
        settings.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        db = Database(settings)
        indexes, models = indexes_factory(settings), models_factory(settings)
        try:
            await ensure_default_library(db, settings)
            async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoint_path)) as saver:
                runs = RunHub(settings, db, build_graph(saver))
                await runs.recover()
                evaluation = EvaluationRunner(db, settings)
                await evaluation.recover()
                app.state.services = Services(
                    settings, db, indexes, models, AuthService(db, settings), runs, evaluation,
                )
                try:
                    yield
                finally:
                    try:
                        await evaluation.close()
                    finally:
                        await runs.close()
        finally:
            try:
                await indexes.close()
            finally:
                await models.close()
                await db.close()

    app = FastAPI(title="本地企业知识库 · M1 API", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.include_router(router, prefix="/api/v1")
    app.include_router(router, include_in_schema=False)

    frontend_assets = settings.frontend_dir / "assets"
    if frontend_assets.is_dir():
        app.mount("/assets", StaticFiles(directory=frontend_assets), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    async def frontend_page():
        """Serve the built SPA on the same origin as the protected API."""
        index = settings.frontend_dir / "index.html"
        if not index.is_file():
            return PlainTextResponse("Frontend build is missing. See the M1 frontend startup guide.", 503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    @app.exception_handler(SQLAlchemyError)
    async def handle_database_error(_: Request, exc: SQLAlchemyError):
        logger.error("SQL operation failed (%s)", type(exc).__name__)
        return JSONResponse({"detail": "database_unavailable"}, status_code=503)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError):
        errors = [
            {"loc": item["loc"], "type": item["type"], "msg": item["msg"]}
            for item in exc.errors()
        ]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.get("/docs-assets/{asset}", include_in_schema=False)
    async def docs_asset(asset: str):
        if asset not in SWAGGER_ASSETS or not (settings.swagger_dir / asset).is_file():
            raise HTTPException(404, "docs_asset_not_found")
        return FileResponse(settings.swagger_dir / asset)

    @app.get("/docs", include_in_schema=False)
    async def docs():
        if not all((settings.swagger_dir / asset).is_file() for asset in ("swagger-ui-bundle.js", "swagger-ui.css")):
            return PlainTextResponse("Local Swagger UI assets are missing. See the M1 backend startup guide.", 503)
        return get_swagger_ui_html(
            openapi_url=app.openapi_url, title=app.title,
            swagger_js_url="/docs-assets/swagger-ui-bundle.js",
            swagger_css_url="/docs-assets/swagger-ui.css",
            swagger_favicon_url="/docs-assets/favicon-32x32.png",
            swagger_ui_parameters={"persistAuthorization": False},
        )

    return app
