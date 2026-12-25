"""Memos 26.x REST client (/api/auth/me, /api/memos) and historical backfill helper."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal

_PROTO_VISIBILITY_MAP: dict[int, str] = {
    0: "PRIVATE",
    1: "PRIVATE",
    2: "PROTECTED",
    3: "PUBLIC",
}

_PROTO_STATE_MAP: dict[int, str] = {
    0: "NORMAL",
    1: "NORMAL",
    2: "ARCHIVED",
}


def normalize_proto_timestamp(value: Any) -> str | None:
    """Normalize Memos protobuf-JSON Timestamp dicts or Unix epochs to UTC ISO-8601 strings."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise ValueError(f"Unsupported timestamp boolean value: {value!r}")
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, dict):
        if not value:
            return None
        if "seconds" in value and value["seconds"] is not None:
            seconds = int(value["seconds"])
            nanos = int(value.get("nanos") or 0)
            epoch = seconds + nanos / 1_000_000_000
            return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        raise ValueError(f"Unsupported protobuf Timestamp object: {value!r}")
    raise ValueError(f"Unsupported timestamp type: {type(value).__name__}")

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from personal_memory.auth import TokenPolicy
from personal_memory.service import IngestionInput, MemoryGateway


class MemosClientError(Exception):
    """Base error raised by the Memos 26.x client."""


class MemosAuthenticationError(MemosClientError):
    """Raised when Memos authentication fails or /api/auth/me returns no user."""


class MemosCreatorMismatchError(MemosClientError):
    """Raised when the authenticated Memos user does not match expected_creator."""


class MemosUser(BaseModel):
    """Authenticated user returned by Memos 26.x GET /api/auth/me."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    name: str = Field(min_length=1, description="User resource name, e.g. 'users/scarleast'")
    username: str | None = None
    display_name: str | None = Field(default=None, alias="displayName")
    role: str | None = None


class MemosMemo(BaseModel):
    """Memo resource returned by Memos 26.x GET /api/memos and webhooks."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    name: str = Field(min_length=1, description="Memo resource name, e.g. 'memos/abc123'")
    creator: str = Field(default="", description="Author resource name, e.g. 'users/scarleast'")
    content: str = ""
    visibility: str = "PRIVATE"
    state: str = "NORMAL"
    tags: list[str] = Field(default_factory=list)
    create_time: str | None = Field(default=None, alias="createTime")
    update_time: str | None = Field(default=None, alias="updateTime")
    memo_property: dict[str, Any] | None = Field(default=None, alias="property")
    attachments: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("creator", "content", mode="before")
    @classmethod
    def _none_to_empty_str(cls, value: Any) -> Any:
        return "" if value is None else value

    @field_validator("visibility", mode="before")
    @classmethod
    def _default_visibility(cls, value: Any) -> Any:
        if value is None:
            return "PRIVATE"
        if isinstance(value, int) and not isinstance(value, bool):
            return _PROTO_VISIBILITY_MAP.get(value, str(value))
        if isinstance(value, str) and value.strip().isdigit():
            return _PROTO_VISIBILITY_MAP.get(int(value.strip()), value.strip())
        return value

    @field_validator("state", mode="before")
    @classmethod
    def _default_state(cls, value: Any) -> Any:
        if value is None:
            return "NORMAL"
        if isinstance(value, int) and not isinstance(value, bool):
            return _PROTO_STATE_MAP.get(value, str(value))
        if isinstance(value, str) and value.strip().isdigit():
            return _PROTO_STATE_MAP.get(int(value.strip()), value.strip())
        return value

    @field_validator("create_time", "update_time", mode="before")
    @classmethod
    def _normalize_timestamps(cls, value: Any) -> Any:
        return normalize_proto_timestamp(value)

    @field_validator("tags", "attachments", mode="before")
    @classmethod
    def _none_to_empty_list(cls, value: Any) -> Any:
        return [] if value is None else value

    @property
    def is_normal(self) -> bool:
        """True when the memo state is active (NORMAL)."""
        return self.state.upper() == "NORMAL"

    def effective_tags(self) -> list[str]:
        """Return deduplicated tags from top-level `tags` and `property.tags`."""
        raw_tags: list[Any] = list(self.tags)
        if isinstance(self.memo_property, dict) and isinstance(self.memo_property.get("tags"), list):
            raw_tags.extend(self.memo_property["tags"])

        seen: set[str] = set()
        result: list[str] = []
        for tag in raw_tags:
            if not isinstance(tag, str):
                continue
            normalized = tag.strip().lstrip("#").strip()
            if normalized and normalized not in seen:
                seen.add(normalized)
                result.append(normalized)
        return result


class MemosPage(BaseModel):
    """Single paginated response from Memos 26.x GET /api/memos."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    memos: list[MemosMemo] = Field(default_factory=list)
    next_page_token: str | None = Field(default=None, alias="nextPageToken")

    @field_validator("memos", mode="before")
    @classmethod
    def _none_memos_to_empty(cls, value: Any) -> Any:
        return [] if value is None else value


class MemoIngestItem(BaseModel):
    """Normalized Memos record ready to feed into MemoryGateway or a custom callback."""

    source_type: Literal["memos"] = "memos"
    source_ref: str
    content: str
    tags: list[str] = Field(default_factory=list)
    recorded_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)

    def to_ingestion_input(
        self,
        *,
        owner: str | None = None,
        domain: str | None = None,
    ) -> IngestionInput:
        """Convert this memo item into a MemoryGateway IngestionInput."""
        return IngestionInput(
            source_type=self.source_type,
            source_ref=self.source_ref,
            text=self.content,
            owner=owner,
            domain=domain,
            tags=list(self.tags),
            recorded_at=self.recorded_at,
            raw_payload=dict(self.raw_payload),
            metadata=dict(self.metadata),
        )


class BackfillSummary(BaseModel):
    """Outcome summary returned by backfill_memos / backfill_memos_sync."""

    authenticated_user: str = ""
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0

    def as_counts(self) -> dict[str, int]:
        """Return the canonical {created, updated, unchanged, skipped} counter dict."""
        return {
            "created": self.created,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped": self.skipped,
        }


def build_memo_ingest_item(memo: MemosMemo) -> MemoIngestItem:
    """Convert a MemosMemo into a normalized MemoIngestItem."""
    tags = memo.effective_tags()
    metadata: dict[str, Any] = {
        "source_type": "memos",
        "source_ref": memo.name,
        "creator": memo.creator,
        "visibility": memo.visibility,
        "state": memo.state,
        "tags": tags,
    }
    if memo.create_time is not None:
        metadata["createTime"] = memo.create_time
    if memo.update_time is not None:
        metadata["updateTime"] = memo.update_time
    if memo.attachments:
        metadata["attachment_count"] = len(memo.attachments)

    return MemoIngestItem(
        source_ref=memo.name,
        content=memo.content,
        tags=tags,
        recorded_at=memo.create_time or memo.update_time,
        metadata=metadata,
        raw_payload=memo.model_dump(by_alias=True, mode="json"),
    )


def _parse_auth_me_payload(data: Any) -> MemosUser:
    if not isinstance(data, dict):
        raise MemosAuthenticationError("Unexpected /api/auth/me response shape")
    user_payload = data.get("user") if isinstance(data.get("user"), dict) else data
    if not isinstance(user_payload, dict) or not user_payload.get("name"):
        raise MemosAuthenticationError("Memos /api/auth/me did not return an authenticated user")
    return MemosUser.model_validate(user_payload)


def _check_response(response: httpx.Response, endpoint: str) -> Any:
    if response.status_code in (401, 403):
        raise MemosAuthenticationError(f"Memos {endpoint} rejected credentials (HTTP {response.status_code})")
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise MemosClientError(f"Memos {endpoint} failed with HTTP {response.status_code}") from exc
    try:
        return response.json()
    except ValueError as exc:
        raise MemosClientError(f"Memos {endpoint} returned invalid JSON") from exc


def _should_ingest_memo(memo: MemosMemo, authenticated_creator: str) -> bool:
    """Strict multi-tenant and active-state filter for Memos backfill."""
    if memo.creator != authenticated_creator:
        return False
    if not memo.is_normal:
        return False
    if not memo.content.strip():
        return False
    return True


def _extract_ingest_status(result: Any) -> str:
    if isinstance(result, str):
        return result.lower()
    if isinstance(result, dict):
        return str(result.get("status", "")).lower()
    if hasattr(result, "status"):
        return str(result.status).lower()
    raise MemosClientError(f"Unsupported ingest callback return value: {type(result).__name__}")


def _record_status(summary: BackfillSummary, status: str) -> None:
    if status == "created":
        summary.created += 1
    elif status == "updated":
        summary.updated += 1
    elif status == "unchanged":
        summary.unchanged += 1
    elif status == "skipped":
        summary.skipped += 1
    else:
        raise MemosClientError(f"Unexpected ingest status during backfill: {status!r}")


class AsyncMemosClient:
    """Async httpx client targeting Memos 26.x REST endpoints (/api/auth/me, /api/memos)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=timeout,
                transport=transport,
            )

    async def __aenter__(self) -> AsyncMemosClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get_current_user(self) -> MemosUser:
        """Fetch the authenticated user identity via GET /api/auth/me."""
        response = await self._client.get("/api/auth/me")
        data = _check_response(response, "/api/auth/me")
        return _parse_auth_me_payload(data)

    async def list_memos_page(self, *, page_size: int = 100, page_token: str | None = None) -> MemosPage:
        """Fetch a single page of memos via GET /api/memos."""
        params: dict[str, Any] = {"pageSize": page_size}
        if page_token:
            params["pageToken"] = page_token
        response = await self._client.get("/api/memos", params=params)
        data = _check_response(response, "/api/memos")
        return MemosPage.model_validate(data)

    async def fetch_owned_normal_memos(
        self,
        *,
        page_size: int = 100,
        expected_creator: str | None = None,
    ) -> tuple[MemosUser, list[MemosMemo], int]:
        """Paginate /api/memos and return strictly owned NORMAL memos plus skipped count."""
        user = await self.get_current_user()
        if expected_creator is not None and user.name != expected_creator:
            raise MemosCreatorMismatchError(
                f"Authenticated Memos user {user.name!r} does not match expected creator {expected_creator!r}"
            )

        kept: list[MemosMemo] = []
        skipped = 0
        seen_tokens: set[str] = set()
        page_token: str | None = None

        while True:
            page = await self.list_memos_page(page_size=page_size, page_token=page_token)
            for memo in page.memos:
                if _should_ingest_memo(memo, user.name):
                    kept.append(memo)
                else:
                    skipped += 1

            next_token = (page.next_page_token or "").strip()
            if not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(next_token)
            page_token = next_token

        return user, kept, skipped


class MemosClient:
    """Synchronous httpx client targeting Memos 26.x REST endpoints (/api/auth/me, /api/memos)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            self._client = httpx.Client(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=timeout,
                transport=transport,
            )

    def __enter__(self) -> MemosClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def get_current_user(self) -> MemosUser:
        """Fetch the authenticated user identity via GET /api/auth/me."""
        response = self._client.get("/api/auth/me")
        data = _check_response(response, "/api/auth/me")
        return _parse_auth_me_payload(data)

    def list_memos_page(self, *, page_size: int = 100, page_token: str | None = None) -> MemosPage:
        """Fetch a single page of memos via GET /api/memos."""
        params: dict[str, Any] = {"pageSize": page_size}
        if page_token:
            params["pageToken"] = page_token
        response = self._client.get("/api/memos", params=params)
        data = _check_response(response, "/api/memos")
        return MemosPage.model_validate(data)

    def fetch_owned_normal_memos(
        self,
        *,
        page_size: int = 100,
        expected_creator: str | None = None,
    ) -> tuple[MemosUser, list[MemosMemo], int]:
        """Paginate /api/memos and return strictly owned NORMAL memos plus skipped count."""
        user = self.get_current_user()
        if expected_creator is not None and user.name != expected_creator:
            raise MemosCreatorMismatchError(
                f"Authenticated Memos user {user.name!r} does not match expected creator {expected_creator!r}"
            )

        kept: list[MemosMemo] = []
        skipped = 0
        seen_tokens: set[str] = set()
        page_token: str | None = None

        while True:
            page = self.list_memos_page(page_size=page_size, page_token=page_token)
            for memo in page.memos:
                if _should_ingest_memo(memo, user.name):
                    kept.append(memo)
                else:
                    skipped += 1

            next_token = (page.next_page_token or "").strip()
            if not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(next_token)
            page_token = next_token

        return user, kept, skipped


async def backfill_memos(
    client: AsyncMemosClient,
    *,
    owner: str,
    ingest_callback: Callable[[MemoIngestItem], Any] | None = None,
    gateway: MemoryGateway | None = None,
    policy: TokenPolicy | None = None,
    domain: str | None = None,
    expected_creator: str | None = None,
    page_size: int = 100,
    delay_seconds: float = 0.0,
) -> BackfillSummary:
    """Backfill owned NORMAL memos into MemoryGateway or a custom ingest callback.

    Returns a BackfillSummary with `{created, updated, unchanged, skipped}` counts.
    """
    if ingest_callback is None and gateway is None:
        raise ValueError("Either ingest_callback or gateway must be provided")

    user, memos, skipped_count = await client.fetch_owned_normal_memos(
        page_size=page_size,
        expected_creator=expected_creator,
    )
    summary = BackfillSummary(authenticated_user=user.name, skipped=skipped_count)

    for index, memo in enumerate(memos):
        item = build_memo_ingest_item(memo)
        if ingest_callback is not None:
            result = ingest_callback(item)
            if inspect.isawaitable(result):
                result = await result
        else:
            result = await _invoke_gateway_ingest(
                gateway=gateway,
                policy=policy,
                owner=owner,
                domain=domain,
                item=item,
            )

        _record_status(summary, _extract_ingest_status(result))

        if delay_seconds > 0 and index + 1 < len(memos):
            await asyncio.sleep(delay_seconds)

    return summary


def backfill_memos_sync(
    client: MemosClient,
    *,
    ingest_callback: Callable[[MemoIngestItem], Any],
    expected_creator: str | None = None,
    page_size: int = 100,
) -> BackfillSummary:
    """Synchronous backfill helper for scripts or sync tests."""
    user, memos, skipped_count = client.fetch_owned_normal_memos(
        page_size=page_size,
        expected_creator=expected_creator,
    )
    summary = BackfillSummary(authenticated_user=user.name, skipped=skipped_count)

    for memo in memos:
        item = build_memo_ingest_item(memo)
        result = ingest_callback(item)
        _record_status(summary, _extract_ingest_status(result))

    return summary


async def _invoke_gateway_ingest(
    *,
    gateway: MemoryGateway,
    policy: TokenPolicy | None,
    owner: str,
    domain: str | None,
    item: MemoIngestItem,
) -> Any:
    """Invoke MemoryGateway.ingest(policy, IngestionInput) with normalized memo fields."""
    effective_policy = policy or TokenPolicy.admin_local(owners=[owner], token_id="memos-backfill")
    ingestion_input = item.to_ingestion_input(owner=owner, domain=domain)
    return await gateway.ingest(effective_policy, ingestion_input)
