"""Unit tests for auth.py (constant-time Bearer verification and TokenPolicy allowlists)."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from personal_memory.auth import (
    AuthenticationError,
    AuthorizationError,
    AuthPolicyService,
    TokenPolicy,
)


def _build_policies() -> tuple[TokenPolicy, TokenPolicy, TokenPolicy]:
    user_a = TokenPolicy(
        id="agy-a",
        secret=SecretStr("secret-user-a"),
        owners=("user:a",),
        read_domains=("thought", "voice"),
        write_domains=("thought", "voice", "work"),
    )
    write_only = TokenPolicy(
        id="memos-a",
        secret=SecretStr("secret-memos-a"),
        owners=("user:a",),
        read_domains=(),
        write_domains=("thought",),
        memos_creator="users/alice",
    )
    couple = TokenPolicy(
        id="emotion-couple",
        secret=SecretStr("secret-couple"),
        owners=("space:couple_1",),
        read_domains=("emotion_shared",),
        write_domains=("emotion_shared",),
    )
    return user_a, write_only, couple


def test_bearer_and_query_authentication() -> None:
    user_a, write_only, couple = _build_policies()
    auth = AuthPolicyService([user_a, write_only, couple])

    assert auth.authenticate_bearer("Bearer secret-user-a").id == "agy-a"
    assert auth.authenticate_bearer("bearer secret-memos-a").id == "memos-a"
    assert auth.authenticate_request(query_token="secret-memos-a", allow_query_token=True).id == "memos-a"

    with pytest.raises(AuthenticationError):
        auth.authenticate_request(query_token="secret-memos-a", allow_query_token=False)

    with pytest.raises(AuthenticationError):
        auth.authenticate_bearer("Bearer wrong-secret")

    with pytest.raises(AuthenticationError):
        auth.authenticate_bearer("Basic dXNlcjpwYXNz")

    with pytest.raises(AuthenticationError):
        auth.authenticate_bearer(None)


def test_cross_owner_and_cross_domain_read_rejected() -> None:
    _, _, couple = _build_policies()

    assert couple.resolve_owner(None) == "space:couple_1"
    assert couple.resolve_read_domains("space:couple_1", None) == ["emotion_shared"]

    with pytest.raises(AuthorizationError):
        couple.resolve_owner("user:a")

    with pytest.raises(AuthorizationError):
        couple.resolve_read_domains("user:a", ["emotion_shared"])

    with pytest.raises(AuthorizationError):
        couple.resolve_read_domains("space:couple_1", ["thought"])


def test_write_only_token_rejected_on_read() -> None:
    _, write_only, _ = _build_policies()

    with pytest.raises(AuthorizationError, match="write-only"):
        write_only.resolve_read_domains("user:a")

    write_only.require_write("user:a", "thought")
    with pytest.raises(AuthorizationError):
        write_only.require_write("user:a", "voice")


def test_memos_creator_binding() -> None:
    user_a, write_only, _ = _build_policies()

    write_only.require_memos_creator("users/alice")

    with pytest.raises(AuthorizationError):
        write_only.require_memos_creator("users/bob")

    with pytest.raises(AuthorizationError):
        user_a.require_memos_creator("users/alice")


def test_multi_owner_token_requires_explicit_owner() -> None:
    multi = TokenPolicy(
        id="multi",
        secret=SecretStr("secret-multi"),
        owners=("user:a", "space:couple_1"),
        read_domains=("thought", "emotion_shared"),
        write_domains=("thought", "emotion_shared"),
    )
    with pytest.raises(AuthorizationError):
        multi.resolve_owner(None)
    assert multi.resolve_owner("space:couple_1") == "space:couple_1"
