"""Configuration and token policy loader (.env + tokens.yaml)."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from personal_memory.auth import TokenPolicy

_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

DEFAULT_MAGPIE_BASE_URL = "https://magpie.gaficat.cn/v1"
DEFAULT_LLM_MODEL = "deepseek-flash"
DEFAULT_EMBEDDER_MODEL = "zhipu/embedding-3"
DEFAULT_EMBEDDING_DIMS = 2048
DEFAULT_LLM_MAX_TOKENS = 8192
DEFAULT_AGENT_MAX_TOKENS = 8192
DEFAULT_LLM_TIMEOUT = 120
DEFAULT_MEMOS_GATEKEEPER_MAX_TOKENS = 4096
DEFAULT_EMBEDDER_MAX_TOKENS = 2500
VALID_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
DEFAULT_LLM_REASONING_EFFORT = "low"
DEFAULT_EVOLVE_LLM_REASONING_EFFORT = "medium"
DEFAULT_MEMOS_GATEKEEPER_REASONING_EFFORT = "none"


def _normalize_reasoning_effort(value: Any, *, default: str | None) -> str | None:
    if value is None:
        return default
    cleaned = str(value).strip().lower()
    if not cleaned:
        return default
    if cleaned in {"auto", "default"}:
        return None
    if cleaned not in VALID_REASONING_EFFORTS:
        valid = ", ".join(sorted(VALID_REASONING_EFFORTS))
        raise ValueError(
            f"Unsupported reasoning_effort {value!r}; expected one of: {valid}, auto, default"
        )
    return cleaned


class ConfigError(ValueError):
    """Raised when configuration or token policy files are invalid or missing secrets."""


def parse_dotenv_file(path: Path) -> dict[str, str]:
    """Parse a .env file into a key-value dict without mutating os.environ."""
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def interpolate_env_vars(value: Any, env: Mapping[str, str]) -> Any:
    """Recursively interpolate ${ENV_VAR} placeholders in loaded YAML data.

    Raises ConfigError naming the missing variable (never leaking secret values).
    """
    if isinstance(value, str):

        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            resolved = env.get(var_name)
            if resolved is None or not resolved.strip():
                raise ConfigError(f"Missing or empty environment variable referenced in config: {var_name}")
            return resolved

        return _ENV_VAR_PATTERN.sub(_replace, value)
    if isinstance(value, list):
        return [interpolate_env_vars(item, env) for item in value]
    if isinstance(value, dict):
        return {k: interpolate_env_vars(v, env) for k, v in value.items()}
    return value


def load_token_policies(
    tokens_file: Path | str,
    *,
    env: Mapping[str, str] | None = None,
    env_file: Path | str | None = ".env",
) -> list[TokenPolicy]:
    """Load and validate TokenPolicy entries from a YAML file with ${ENV_VAR} interpolation."""
    path = Path(tokens_file)
    if not path.is_file():
        raise ConfigError(f"Token policy file not found: {path}")

    merged_env: dict[str, str] = {}
    if env is not None:
        merged_env.update(env)
    else:
        if env_file is not None:
            merged_env.update(parse_dotenv_file(Path(env_file)))
        merged_env.update(os.environ)

    try:
        raw_data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in token policy file '{path}': {exc}") from exc

    if not isinstance(raw_data, dict) or "tokens" not in raw_data:
        raise ConfigError(f"Token policy file '{path}' must contain a top-level 'tokens' list")

    raw_tokens = raw_data["tokens"]
    if not isinstance(raw_tokens, list):
        raise ConfigError(f"'tokens' in '{path}' must be a list")

    interpolated = interpolate_env_vars(raw_tokens, merged_env)

    policies: list[TokenPolicy] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(interpolated):
        if not isinstance(entry, dict):
            raise ConfigError(f"Token entry #{idx} in '{path}' must be a mapping")
        try:
            policy = TokenPolicy.model_validate(entry)
        except Exception as exc:
            token_id = entry.get("id", f"#{idx}")
            raise ConfigError(f"Invalid token policy '{token_id}' in '{path}': {exc}") from exc
        if policy.id in seen_ids:
            raise ConfigError(f"Duplicate token id '{policy.id}' in '{path}'")
        seen_ids.add(policy.id)
        policies.append(policy)

    return policies


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Magpie OpenAI-compatible gateway
    magpie_base_url: str = Field(default=DEFAULT_MAGPIE_BASE_URL)
    magpie_api_key: SecretStr = Field(default=SecretStr(""), repr=False)

    # Models routed through Magpie
    memory_llm_model: str = Field(default=DEFAULT_LLM_MODEL)
    memory_llm_max_tokens: int = Field(default=DEFAULT_LLM_MAX_TOKENS, ge=256)
    memory_agent_max_tokens: int = Field(default=DEFAULT_AGENT_MAX_TOKENS, ge=256)
    memory_llm_stream: bool = Field(default=True)
    memory_llm_timeout: int = Field(default=DEFAULT_LLM_TIMEOUT, ge=5)
    memory_llm_reasoning_effort: str | None = Field(default=DEFAULT_LLM_REASONING_EFFORT)
    memory_evolve_llm_model: str | None = Field(default=None)
    memory_evolve_llm_reasoning_effort: str | None = Field(
        default=DEFAULT_EVOLVE_LLM_REASONING_EFFORT
    )
    memory_embedder_model: str = Field(default=DEFAULT_EMBEDDER_MODEL)
    memory_embedder_max_tokens: int = Field(default=DEFAULT_EMBEDDER_MAX_TOKENS, ge=256)
    memory_embedding_dims: int = Field(default=DEFAULT_EMBEDDING_DIMS, ge=1)

    # Hy-Memory runtime & single-volume persistence
    hy_memory_mode: str = Field(default="pro")
    hy_memory_enable_graph: bool = Field(default=False)
    hy_memory_language: str | None = Field(default=None)
    data_dir: Path = Field(default=Path("./data"))
    tokens_file: Path = Field(default=Path("./config/tokens.yaml"))

    # Memos integration (optional for backfill / webhook signature)
    memos_base_url: str = Field(default="")
    memos_api_token: SecretStr = Field(default=SecretStr(""), repr=False)
    memos_owner_id: str = Field(default="user:scarleast")
    memos_webhook_secret: SecretStr = Field(default=SecretStr(""), repr=False)
    memos_gatekeeper_enabled: bool = Field(default=True)
    memos_gatekeeper_ai_enabled: bool = Field(default=False)
    memos_gatekeeper_model: str | None = Field(default=None)
    memos_gatekeeper_min_chars: int = Field(default=12, ge=0)
    memos_gatekeeper_timeout_seconds: float = Field(default=15.0, gt=0)
    memos_gatekeeper_max_tokens: int = Field(default=DEFAULT_MEMOS_GATEKEEPER_MAX_TOKENS, ge=256)
    memos_gatekeeper_reasoning_effort: str | None = Field(default=DEFAULT_MEMOS_GATEKEEPER_REASONING_EFFORT)

    # S3 / MinIO paired voice archive (optional)
    s3_endpoint: str = Field(default="")
    s3_region: str = Field(default="us-east-1")
    s3_bucket: str = Field(default="")
    s3_prefix: str = Field(default="voice")
    s3_access_key: SecretStr = Field(default=SecretStr(""), repr=False)
    s3_secret_key: SecretStr = Field(default=SecretStr(""), repr=False)
    s3_addressing_style: str = Field(default="path")

    # HTTP server settings
    api_host: str = Field(default="0.0.0.0")
    api_port: int = Field(default=8000, ge=1, le=65535)

    @field_validator("memory_embedding_dims", mode="before")
    @classmethod
    def _default_embedding_dims_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_EMBEDDING_DIMS
        return value

    @field_validator("memory_llm_max_tokens", mode="before")
    @classmethod
    def _default_llm_max_tokens_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_LLM_MAX_TOKENS
        return value

    @field_validator("memory_agent_max_tokens", mode="before")
    @classmethod
    def _default_agent_max_tokens_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_AGENT_MAX_TOKENS
        return value

    @field_validator("memory_llm_stream", mode="before")
    @classmethod
    def _default_llm_stream_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return True
        return value

    @field_validator("memory_llm_timeout", mode="before")
    @classmethod
    def _default_llm_timeout_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_LLM_TIMEOUT
        return value

    @field_validator("memos_gatekeeper_max_tokens", mode="before")
    @classmethod
    def _default_gatekeeper_max_tokens_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_MEMOS_GATEKEEPER_MAX_TOKENS
        return value

    @field_validator("memory_embedder_max_tokens", mode="before")
    @classmethod
    def _default_embedder_max_tokens_when_blank(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_EMBEDDER_MAX_TOKENS
        return value

    @field_validator("memory_llm_reasoning_effort", mode="before")
    @classmethod
    def _validate_llm_reasoning_effort(cls, value: Any) -> str | None:
        return _normalize_reasoning_effort(value, default=DEFAULT_LLM_REASONING_EFFORT)

    @field_validator("memory_evolve_llm_model", mode="before")
    @classmethod
    def _normalize_evolve_llm_model(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("memory_evolve_llm_reasoning_effort", mode="before")
    @classmethod
    def _validate_evolve_llm_reasoning_effort(cls, value: Any) -> str | None:
        return _normalize_reasoning_effort(value, default=DEFAULT_EVOLVE_LLM_REASONING_EFFORT)

    @field_validator("memos_gatekeeper_reasoning_effort", mode="before")
    @classmethod
    def _validate_gatekeeper_reasoning_effort(cls, value: Any) -> str | None:
        return _normalize_reasoning_effort(
            value, default=DEFAULT_MEMOS_GATEKEEPER_REASONING_EFFORT
        )

    @field_validator("hy_memory_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: Any) -> str:
        mode = str(value or "pro").strip().lower()
        if mode not in {"lite", "pro", "ultra"}:
            raise ValueError(f"Unsupported HY_MEMORY_MODE '{mode}'; expected lite, pro, or ultra")
        return mode

    @field_validator("hy_memory_enable_graph", mode="before")
    @classmethod
    def _normalize_enable_graph(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return False
        return value

    @field_validator("memos_gatekeeper_model", mode="before")
    @classmethod
    def _normalize_gatekeeper_model(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("hy_memory_language", mode="before")
    @classmethod
    def _normalize_language(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("s3_addressing_style", mode="before")
    @classmethod
    def _normalize_s3_addressing_style(cls, value: Any) -> str:
        style = str(value or "path").strip().lower()
        if style not in {"path", "virtual", "auto"}:
            raise ValueError(
                f"Unsupported S3_ADDRESSING_STYLE '{style}'; expected path, virtual, or auto"
            )
        return style

    @field_validator("s3_endpoint", mode="before")
    @classmethod
    def _strip_s3_endpoint(cls, value: Any) -> str:
        return str(value or "").strip().rstrip("/")

    @field_validator("s3_prefix", mode="before")
    @classmethod
    def _normalize_s3_prefix(cls, value: Any) -> str:
        if value is None:
            return "voice"
        return str(value).strip().strip("/")

    @property
    def s3_configured(self) -> bool:
        return bool(
            self.s3_endpoint
            and self.s3_bucket.strip()
            and self.s3_access_key.get_secret_value().strip()
            and self.s3_secret_key.get_secret_value().strip()
        )

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def chroma_dir(self) -> Path:
        return self.data_dir / "chroma"

    @property
    def hy_memory_dir(self) -> Path:
        return self.data_dir / "hy_memory"

    def ensure_data_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.chroma_dir.mkdir(parents=True, exist_ok=True)
        self.hy_memory_dir.mkdir(parents=True, exist_ok=True)

    def require_magpie_api_key(self) -> str:
        key = self.magpie_api_key.get_secret_value().strip()
        if not key:
            raise ConfigError("MAGPIE_API_KEY is required when running with HyMemoryAdapter")
        return key

    def load_tokens(
        self,
        *,
        env: Mapping[str, str] | None = None,
        env_file: Path | str | None = ".env",
    ) -> list[TokenPolicy]:
        return load_token_policies(self.tokens_file, env=env, env_file=env_file)


def load_settings(env_file: Path | str | None = ".env") -> Settings:
    """Instantiate Settings from the specified .env file and process environment."""
    if env_file is None:
        return Settings(_env_file=None)  # type: ignore[call-arg]
    return Settings(_env_file=str(env_file))  # type: ignore[call-arg]
