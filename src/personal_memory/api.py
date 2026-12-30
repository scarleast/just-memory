"""FastAPI HTTP REST API and mounted Streamable HTTP MCP endpoint."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError
from starlette.routing import Route

from personal_memory import __version__
from personal_memory.auth import AuthenticationError, AuthorizationError, AuthPolicyService, TokenPolicy
from personal_memory.config import Settings, load_settings
from personal_memory.db import GovernanceStore
from personal_memory.engine import HyMemoryAdapter, SearchModeName
from personal_memory.guide import (
    build_discovery_card,
    build_guide_payload,
    introspect_mcp_tools,
    render_guide_markdown,
    resolve_external_base_url,
    should_return_json_guide,
)
from personal_memory.mcp_server import (
    MCPRuntime,
    build_ingestion_input,
    create_mcp_asgi_app,
    create_mcp_server,
)
from personal_memory.memos_gatekeeper import MemosGatekeeper
from personal_memory.memos_webhook import MemosWebhookResult, WebhookPayloadError, handle_memos_webhook
from personal_memory.s3_archive import S3ArchiveClient
from personal_memory.service import (
    ArchiveTextResult,
    DeleteResult,
    EvolveResult,
    GraphBuildResult,
    IngestResult,
    MemoryGateway,
    MemoryHistoryResult,
    MemoryRecordItem,
    MemoryStatsResult,
    NotFoundError,
    PreconditionError,
    ProfileResult,
    RecentHistoryResult,
    SearchResult,
    ServiceUnavailableError,
    SweepResult,
    UpstreamEngineError,
)


class HealthResponse(BaseModel):
    """Unauthenticated liveness response returned by GET /health."""

    status: str = "ok"
    service: str = "personal-memory"
    version: str = __version__


class IngestRequest(BaseModel):
    """Request body for POST /v1/memories/ingest (generic text, extracted_facts, or anker_voice)."""

    model_config = ConfigDict(extra="allow")

    source_type: str = Field(min_length=1)
    source_ref: str | None = None
    text: str | None = None
    content: str | None = None
    extracted_facts: list[str] | None = None
    owner: str | None = None
    domain: str | None = None
    tags: list[str] = Field(default_factory=list)
    recorded_at: str | datetime | None = None
    raw_payload: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    voice_payload: dict[str, Any] | None = None
    language: str | None = None


class SearchRequest(BaseModel):
    """Request body for POST /v1/memories/search."""

    model_config = ConfigDict(populate_by_name=True)

    query: str = Field(min_length=1)
    owner: str | None = None
    domains: list[str] | None = None
    limit: int = Field(default=10, ge=1, le=100, validation_alias=AliasChoices("limit", "top_k"))
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    search_mode: SearchModeName = "default"
    intention_limit: int = Field(default=0, ge=0, le=50)
    created_after: str | float | int | None = None
    layers: list[str] | None = None
    queries: list[str] | None = None
    rerank: bool = True


class MemoryListResponse(BaseModel):
    """Paginated response returned by GET /v1/memories."""

    items: list[MemoryRecordItem] = Field(default_factory=list)
    count: int = 0
    limit: int = 50
    offset: int = 0


class UpdateMemoryRequest(BaseModel):
    """Request body for PATCH /v1/memories/{memory_id}."""

    content: str = Field(min_length=1)


class EvolveRequest(BaseModel):
    """Request body for POST /v1/memories/evolve."""

    owner: str | None = None
    domain: str | None = None
    max_batches: int | None = Field(default=None, ge=1)
    language: str | None = None


class SweepRequest(BaseModel):
    """Request body for POST /v1/memories/sweep."""

    owner: str | None = None
    domains: list[str] | None = None
    language: str | None = None


class GraphBuildRequest(BaseModel):
    """Request body for POST /v1/memories/graph/build."""

    owner: str | None = None
    domain: str | None = None
    limit: int = Field(default=10000, ge=1, le=1000000)
    clear_first: bool = False


def _normalize_csv_query(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    expanded: list[str] = []
    for entry in values:
        for part in entry.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in expanded:
                expanded.append(cleaned)
    return expanded or None


def _require_bearer_policy(request: Request) -> TokenPolicy:
    runtime: MCPRuntime = request.app.state.runtime
    return runtime.require_auth_service().authenticate_bearer(request.headers.get("authorization"))


BearerPolicy = Annotated[TokenPolicy, Depends(_require_bearer_policy)]


def create_app(
    *,
    gateway: MemoryGateway | None = None,
    auth_service: AuthPolicyService | None = None,
    settings: Settings | None = None,
    webhook_secret: str | None = None,
    enable_mcp: bool = True,
) -> FastAPI:
    """Create and wire the FastAPI application with REST routes and Streamable HTTP MCP."""
    runtime = MCPRuntime(gateway=gateway, auth_service=auth_service)
    mcp_server = create_mcp_server(runtime=runtime) if enable_mcp else None
    mcp_asgi_app = create_mcp_asgi_app(mcp_server, runtime) if mcp_server is not None else None

    @contextlib.asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        owned_store: GovernanceStore | None = None
        owned_engine: HyMemoryAdapter | None = None
        active_settings = settings

        if runtime.gateway is None or runtime.auth_service is None:
            if active_settings is None:
                active_settings = load_settings()

        if runtime.gateway is None:
            assert active_settings is not None
            active_settings.ensure_data_dirs()
            owned_store = GovernanceStore(active_settings.sqlite_path)
            owned_engine = HyMemoryAdapter(settings=active_settings)
            s3_archive = (
                S3ArchiveClient.from_settings(active_settings)
                if active_settings.s3_configured
                else None
            )
            runtime.gateway = MemoryGateway(
                store=owned_store,
                engine=owned_engine,
                s3_archive=s3_archive,
            )

        if runtime.auth_service is None:
            assert active_settings is not None
            runtime.auth_service = AuthPolicyService(active_settings.load_tokens())

        fastapi_app.state.settings = active_settings
        fastapi_app.state.gateway = runtime.gateway
        fastapi_app.state.auth_service = runtime.auth_service
        fastapi_app.state.mcp_server = mcp_server

        try:
            if mcp_server is not None:
                async with mcp_server.session_manager.run():
                    yield
            else:
                yield
        finally:
            if owned_engine is not None:
                await owned_engine.close()
            if owned_store is not None:
                owned_store.close()

    fastapi_app = FastAPI(
        title="Personal Memory Service",
        version=__version__,
        lifespan=lifespan,
    )
    fastapi_app.state.runtime = runtime
    fastapi_app.state.settings = settings
    fastapi_app.state.gateway = gateway
    fastapi_app.state.auth_service = auth_service
    fastapi_app.state.mcp_server = mcp_server

    @fastapi_app.exception_handler(AuthenticationError)
    async def _handle_authentication_error(_: Request, exc: AuthenticationError) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"detail": str(exc)},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @fastapi_app.exception_handler(AuthorizationError)
    async def _handle_authorization_error(_: Request, exc: AuthorizationError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @fastapi_app.exception_handler(NotFoundError)
    async def _handle_not_found_error(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @fastapi_app.exception_handler(PreconditionError)
    async def _handle_precondition_error(_: Request, exc: PreconditionError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @fastapi_app.exception_handler(WebhookPayloadError)
    async def _handle_webhook_payload_error(_: Request, exc: WebhookPayloadError) -> JSONResponse:
        logging.getLogger(__name__).warning("Webhook payload error (422): %s", exc)
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @fastapi_app.exception_handler(ValidationError)
    async def _handle_pydantic_validation_error(_: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": exc.errors()})

    @fastapi_app.exception_handler(ServiceUnavailableError)
    async def _handle_service_unavailable_error(_: Request, exc: ServiceUnavailableError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @fastapi_app.exception_handler(UpstreamEngineError)
    async def _handle_upstream_engine_error(_: Request, exc: UpstreamEngineError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @fastapi_app.get("/", tags=["discovery"])
    async def discovery_root(request: Request) -> JSONResponse:
        base_url = resolve_external_base_url(request)
        return JSONResponse(content=build_discovery_card(base_url=base_url, version=__version__))

    @fastapi_app.get("/guide", tags=["discovery"])
    async def integration_guide(
        request: Request,
        format_param: Annotated[str | None, Query(alias="format")] = None,
    ) -> Response:
        base_url = resolve_external_base_url(request)
        mcp_tools = await introspect_mcp_tools(mcp_server)
        if should_return_json_guide(request, format_param):
            payload = build_guide_payload(
                base_url=base_url,
                version=__version__,
                mcp_tools=mcp_tools,
            )
            return JSONResponse(content=payload)
        markdown = render_guide_markdown(
            base_url=base_url,
            version=__version__,
            mcp_tools=mcp_tools,
        )
        return PlainTextResponse(content=markdown, media_type="text/markdown; charset=utf-8")

    @fastapi_app.get("/llms.txt", tags=["discovery"])
    async def llms_txt(request: Request) -> PlainTextResponse:
        base_url = resolve_external_base_url(request)
        mcp_tools = await introspect_mcp_tools(mcp_server)
        markdown = render_guide_markdown(
            base_url=base_url,
            version=__version__,
            mcp_tools=mcp_tools,
        )
        return PlainTextResponse(content=markdown, media_type="text/markdown; charset=utf-8")

    @fastapi_app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        return HealthResponse()

    # ------------------------------------------------------------------
    # Static /v1/memories/* routes (MUST be registered before /{memory_id})
    # ------------------------------------------------------------------

    @fastapi_app.post("/v1/memories/ingest", response_model=IngestResult, tags=["memories"])
    async def ingest_memory(
        payload: IngestRequest,
        policy: BearerPolicy,
    ) -> IngestResult:
        try:
            ingestion_input = build_ingestion_input(
                source_type=payload.source_type,
                source_ref=payload.source_ref,
                text=payload.text,
                content=payload.content,
                extracted_facts=payload.extracted_facts,
                owner=payload.owner,
                domain=payload.domain,
                tags=payload.tags,
                recorded_at=payload.recorded_at,
                raw_payload=payload.raw_payload,
                metadata=payload.metadata,
                voice_payload=payload.voice_payload,
                extra_fields=dict(payload.model_extra or {}),
                language=payload.language,
            )
        except ValueError as exc:
            raise WebhookPayloadError(str(exc)) from exc
        return await runtime.require_gateway().ingest(policy, ingestion_input)

    @fastapi_app.post("/v1/memories/search", response_model=SearchResult, tags=["memories"])
    async def search_memories(
        payload: SearchRequest,
        policy: BearerPolicy,
    ) -> SearchResult:
        try:
            return await runtime.require_gateway().search(
                policy,
                query=payload.query,
                owner=payload.owner,
                domains=payload.domains,
                limit=payload.limit,
                min_score=payload.min_score,
                search_mode=payload.search_mode,
                intention_limit=payload.intention_limit,
                created_after=payload.created_after,
                layers=payload.layers,
                queries=payload.queries,
                rerank=payload.rerank,
            )
        except ValueError as exc:
            raise WebhookPayloadError(str(exc)) from exc

    @fastapi_app.get("/v1/memories", response_model=MemoryListResponse, tags=["memories"])
    async def list_memories(
        policy: BearerPolicy,
        owner: Annotated[str | None, Query()] = None,
        domain: Annotated[list[str] | None, Query()] = None,
        source_type: Annotated[str | None, Query()] = None,
        source_ref: Annotated[str | None, Query()] = None,
        layers: Annotated[list[str] | None, Query()] = None,
        statuses: Annotated[list[str] | None, Query()] = None,
        with_evolution: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> MemoryListResponse:
        try:
            items = await runtime.require_gateway().list_memories(
                policy,
                owner=owner,
                domains=_normalize_csv_query(domain),
                source_type=source_type,
                source_ref=source_ref,
                layers=_normalize_csv_query(layers),
                statuses=_normalize_csv_query(statuses),
                with_evolution=with_evolution,
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            raise WebhookPayloadError(str(exc)) from exc
        return MemoryListResponse(items=items, count=len(items), limit=limit, offset=offset)

    @fastapi_app.get("/v1/memories/profile", response_model=ProfileResult, tags=["cognition"])
    async def get_profile(
        policy: BearerPolicy,
        owner: Annotated[str | None, Query()] = None,
    ) -> ProfileResult:
        return await runtime.require_gateway().get_profile(policy, owner=owner)

    @fastapi_app.get("/v1/memories/stats", response_model=MemoryStatsResult, tags=["observability"])
    async def get_stats(
        policy: BearerPolicy,
        owner: Annotated[str | None, Query()] = None,
    ) -> MemoryStatsResult:
        return await runtime.require_gateway().get_stats(policy, owner=owner)

    @fastapi_app.get("/v1/memories/history", response_model=RecentHistoryResult, tags=["observability"])
    async def get_recent_history(
        policy: BearerPolicy,
        owner: Annotated[str | None, Query()] = None,
        domain: Annotated[list[str] | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> RecentHistoryResult:
        return await runtime.require_gateway().get_recent_history(
            policy,
            owner=owner,
            domains=_normalize_csv_query(domain),
            limit=limit,
        )

    @fastapi_app.post("/v1/memories/evolve", response_model=EvolveResult, tags=["cognition"])
    async def evolve_memories(
        policy: BearerPolicy,
        payload: EvolveRequest | None = None,
    ) -> EvolveResult:
        req = payload or EvolveRequest()
        return await runtime.require_gateway().evolve(
            policy,
            owner=req.owner,
            domain=req.domain,
            max_batches=req.max_batches,
            language=req.language,
        )

    @fastapi_app.post("/v1/memories/sweep", response_model=SweepResult, tags=["cognition"])
    async def sweep_memories(
        policy: BearerPolicy,
        payload: SweepRequest | None = None,
    ) -> SweepResult:
        req = payload or SweepRequest()
        return await runtime.require_gateway().sweep(
            policy,
            owner=req.owner,
            domains=req.domains,
            language=req.language,
        )

    @fastapi_app.post("/v1/memories/graph/build", response_model=GraphBuildResult, tags=["cognition"])
    async def build_memory_graph(
        policy: BearerPolicy,
        payload: GraphBuildRequest | None = None,
    ) -> GraphBuildResult:
        req = payload or GraphBuildRequest()
        return await runtime.require_gateway().build_memory_graph(
            policy,
            owner=req.owner,
            domain=req.domain,
            limit=req.limit,
            clear_first=req.clear_first,
        )

    # ------------------------------------------------------------------
    # Parameterized /v1/memories/{memory_id}* routes
    # ------------------------------------------------------------------

    @fastapi_app.get(
        "/v1/memories/{memory_id}/history",
        response_model=MemoryHistoryResult,
        tags=["observability"],
    )
    async def get_memory_history(
        memory_id: str,
        policy: BearerPolicy,
    ) -> MemoryHistoryResult:
        return await runtime.require_gateway().get_memory_history(policy, memory_id=memory_id)

    @fastapi_app.patch("/v1/memories/{memory_id}", response_model=MemoryRecordItem, tags=["memories"])
    async def update_memory(
        memory_id: str,
        payload: UpdateMemoryRequest,
        policy: BearerPolicy,
    ) -> MemoryRecordItem:
        return await runtime.require_gateway().update_memory(
            policy,
            memory_id=memory_id,
            content=payload.content,
        )

    @fastapi_app.delete("/v1/memories/{memory_id}", response_model=DeleteResult, tags=["memories"])
    async def delete_memory(
        memory_id: str,
        policy: BearerPolicy,
    ) -> DeleteResult:
        return await runtime.require_gateway().delete_memory(policy, memory_id=memory_id)

    @fastapi_app.delete("/v1/sources/{source_type}/{source_ref:path}", response_model=DeleteResult, tags=["sources"])
    async def delete_by_source(
        source_type: str,
        source_ref: str,
        policy: BearerPolicy,
        owner: Annotated[str | None, Query()] = None,
    ) -> DeleteResult:
        return await runtime.require_gateway().delete_by_source(
            policy,
            source_type=source_type,
            source_ref=source_ref,
            owner=owner,
        )

    # ------------------------------------------------------------------
    # Ownership-verified S3 text archive retrieval
    # ------------------------------------------------------------------

    @fastapi_app.get("/v1/archives/text", response_model=ArchiveTextResult, tags=["archives"])
    async def get_archive_text(
        uri: Annotated[str, Query(min_length=1)],
        policy: BearerPolicy,
    ) -> ArchiveTextResult:
        return await runtime.require_gateway().get_archive_text(policy, uri=uri)

    # ------------------------------------------------------------------
    # Memos webhook & Streamable HTTP MCP
    # ------------------------------------------------------------------

    @fastapi_app.post("/v1/webhooks/memos", response_model=MemosWebhookResult, tags=["webhooks"])
    async def memos_webhook(request: Request) -> MemosWebhookResult:
        policy = runtime.require_auth_service().authenticate_request(
            authorization_header=request.headers.get("authorization"),
            query_token=request.query_params.get("token"),
            allow_query_token=True,
        )
        raw_body = await request.body()
        effective_secret = webhook_secret
        if not effective_secret and policy.webhook_secret is not None:
            policy_secret = policy.webhook_secret.get_secret_value().strip()
            if policy_secret:
                effective_secret = policy_secret
        active_settings: Settings | None = fastapi_app.state.settings
        if not effective_secret and active_settings is not None:
            candidate = active_settings.memos_webhook_secret.get_secret_value().strip()
            if candidate:
                effective_secret = candidate

        gatekeeper: MemosGatekeeper | None = None
        if active_settings is not None:
            gatekeeper = MemosGatekeeper(
                enabled=active_settings.memos_gatekeeper_enabled,
                ai_enabled=active_settings.memos_gatekeeper_ai_enabled,
                min_chars=active_settings.memos_gatekeeper_min_chars,
                llm_base_url=active_settings.magpie_base_url,
                llm_api_key=active_settings.magpie_api_key.get_secret_value(),
                llm_model=active_settings.memos_gatekeeper_model or active_settings.memory_llm_model,
                timeout_seconds=active_settings.memos_gatekeeper_timeout_seconds,
                max_tokens=active_settings.memos_gatekeeper_max_tokens,
                stream=active_settings.memory_llm_stream,
                reasoning_effort=active_settings.memos_gatekeeper_reasoning_effort,
            )

        return await handle_memos_webhook(
            raw_body=raw_body,
            policy=policy,
            gateway=runtime.require_gateway(),
            headers=request.headers,
            webhook_secret=effective_secret,
            gatekeeper=gatekeeper,
        )

    if mcp_asgi_app is not None:
        fastapi_app.router.routes.append(
            Route("/mcp", endpoint=mcp_asgi_app, methods=["GET", "POST", "DELETE", "OPTIONS"])
        )
        fastapi_app.router.routes.append(
            Route("/mcp/", endpoint=mcp_asgi_app, methods=["GET", "POST", "DELETE", "OPTIONS"])
        )

    return fastapi_app


app = create_app()
