"""Operational Typer CLI for Personal Memory."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from personal_memory.auth import AuthorizationError, TokenPolicy
from personal_memory.config import ConfigError, Settings, load_settings
from personal_memory.db import GovernanceStore
from personal_memory.engine import EnginePreconditionError, HyMemoryAdapter, MemoryEngine
from personal_memory.memos_client import AsyncMemosClient, MemosClientError, backfill_memos
from personal_memory.s3_archive import S3ArchiveClient, S3ArchiveError
from personal_memory.service import MemoryGateway, NotFoundError, PreconditionError

os.environ.setdefault("MEMORY_LOG_STREAM", "stderr")

app = typer.Typer(
    name="personal-memory",
    help="Operational CLI for the Personal Memory Service.",
    no_args_is_help=True,
)

_DEFAULT_CLI_DOMAINS: tuple[str, ...] = (
    "thought",
    "voice",
    "work",
    "health",
    "finance",
    "emotion_private",
    "emotion_shared",
)


@dataclass
class CLIRuntime:
    """Runtime dependencies constructed for a CLI command invocation."""

    settings: Settings
    store: GovernanceStore
    engine: MemoryEngine
    gateway: MemoryGateway
    owns_resources: bool = True

    async def aclose(self) -> None:
        if self.owns_resources:
            await self.engine.close()
            self.store.close()


def _build_cli_runtime(*, env_file: Path | None = Path(".env"), data_dir: Path | None = None) -> CLIRuntime:
    """Build local CLI runtime (monkeypatchable in tests to inject FakeMemoryEngine)."""
    os.environ.setdefault("MEMORY_LOG_STREAM", "stderr")
    settings = load_settings(env_file=env_file)
    if data_dir is not None:
        settings = settings.model_copy(update={"data_dir": data_dir})
    settings.ensure_data_dirs()
    store = GovernanceStore(settings.sqlite_path)
    engine = HyMemoryAdapter(settings=settings)
    s3_archive = S3ArchiveClient.from_settings(settings) if settings.s3_configured else None
    gateway = MemoryGateway(store=store, engine=engine, s3_archive=s3_archive)
    return CLIRuntime(settings=settings, store=store, engine=engine, gateway=gateway, owns_resources=True)


def _build_memos_client(base_url: str, token: str) -> AsyncMemosClient:
    """Build AsyncMemosClient (monkeypatchable in tests)."""
    return AsyncMemosClient(base_url=base_url, token=token)


def _build_s3_client(*, env_file: Path | None = Path(".env")) -> tuple[Settings, S3ArchiveClient]:
    """Load Settings and build an S3ArchiveClient (monkeypatchable in tests)."""
    settings = load_settings(env_file=env_file)
    return settings, S3ArchiveClient.from_settings(settings)


def _merge_domains(*domain_groups: Any) -> tuple[str, ...]:
    merged: list[str] = list(_DEFAULT_CLI_DOMAINS)
    for group in domain_groups:
        if not group:
            continue
        if isinstance(group, str):
            candidates = [group]
        else:
            candidates = list(group)
        for item in candidates:
            cleaned = str(item).strip()
            if cleaned and cleaned not in merged:
                merged.append(cleaned)
    return tuple(merged)


def _discover_active_owners_and_domains(
    store: GovernanceStore,
    *,
    owner: str | None = None,
) -> tuple[list[str], list[str]]:
    owners: list[str] = []
    domains: list[str] = []
    offset = 0
    page_size = 500
    while True:
        batch = store.list_ingestion_records(owner=owner, status="active", limit=page_size, offset=offset)
        if not batch:
            break
        for rec in batch:
            if rec.owner not in owners:
                owners.append(rec.owner)
            if rec.domain not in domains:
                domains.append(rec.domain)
        if len(batch) < page_size:
            break
        offset += page_size
    return owners, domains


def _print_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))


EnvFileOption = Annotated[Path, typer.Option("--env-file", help="Path to .env file.")]
DataDirOption = Annotated[Path | None, typer.Option("--data-dir", help="Optional override for DATA_DIR.")]
JsonOption = Annotated[bool, typer.Option("--json", help="Emit JSON output.")]
DomainOption = Annotated[list[str] | None, typer.Option("--domain", "-d", help="Filter by domain (repeatable).")]
LayerOption = Annotated[list[str] | None, typer.Option("--layer", "-l", help="Filter by memory layer (repeatable).")]
StatusOption = Annotated[list[str] | None, typer.Option("--status", help="Filter by memory status (repeatable).")]


@app.command("memos-backfill")
def memos_backfill_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    memos_base_url: Annotated[
        str | None,
        typer.Option("--memos-base-url", help="Memos 26.x base URL (default: MEMOS_BASE_URL)."),
    ] = None,
    memos_token: Annotated[
        str | None,
        typer.Option("--memos-token", help="Personal Memos Access Token (default: MEMOS_API_TOKEN)."),
    ] = None,
    domain: Annotated[
        str | None,
        typer.Option("--domain", help="Optional explicit domain override (default: thought)."),
    ] = None,
    expected_creator: Annotated[
        str | None,
        typer.Option(
            "--expected-creator",
            help="Optional strict Memos creator resource name check (e.g. users/scarleast).",
        ),
    ] = None,
    page_size: Annotated[
        int,
        typer.Option("--page-size", min=1, max=500, help="Memos pagination page size."),
    ] = 100,
    delay: Annotated[
        float,
        typer.Option("--delay", min=0.0, help="Optional sleep seconds between memo ingests."),
    ] = 0.0,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Run historical backfill from a Memos 26.x instance with strict creator filtering."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            base_url = (memos_base_url or runtime.settings.memos_base_url).strip()
            token = (memos_token or runtime.settings.memos_api_token.get_secret_value()).strip()

            if not target_owner:
                typer.echo("Error: --owner (or MEMOS_OWNER_ID) is required.", err=True)
                raise typer.Exit(code=1)
            if not base_url:
                typer.echo("Error: --memos-base-url (or MEMOS_BASE_URL) is required.", err=True)
                raise typer.Exit(code=1)
            if not token:
                typer.echo("Error: --memos-token (or MEMOS_API_TOKEN) is required.", err=True)
                raise typer.Exit(code=1)

            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(domain),
                token_id="cli-memos-backfill",
            )
            async with _build_memos_client(base_url, token) as client:
                summary = await backfill_memos(
                    client,
                    owner=target_owner,
                    gateway=runtime.gateway,
                    policy=policy,
                    domain=domain,
                    expected_creator=expected_creator,
                    page_size=page_size,
                    delay_seconds=delay,
                )

            if as_json:
                _print_json(summary.model_dump(mode="json"))
            else:
                typer.echo(f"authenticated_user={summary.authenticated_user} owner={target_owner}")
                typer.echo(
                    f"created={summary.created} updated={summary.updated} "
                    f"unchanged={summary.unchanged} skipped={summary.skipped}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, MemosClientError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("replay")
def replay_command(
    owner: Annotated[
        str | None,
        typer.Option("--owner", help="Optional owner filter; omit to replay all active owners."),
    ] = None,
    source_type: Annotated[str | None, typer.Option("--source-type", help="Optional source_type filter.")] = None,
    rebuild: Annotated[
        bool,
        typer.Option(
            "--rebuild/--no-rebuild",
            help="Clear existing engine memories before replaying archived ingestion records.",
        ),
    ] = True,
    re_route: Annotated[
        bool,
        typer.Option("--re-route/--no-re-route", help="Re-evaluate DomainRouter rules during replay."),
    ] = True,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Rebuild memory engine entries from active SQLite ingestion_records."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            active_owners, active_domains = _discover_active_owners_and_domains(runtime.store)
            if owner:
                target_owners = [owner.strip()]
            elif active_owners:
                target_owners = active_owners
            else:
                target_owners = [runtime.settings.memos_owner_id]

            policy = TokenPolicy.admin_local(
                owners=target_owners,
                domains=_merge_domains(active_domains),
                token_id="cli-replay",
            )
            result = await runtime.gateway.replay(
                policy,
                owner=owner,
                source_type=source_type,
                re_route=re_route,
                clear_engine=rebuild,
            )

            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"processed={result.processed} succeeded={result.succeeded} "
                    f"failed={result.failed} cleared={result.cleared_count}"
                )
                for err in result.errors:
                    typer.echo(f"error: {err}", err=True)

            if result.failed > 0:
                raise typer.Exit(code=1)
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("search")
def search_command(
    query: Annotated[str, typer.Argument(help="Semantic search query.")],
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: DomainOption = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=100, help="Maximum number of results.")] = 10,
    min_score: Annotated[float, typer.Option("--min-score", min=0.0, max=1.0, help="Minimum similarity score.")] = 0.0,
    search_mode: Annotated[
        str,
        typer.Option("--search-mode", help="Search strategy: 'default' or 'agentic'."),
    ] = "default",
    intention_limit: Annotated[
        int,
        typer.Option("--intention-limit", min=0, max=50, help="Number of L7 intention memories to recall (0=off)."),
    ] = 0,
    created_after: Annotated[
        str | None,
        typer.Option("--created-after", help="Lower bound timestamp (ISO-8601 or Unix epoch seconds)."),
    ] = None,
    layer: LayerOption = None,
    rerank: Annotated[
        bool,
        typer.Option("--rerank/--no-rerank", help="Enable or disable engine reranking."),
    ] = True,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Search stored memories from the terminal."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains, domain),
                token_id="cli-search",
            )
            result = await runtime.gateway.search(
                policy,
                query=query,
                owner=target_owner,
                domains=domain,
                limit=limit,
                min_score=min_score,
                search_mode=search_mode,
                intention_limit=intention_limit,
                created_after=created_after,
                layers=layer,
                rerank=rerank,
            )

            if as_json:
                _print_json(result.model_dump(mode="json"))
                return

            if not result.items:
                typer.echo("No matching memories found.")
                return

            for idx, item in enumerate(result.items, start=1):
                score_str = f"{item.score:.4f}" if item.score is not None else "n/a"
                layer_str = f" layer={item.layer}" if item.layer else ""
                source_desc = f"{item.source_type}:{item.source_ref}" if item.source_ref else (item.source_type or "-")
                typer.echo(
                    f"[{idx}] id={item.memory_id} domain={item.domain}{layer_str} score={score_str} "
                    f"source={source_desc} recorded_at={item.recorded_at or '-'}"
                )
                typer.echo(f"    {item.content}")
                if item.raw_ref:
                    typer.echo(f"    raw_ref={json.dumps(item.raw_ref, ensure_ascii=False)}")
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("list")
def list_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: DomainOption = None,
    source_type: Annotated[str | None, typer.Option("--source-type", help="Filter by source_type.")] = None,
    source_ref: Annotated[str | None, typer.Option("--source-ref", help="Filter by source_ref.")] = None,
    layer: LayerOption = None,
    status: StatusOption = None,
    with_evolution: Annotated[
        bool,
        typer.Option("--with-evolution", help="Include evolution chains via engine-layer listing."),
    ] = False,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=200, help="Maximum number of items.")] = 50,
    offset: Annotated[int, typer.Option("--offset", min=0, help="Pagination offset.")] = 0,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """List stored memories and source provenance metadata."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains, domain),
                token_id="cli-list",
            )
            items = await runtime.gateway.list_memories(
                policy,
                owner=target_owner,
                domains=domain,
                source_type=source_type,
                source_ref=source_ref,
                layers=layer,
                statuses=status,
                with_evolution=with_evolution,
                limit=limit,
                offset=offset,
            )

            if as_json:
                _print_json({"items": [item.model_dump(mode="json") for item in items], "count": len(items)})
                return

            if not items:
                typer.echo("No memories found.")
                return

            for item in items:
                source_desc = f"{item.source_type}:{item.source_ref}" if item.source_ref else (item.source_type or "-")
                layer_str = f" layer={item.layer}" if item.layer else ""
                status_str = f" status={item.status}" if item.status else ""
                typer.echo(
                    f"id={item.memory_id} owner={item.owner} domain={item.domain}{layer_str}{status_str} "
                    f"source={source_desc} recorded_at={item.recorded_at or '-'}"
                )
                typer.echo(f"  {item.content}")
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("update")
def update_command(
    memory_id: Annotated[str, typer.Argument(help="Target memory_id to update.")],
    content: Annotated[str, typer.Option("--content", "-c", help="Corrected memory content.")],
    owner: Annotated[
        str | None,
        typer.Option("--owner", help="Optional owner constraint (default: inferred from record)."),
    ] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Update an individual memory's text content by memory_id."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            active_owners, active_domains = _discover_active_owners_and_domains(runtime.store)
            if owner:
                policy_owners = [owner.strip()]
            else:
                link = runtime.store.get_link_by_memory_id(memory_id)
                if link is not None:
                    policy_owners = [link.owner]
                elif active_owners:
                    policy_owners = active_owners
                else:
                    policy_owners = [runtime.settings.memos_owner_id]

            policy = TokenPolicy.admin_local(
                owners=policy_owners,
                domains=_merge_domains(active_domains),
                token_id="cli-update",
            )
            updated = await runtime.gateway.update_memory(policy, memory_id=memory_id, content=content)

            if as_json:
                _print_json(updated.model_dump(mode="json"))
            else:
                typer.echo(f"Updated memory_id={updated.memory_id} owner={updated.owner} domain={updated.domain}")
                typer.echo(f"  {updated.content}")
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, NotFoundError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("delete")
def delete_command(
    memory_id_arg: Annotated[str | None, typer.Argument(help="Individual memory_id to delete.")] = None,
    memory_id: Annotated[str | None, typer.Option("--memory-id", help="Individual memory_id to delete.")] = None,
    source_type: Annotated[str | None, typer.Option("--source-type", help="Source type for cascade delete.")] = None,
    source_ref: Annotated[str | None, typer.Option("--source-ref", help="Source ref for cascade delete.")] = None,
    owner: Annotated[
        str | None,
        typer.Option("--owner", help="Target owner (required/defaulted for source delete)."),
    ] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Delete an individual memory by memory_id or cascade-delete by source_type + source_ref."""
    resolved_memory_id = memory_id or memory_id_arg
    if memory_id and memory_id_arg and memory_id != memory_id_arg:
        typer.echo("Error: Provide memory_id either positionally or via --memory-id, not both.", err=True)
        raise typer.Exit(code=2)

    has_source_args = bool(source_type or source_ref)
    if resolved_memory_id and has_source_args:
        typer.echo("Error: Cannot combine memory_id with --source-type/--source-ref.", err=True)
        raise typer.Exit(code=2)

    if not resolved_memory_id and not (source_type and source_ref):
        typer.echo("Error: Specify either a memory_id or both --source-type and --source-ref.", err=True)
        raise typer.Exit(code=2)

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            active_owners, active_domains = _discover_active_owners_and_domains(runtime.store)

            if resolved_memory_id:
                if owner:
                    policy_owners = [owner.strip()]
                else:
                    link = runtime.store.get_link_by_memory_id(resolved_memory_id)
                    if link is not None:
                        policy_owners = [link.owner]
                    elif active_owners:
                        policy_owners = active_owners
                    else:
                        policy_owners = [runtime.settings.memos_owner_id]

                policy = TokenPolicy.admin_local(
                    owners=policy_owners,
                    domains=_merge_domains(active_domains),
                    token_id="cli-delete",
                )
                result = await runtime.gateway.delete_memory(policy, memory_id=resolved_memory_id)
            else:
                assert source_type is not None and source_ref is not None
                target_owner = (owner or runtime.settings.memos_owner_id).strip()
                policy = TokenPolicy.admin_local(
                    owners=[target_owner],
                    domains=_merge_domains(active_domains),
                    token_id="cli-delete",
                )
                result = await runtime.gateway.delete_by_source(
                    policy,
                    source_type=source_type,
                    source_ref=source_ref,
                    owner=target_owner,
                )

            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"deleted={result.deleted} owner={result.owner} "
                    f"deleted_count={len(result.deleted_memory_ids)} "
                    f"memory_ids={','.join(result.deleted_memory_ids) or '-'}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, NotFoundError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


# ------------------------------------------------------------------
# v1.1 Cognition, Observability & CLI-Only Admin/Backup Commands
# ------------------------------------------------------------------


@app.command("profile")
def profile_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Inspect the owner's assembled L0 personal profile and basic info."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains),
                token_id="cli-profile",
            )
            result = await runtime.gateway.get_profile(policy, owner=target_owner)
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(f"owner={result.owner} basic_info_count={len(result.basic_info)}")
                if result.profile is not None:
                    typer.echo(json.dumps(result.profile, ensure_ascii=False, indent=2))
                else:
                    typer.echo("profile=None")
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("evolve")
def evolve_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: Annotated[str | None, typer.Option("--domain", "-d", help="Target domain (default: thought).")] = None,
    max_batches: Annotated[
        int | None,
        typer.Option("--max-batches", min=1, help="Optional max System 2 batches."),
    ] = None,
    language: Annotated[str | None, typer.Option("--language", help="Optional output language override.")] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Manually trigger one System 2 cognitive evolution cycle (requires HY_MEMORY_MODE=ultra)."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains, domain),
                token_id="cli-evolve",
            )
            result = await runtime.gateway.evolve(
                policy,
                owner=target_owner,
                domain=domain,
                max_batches=max_batches,
                language=language,
            )
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"owner={result.owner} domain={result.domain} success={result.success} "
                    f"tasks_processed={result.tasks_processed} elapsed_ms={result.elapsed_ms:.1f}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError, PreconditionError, RuntimeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("sweep")
def sweep_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: DomainOption = None,
    language: Annotated[str | None, typer.Option("--language", help="Optional output language override.")] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Manually trigger cross-domain cognitive sweeper (requires HY_MEMORY_MODE=ultra)."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains, domain),
                token_id="cli-sweep",
            )
            result = await runtime.gateway.sweep(
                policy,
                owner=target_owner,
                domains=domain,
                language=language,
            )
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"owner={result.owner} domains={','.join(result.domains)} "
                    f"success={result.success} results={len(result.results)} elapsed_ms={result.elapsed_ms:.1f}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError, PreconditionError, RuntimeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("stats")
def stats_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Show governance and memory engine statistics for an owner."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains),
                token_id="cli-stats",
            )
            result = await runtime.gateway.get_stats(policy, owner=target_owner)
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"owner={result.owner} active_records={result.active_records} "
                    f"linked_memories={result.linked_memories} engine_total={result.engine_total}"
                )
                typer.echo(f"by_domain={json.dumps(result.by_domain, ensure_ascii=False)}")
                typer.echo(f"by_source_type={json.dumps(result.by_source_type, ensure_ascii=False)}")
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("history")
def history_command(
    memory_id: Annotated[str, typer.Argument(help="Target memory_id to inspect mutation history for.")],
    owner: Annotated[
        str | None,
        typer.Option("--owner", help="Optional owner constraint (default: inferred from record)."),
    ] = None,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Show chronological mutation history for a single memory_id."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            active_owners, active_domains = _discover_active_owners_and_domains(runtime.store)
            if owner:
                policy_owners = [owner.strip()]
            else:
                link = runtime.store.get_link_by_memory_id(memory_id)
                if link is not None:
                    policy_owners = [link.owner]
                elif active_owners:
                    policy_owners = active_owners
                else:
                    policy_owners = [runtime.settings.memos_owner_id]

            policy = TokenPolicy.admin_local(
                owners=policy_owners,
                domains=_merge_domains(active_domains),
                token_id="cli-history",
            )
            result = await runtime.gateway.get_memory_history(policy, memory_id=memory_id)
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"memory_id={result.memory_id} owner={result.owner} "
                    f"domain={result.domain} entries={len(result.entries)}"
                )
                for entry in result.entries:
                    typer.echo(
                        f"  [{entry.created_at or '-'}] {entry.event}: "
                        f"{entry.old_memory or '-'} -> {entry.new_memory or '-'}"
                    )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, NotFoundError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("recent-history")
def recent_history_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: DomainOption = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=500, help="Maximum history entries.")] = 50,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Show reverse-chronological recent memory mutation history."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains, domain),
                token_id="cli-recent-history",
            )
            result = await runtime.gateway.get_recent_history(
                policy,
                owner=target_owner,
                domains=domain,
                limit=limit,
            )
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"owner={result.owner} domains={','.join(result.domains)} entries={len(result.entries)}"
                )
                for entry in result.entries:
                    typer.echo(
                        f"  [{entry.created_at or '-'}] {entry.event} id={entry.memory_id or '-'} "
                        f"domain={entry.domain or '-'}: {entry.new_memory or entry.old_memory or '-'}"
                    )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("build-graph")
def build_graph_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: Annotated[str | None, typer.Option("--domain", "-d", help="Optional domain filter.")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000000, help="Max memories to scan.")] = 10000,
    clear_first: Annotated[
        bool,
        typer.Option("--clear-first", help="Clear existing graph nodes before backfilling."),
    ] = False,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Manually backfill Kuzu knowledge graph (requires HY_MEMORY_ENABLE_GRAPH=true)."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
            policy = TokenPolicy.admin_local(
                owners=[target_owner],
                domains=_merge_domains(active_domains, domain),
                token_id="cli-build-graph",
            )
            result = await runtime.gateway.build_memory_graph(
                policy,
                owner=target_owner,
                domain=domain,
                limit=limit,
                clear_first=clear_first,
            )
            if as_json:
                _print_json(result.model_dump(mode="json"))
            else:
                typer.echo(
                    f"owner={result.owner} domain={result.domain or 'all'} scanned={result.memories_scanned} "
                    f"nodes={result.nodes} tags={result.tags} semantic={result.semantic} errors={result.errors}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, AuthorizationError, PreconditionError, RuntimeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("export")
def export_command(
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination JSON file path for exported memories.")],
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    layer: LayerOption = None,
    include_embeddings: Annotated[
        bool,
        typer.Option("--include-embeddings/--no-embeddings", help="Include raw embedding vectors in export."),
    ] = True,
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, max=10000000, help="Maximum memory nodes to export."),
    ] = 1000000,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Export all user memory nodes (with optional embeddings, zero LLM calls) to a JSON backup file."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            exported = await runtime.engine.export_user_memories(
                owner=target_owner,
                layers=layer,
                include_embeddings=include_embeddings,
                limit=limit,
            )
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(exported, ensure_ascii=False, indent=2), encoding="utf-8")

            summary = {
                "owner": target_owner,
                "output": str(output),
                "count": int(exported.get("count", len(exported.get("nodes", [])))),
                "by_layer": dict(exported.get("by_layer") or {}),
                "include_embeddings": include_embeddings,
            }
            if as_json:
                _print_json(summary)
            else:
                typer.echo(
                    f"Exported owner={target_owner} count={summary['count']} "
                    f"by_layer={json.dumps(summary['by_layer'], ensure_ascii=False)} -> {output}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, EnginePreconditionError, RuntimeError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("import")
def import_memories(
    input_file: Annotated[Path, typer.Option("--input", "-i", help="Source JSON backup file created by export.")],
    owner: Annotated[
        str | None,
        typer.Option("--owner", help="Target memory owner (default: payload user_id or MEMOS_OWNER_ID)."),
    ] = None,
    require_empty: Annotated[
        bool,
        typer.Option(
            "--require-empty/--allow-non-empty",
            help="Require target owner's vector store to be empty before importing.",
        ),
    ] = True,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Restore exported memory nodes (with vectors) from a JSON backup file."""
    if not input_file.is_file():
        typer.echo(f"Error: Import file not found: {input_file}", err=True)
        raise typer.Exit(code=1)

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            raw_data = json.loads(input_file.read_text(encoding="utf-8"))
            if isinstance(raw_data, dict):
                nodes = raw_data.get("nodes")
                payload_owner = raw_data.get("user_id") or raw_data.get("owner")
            elif isinstance(raw_data, list):
                nodes = raw_data
                payload_owner = None
            else:
                raise ValueError("Import JSON must be an export envelope object or a list of memory nodes")

            if not isinstance(nodes, list):
                raise ValueError("Import JSON is missing a valid 'nodes' list")

            target_owner = (owner or payload_owner or runtime.settings.memos_owner_id).strip()
            result = await runtime.engine.import_user_memories(
                owner=target_owner,
                nodes=nodes,
                require_empty=require_empty,
            )
            imported_count = int(result.get("imported_count", result.get("imported", len(nodes))))
            by_layer = dict(result.get("by_layer") or {})
            re_embedded = int(result.get("re_embedded", 0))
            summary = {
                "owner": target_owner,
                "input": str(input_file),
                "imported_count": imported_count,
                "by_layer": by_layer,
                "re_embedded": re_embedded,
                "success": bool(result.get("success", True)),
            }
            if as_json:
                _print_json(summary)
            else:
                typer.echo(
                    f"Imported owner={target_owner} imported_count={imported_count} "
                    f"re_embedded={re_embedded} by_layer={json.dumps(by_layer, ensure_ascii=False)} "
                    f"from {input_file}"
                )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, EnginePreconditionError, RuntimeError, ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("build-entity-store")
def build_entity_store_command(
    owner: Annotated[str | None, typer.Option("--owner", help="Target memory owner (default: MEMOS_OWNER_ID).")] = None,
    domain: DomainOption = None,
    rebuild: Annotated[
        bool,
        typer.Option("--rebuild", help="Clear and rebuild entity index from scratch."),
    ] = False,
    env_file: EnvFileOption = Path(".env"),
    data_dir: DataDirOption = None,
    as_json: JsonOption = False,
) -> None:
    """Backfill the entity store from existing L2 facts (supported in both pro and ultra modes)."""

    async def _run() -> None:
        runtime = _build_cli_runtime(env_file=env_file, data_dir=data_dir)
        try:
            target_owner = (owner or runtime.settings.memos_owner_id).strip()
            if domain:
                target_domains = [d.strip() for d in domain if d.strip()]
            else:
                _, active_domains = _discover_active_owners_and_domains(runtime.store, owner=target_owner)
                target_domains = active_domains or ["thought"]

            results: list[dict[str, Any]] = []
            for dom in target_domains:
                raw = await runtime.engine.build_entity_store(
                    owner=target_owner,
                    domain=dom,
                    rebuild=rebuild,
                )
                results.append({"domain": dom, **raw})

            payload = {"owner": target_owner, "domains": target_domains, "results": results}
            if as_json:
                _print_json(payload)
            else:
                for entry in results:
                    typer.echo(
                        f"owner={target_owner} domain={entry['domain']} "
                        f"memories_scanned={entry.get('memories_scanned', 0)} "
                        f"entities_indexed={entry.get('entities_indexed', 0)}"
                    )
        finally:
            await runtime.aclose()

    try:
        asyncio.run(_run())
    except (ConfigError, EnginePreconditionError, RuntimeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


# ------------------------------------------------------------------
# MinIO / S3 Archive CLI Commands
# ------------------------------------------------------------------


@app.command("s3-check")
def s3_check_command(
    env_file: EnvFileOption = Path(".env"),
    as_json: JsonOption = False,
) -> None:
    """Verify MinIO/S3 archive configuration and bucket accessibility."""
    try:
        settings, client = _build_s3_client(env_file=env_file)
        accessible = client.check_bucket()
    except (ConfigError, S3ArchiveError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if not accessible:
        typer.echo(
            f"Error: S3 bucket '{client.bucket}' does not exist or is not accessible at {settings.s3_endpoint}.",
            err=True,
        )
        raise typer.Exit(code=1)

    payload = {
        "ok": True,
        "bucket": client.bucket,
        "endpoint": settings.s3_endpoint,
        "prefix": client.prefix,
    }
    if as_json:
        _print_json(payload)
    else:
        typer.echo(
            f"ok=True bucket={client.bucket} endpoint={settings.s3_endpoint} prefix={client.prefix}"
        )


@app.command("s3-upload-voice")
def s3_upload_voice_command(
    minute_token: Annotated[
        str,
        typer.Option("--minute-token", help="Feishu minute token (or recording identifier)."),
    ],
    recorded_at: Annotated[
        str,
        typer.Option("--recorded-at", help="Recording timestamp in ISO-8601 format."),
    ],
    md_file: Annotated[
        Path,
        typer.Option("--md-file", help="Path to the UTF-8 Markdown archive file (.md)."),
    ],
    audio_file: Annotated[
        Path,
        typer.Option("--audio-file", help="Path to the raw audio file (e.g. .ogg)."),
    ],
    env_file: EnvFileOption = Path(".env"),
    as_json: JsonOption = False,
) -> None:
    """Upload a paired voice Markdown archive (.md) and raw audio file to MinIO/S3."""
    if not md_file.is_file():
        typer.echo(f"Error: Markdown file not found: {md_file}", err=True)
        raise typer.Exit(code=1)

    try:
        md_text = md_file.read_text(encoding="utf-8")
        _, client = _build_s3_client(env_file=env_file)
        result = client.upload_voice_pair(
            md_text=md_text,
            audio_path=audio_file,
            recorded_at=recorded_at,
            minute_token=minute_token,
        )
    except (ConfigError, S3ArchiveError, ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if as_json:
        _print_json(result.model_dump(mode="json"))
    else:
        typer.echo(f"bucket={result.bucket}")
        typer.echo(f"md_uri={result.md_uri} ({result.md_size_bytes} bytes)")
        typer.echo(f"audio_uri={result.audio_uri} ({result.audio_size_bytes} bytes)")


@app.command("s3-get")
def s3_get_command(
    key_or_uri: Annotated[str, typer.Argument(help="S3 object key or s3://bucket/key URI.")],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Download object to this local file path instead of printing text."),
    ] = None,
    env_file: EnvFileOption = Path(".env"),
    as_json: JsonOption = False,
) -> None:
    """Fetch a text object from MinIO/S3 to stdout or download any object to a local file."""
    try:
        _, client = _build_s3_client(env_file=env_file)
        if output is None:
            content = client.get_text(key_or_uri)
            if as_json:
                _print_json({"key_or_uri": key_or_uri, "content": content})
            else:
                typer.echo(content, nl=not content.endswith("\n"))
        else:
            dest = client.download_file(key_or_uri, output)
            if as_json:
                _print_json({"key_or_uri": key_or_uri, "output": str(dest)})
            else:
                typer.echo(f"Downloaded {key_or_uri} -> {dest}")
    except (ConfigError, S3ArchiveError, ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


if __name__ == "__main__":
    app()
