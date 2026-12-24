"""Unit tests for Anker voice payload validation and speaker-attributed normalization."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from personal_memory.auth import TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import FakeMemoryEngine
from personal_memory.service import MemoryGateway
from personal_memory.voice import (
    AnkerVoicePayload,
    RawTranscriptRef,
    build_voice_metadata,
    normalize_voice_payload,
    render_voice_text,
)


def test_valid_dialogue_normalization_separates_speakers_and_preserves_metadata() -> None:
    raw = {
        "source_ref": "lark:doc_dialogue_001",
        "recorded_at": "2026-12-20T19:30:00+08:00",
        "recording_kind": "dialogue",
        "title": "关于今年旅行计划的晚间讨论",
        "summary": "和伴侣讨论国庆出行目的地和预算分配。",
        "participants": ["我", "伴侣"],
        "my_points": ["我倾向去云南慢游一周", "预算控制在两万以内"],
        "other_points": ["伴侣更想去日本看秋景"],
        "decisions_and_todos": ["周末前各自查一版机票价格"],
        "key_quotes": ["先看假期天数再拍板"],
        "tags": ["travel", "couple"],
        "raw_ref": {
            "provider": "lark",
            "doc_token": "doxcnDialogue123",
            "url": "https://example.feishu.cn/docx/doxcnDialogue123",
        },
    }

    normalized = normalize_voice_payload(raw)

    assert normalized.source_type == "anker_voice"
    assert normalized.source_ref == "lark:doc_dialogue_001"
    assert normalized.recording_kind == "dialogue"
    assert normalized.recorded_at == "2026-12-20T19:30:00+08:00"
    assert normalized.tags == ["travel", "couple"]

    text = normalized.normalized_text
    assert "关于今年旅行计划的晚间讨论" in text
    assert "2026-12-20T19:30:00+08:00" in text
    assert "对话(dialogue)" in text
    assert "[我的观点/感受/决定 (本人立场)]" in text
    assert "- [本人] 我倾向去云南慢游一周" in text
    assert "[他人观点/陈述 (非本人观点，请勿归因为本人)]" in text
    assert "- [他人] 伴侣更想去日本看秋景" in text
    assert "[结论与待办]" in text
    assert "周末前各自查一版机票价格" in text
    assert "[关键原话]" in text
    assert "doxcnDialogue123" in text

    assert normalized.metadata["source_ref"] == "lark:doc_dialogue_001"
    assert normalized.metadata["recorded_at"] == "2026-12-20T19:30:00+08:00"
    assert normalized.metadata["recording_kind"] == "dialogue"
    assert normalized.metadata["tags"] == ["travel", "couple"]
    assert normalized.metadata["raw_ref"] == {
        "provider": "lark",
        "doc_token": "doxcnDialogue123",
        "url": "https://example.feishu.cn/docx/doxcnDialogue123",
    }
    assert normalized.raw_payload["title"] == "关于今年旅行计划的晚间讨论"


def test_meeting_separates_owner_and_colleague_viewpoints() -> None:
    payload = AnkerVoicePayload(
        source_ref="lark:doc_meeting_002",
        recorded_at="2026-12-21T10:00:00+08:00",
        recording_kind="meeting",
        title="产品立项评审会",
        summary="讨论 v1 范围与上线节奏。",
        participants=["我", "同事A"],
        my_points=["我倾向先做验证版"],
        other_points=["同事A希望直接上线全功能"],
        raw_ref=RawTranscriptRef(provider="lark", doc_token="doxcnMeet456"),
    )

    text = render_voice_text(payload)
    my_section_idx = text.index("[我的观点/感受/决定 (本人立场)]")
    other_section_idx = text.index("[他人观点/陈述 (非本人观点，请勿归因为本人)]")
    my_point_idx = text.index("- [本人] 我倾向先做验证版")
    other_point_idx = text.index("- [他人] 同事A希望直接上线全功能")

    assert my_section_idx < my_point_idx < other_section_idx < other_point_idx
    assert "产品立项评审会" in text
    assert "2026-12-21T10:00:00+08:00" in text

    meta = build_voice_metadata(payload)
    assert meta["raw_ref"] == {"provider": "lark", "doc_token": "doxcnMeet456"}
    assert "url" not in meta["raw_ref"]


def test_lightweight_solo_memo_succeeds_without_multi_speaker_fields() -> None:
    normalized = normalize_voice_payload(
        {
            "source_ref": "lark:doc_solo_003",
            "recorded_at": "2026-12-22T08:15:00+08:00",
            "recording_kind": "solo_memo",
            "title": "晨间散步灵感",
            "summary": "记录把个人记忆服务独立部署的想法。",
            "my_points": ["记忆服务需要支持单命令 replay 重建向量库"],
        }
    )

    assert normalized.recording_kind == "solo_memo"
    assert "个人独白(solo_memo)" in normalized.normalized_text
    assert "- [本人] 记忆服务需要支持单命令 replay 重建向量库" in normalized.normalized_text
    assert "参与人:" not in normalized.normalized_text
    assert "[他人观点" not in normalized.normalized_text
    assert "raw_ref" not in normalized.metadata


def test_other_points_accepts_speaker_dict_entries() -> None:
    normalized = normalize_voice_payload(
        {
            "source_ref": "lark:doc_dict_004",
            "recorded_at": "2026-12-22T15:00:00Z",
            "recording_kind": "meeting",
            "title": "架构讨论",
            "summary": "讨论存储选型。",
            "other_points": [{"speaker": "同事B", "point": "建议先用 SQLite 降低运维成本"}],
        }
    )

    assert "- [他人] 同事B: 建议先用 SQLite 降低运维成本" in normalized.normalized_text


@pytest.mark.parametrize(
    "bad_payload",
    [
        {
            "source_ref": "lark:bad_kind",
            "recorded_at": "2026-12-22T08:15:00+08:00",
            "recording_kind": "podcast",
            "title": "Invalid kind",
            "summary": "Should fail.",
        },
        {
            "source_ref": "lark:missing_recorded_at",
            "recording_kind": "solo_memo",
            "title": "Missing date",
            "summary": "Should fail.",
        },
        {
            "source_ref": "lark:invalid_date",
            "recorded_at": "not-a-timestamp",
            "recording_kind": "solo_memo",
            "title": "Bad date",
            "summary": "Should fail.",
        },
        {
            "source_ref": "lark:numeric_date",
            "recorded_at": 1700000000,
            "recording_kind": "solo_memo",
            "title": "Numeric date",
            "summary": "Should fail.",
        },
        {
            "source_ref": "   ",
            "recorded_at": "2026-12-22T08:15:00+08:00",
            "recording_kind": "solo_memo",
            "title": "Blank ref",
            "summary": "Should fail.",
        },
        {
            "source_ref": "lark:bad_raw_ref",
            "recorded_at": "2026-12-22T08:15:00+08:00",
            "recording_kind": "solo_memo",
            "title": "Bad raw_ref",
            "summary": "Missing doc_token.",
            "raw_ref": {"provider": "lark"},
        },
    ],
)
def test_invalid_voice_payloads_rejected(bad_payload: dict) -> None:
    with pytest.raises(ValidationError):
        normalize_voice_payload(bad_payload)


@pytest.mark.asyncio
async def test_voice_payload_gateway_roundtrip_preserves_raw_ref(tmp_path: Path) -> None:
    gateway = MemoryGateway(store=GovernanceStore(tmp_path / "app.db"), engine=FakeMemoryEngine())
    policy = TokenPolicy(
        id="agy-scarleast",
        secret=SecretStr("secret-agy"),
        owners=("user:scarleast",),
        read_domains=("voice",),
        write_domains=("voice",),
    )

    normalized = normalize_voice_payload(
        {
            "source_ref": "lark:doc_voice_999",
            "recorded_at": "2026-12-23T11:00:00+08:00",
            "recording_kind": "meeting",
            "title": "记忆系统路线讨论",
            "summary": "明确先做单容器验证版。",
            "participants": ["我", "同事A"],
            "my_points": ["我倾向先做验证版"],
            "other_points": ["同事A希望直接上线全功能"],
            "tags": ["architecture"],
            "raw_ref": {
                "provider": "lark",
                "doc_token": "doxcnTrace999",
                "url": "https://example.feishu.cn/docx/doxcnTrace999",
            },
        }
    )

    ingest_res = await gateway.ingest(policy, normalized.to_ingestion_input(owner="user:scarleast"))
    assert ingest_res.status == "created"
    assert ingest_res.domain == "voice"

    search_res = await gateway.search(policy, query="验证版", domains=["voice"])
    assert len(search_res.items) == 1
    hit = search_res.items[0]
    assert hit.source_ref == "lark:doc_voice_999"
    assert hit.recorded_at == "2026-12-23T11:00:00+08:00"
    assert hit.raw_ref == {
        "provider": "lark",
        "doc_token": "doxcnTrace999",
        "url": "https://example.feishu.cn/docx/doxcnTrace999",
    }
