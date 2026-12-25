"""Memos 26.x webhook parser, Standard Webhooks signature verifier, and handler."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from personal_memory.auth import AuthenticationError, AuthorizationError, TokenPolicy
from personal_memory.memos_client import MemosMemo, build_memo_ingest_item, normalize_proto_timestamp
from personal_memory.memos_gatekeeper import MemosGatekeeper, apply_quote_framing
from personal_memory.service import MemoryGateway

logger = logging.getLogger(__name__)

WebhookAction = Literal["create", "update", "delete", "unknown"]

_ACTIVITY_ACTION_MAP: dict[str, WebhookAction] = {
    "memo.create": "create",
    "memo.created": "create",
    "memos.memo.create": "create",
    "memos.memo.created": "create",
    "memo.update": "update",
    "memo.updated": "update",
    "memos.memo.update": "update",
    "memos.memo.updated": "update",
    "memo.delete": "delete",
    "memo.deleted": "delete",
    "memos.memo.delete": "delete",
    "memos.memo.deleted": "delete",
}


class WebhookError(Exception):
    """Base error for Memos webhook processing."""


class WebhookPayloadError(WebhookError):
    """Raised when a Memos webhook body is malformed or missing required fields (HTTP 422)."""


class WebhookSignatureError(AuthenticationError):
    """Raised when Standard Webhooks signature verification fails (HTTP 401)."""


class WebhookCreatorMismatchError(AuthorizationError):
    """Raised when the webhook memo creator does not match token.memos_creator (HTTP 403)."""


class MemosWebhookPayload(BaseModel):
    """Envelope sent by Memos 26.x user webhooks."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    url: str | None = None
    activity_type: str | None = Field(default="", alias="activityType")
    creator: str | None = None
    create_time: str | None = Field(default=None, alias="createTime")
    memo: MemosMemo | None = None

    @field_validator("create_time", mode="before")
    @classmethod
    def _normalize_create_time(cls, value: Any) -> Any:
        return normalize_proto_timestamp(value)


class MemosWebhookResult(BaseModel):
    """Structured outcome returned by handle_memos_webhook()."""

    action: Literal["create", "update", "delete", "ignored"]
    status: Literal["created", "updated", "unchanged", "deleted", "skipped", "ignored"]
    owner: str
    domain: str | None = None
    source_type: Literal["memos"] = "memos"
    source_ref: str | None = None
    memory_ids: list[str] = Field(default_factory=list)
    deleted_memory_ids: list[str] = Field(default_factory=list)
    detail: str | None = None


def normalize_activity_type(activity_type: str | None) -> WebhookAction:
    """Normalize Memos 26.x webhook activityType strings to create/update/delete/unknown."""
    if not activity_type:
        return "unknown"
    return _ACTIVITY_ACTION_MAP.get(activity_type.strip().lower(), "unknown")


def _decode_webhook_secret(secret: str) -> bytes:
    cleaned = secret.strip()
    if not cleaned:
        raise WebhookSignatureError("Webhook secret must not be empty")
    if cleaned.startswith("whsec_"):
        encoded = cleaned[len("whsec_") :]
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise WebhookSignatureError("Invalid base64 encoding in whsec_ webhook secret") from exc
        if not decoded:
            raise WebhookSignatureError("Decoded webhook secret is empty")
        return decoded
    return cleaned.encode("utf-8")


def sign_standard_webhook(
    raw_body: bytes,
    *,
    webhook_id: str,
    webhook_timestamp: int | str,
    secret: str,
) -> dict[str, str]:
    """Generate Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, `webhook-signature`)."""
    secret_bytes = _decode_webhook_secret(secret)
    ts_str = str(webhook_timestamp)
    signed_content = f"{webhook_id}.{ts_str}.".encode() + raw_body
    digest = hmac.new(secret_bytes, signed_content, hashlib.sha256).digest()
    sig_b64 = base64.b64encode(digest).decode("ascii")
    return {
        "webhook-id": webhook_id,
        "webhook-timestamp": ts_str,
        "webhook-signature": f"v1,{sig_b64}",
    }


def _lookup_header(headers: Mapping[str, str], *names: str) -> str | None:
    lowered = {k.lower(): v for k, v in headers.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value is not None and value.strip():
            return value.strip()
    return None


def verify_standard_webhook_signature(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    *,
    tolerance_seconds: int = 300,
    now: float | None = None,
) -> None:
    """Verify Standard Webhooks (`whsec_...`) HMAC-SHA256 headers against raw request bytes."""
    webhook_id = _lookup_header(headers, "webhook-id", "svix-id")
    webhook_timestamp = _lookup_header(headers, "webhook-timestamp", "svix-timestamp")
    webhook_signature = _lookup_header(headers, "webhook-signature", "svix-signature")

    if not webhook_id or not webhook_timestamp or not webhook_signature:
        raise WebhookSignatureError(
            "Missing required Standard Webhooks headers (webhook-id, webhook-timestamp, webhook-signature)"
        )

    try:
        ts_value = float(webhook_timestamp)
    except ValueError as exc:
        raise WebhookSignatureError("Invalid webhook-timestamp header") from exc

    current_time = time.time() if now is None else now
    if tolerance_seconds >= 0 and abs(current_time - ts_value) > tolerance_seconds:
        raise WebhookSignatureError("Webhook timestamp is outside the allowed tolerance window")

    secret_bytes = _decode_webhook_secret(secret)
    signed_content = f"{webhook_id}.{webhook_timestamp}.".encode() + raw_body
    expected_digest = base64.b64encode(
        hmac.new(secret_bytes, signed_content, hashlib.sha256).digest()
    ).decode("ascii")

    for entry in webhook_signature.split():
        parts = entry.split(",", 1)
        if len(parts) != 2:
            continue
        version, provided_sig = parts
        if version == "v1" and hmac.compare_digest(provided_sig, expected_digest):
            return

    raise WebhookSignatureError("Webhook signature verification failed")


def parse_memos_webhook_payload(raw_body: bytes | str | dict[str, Any]) -> MemosWebhookPayload:
    """Parse raw JSON bytes/string or dict into a validated MemosWebhookPayload."""
    if isinstance(raw_body, bytes):
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebhookPayloadError("Invalid UTF-8 JSON body in Memos webhook") from exc
    elif isinstance(raw_body, str):
        try:
            data = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise WebhookPayloadError("Invalid JSON body in Memos webhook") from exc
    elif isinstance(raw_body, dict):
        data = raw_body
    else:
        raise WebhookPayloadError(f"Unsupported webhook payload type: {type(raw_body).__name__}")

    if not isinstance(data, dict):
        raise WebhookPayloadError("Memos webhook JSON body must be an object")

    try:
        return MemosWebhookPayload.model_validate(data)
    except ValidationError as exc:
        raise WebhookPayloadError(f"Malformed Memos webhook payload: {exc}") from exc


def _enforce_webhook_creator(policy: TokenPolicy, creator: str) -> None:
    try:
        policy.require_memos_creator(creator)
    except AuthorizationError as exc:
        raise WebhookCreatorMismatchError(str(exc)) from exc


async def handle_memos_webhook(
    *,
    raw_body: bytes | str | dict[str, Any],
    policy: TokenPolicy,
    gateway: MemoryGateway,
    headers: Mapping[str, str] | None = None,
    webhook_secret: str | None = None,
    owner: str | None = None,
    tolerance_seconds: int = 300,
    now: float | None = None,
    gatekeeper: MemosGatekeeper | None = None,
) -> MemosWebhookResult:
    """Verify, authorize, and process a Memos 26.x webhook event.

    Enforces:
    - Optional Standard Webhooks signature verification when `webhook_secret` or
      `policy.webhook_secret` is configured.
    - Strict `memo.creator == policy.memos_creator` binding (raises 403 error on mismatch).
    - Idempotent ingest on active `NORMAL` memos.
    - Cascade delete on delete events or non-`NORMAL` states (such as `ARCHIVED`).
    """
    effective_secret = webhook_secret
    if not effective_secret and policy.webhook_secret is not None:
        effective_secret = policy.webhook_secret.get_secret_value()

    if effective_secret:
        if isinstance(raw_body, bytes):
            raw_bytes = raw_body
        elif isinstance(raw_body, str):
            raw_bytes = raw_body.encode("utf-8")
        else:
            raise WebhookSignatureError("Raw request body bytes are required for webhook signature verification")
        verify_standard_webhook_signature(
            raw_bytes,
            headers or {},
            effective_secret,
            tolerance_seconds=tolerance_seconds,
            now=now,
        )

    payload = parse_memos_webhook_payload(raw_body)
    resolved_owner = policy.resolve_owner(owner)

    if not policy.memos_creator:
        raise WebhookCreatorMismatchError(f"Token '{policy.id}' is not bound to any memos_creator")

    action = normalize_activity_type(payload.activity_type)
    if action == "unknown":
        candidate_creator = (payload.memo.creator if payload.memo else None) or payload.creator
        if candidate_creator:
            _enforce_webhook_creator(policy, candidate_creator)
        logger.warning(
            "Ignoring unsupported Memos webhook activityType=%r memo=%r creator=%r",
            payload.activity_type,
            payload.memo.name if payload.memo else None,
            candidate_creator,
        )
        return MemosWebhookResult(
            action="ignored",
            status="ignored",
            owner=resolved_owner,
            source_ref=payload.memo.name if payload.memo else None,
            detail=f"Unsupported activityType: {payload.activity_type!r}",
        )

    if payload.memo is None or not payload.memo.name.strip():
        raise WebhookPayloadError("Memos webhook payload is missing required 'memo.name'")

    memo = payload.memo
    effective_creator = memo.creator.strip() if memo.creator.strip() else (payload.creator or "").strip()
    _enforce_webhook_creator(policy, effective_creator)

    if action == "delete" or not memo.is_normal:
        del_res = await gateway.delete_by_source(
            policy,
            source_type="memos",
            source_ref=memo.name,
            owner=resolved_owner,
        )
        return MemosWebhookResult(
            action="delete",
            status="deleted",
            owner=resolved_owner,
            source_ref=memo.name,
            deleted_memory_ids=del_res.deleted_memory_ids,
        )

    if not memo.content.strip():
        return MemosWebhookResult(
            action=action,
            status="skipped",
            owner=resolved_owner,
            source_ref=memo.name,
            detail="Memo content is empty",
        )

    ingest_item = build_memo_ingest_item(memo)
    effective_gatekeeper = gatekeeper if gatekeeper is not None else MemosGatekeeper(enabled=True, ai_enabled=False)
    allowed_domains = [d for d in policy.write_domains if d]
    default_domain = "thought" if "thought" in allowed_domains or not allowed_domains else allowed_domains[0]
    decision = await effective_gatekeeper.evaluate(
        content=ingest_item.content,
        tags=ingest_item.tags,
        attachment_count=len(memo.attachments),
        allowed_domains=allowed_domains,
        default_domain=default_domain,
    )
    if not decision.ingest:
        deleted_ids: list[str] = []
        if action == "update":
            del_res = await gateway.delete_by_source(
                policy,
                source_type="memos",
                source_ref=memo.name,
                owner=resolved_owner,
            )
            deleted_ids = del_res.deleted_memory_ids
        return MemosWebhookResult(
            action=action,
            status="skipped",
            owner=resolved_owner,
            source_ref=memo.name,
            deleted_memory_ids=deleted_ids,
            detail=f"gatekeeper({decision.stage}/{decision.kind}): {decision.reason}",
        )

    framed_text = apply_quote_framing(ingest_item.content, decision)
    ingest_input = ingest_item.to_ingestion_input(owner=resolved_owner, domain=decision.domain)
    ingest_input = ingest_input.model_copy(
        update={
            "text": framed_text,
            "metadata": {
                **ingest_input.metadata,
                "gatekeeper_stage": decision.stage,
                "gatekeeper_kind": decision.kind,
                "gatekeeper_quoted": decision.needs_quote_framing,
            },
        }
    )
    ingest_res = await gateway.ingest(policy, ingest_input)
    return MemosWebhookResult(
        action=action,
        status=ingest_res.status,
        owner=ingest_res.owner,
        domain=ingest_res.domain,
        source_ref=ingest_res.source_ref,
        memory_ids=ingest_res.memory_ids,
        deleted_memory_ids=ingest_res.replaced_memory_ids,
        detail=f"gatekeeper({decision.stage}/{decision.kind}): {decision.reason}",
    )
