"""Anker voice (anker_voice) structured payload schema and speaker-attributed normalizer."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from personal_memory.service import IngestionInput

RecordingKind = Literal["solo_memo", "dialogue", "meeting"]

_RECORDING_KIND_LABELS: dict[RecordingKind, str] = {
    "solo_memo": "个人独白(solo_memo)",
    "dialogue": "对话(dialogue)",
    "meeting": "会议(meeting)",
}


def _clean_string_list(value: Any, *, allow_speaker_dict: bool = False) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Expected a list of strings")

    cleaned: list[str] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
            if text:
                cleaned.append(text)
            continue

        if allow_speaker_dict and isinstance(item, dict):
            speaker = str(item.get("speaker") or "").strip()
            body = str(item.get("point") or item.get("content") or item.get("text") or "").strip()
            if speaker and body:
                cleaned.append(f"{speaker}: {body}")
                continue
            if body:
                cleaned.append(body)
                continue

        raise ValueError("List entries must be non-empty strings")
    return cleaned


class RawTranscriptRef(BaseModel):
    """Pointer back to the raw transcript stored in an external system (e.g. Lark)."""

    model_config = ConfigDict(str_strip_whitespace=True)

    provider: str = Field(min_length=1, description="External transcript provider, e.g. 'lark'")
    doc_token: str = Field(min_length=1, description="Document token or identifier in the provider")
    url: str | None = Field(default=None, description="Optional direct URL to the raw transcript")

    @field_validator("url", mode="before")
    @classmethod
    def _empty_url_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class AnkerVoicePayload(BaseModel):
    """Structured analysis payload produced from an Anker voice recording."""

    model_config = ConfigDict(str_strip_whitespace=True)

    source_ref: str = Field(min_length=1, description="Unique source identifier for the recording")
    recorded_at: datetime = Field(description="Original recording timestamp (ISO-8601)")
    recording_kind: RecordingKind = Field(description="Recording category: solo_memo, dialogue, or meeting")
    title: str = Field(min_length=1, description="Concise title of the recording")
    summary: str = Field(min_length=1, description="High-level summary of the recording")

    participants: list[str] = Field(default_factory=list, description="Participants present in the recording")
    my_points: list[str] = Field(
        default_factory=list,
        description="The owner's own viewpoints, feelings, reflections, or decisions",
    )
    other_points: list[str] = Field(
        default_factory=list,
        description="Statements or viewpoints attributed to other speakers",
    )
    decisions_and_todos: list[str] = Field(
        default_factory=list,
        description="Concrete decisions and follow-up action items",
    )
    key_quotes: list[str] = Field(default_factory=list, description="Notable verbatim quotes")
    tags: list[str] = Field(default_factory=list, description="Topic tags")
    raw_ref: RawTranscriptRef | None = Field(
        default=None,
        description="Pointer to the raw transcript document (e.g. Lark doc_token/url)",
    )

    @field_validator("recorded_at", mode="before")
    @classmethod
    def _validate_recorded_at(cls, value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float)):
            raise ValueError("recorded_at must be a valid ISO-8601 datetime string or datetime object")
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("recorded_at cannot be empty")
            try:
                return datetime.fromisoformat(stripped)
            except ValueError as exc:
                raise ValueError("recorded_at must be a valid ISO-8601 datetime string") from exc
        raise ValueError("recorded_at must be a valid ISO-8601 datetime string or datetime object")

    @field_validator("participants", "my_points", "decisions_and_todos", "key_quotes", "tags", mode="before")
    @classmethod
    def _validate_string_lists(cls, value: Any) -> list[str]:
        return _clean_string_list(value, allow_speaker_dict=False)

    @field_validator("other_points", mode="before")
    @classmethod
    def _validate_other_points(cls, value: Any) -> list[str]:
        return _clean_string_list(value, allow_speaker_dict=True)

    @property
    def recorded_at_iso(self) -> str:
        """ISO-8601 representation of recorded_at."""
        return self.recorded_at.isoformat()


class NormalizedVoiceRecord(BaseModel):
    """Normalized voice record ready for MemoryGateway ingestion."""

    source_type: Literal["anker_voice"] = "anker_voice"
    source_ref: str
    recorded_at: str
    recording_kind: RecordingKind
    title: str
    normalized_text: str
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)

    def to_ingestion_input(
        self,
        *,
        owner: str | None = None,
        domain: str | None = None,
    ) -> IngestionInput:
        """Convert this normalized voice record into a MemoryGateway IngestionInput."""
        return IngestionInput(
            source_type=self.source_type,
            source_ref=self.source_ref,
            text=self.normalized_text,
            owner=owner,
            domain=domain,
            tags=list(self.tags),
            recorded_at=self.recorded_at,
            raw_payload=dict(self.raw_payload),
            metadata=dict(self.metadata),
        )


def build_voice_metadata(payload: AnkerVoicePayload) -> dict[str, Any]:
    """Extract structured metadata to store alongside derived voice memories."""
    metadata: dict[str, Any] = {
        "source_type": "anker_voice",
        "source_ref": payload.source_ref,
        "recorded_at": payload.recorded_at_iso,
        "recording_kind": payload.recording_kind,
        "title": payload.title,
        "tags": list(payload.tags),
    }
    if payload.participants:
        metadata["participants"] = list(payload.participants)
    if payload.raw_ref is not None:
        metadata["raw_ref"] = payload.raw_ref.model_dump(exclude_none=True)
    return metadata


def render_voice_text(payload: AnkerVoicePayload) -> str:
    """Render an AnkerVoicePayload into clear, speaker-attributed cognitive text.

    Explicitly separates the owner's own points (`my_points`) from other participants'
    statements (`other_points`) so downstream memory extraction never attributes another
    speaker's opinion to the owner.
    """
    kind_label = _RECORDING_KIND_LABELS[payload.recording_kind]
    lines: list[str] = [
        f"[语音记录 | {kind_label}] 标题: {payload.title}",
        f"记录时间: {payload.recorded_at_iso}",
    ]

    if payload.participants:
        lines.append(f"参与人: {', '.join(payload.participants)}")

    lines.append(f"摘要: {payload.summary}")

    if payload.my_points:
        lines.append("")
        lines.append("[我的观点/感受/决定 (本人立场)]")
        for point in payload.my_points:
            lines.append(f"- [本人] {point}")

    if payload.other_points:
        lines.append("")
        lines.append("[他人观点/陈述 (非本人观点，请勿归因为本人)]")
        for point in payload.other_points:
            lines.append(f"- [他人] {point}")

    if payload.decisions_and_todos:
        lines.append("")
        lines.append("[结论与待办]")
        for item in payload.decisions_and_todos:
            lines.append(f"- {item}")

    if payload.key_quotes:
        lines.append("")
        lines.append("[关键原话]")
        for quote in payload.key_quotes:
            lines.append(f"- {quote}")

    footer: list[str] = []
    if payload.tags:
        footer.append(f"标签: {', '.join(payload.tags)}")
    if payload.raw_ref is not None:
        ref_desc = f"{payload.raw_ref.provider} / {payload.raw_ref.doc_token}"
        if payload.raw_ref.url:
            ref_desc = f"{ref_desc} ({payload.raw_ref.url})"
        footer.append(f"原文参考: {ref_desc}")

    if footer:
        lines.append("")
        lines.extend(footer)

    return "\n".join(lines)


def normalize_voice_payload(payload: AnkerVoicePayload | dict[str, Any]) -> NormalizedVoiceRecord:
    """Validate and normalize an Anker voice payload for MemoryGateway ingestion."""
    validated = payload if isinstance(payload, AnkerVoicePayload) else AnkerVoicePayload.model_validate(payload)
    return NormalizedVoiceRecord(
        source_ref=validated.source_ref,
        recorded_at=validated.recorded_at_iso,
        recording_kind=validated.recording_kind,
        title=validated.title,
        normalized_text=render_voice_text(validated),
        tags=list(validated.tags),
        metadata=build_voice_metadata(validated),
        raw_payload=validated.model_dump(mode="json", exclude_none=True),
    )
