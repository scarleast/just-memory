"""Bearer token authentication and owner/domain authorization policies."""

from __future__ import annotations

import hmac
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class AuthenticationError(Exception):
    """Raised when a caller fails Bearer token authentication (HTTP 401)."""


class AuthorizationError(Exception):
    """Raised when an authenticated caller violates its TokenPolicy (HTTP 403)."""


class TokenPolicy(BaseModel):
    """Server-side access policy bound to a single API Bearer token."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    secret: SecretStr = Field(repr=False)
    owners: tuple[str, ...] = Field(min_length=1)
    read_domains: tuple[str, ...] = ()
    write_domains: tuple[str, ...] = ()
    memos_creator: str | None = None
    webhook_secret: SecretStr | None = Field(default=None, repr=False)

    @field_validator("owners", "read_domains", "write_domains", mode="before")
    @classmethod
    def _normalize_tuple(cls, value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("Expected a sequence of strings")
        seen: list[str] = []
        for item in value:
            cleaned = str(item).strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
        return tuple(seen)

    @field_validator("secret", mode="after")
    @classmethod
    def _validate_non_empty_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("Token secret must not be empty")
        return value

    def can_access_owner(self, owner: str) -> bool:
        return owner in self.owners

    def can_read(self, owner: str, domain: str) -> bool:
        return owner in self.owners and domain in self.read_domains

    def can_write(self, owner: str, domain: str) -> bool:
        return owner in self.owners and domain in self.write_domains

    def resolve_owner(self, requested_owner: str | None = None) -> str:
        """Resolve and authorize target owner.

        If requested_owner is omitted and the token is scoped to exactly one owner,
        that owner is selected automatically.
        """
        if requested_owner is None or not requested_owner.strip():
            if len(self.owners) == 1:
                return self.owners[0]
            raise AuthorizationError(
                f"Token '{self.id}' has multiple owners; explicit owner must be specified"
            )
        owner = requested_owner.strip()
        if owner not in self.owners:
            raise AuthorizationError(
                f"Token '{self.id}' is not authorized to access owner '{owner}'"
            )
        return owner

    def resolve_read_domains(
        self,
        owner: str,
        requested_domains: Sequence[str] | None = None,
    ) -> list[str]:
        """Validate owner and read_domains allowlist, returning authorized domains."""
        if owner not in self.owners:
            raise AuthorizationError(
                f"Token '{self.id}' is not authorized to access owner '{owner}'"
            )
        if not self.read_domains:
            raise AuthorizationError(
                f"Token '{self.id}' has no read permissions (write-only token)"
            )
        if not requested_domains:
            return list(self.read_domains)
        normalized: list[str] = []
        for domain in requested_domains:
            d = domain.strip()
            if not d:
                continue
            if d not in self.read_domains:
                raise AuthorizationError(
                    f"Token '{self.id}' is not authorized to read domain '{d}'"
                )
            if d not in normalized:
                normalized.append(d)
        if not normalized:
            return list(self.read_domains)
        return normalized

    def require_write(self, owner: str, domain: str) -> None:
        """Ensure token is authorized to write/update/delete in (owner, domain)."""
        if owner not in self.owners:
            raise AuthorizationError(
                f"Token '{self.id}' is not authorized to access owner '{owner}'"
            )
        if domain not in self.write_domains:
            raise AuthorizationError(
                f"Token '{self.id}' is not authorized to write domain '{domain}'"
            )

    def require_memos_creator(self, creator: str) -> None:
        """Ensure Memos webhook payload creator strictly matches token binding."""
        if not self.memos_creator:
            raise AuthorizationError(
                f"Token '{self.id}' is not bound to any memos_creator"
            )
        if not creator or not hmac.compare_digest(self.memos_creator, creator.strip()):
            raise AuthorizationError(
                f"Memos creator '{creator}' does not match authorized creator for token '{self.id}'"
            )

    @classmethod
    def admin_local(
        cls,
        owners: Sequence[str],
        domains: Sequence[str] | None = None,
        token_id: str = "cli-local",
    ) -> TokenPolicy:
        """Create an in-process policy for trusted local CLI administration."""
        default_domains = (
            tuple(domains)
            if domains is not None
            else ("thought", "voice", "work", "health", "finance", "emotion_private", "emotion_shared")
        )
        return cls(
            id=token_id,
            secret=SecretStr("cli-local-internal"),
            owners=tuple(owners),
            read_domains=default_domains,
            write_domains=default_domains,
        )


class AuthPolicyService:
    """Verifies Bearer tokens against configured TokenPolicies in constant time."""

    def __init__(self, policies: Sequence[TokenPolicy]) -> None:
        seen_ids: set[str] = set()
        for policy in policies:
            if policy.id in seen_ids:
                raise ValueError(f"Duplicate token policy id: '{policy.id}'")
            seen_ids.add(policy.id)
        self._policies: tuple[TokenPolicy, ...] = tuple(policies)
        self._by_id: dict[str, TokenPolicy] = {p.id: p for p in self._policies}

    @property
    def policies(self) -> tuple[TokenPolicy, ...]:
        return self._policies

    def get_policy_by_id(self, token_id: str) -> TokenPolicy | None:
        return self._by_id.get(token_id)

    def authenticate(self, raw_token: str | None) -> TokenPolicy:
        """Authenticate a raw token string using constant-time comparison across all policies."""
        if not raw_token or not raw_token.strip():
            raise AuthenticationError("Missing authentication token")
        candidate = raw_token.strip()
        matched: TokenPolicy | None = None
        for policy in self._policies:
            expected = policy.secret.get_secret_value()
            if hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8")):
                matched = policy
        if matched is None:
            raise AuthenticationError("Invalid authentication token")
        return matched

    def authenticate_bearer(self, authorization_header: str | None) -> TokenPolicy:
        """Extract and verify a Bearer token from an HTTP Authorization header."""
        if not authorization_header:
            raise AuthenticationError("Missing Authorization header")
        parts = authorization_header.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise AuthenticationError("Invalid Authorization header; expected 'Bearer <token>'")
        return self.authenticate(parts[1].strip())

    def authenticate_request(
        self,
        authorization_header: str | None = None,
        query_token: str | None = None,
        *,
        allow_query_token: bool = False,
    ) -> TokenPolicy:
        """Authenticate via Authorization Bearer header or optional query token fallback."""
        if authorization_header:
            return self.authenticate_bearer(authorization_header)
        if allow_query_token and query_token:
            return self.authenticate(query_token)
        raise AuthenticationError("Missing authentication credentials")
