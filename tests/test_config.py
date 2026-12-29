"""Unit tests for config.py (.env + tokens.yaml loading and secret interpolation)."""

from __future__ import annotations

from pathlib import Path

import pytest

from personal_memory.config import (
    DEFAULT_EMBEDDER_MODEL,
    DEFAULT_EMBEDDING_DIMS,
    DEFAULT_LLM_MODEL,
    DEFAULT_MAGPIE_BASE_URL,
    ConfigError,
    Settings,
    load_settings,
    load_token_policies,
)


def test_settings_defaults_and_blank_embedding_dims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "MAGPIE_BASE_URL",
        "MAGPIE_API_KEY",
        "MEMORY_LLM_MODEL",
        "MEMORY_EMBEDDER_MODEL",
        "MEMORY_EMBEDDING_DIMS",
        "HY_MEMORY_MODE",
        "DATA_DIR",
        "TOKENS_FILE",
    ):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "MAGPIE_API_KEY=test-secret-key\n"
        "MEMORY_EMBEDDING_DIMS=\n"
        f"DATA_DIR={tmp_path / 'data'}\n",
        encoding="utf-8",
    )

    settings = load_settings(env_file=env_file)
    assert settings.magpie_base_url == DEFAULT_MAGPIE_BASE_URL
    assert settings.memory_llm_model == DEFAULT_LLM_MODEL
    assert settings.memory_embedder_model == DEFAULT_EMBEDDER_MODEL
    assert settings.memory_embedding_dims == DEFAULT_EMBEDDING_DIMS == 2048
    assert settings.hy_memory_mode == "pro"
    assert settings.require_magpie_api_key() == "test-secret-key"
    assert "test-secret-key" not in repr(settings)
    assert settings.sqlite_path == tmp_path / "data" / "app.db"
    assert settings.chroma_dir == tmp_path / "data" / "chroma"
    assert settings.hy_memory_dir == tmp_path / "data" / "hy_memory"


def test_settings_missing_magpie_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAGPIE_API_KEY", raising=False)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(ConfigError, match="MAGPIE_API_KEY"):
        settings.require_magpie_api_key()


def test_load_token_policies_interpolates_env_and_hides_secrets(tmp_path: Path) -> None:
    tokens_yaml = tmp_path / "tokens.yaml"
    tokens_yaml.write_text(
        """
tokens:
  - id: agy-scarleast
    secret: "${TOKEN_AGY}"
    owners: ["user:scarleast"]
    read_domains: ["thought", "voice"]
    write_domains: ["thought", "voice"]
  - id: memos-scarleast
    secret: "${TOKEN_MEMOS}"
    owners: ["user:scarleast"]
    read_domains: []
    write_domains: ["thought"]
    memos_creator: "users/scarleast"
""",
        encoding="utf-8",
    )

    policies = load_token_policies(
        tokens_yaml,
        env={"TOKEN_AGY": "super-secret-agy", "TOKEN_MEMOS": "super-secret-memos"},
    )
    assert len(policies) == 2
    assert policies[0].id == "agy-scarleast"
    assert policies[0].owners == ("user:scarleast",)
    assert policies[0].read_domains == ("thought", "voice")
    assert policies[0].secret.get_secret_value() == "super-secret-agy"
    assert "super-secret-agy" not in repr(policies[0])

    assert policies[1].id == "memos-scarleast"
    assert policies[1].read_domains == ()
    assert policies[1].write_domains == ("thought",)
    assert policies[1].memos_creator == "users/scarleast"


def test_load_token_policies_from_dotenv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TOKEN_FROM_DOTENV", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text('TOKEN_FROM_DOTENV="dotenv-secret-123"\n', encoding="utf-8")

    tokens_yaml = tmp_path / "tokens.yaml"
    tokens_yaml.write_text(
        """
tokens:
  - id: client-1
    secret: "${TOKEN_FROM_DOTENV}"
    owners: ["user:a"]
    read_domains: ["thought"]
    write_domains: ["thought"]
""",
        encoding="utf-8",
    )

    policies = load_token_policies(tokens_yaml, env_file=env_file)
    assert policies[0].secret.get_secret_value() == "dotenv-secret-123"


def test_load_token_policies_missing_env_var_raises_without_leaking(tmp_path: Path) -> None:
    tokens_yaml = tmp_path / "tokens.yaml"
    tokens_yaml.write_text(
        """
tokens:
  - id: agy
    secret: "${MISSING_TOKEN_SECRET}"
    owners: ["user:a"]
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="MISSING_TOKEN_SECRET"):
        load_token_policies(tokens_yaml, env={})


def test_load_token_policies_duplicate_id_rejected(tmp_path: Path) -> None:
    tokens_yaml = tmp_path / "tokens.yaml"
    tokens_yaml.write_text(
        """
tokens:
  - id: dup
    secret: "s1"
    owners: ["user:a"]
  - id: dup
    secret: "s2"
    owners: ["user:b"]
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Duplicate token id"):
        load_token_policies(tokens_yaml, env={})


def test_tokens_example_yaml_parses_cleanly() -> None:
    example_path = Path(__file__).resolve().parents[1] / "config" / "tokens.example.yaml"
    policies = load_token_policies(
        example_path,
        env={
            "TOKEN_AGY_SCARLEAST": "tok-agy-1",
            "TOKEN_MEMOS_SCARLEAST": "tok-memos-1",
        },
    )
    assert [p.id for p in policies] == ["agy-scarleast", "memos-scarleast"]


def test_settings_s3_defaults_and_secret_masking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "S3_ENDPOINT",
        "S3_REGION",
        "S3_BUCKET",
        "S3_PREFIX",
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
        "S3_ADDRESSING_STYLE",
    ):
        monkeypatch.delenv(key, raising=False)

    # Unconfigured by default so existing deployments work without S3
    empty_settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert empty_settings.s3_endpoint == ""
    assert empty_settings.s3_region == "us-east-1"
    assert empty_settings.s3_bucket == ""
    assert empty_settings.s3_prefix == "voice"
    assert empty_settings.s3_addressing_style == "path"
    assert empty_settings.s3_configured is False

    env_file = tmp_path / ".env"
    env_file.write_text(
        "S3_ENDPOINT=https://s3.example.test/\n"
        "S3_REGION=us-east-1\n"
        "S3_BUCKET=personal-memory\n"
        "S3_PREFIX=/voice/\n"
        "S3_ACCESS_KEY=AKIAEXAMPLEACCESSKEY\n"
        "S3_SECRET_KEY=SUPERSECRETKEYVALUE123456\n"
        "S3_ADDRESSING_STYLE=path\n",
        encoding="utf-8",
    )
    loaded = load_settings(env_file=env_file)
    assert loaded.s3_endpoint == "https://s3.example.test"
    assert loaded.s3_bucket == "personal-memory"
    assert loaded.s3_prefix == "voice"
    assert loaded.s3_addressing_style == "path"
    assert loaded.s3_configured is True
    assert loaded.s3_access_key.get_secret_value() == "AKIAEXAMPLEACCESSKEY"
    assert loaded.s3_secret_key.get_secret_value() == "SUPERSECRETKEYVALUE123456"
    assert "AKIAEXAMPLEACCESSKEY" not in repr(loaded)
    assert "SUPERSECRETKEYVALUE123456" not in repr(loaded)


def test_settings_graph_and_language_defaults_and_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("HY_MEMORY_ENABLE_GRAPH", "HY_MEMORY_LANGUAGE"):
        monkeypatch.delenv(key, raising=False)

    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert defaults.hy_memory_enable_graph is False
    assert defaults.hy_memory_language is None

    env_file = tmp_path / ".env"
    env_file.write_text(
        "HY_MEMORY_ENABLE_GRAPH=true\n"
        "HY_MEMORY_LANGUAGE= zh-Hans \n",
        encoding="utf-8",
    )
    loaded = load_settings(env_file=env_file)
    assert loaded.hy_memory_enable_graph is True
    assert loaded.hy_memory_language == "zh-Hans"

    blank_env = tmp_path / ".env.blank"
    blank_env.write_text("HY_MEMORY_ENABLE_GRAPH=\nHY_MEMORY_LANGUAGE=   \n", encoding="utf-8")
    loaded_blank = load_settings(env_file=blank_env)
    assert loaded_blank.hy_memory_enable_graph is False
    assert loaded_blank.hy_memory_language is None


def test_settings_llm_stream_and_max_tokens_defaults_and_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "MEMORY_LLM_MAX_TOKENS",
        "MEMORY_AGENT_MAX_TOKENS",
        "MEMORY_LLM_STREAM",
        "MEMORY_LLM_TIMEOUT",
        "MEMOS_GATEKEEPER_MAX_TOKENS",
    ):
        monkeypatch.delenv(key, raising=False)

    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert defaults.memory_llm_max_tokens == 8192
    assert defaults.memory_agent_max_tokens == 8192
    assert defaults.memory_llm_stream is True
    assert defaults.memory_llm_timeout == 120
    assert defaults.memos_gatekeeper_max_tokens == 4096

    env_file = tmp_path / ".env"
    env_file.write_text(
        "MEMORY_LLM_MAX_TOKENS=6144\n"
        "MEMORY_AGENT_MAX_TOKENS=10240\n"
        "MEMORY_LLM_STREAM=false\n"
        "MEMORY_LLM_TIMEOUT=90\n"
        "MEMOS_GATEKEEPER_MAX_TOKENS=3072\n",
        encoding="utf-8",
    )
    loaded = load_settings(env_file=env_file)
    assert loaded.memory_llm_max_tokens == 6144
    assert loaded.memory_agent_max_tokens == 10240
    assert loaded.memory_llm_stream is False
    assert loaded.memory_llm_timeout == 90
    assert loaded.memos_gatekeeper_max_tokens == 3072

    blank_env = tmp_path / ".env.blank"
    blank_env.write_text(
        "MEMORY_LLM_MAX_TOKENS=\n"
        "MEMORY_AGENT_MAX_TOKENS=   \n"
        "MEMORY_LLM_STREAM=\n"
        "MEMORY_LLM_TIMEOUT=\n"
        "MEMOS_GATEKEEPER_MAX_TOKENS=\n",
        encoding="utf-8",
    )
    loaded_blank = load_settings(env_file=blank_env)
    assert loaded_blank.memory_llm_max_tokens == 8192
    assert loaded_blank.memory_agent_max_tokens == 8192
    assert loaded_blank.memory_llm_stream is True
    assert loaded_blank.memory_llm_timeout == 120
    assert loaded_blank.memos_gatekeeper_max_tokens == 4096


def test_settings_embedder_max_tokens_default_and_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MEMORY_EMBEDDER_MAX_TOKENS", raising=False)
    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert defaults.memory_embedder_max_tokens == 2500

    env_file = tmp_path / ".env"
    env_file.write_text("MEMORY_EMBEDDER_MAX_TOKENS=2000\n", encoding="utf-8")
    assert load_settings(env_file=env_file).memory_embedder_max_tokens == 2000

    blank_env = tmp_path / ".env.blank"
    blank_env.write_text("MEMORY_EMBEDDER_MAX_TOKENS=   \n", encoding="utf-8")
    assert load_settings(env_file=blank_env).memory_embedder_max_tokens == 2500


def test_settings_reasoning_effort_tiers_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import ValidationError

    for key in (
        "MEMORY_LLM_REASONING_EFFORT",
        "MEMORY_EVOLVE_LLM_MODEL",
        "MEMORY_EVOLVE_LLM_REASONING_EFFORT",
        "MEMOS_GATEKEEPER_REASONING_EFFORT",
    ):
        monkeypatch.delenv(key, raising=False)

    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert defaults.memory_llm_reasoning_effort == "low"
    assert defaults.memory_evolve_llm_model is None
    assert defaults.memory_evolve_llm_reasoning_effort == "medium"
    assert defaults.memos_gatekeeper_reasoning_effort == "none"

    env_file = tmp_path / ".env"
    env_file.write_text(
        "MEMORY_LLM_REASONING_EFFORT=AUTO\n"
        "MEMORY_EVOLVE_LLM_MODEL= group/just-memory-deep \n"
        "MEMORY_EVOLVE_LLM_REASONING_EFFORT=high\n"
        "MEMOS_GATEKEEPER_REASONING_EFFORT=default\n",
        encoding="utf-8",
    )
    loaded = load_settings(env_file=env_file)
    assert loaded.memory_llm_reasoning_effort is None
    assert loaded.memory_evolve_llm_model == "group/just-memory-deep"
    assert loaded.memory_evolve_llm_reasoning_effort == "high"
    assert loaded.memos_gatekeeper_reasoning_effort is None

    blank_env = tmp_path / ".env.blank"
    blank_env.write_text(
        "MEMORY_LLM_REASONING_EFFORT=\n"
        "MEMORY_EVOLVE_LLM_MODEL=   \n"
        "MEMORY_EVOLVE_LLM_REASONING_EFFORT=\n"
        "MEMOS_GATEKEEPER_REASONING_EFFORT=\n",
        encoding="utf-8",
    )
    blank = load_settings(env_file=blank_env)
    assert blank.memory_llm_reasoning_effort == "low"
    assert blank.memory_evolve_llm_model is None
    assert blank.memory_evolve_llm_reasoning_effort == "medium"
    assert blank.memos_gatekeeper_reasoning_effort == "none"

    bad_env = tmp_path / ".env.bad"
    bad_env.write_text("MEMORY_LLM_REASONING_EFFORT=turbo\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_settings(env_file=bad_env)
