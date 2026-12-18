"""FastAPI app factory and HTTP/SSE contract."""

import asyncio
import hmac
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .chat import ChatService, StreamTrace, estimate_text_tokens
from .config import Settings, get_settings
from .runtime import prepare_runtime_workspace, validate_runtime_workspace
from .errors import (
    ContextTooLarge,
    InferenceBusy,
    InvalidProviderResponse,
    ModelUnavailable,
    ProviderTimeout,
    ProviderUnavailable,
    ExecutionBudgetExceeded,
)
from .ollama import OllamaProvider
from .schemas import (
    ChatRequest,
    ChatResponse,
    ChatMessage,
    ErrorDetail,
    ErrorResponse,
    HealthResponse,
    InferenceMetrics,
    ModelInfo,
    ModelsResponse,
    RuntimeIdentityResponse,
)
from .documents.repository import DocumentRepository
from .documents.routes import router as documents_router
from .documents.service import DocumentProcessingJobService
from .documents.storage import FileStorageService
from .rag.database import RagDatabase
from .rag.database import current_owner_id
from .rag.embeddings import OllamaEmbeddingProvider
from .rag.indexing import RagIndexingService
from .rag.repository import RagRepository
from .rag.retrieval import RetrievalService
from .rag.context import RagContextBuilder
from .rag.chat import RagChatService
from .rag.agentic import AgenticRagService
from .rag.errors import RagError
from .rag.routes import router as rag_router
from .conversations.repository import ConversationRepository
from .conversations.routes import router as conversations_router
from .auth import AuthRepository, AuthService
from .auth_routes import router as auth_router
from .agent_runtime.runtime import ExecutionRuntime, encode_legacy_sse, format_sse
from .agent_runtime.streaming import CancellableStreamingResponse
from .agent_runtime.workflows import (
    AdaptiveDocumentWorkflow, AgenticDocumentWorkflow, DocumentWorkflowServices,
    GeneralAssistantWorkflow, StandardDocumentWorkflow,
)
from .agent_runtime.runtime import WorkflowRegistry
from .agent_runtime.registry import default_agent_registry
from .agent_runtime.resources import ResourceController, ResourceError
from .medical.extraction import MedicalExtractionWorkflow
from .medical.prescription_extraction import PrescriptionExtractionWorkflow
from .medical.repository import MedicalRepository
from .medical.routes import router as medical_router
from .medical.service import MedicalProcessingService
from .medical.prescription_service import PrescriptionProcessingService
from .medical.rag import MedicalDocumentAdapter, MedicalIndexingService
from .medical.deletion import (MedicalDeletionService, MedicalOperationRegistry,
    UnavailableMedicalProjectionCleanup)
from .medical.qa import MedicalChatWorkflow, MedicalRetrievalService

logger = logging.getLogger("documind")
SAFE_HOSTS = ["127.0.0.1", "localhost"]


class RequestSizeLimitMiddleware:
    def __init__(self, app: Any, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Awaitable[Any]], send: Callable[..., Awaitable[Any]]) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        declared_size = headers.get(b"content-length")
        if declared_size:
            try:
                if int(declared_size) > self.max_bytes:
                    response = JSONResponse(status_code=413, content={"error": {"code": "request_too_large", "message": "Request exceeds the allowed size.", "request_id": str(uuid.uuid4())}})
                    await response(scope, receive, send)
                    return
            except ValueError:
                response = JSONResponse(status_code=400, content={"error": {"code": "invalid_content_length", "message": "Invalid request size.", "request_id": str(uuid.uuid4())}})
                await response(scope, receive, send)
                return
        consumed = 0

        async def limited_receive() -> Any:
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > self.max_bytes:
                    raise RequestTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestTooLarge:
            response = JSONResponse(status_code=413, content={"error": {"code": "request_too_large", "message": "Request exceeds the allowed size.", "request_id": str(uuid.uuid4())}})
            await response(scope, receive, send)


class RequestTooLarge(Exception):
    pass


def event(name: str, data: dict[str, Any]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def create_app(settings: Settings | None = None, provider: OllamaProvider | None = None) -> FastAPI:
    cfg = settings or get_settings()
    ollama = provider or OllamaProvider(cfg.ollama_base_url, cfg.ollama_timeout_seconds)
    document_repository = DocumentRepository(cfg.data_dir / "documents.sqlite3")
    conversation_repository = ConversationRepository(cfg.data_dir / "conversations.sqlite3")
    resources = ResourceController(cfg, conversation_repository)
    service = ChatService(cfg, ollama, resources)
    auth_repository = AuthRepository(cfg.data_dir / "auth.sqlite3", idle_seconds=cfg.auth_session_idle_seconds, absolute_seconds=cfg.auth_session_absolute_seconds)
    auth_service = AuthService(auth_repository)
    agent_registry = default_agent_registry(medical_ingestion_enabled=cfg.medical_ingestion_enabled,
        medical_chat_enabled=cfg.medical_ingestion_enabled and cfg.rag_enabled and cfg.database_url is not None)
    document_storage = FileStorageService(cfg, cfg.max_document_size_bytes, cfg.max_document_pages)
    database = RagDatabase(cfg)
    rag_repository = RagRepository(database) if database.configured else None
    embeddings = OllamaEmbeddingProvider(cfg, resources) if database.configured else None
    rag_indexing = RagIndexingService(cfg, document_repository, rag_repository, embeddings) if rag_repository and embeddings else None
    document_jobs = DocumentProcessingJobService(cfg, document_repository, document_storage, service, rag_indexing, resources)
    retrieval = RetrievalService(cfg, document_repository, rag_repository, embeddings, 0) if rag_repository and embeddings else None
    rag_chat = RagChatService(cfg, retrieval, RagContextBuilder(cfg), service) if retrieval else None
    medical_repository = MedicalRepository(cfg.data_dir / "documents.sqlite3")
    medical_storage = FileStorageService(cfg, cfg.max_document_size_bytes, cfg.max_document_pages, namespace="medical_documents")
    medical_operations = MedicalOperationRegistry(medical_repository)
    medical_embeddings = OllamaEmbeddingProvider(cfg, resources) if cfg.medical_ingestion_enabled and rag_repository else None
    medical_document_adapter = MedicalDocumentAdapter(medical_repository, medical_operations)
    medical_indexing_worker = RagIndexingService(cfg, medical_document_adapter, rag_repository, medical_embeddings) if rag_repository and medical_embeddings else None
    medical_indexing = MedicalIndexingService(medical_repository, medical_storage, medical_indexing_worker,
        cfg.max_document_pages, cfg.max_extracted_chars) if medical_indexing_worker else None
    medical_retrieval = MedicalRetrievalService(cfg, medical_repository, rag_repository, medical_embeddings, medical_indexing_worker) if rag_repository and medical_embeddings and medical_indexing_worker else None
    medical_rag_chat = RagChatService(cfg, medical_retrieval, RagContextBuilder(cfg), service) if medical_retrieval else None
    medical_chat_workflow = MedicalChatWorkflow(medical_rag_chat, medical_repository) if medical_rag_chat and medical_indexing else None
    def tool_session_is_valid(context: Any) -> bool:
        principal = auth_repository.validate_session(context.session_token, touch=False)
        return bool(principal and principal.user_id == context.owner_id)

    agentic_rag = AgenticRagService(cfg, retrieval, RagContextBuilder(cfg), service, agent_registry, tool_session_is_valid) if retrieval else None
    rag_services = (rag_repository, rag_indexing, retrieval, rag_chat) if all((rag_repository, rag_indexing, retrieval, rag_chat)) else None
    workflows = WorkflowRegistry()
    workflows.register(GeneralAssistantWorkflow(service, cfg))
    medical_workflow = MedicalExtractionWorkflow(service) if cfg.medical_ingestion_enabled else None
    prescription_workflow = PrescriptionExtractionWorkflow(service) if cfg.medical_ingestion_enabled else None
    if medical_workflow is not None:
        workflows.register(medical_workflow)
    if prescription_workflow is not None:
        workflows.register(prescription_workflow)
    if medical_chat_workflow is not None:
        workflows.register(medical_chat_workflow)
    if rag_chat is not None:
        document_workflows = DocumentWorkflowServices(cfg, rag_chat, agentic_rag)
        workflows.register(StandardDocumentWorkflow(document_workflows, "document.standard"))
        workflows.register(AdaptiveDocumentWorkflow(document_workflows, "document.auto"))
        if agentic_rag is not None:
            workflows.register(AgenticDocumentWorkflow(document_workflows, "document.agentic"))
    workflows.validate(agent_registry)
    execution_runtime = ExecutionRuntime(cfg, auth_repository, conversation_repository, workflows, agent_registry, resources)
    medical_processing = MedicalProcessingService(cfg, medical_repository, medical_storage, execution_runtime, medical_workflow, medical_indexing, medical_operations) if medical_workflow else None
    medical_prescription_processing = PrescriptionProcessingService(
        cfg, medical_repository, medical_storage, execution_runtime, prescription_workflow, medical_indexing, medical_operations,
    ) if prescription_workflow else None
    medical_deletion = MedicalDeletionService(medical_repository,
        medical_indexing or UnavailableMedicalProjectionCleanup(), medical_storage,
        medical_operations) if medical_processing is not None else None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        workspace_marker = validate_runtime_workspace(cfg)
        if database.configured:
            await database.validate_identity()
        workspace_marker = prepare_runtime_workspace(cfg, workspace_marker)
        conversation_repository.initialize()
        await resources.quotas.recover_interrupted()
        auth_repository.initialize()
        app.state.runtime_id = workspace_marker["workspace_id"] if workspace_marker else "personal-local"
        if database.configured:
            try:
                await database.migrate()
            except Exception as exc:
                raise RuntimeError("RAG database migration failed after identity validation; refusing startup") from exc
        document_jobs.prepare()
        rag_error_code = None if database.configured else "database_not_configured"
        rag_available = False
        if database.configured and rag_indexing is not None:
            try:
                await rag_indexing.start()
                rag_available = rag_indexing.ready
                rag_error_code = rag_indexing.error_code
                if retrieval is not None and rag_indexing.model_version_id is not None:
                    retrieval.model_version_id = rag_indexing.model_version_id
            except Exception as exc:
                rag_error_code = "rag_startup_failed"
                logger.warning("RAG startup unavailable error_type=%s", type(exc).__name__)
        app.state.rag_available = rag_available
        app.state.rag_error_code = rag_error_code
        await document_jobs.start()
        if medical_processing is not None:
            medical_processing.prepare()
            if medical_deletion is not None:
                await medical_deletion.recover_pending(limit=100)
            if medical_indexing_worker is not None:
                await medical_indexing_worker.start()
                if medical_indexing is not None:
                    await medical_indexing.recover_ready_documents()
            await medical_processing.start()
        if medical_prescription_processing is not None:
            medical_prescription_processing.prepare()
            await medical_prescription_processing.start()
        try:
            yield
        finally:
            if medical_prescription_processing is not None:
                await medical_prescription_processing.stop()
            if medical_indexing_worker is not None:
                await medical_indexing_worker.stop()
            if medical_processing is not None:
                await medical_processing.stop()
            await document_jobs.stop()
            if rag_indexing is not None:
                await rag_indexing.stop()
            await ollama.close()

    app = FastAPI(title=cfg.app_name, version=cfg.app_version, lifespan=lifespan)
    app.state.provider = ollama
    app.state.execution_runtime = execution_runtime
    app.state.resource_controller = resources
    app.state.chat_service = service
    app.state.settings = cfg
    app.state.runtime_id = "uninitialized"
    app.state.document_repository = document_repository
    app.state.conversation_repository = conversation_repository
    app.state.auth_repository = auth_repository
    app.state.auth_service = auth_service
    app.state.document_storage = document_storage
    app.state.document_jobs = document_jobs
    app.state.medical_repository = medical_repository
    app.state.medical_operation_registry = medical_operations
    app.state.medical_deletion_service = medical_deletion
    app.state.medical_indexing = medical_indexing
    app.state.medical_chat_available = medical_chat_workflow is not None
    app.state.medical_processing = medical_processing
    app.state.medical_prescription_processing = medical_prescription_processing
    app.state.rag_services = rag_services
    app.state.agentic_rag_service = agentic_rag
    app.state.rag_available = False
    app.state.rag_error_code = "database_not_configured" if not database.configured else "not_started"
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=cfg.max_request_bytes)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=SAFE_HOSTS)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "Last-Event-ID", "X-DocuMind-Runtime-ID", "X-DocuMind-CSRF"],
    )

    @app.exception_handler(Exception)
    async def safe_error_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        logger.error("Unhandled API error request_id=%s type=%s", request_id, type(exc).__name__)
        error = ErrorResponse(error=ErrorDetail(code="internal_error", message="The request could not be completed.", request_id=request_id))
        return JSONResponse(status_code=500, content=error.model_dump())

    @app.exception_handler(RequestValidationError)
    async def safe_validation_error_handler(request: Request, _: RequestValidationError) -> JSONResponse:
        return error_response(422, "invalid_request", "The request did not match the expected format.", request.state.request_id)

    @app.exception_handler(RagError)
    async def safe_rag_error_handler(request: Request, exc: RagError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, request.state.request_id)

    @app.exception_handler(ResourceError)
    async def safe_resource_error_handler(request: Request, exc: ResourceError) -> JSONResponse:
        response = error_response(exc.status_code, exc.code, exc.message, request.state.request_id)
        if exc.retry_after is not None:
            response.headers["Retry-After"] = str(exc.retry_after)
        return response

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[..., Awaitable[Any]]) -> Any:
        request.state.request_id = str(uuid.uuid4())
        origin = request.headers.get("origin")
        host = request.headers.get("host", "").split(":")[0]
        if host not in {"127.0.0.1", "localhost"}:
            return JSONResponse(status_code=400, content={"error": {"code": "invalid_host", "message": "Request host is not allowed.", "request_id": request.state.request_id}})
        if origin and origin not in cfg.allowed_origins:
            return JSONResponse(status_code=403, content={"error": {"code": "origin_not_allowed", "message": "Request origin is not allowed.", "request_id": request.state.request_id}})
        is_api = request.url.path.startswith("/api/")
        unsafe = request.method not in {"GET", "HEAD", "OPTIONS"}
        if is_api and unsafe and (origin is None or origin not in cfg.allowed_origins):
            return JSONResponse(status_code=403, content={"error": {"code": "origin_required", "message": "A valid local request origin is required.", "request_id": request.state.request_id}})
        if origin and request.url.path.startswith("/api/") and request.url.path != "/api/runtime" and request.method != "OPTIONS":
            expected_runtime_id = getattr(app.state, "runtime_id", "uninitialized")
            if request.headers.get("x-documind-runtime-id") != expected_runtime_id:
                return JSONResponse(status_code=409, content={"error": {"code": "runtime_identity_mismatch", "message": "The selected local runtime changed. Refresh the application before continuing.", "request_id": request.state.request_id}})
        public_paths = {"/api/health", "/api/runtime", "/api/models", "/api/auth/setup", "/api/auth/session"}
        public_auth = {"/api/auth/login", "/api/auth/register"}
        token = request.cookies.get("documind_session")
        idle_activity = is_api and request.url.path not in {"/api/health", "/api/runtime", "/api/models", "/api/auth/setup"}
        principal = auth_repository.validate_session(token, touch=idle_activity) if token else None
        if principal:
            request.state.principal = principal
            request.state.user_id = principal.user_id
            request.state.username = principal.username
            request.state.session_hash = principal.session_hash
        if is_api and request.method != "OPTIONS" and request.url.path not in public_paths and request.url.path not in public_auth and principal is None:
            response = JSONResponse(status_code=401, content={"error": {"code": "authentication_required", "message": "Sign in to continue.", "request_id": request.state.request_id}})
            response.delete_cookie("documind_session", path="/", secure=cfg.auth_cookie_secure, httponly=True, samesite="strict")
            return response
        if is_api and unsafe and request.url.path not in public_auth and request.url.path not in {"/api/auth/logout"}:
            csrf = request.headers.get("x-documind-csrf", "")
            if principal is None or not csrf or not hmac.compare_digest(csrf, principal.csrf_token):
                return JSONResponse(status_code=403, content={"error": {"code": "csrf_validation_failed", "message": "The request could not be verified. Refresh and try again.", "request_id": request.state.request_id}})
        if request.url.path == "/api/auth/logout" and unsafe:
            csrf = request.headers.get("x-documind-csrf", "")
            if principal is None or not csrf or not hmac.compare_digest(csrf, principal.csrf_token):
                return JSONResponse(status_code=403, content={"error": {"code": "csrf_validation_failed", "message": "The request could not be verified. Refresh and try again.", "request_id": request.state.request_id}})
        owner_token = current_owner_id.set(principal.user_id if principal else None)
        try:
            return await call_next(request)
        finally:
            current_owner_id.reset(owner_token)

    @app.get("/api/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        try:
            models = await ollama.list_models()
            available = True
        except (ProviderUnavailable, ProviderTimeout, InvalidProviderResponse):
            models = []
            available = False
        model_present = any(item.get("name") == cfg.ollama_model for item in models)
        return HealthResponse(
            status="ok", backend_available=True, ollama_available=available,
            configured_model=cfg.ollama_model, model_available=model_present, version=cfg.app_version,
            context_length=cfg.ollama_context_length,
            max_output_tokens=cfg.ollama_max_output_tokens,
            context_safety_margin_percent=cfg.resource_context_safety_margin_percent,
            system_prompt_estimated_tokens=estimate_text_tokens(cfg.system_prompt),
        )

    @app.get("/api/runtime", response_model=RuntimeIdentityResponse)
    async def runtime_identity() -> RuntimeIdentityResponse:
        return RuntimeIdentityResponse(
            environment=cfg.runtime_environment,
            isolated=cfg.runtime_environment in {"development", "testing"},
            rag_enabled=cfg.rag_enabled,
            runtime_id=app.state.runtime_id,
        )

    @app.get("/api/models", response_model=ModelsResponse)
    async def models() -> ModelsResponse:
        try:
            installed = await ollama.list_models()
        except (ProviderUnavailable, ProviderTimeout, InvalidProviderResponse):
            return ModelsResponse(ollama_available=False, configured_model=cfg.ollama_model, models=[])
        approved: list[ModelInfo] = []
        for item in installed:
            name = item.get("name")
            if name != cfg.ollama_model:
                continue
            capabilities = item.get("capabilities", [])
            if not isinstance(capabilities, list):
                capabilities = []
            approved.append(ModelInfo(name=name, approved=True, capabilities=[str(cap) for cap in capabilities if cap in {"completion", "tools", "vision", "thinking"}]))
        return ModelsResponse(ollama_available=True, configured_model=cfg.ollama_model, models=approved)

    @app.get("/api/assistants")
    async def assistants() -> dict[str, Any]:
        return {"assistants": list(agent_registry.public_capabilities())}

    @app.get("/api/resources/usage")
    async def resource_usage(request: Request) -> dict[str, Any]:
        return await resources.snapshot(request.state.user_id)

    @app.post("/api/executions/{request_id}/cancel", status_code=204)
    async def cancel_execution(request_id: str, request: Request) -> Response:
        owner_id = request.state.user_id
        if not owner_id:
            return Response(status_code=401)
        await execution_runtime.cancel_execution(owner_id, request_id)
        return Response(status_code=204)

    @app.post(
        "/api/chat",
        response_model=ChatResponse,
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    )
    async def chat(body: ChatRequest, request: Request) -> Any:
        request_started = time.perf_counter()
        if body.conversation_id and not body.response_message_id:
            return error_response(422, "response_message_required", "A persisted conversation turn requires its pending response message ID.", request.state.request_id)
        if len(body.messages) > cfg.max_conversation_messages:
            return error_response(413, "too_many_messages", "The conversation contains too many messages.", request.state.request_id)
        if any(len(message.content) > cfg.max_message_chars for message in body.messages):
            return error_response(413, "message_too_large", "A message exceeds the allowed size.", request.state.request_id)
        try:
            # Validate budgeting before the response starts so the error stays a normal JSON response.
            service._messages(body.messages)
        except ContextTooLarge:
            return error_response(413, "context_too_large", "The conversation is too large for the configured context window.", request.state.request_id)

        if not body.stream:
            try:
                context, branch_messages = execution_runtime.create_context(
                    request, assistant_domain="general", workflow_id="general.direct",
                    conversation_id=body.conversation_id, active_branch_id=body.active_branch_id,
                    response_message_id=body.response_message_id,
                )
                messages = branch_messages if branch_messages is not None else [item.model_dump() for item in body.messages]
                if branch_messages is not None and (not messages or messages[-1]["content"] != body.messages[-1].content):
                    return error_response(409, "conversation_branch_changed", "This conversation branch changed. Reload its latest turn before sending again.", request.state.request_id)
                result: dict[str, Any] | None = None
                failure: tuple[str, str] | None = None
                async for execution_event in execution_runtime.stream(context, "general.direct", {"messages": messages}):
                    if execution_event.type == "execution.completed":
                        result = execution_event.data.result
                    elif execution_event.type == "execution.cancelled":
                        failure = ("execution_cancelled", "The assistant request was cancelled.")
                    elif execution_event.type == "execution.failed":
                        failure = (execution_event.data.code, execution_event.data.message)
                if failure is not None:
                    code, message = failure
                    status = {"session_expired": 401, "provider_unavailable": 503, "model_unavailable": 503,
                              "provider_timeout": 504, "execution_timeout": 504, "inference_busy": 429,
                              "queue_capacity_exceeded": 503, "queue_timeout": 503, "user_limit_reached": 429,
                              "execution_budget_exceeded": 429, "execution_conflict": 409,
                              "execution_cancelled": 409}.get(code, 502)
                    return error_response(status, code, message, request.state.request_id)
                if result is None:
                    return error_response(502, "workflow_incomplete", "The assistant workflow ended before a response was ready.", request.state.request_id)
                metrics = result.get("metrics", {})
                metrics["end_to_end_request_duration_ms"] = round((time.perf_counter() - request_started) * 1000)
                return ChatResponse(message=ChatMessage.model_validate(result.get("message")), metrics=metrics)
            except Exception as exc:
                return mapped_error(exc, request.state.request_id)

        cancellation = asyncio.Event()
        async def stream_events() -> AsyncIterator[bytes]:
            assembled = ""
            final_chunk: dict[str, Any] = {}
            trace = StreamTrace()
            try:
                context, branch_messages = execution_runtime.create_context(
                    request, assistant_domain="general", workflow_id="general.direct",
                    conversation_id=body.conversation_id, active_branch_id=body.active_branch_id,
                    response_message_id=body.response_message_id, cancellation=cancellation,
                )
            except Exception as exc:
                err = mapped_error_data(exc, request.state.request_id)
                yield event("error", err)
                return
            messages = branch_messages if branch_messages is not None else [item.model_dump() for item in body.messages]
            if branch_messages is not None and (not messages or messages[-1]["content"] != body.messages[-1].content):
                yield event("error", {"code": "conversation_branch_changed", "message": "This conversation branch changed. Reload its latest turn before sending again.", "request_id": request.state.request_id})
                return
            execution = execution_runtime.stream(context, "general.direct", {"messages": messages})
            try:
                async for item in execution:
                    name, data = encode_legacy_sse(item)
                    yield format_sse(name, data)
            except asyncio.CancelledError:
                logger.info("Stream cancelled request_id=%s", request.state.request_id)
                raise
            except Exception as exc:
                err = mapped_error_data(exc, request.state.request_id)
                yield event("error", err)
            finally:
                await execution.aclose()
                execution_runtime.forget_execution(context.owner_id, context.request_id)

        return CancellableStreamingResponse(stream_events(), cancellation, media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "X-Request-ID": request.state.request_id})

    app.include_router(documents_router)
    app.include_router(rag_router)
    app.include_router(conversations_router)
    app.include_router(auth_router)
    app.include_router(medical_router)
    return app


def error_response(status: int, code: str, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(status_code=status, content=ErrorResponse(error=ErrorDetail(code=code, message=message, request_id=request_id)).model_dump())


def mapped_error_data(exc: Exception, request_id: str) -> dict[str, str]:
    mappings = {
        ProviderUnavailable: ("provider_unavailable", "Ollama is unavailable. Check that it is running locally."),
        ProviderTimeout: ("provider_timeout", "The local model took too long to respond. Try again."),
        ModelUnavailable: ("model_unavailable", "The configured local model is not available in Ollama."),
        InvalidProviderResponse: ("invalid_provider_response", "Ollama returned an invalid response."),
        InferenceBusy: ("inference_busy", "The model is busy. Try again shortly."),
        ContextTooLarge: ("context_too_large", "The conversation is too large for the configured context window."),
    ExecutionBudgetExceeded: ("execution_budget_exceeded", "The workflow reached its configured execution budget."),
    }
    if isinstance(exc, ResourceError):
        return {"code": exc.code, "message": exc.message, "request_id": request_id}
    code, message = mappings.get(type(exc), ("inference_failed", "The response could not be generated."))
    return {"code": code, "message": message, "request_id": request_id}


def mapped_error(exc: Exception, request_id: str) -> JSONResponse:
    status_by_type = {ProviderUnavailable: 503, ProviderTimeout: 504, ModelUnavailable: 404, InvalidProviderResponse: 502, InferenceBusy: 429, ContextTooLarge: 413, ExecutionBudgetExceeded: 429}
    if isinstance(exc, ResourceError):
        response = error_response(exc.status_code, exc.code, exc.message, request_id)
        if exc.retry_after is not None:
            response.headers["Retry-After"] = str(exc.retry_after)
        return response
    return error_response(status_by_type.get(type(exc), 500), **mapped_error_data(exc, request_id))


class LazyApplication:
    """Defer mandatory runtime configuration until ASGI startup, never module import."""

    def __init__(self) -> None:
        self._application: FastAPI | None = None

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Awaitable[Any]], send: Callable[..., Awaitable[Any]]) -> None:
        if self._application is None:
            self._application = create_app()
        await self._application(scope, receive, send)


app = LazyApplication()
