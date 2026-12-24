"""Remote Streamable HTTP MCP server mounted at /mcp with Bearer Token policy enforcement."""

from __future__ import annotations

import contextvars
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from mcp.server.lowlevel.server import StreamableHTTPASGIApp
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from personal_memory.auth import AuthenticationError, AuthorizationError, AuthPolicyService, TokenPolicy
from personal_memory.service import (
    IngestionInput,
    MemoryGateway,
    NotFoundError,
    PreconditionError,
    ServiceUnavailableError,
)
from personal_memory.voice import normalize_voice_payload

_ACTIVE_MCP_POLICY: contextvars.ContextVar[TokenPolicy | None] = contextvars.ContextVar(
    "personal_memory_active_mcp_policy",
    default=None,
)


@dataclass
class MCPRuntime:
    """Mutable holder allowing lazy lifespan initialization of gateway and auth service."""

    gateway: MemoryGateway | None = None
    auth_service: AuthPolicyService | None = None

    def require_gateway(self) -> MemoryGateway:
        if self.gateway is None:
            raise RuntimeError("MemoryGateway is not initialized")
        return self.gateway

    def require_auth_service(self) -> AuthPolicyService:
        if self.auth_service is None:
            raise RuntimeError("AuthPolicyService is not initialized")
        return self.auth_service


def build_ingestion_input(
    *,
    source_type: str,
    source_ref: str | None = None,
    text: str | None = None,
    content: str | None = None,
    extracted_facts: list[str] | None = None,
    owner: str | None = None,
    domain: str | None = None,
    tags: list[str] | None = None,
    recorded_at: str | datetime | None = None,
    raw_payload: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    voice_payload: dict[str, Any] | None = None,
    extra_fields: dict[str, Any] | None = None,
    language: str | None = None,
) -> IngestionInput:
    """Normalize generic text, pre-extracted facts, or structured `anker_voice` into IngestionInput.

    Raises:
        pydantic.ValidationError: When an `anker_voice` payload fails schema validation.
        ValueError: When required fields are missing or mutually exclusive fields conflict.
    """
    cleaned_source_type = source_type.strip()
    if not cleaned_source_type:
        raise ValueError("source_type must not be empty")

    cleaned_language = language.strip() if isinstance(language, str) and language.strip() else None

    if extracted_facts is not None:
        has_text = (text is not None and str(text).strip() != "") or (
            content is not None and str(content).strip() != ""
        )
        has_voice = voice_payload is not None or (cleaned_source_type == "anker_voice" and bool(extra_fields))
        if has_text or has_voice:
            raise ValueError("Provide either 'extracted_facts' or 'text'/'voice_payload', not both")
        if source_ref is None or not source_ref.strip():
            raise ValueError("source_ref is required")
        cleaned_facts = [str(f).strip() for f in extracted_facts if str(f).strip()]
        if not cleaned_facts:
            raise ValueError("extracted_facts must contain at least one non-empty fact string")

        return IngestionInput(
            source_type=cleaned_source_type,
            source_ref=source_ref.strip(),
            extracted_facts=cleaned_facts,
            owner=owner,
            domain=domain,
            tags=[str(t).strip() for t in (tags or []) if str(t).strip()],
            recorded_at=recorded_at,
            raw_payload=raw_payload,
            metadata=dict(metadata or {}),
            language=cleaned_language,
        )

    if cleaned_source_type == "anker_voice":
        candidate: dict[str, Any] = {}
        if voice_payload is not None:
            if not isinstance(voice_payload, dict):
                raise ValueError("voice_payload must be a JSON object")
            candidate.update(voice_payload)
        elif raw_payload is not None and isinstance(raw_payload, dict):
            candidate.update(raw_payload)
        elif extra_fields:
            candidate.update(extra_fields)

        if source_ref is not None and source_ref.strip():
            top_ref = source_ref.strip()
            existing_ref = candidate.get("source_ref")
            if isinstance(existing_ref, str) and existing_ref.strip() and existing_ref.strip() != top_ref:
                raise ValueError("Top-level source_ref does not match voice_payload.source_ref")
            candidate.setdefault("source_ref", top_ref)

        if recorded_at is not None and "recorded_at" not in candidate:
            candidate["recorded_at"] = recorded_at

        if tags and "tags" not in candidate:
            candidate["tags"] = list(tags)

        normalized = normalize_voice_payload(candidate)
        ingestion_input = normalized.to_ingestion_input(owner=owner, domain=domain)
        ingestion_input.language = cleaned_language

        if tags:
            merged_tags = list(ingestion_input.tags)
            for tag in tags:
                cleaned = str(tag).strip()
                if cleaned and cleaned not in merged_tags:
                    merged_tags.append(cleaned)
            ingestion_input.tags = merged_tags
            ingestion_input.metadata["tags"] = list(merged_tags)

        if metadata:
            merged_meta = dict(metadata)
            merged_meta.update(ingestion_input.metadata)
            ingestion_input.metadata = merged_meta

        return ingestion_input

    resolved_text = text if text is not None else content
    if resolved_text is None or not str(resolved_text).strip():
        raise ValueError("Either 'text'/'content' or 'extracted_facts' is required for non-voice ingestion")

    if source_ref is None or not source_ref.strip():
        raise ValueError("source_ref is required")

    return IngestionInput(
        source_type=cleaned_source_type,
        source_ref=source_ref.strip(),
        text=str(resolved_text),
        owner=owner,
        domain=domain,
        tags=[str(t).strip() for t in (tags or []) if str(t).strip()],
        recorded_at=recorded_at,
        raw_payload=raw_payload,
        metadata=dict(metadata or {}),
        language=cleaned_language,
    )


def _extract_authorization_header(scope: Scope) -> str | None:
    for raw_name, raw_value in scope.get("headers") or ():
        if raw_name.lower() == b"authorization":
            return raw_value.decode("latin-1")
    return None


class BearerAuthMCPASGIApp:
    """ASGI wrapper enforcing Bearer Token auth before handing off to Streamable HTTP MCP."""

    def __init__(self, inner: ASGIApp, runtime: MCPRuntime) -> None:
        self._inner = inner
        self._runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return

        auth_header = _extract_authorization_header(scope)
        try:
            policy = self._runtime.require_auth_service().authenticate_bearer(auth_header)
        except AuthenticationError as exc:
            response = JSONResponse(
                status_code=401,
                content={"detail": str(exc)},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        token = _ACTIVE_MCP_POLICY.set(policy)
        try:
            await self._inner(scope, receive, send)
        finally:
            _ACTIVE_MCP_POLICY.reset(token)


def _resolve_mcp_policy(ctx: Context | None, runtime: MCPRuntime) -> TokenPolicy:
    policy = _ACTIVE_MCP_POLICY.get()
    if policy is not None:
        return policy

    if ctx is not None and ctx.headers:
        auth_header = ctx.headers.get("authorization") or ctx.headers.get("Authorization")
        return runtime.require_auth_service().authenticate_bearer(auth_header)

    raise AuthenticationError("Missing authentication credentials")


def _format_validation_error(exc: ValidationError) -> str:
    details = [
        f"{'.'.join(str(part) for part in err.get('loc', ())) or 'payload'}: {err.get('msg', 'invalid')}"
        for err in exc.errors()
    ]
    return "; ".join(details)


async def _run_tool_safely(
    action: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    try:
        return await action()
    except AuthenticationError as exc:
        raise ToolError(f"AuthenticationError: {exc}") from exc
    except AuthorizationError as exc:
        raise ToolError(f"AuthorizationError: {exc}") from exc
    except NotFoundError as exc:
        raise ToolError(f"NotFoundError: {exc}") from exc
    except PreconditionError as exc:
        raise ToolError(f"PreconditionError: {exc}") from exc
    except ServiceUnavailableError as exc:
        raise ToolError(f"ServiceUnavailableError: {exc}") from exc
    except ValidationError as exc:
        raise ToolError(f"ValidationError: {_format_validation_error(exc)}") from exc
    except ValueError as exc:
        raise ToolError(f"ValidationError: {exc}") from exc


def create_mcp_server(
    gateway: MemoryGateway | None = None,
    auth_service: AuthPolicyService | None = None,
    *,
    runtime: MCPRuntime | None = None,
) -> MCPServer:
    """Create the Personal Memory MCPServer exposing all 12 governed memory tools."""
    effective_runtime = runtime or MCPRuntime(gateway=gateway, auth_service=auth_service)
    mcp = MCPServer(
        name="personal-memory",
        title="Personal Memory Service",
        instructions=(
            "Multi-tenant personal cognitive memory server. "
            "Every tool enforces server-side Bearer Token owner/domain policies. "
            "For Anker voice recordings, pass source_type='anker_voice' with structured voice_payload "
            "separating my_points from other_points and preserving raw_ref. "
            "Use memory_get_archive to retrieve owned S3 provenance Markdown documents cross-host."
        ),
        version="0.1.0",
    )

    @mcp.tool(
        name="memory_save",
        description=(
            "Save or update a personal memory (generic text, pre-extracted facts via extracted_facts, "
            "or structured anker_voice payload). Returns ingestion status ('created', 'updated', or 'unchanged') "
            "and linked memory_ids."
        ),
    )
    async def memory_save(
        source_type: str = "manual",
        source_ref: str | None = None,
        text: str | None = None,
        content: str | None = None,
        extracted_facts: list[str] | None = None,
        owner: str | None = None,
        domain: str | None = None,
        tags: list[str] | None = None,
        recorded_at: str | None = None,
        metadata: dict[str, Any] | None = None,
        voice_payload: dict[str, Any] | None = None,
        language: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            parsed_voice = voice_payload
            if isinstance(parsed_voice, str):
                parsed_voice = json.loads(parsed_voice)
            ingestion_input = build_ingestion_input(
                source_type=source_type,
                source_ref=source_ref,
                text=text,
                content=content,
                extracted_facts=extracted_facts,
                owner=owner,
                domain=domain,
                tags=tags,
                recorded_at=recorded_at,
                metadata=metadata,
                voice_payload=parsed_voice,
                language=language,
            )
            result = await gw.ingest(policy, ingestion_input)
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_search",
        description=(
            "Search personal memories semantically within the caller token's authorized read_domains. "
            "Supports optional search_mode ('default'|'agentic'), intention_limit (L7 intentions), "
            "created_after (ISO-8601 or epoch seconds), layers, queries, and rerank."
        ),
    )
    async def memory_search(
        query: str,
        owner: str | None = None,
        domains: list[str] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
        search_mode: str = "default",
        intention_limit: int = 0,
        created_after: str | float | int | None = None,
        layers: list[str] | None = None,
        queries: list[str] | None = None,
        rerank: bool = True,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if not query or not query.strip():
                raise ValueError("query must not be empty")
            if limit < 1 or limit > 100:
                raise ValueError("limit must be between 1 and 100")
            if intention_limit < 0 or intention_limit > 50:
                raise ValueError("intention_limit must be between 0 and 50")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.search(
                policy,
                query=query,
                owner=owner,
                domains=domains,
                limit=limit,
                min_score=min_score,
                search_mode=search_mode,
                intention_limit=intention_limit,
                created_after=created_after,
                layers=layers,
                queries=queries,
                rerank=rerank,
            )
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_list",
        description=(
            "List stored memories within the caller token's authorized read_domains. "
            "Optionally filter by owner, domains, source_type, source_ref, or pass engine-layer "
            "filters (layers, statuses, with_evolution=True) to inspect L0-L7 memory layers and evolution chains."
        ),
    )
    async def memory_list(
        owner: str | None = None,
        domains: list[str] | None = None,
        source_type: str | None = None,
        source_ref: str | None = None,
        layers: list[str] | None = None,
        statuses: list[str] | None = None,
        with_evolution: bool = False,
        limit: int = 50,
        offset: int = 0,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if limit < 1 or limit > 200:
                raise ValueError("limit must be between 1 and 200")
            if offset < 0:
                raise ValueError("offset must be >= 0")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            items = await gw.list_memories(
                policy,
                owner=owner,
                domains=domains,
                source_type=source_type,
                source_ref=source_ref,
                layers=layers,
                statuses=statuses,
                with_evolution=with_evolution,
                limit=limit,
                offset=offset,
            )
            return {
                "items": [item.model_dump(mode="json") for item in items],
                "count": len(items),
                "limit": limit,
                "offset": offset,
            }

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_update",
        description="Update the text content of an individual memory by memory_id within caller write_domains.",
    )
    async def memory_update(
        memory_id: str,
        content: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if not memory_id.strip():
                raise ValueError("memory_id must not be empty")
            if not content.strip():
                raise ValueError("content must not be empty")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            updated = await gw.update_memory(policy, memory_id=memory_id.strip(), content=content)
            return updated.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_delete",
        description="Delete an individual memory by memory_id within caller write_domains.",
    )
    async def memory_delete(
        memory_id: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if not memory_id.strip():
                raise ValueError("memory_id must not be empty")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            deleted = await gw.delete_memory(policy, memory_id=memory_id.strip())
            return deleted.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_delete_by_source",
        description="Cascade-delete all memories derived from (owner, source_type, source_ref).",
    )
    async def memory_delete_by_source(
        source_type: str,
        source_ref: str,
        owner: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if not source_type.strip() or not source_ref.strip():
                raise ValueError("source_type and source_ref must not be empty")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            deleted = await gw.delete_by_source(
                policy,
                source_type=source_type.strip(),
                source_ref=source_ref.strip(),
                owner=owner,
            )
            return deleted.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_profile",
        description=(
            "Retrieve the owner's assembled L0 personal profile and basic-info items "
            "(zero LLM/embedding cost; requires read permissions)."
        ),
    )
    async def memory_profile(
        owner: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.get_profile(policy, owner=owner)
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_evolve",
        description=(
            "Manually trigger one System 2 cognitive evolution cycle for an authorized owner and domain "
            "(requires HY_MEMORY_MODE=ultra and write permission)."
        ),
    )
    async def memory_evolve(
        owner: str | None = None,
        domain: str | None = None,
        max_batches: int | None = None,
        language: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if max_batches is not None and max_batches < 1:
                raise ValueError("max_batches must be >= 1")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.evolve(
                policy,
                owner=owner,
                domain=domain,
                max_batches=max_batches,
                language=language,
            )
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_stats",
        description="Return policy-scoped memory statistics (governance counts by domain/source and engine stats).",
    )
    async def memory_stats(
        owner: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.get_stats(policy, owner=owner)
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_history",
        description="Retrieve chronological mutation history for a single memory_id within caller read_domains.",
    )
    async def memory_history(
        memory_id: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if not memory_id.strip():
                raise ValueError("memory_id must not be empty")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.get_memory_history(policy, memory_id=memory_id.strip())
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_recent_history",
        description=(
            "Retrieve reverse-chronological recent memory mutation history scoped strictly "
            "to the caller's authorized owner and read_domains."
        ),
    )
    async def memory_recent_history(
        owner: str | None = None,
        domains: list[str] | None = None,
        limit: int = 50,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if limit < 1 or limit > 500:
                raise ValueError("limit must be between 1 and 500")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.get_recent_history(
                policy,
                owner=owner,
                domains=domains,
                limit=limit,
            )
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    @mcp.tool(
        name="memory_get_archive",
        description=(
            "Retrieve the UTF-8 Markdown provenance archive text for an S3 URI or key "
            "after strictly verifying it belongs to an active record in the caller's authorized owner and read_domains."
        ),
    )
    async def memory_get_archive(
        uri: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        async def _execute() -> dict[str, Any]:
            if not uri or not uri.strip():
                raise ValueError("uri must not be empty")
            policy = _resolve_mcp_policy(ctx, effective_runtime)
            gw = effective_runtime.require_gateway()
            result = await gw.get_archive_text(policy, uri=uri.strip())
            return result.model_dump(mode="json")

        return await _run_tool_safely(_execute)

    return mcp


def create_mcp_asgi_app(
    mcp_server: MCPServer,
    runtime: MCPRuntime,
    *,
    stateless_http: bool = True,
    json_response: bool = True,
) -> BearerAuthMCPASGIApp:
    """Initialize MCP Streamable HTTP session manager and return a Bearer-authenticated ASGI app."""
    mcp_server.streamable_http_app(
        streamable_http_path="/",
        json_response=json_response,
        stateless_http=stateless_http,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    inner = StreamableHTTPASGIApp(mcp_server.session_manager)
    return BearerAuthMCPASGIApp(inner=inner, runtime=runtime)
