"""Offline unit tests for s3_archive.py (MinIO/S3 paired voice archive)."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from personal_memory.config import Settings
from personal_memory.s3_archive import (
    S3ArchiveClient,
    S3ArchiveError,
    VoiceArchiveResult,
    build_voice_object_keys,
    parse_s3_uri,
)


class _FakeClientError(Exception):
    def __init__(self, code: str, status: int, message: str = "error") -> None:
        super().__init__(message)
        self.response = {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class _FakeBody:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)
        self.closed = False

    def read(self) -> bytes:
        return self._buf.read()

    def iter_chunks(self, chunk_size: int = 1024) -> Any:
        while True:
            chunk = self._buf.read(chunk_size)
            if not chunk:
                break
            yield chunk

    def close(self) -> None:
        self.closed = True


class _FakeBoto3S3Client:
    def __init__(self, existing_buckets: set[str] | None = None) -> None:
        self.buckets: set[str] = set(existing_buckets or {"personal-memory"})
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}
        self.fail_head_with: Exception | None = None

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        if self.fail_head_with is not None:
            raise self.fail_head_with
        if Bucket not in self.buckets:
            raise _FakeClientError("404", 404, "Not Found")
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def put_object(self, *, Bucket: str, Key: str, Body: Any, ContentType: str = "") -> dict[str, Any]:
        if Bucket not in self.buckets:
            raise _FakeClientError("NoSuchBucket", 404, "Bucket does not exist")
        raw = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[(Bucket, Key)] = {"body": raw, "content_type": ContentType}
        return {"ETag": '"fake-etag"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        entry = self.objects.get((Bucket, Key))
        if entry is None:
            raise _FakeClientError("NoSuchKey", 404, "The specified key does not exist.")
        return {"Body": _FakeBody(entry["body"]), "ContentType": entry["content_type"]}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop((Bucket, Key), None)
        return {"ResponseMetadata": {"HTTPStatusCode": 204}}


def test_build_voice_object_keys_timezone_and_sanitization() -> None:
    shanghai = timezone(timedelta(hours=8))
    recorded_at = datetime(2026, 10, 13, 10, 1, 47, tzinfo=shanghai)

    md_key, audio_key = build_voice_object_keys(
        prefix="voice/",
        recorded_at=recorded_at,
        minute_token="obcnldukz6bfwbf9d5x8ezor",
    )
    assert md_key == "voice/2026/10/2026-10-13_100147_obcnldukz6bfwbf9d5x8ezor.md"
    assert audio_key == "voice/2026/10/2026-10-13_100147_obcnldukz6bfwbf9d5x8ezor.ogg"

    # ISO string, custom ext, empty prefix, and unsafe token characters
    md2, audio2 = build_voice_object_keys(
        prefix="",
        recorded_at="2026-12-09T18:13:12+08:00",
        minute_token="../weird/token?x=1",
        audio_ext="m4a",
    )
    assert md2 == "2026/12/2026-12-09_181312_weird_token_x_1.md"
    assert audio2 == "2026/12/2026-12-09_181312_weird_token_x_1.m4a"
    assert ".." not in md2

    with pytest.raises(ValueError):
        build_voice_object_keys(prefix="voice", recorded_at=recorded_at, minute_token="///...")


def test_parse_s3_uri_accepts_uri_and_bare_key() -> None:
    assert parse_s3_uri("s3://my-bucket/voice/2026/10/a.md", "default-bucket") == (
        "my-bucket",
        "voice/2026/10/a.md",
    )
    assert parse_s3_uri("voice/2026/10/a.md", "default-bucket") == (
        "default-bucket",
        "voice/2026/10/a.md",
    )
    assert parse_s3_uri("/voice/2026/10/a.md", "default-bucket") == (
        "default-bucket",
        "voice/2026/10/a.md",
    )

    with pytest.raises(ValueError):
        parse_s3_uri("s3://only-bucket", "default-bucket")
    with pytest.raises(ValueError):
        parse_s3_uri("", "default-bucket")


def test_s3_archive_client_upload_read_download_delete(tmp_path: Path) -> None:
    fake_s3 = _FakeBoto3S3Client({"personal-memory"})
    archive = S3ArchiveClient(client=fake_s3, bucket="personal-memory", prefix="voice")

    assert archive.check_bucket() is True

    audio_src = tmp_path / "sample.ogg"
    audio_bytes = b"OggS\x00\x02fake-audio-payload-1234567890"
    audio_src.write_bytes(audio_bytes)
    md_text = "# 近期个人待开展项目规划\n\n## 摘要\n讨论点阵闹钟与数字资产工具。\n"

    result = archive.upload_voice_pair(
        md_text=md_text,
        audio_path=audio_src,
        recorded_at=datetime(2026, 10, 13, 10, 1, 47, tzinfo=timezone(timedelta(hours=8))),
        minute_token="obcnldukz6bfwbf9d5x8ezor",
    )
    assert isinstance(result, VoiceArchiveResult)
    assert result.bucket == "personal-memory"
    assert result.md_key == "voice/2026/10/2026-10-13_100147_obcnldukz6bfwbf9d5x8ezor.md"
    assert result.md_uri == f"s3://personal-memory/{result.md_key}"
    assert result.audio_key == "voice/2026/10/2026-10-13_100147_obcnldukz6bfwbf9d5x8ezor.ogg"
    assert result.audio_uri == f"s3://personal-memory/{result.audio_key}"
    assert result.md_size_bytes == len(md_text.encode("utf-8"))
    assert result.audio_size_bytes == len(audio_bytes)

    # Verify Content-Type headers
    assert fake_s3.objects[("personal-memory", result.md_key)]["content_type"] == "text/markdown; charset=utf-8"
    assert fake_s3.objects[("personal-memory", result.audio_key)]["content_type"] == "audio/ogg"

    # Read back via both s3:// URI and bare key
    assert archive.get_text(result.md_uri) == md_text
    assert archive.get_text(result.md_key) == md_text

    # Download audio back to a nested path
    dest = tmp_path / "downloads" / "restored.ogg"
    downloaded = archive.download_file(result.audio_uri, dest)
    assert downloaded == dest
    assert dest.read_bytes() == audio_bytes

    # Delete objects via URI and bare key
    archive.delete_object(result.md_uri)
    archive.delete_object(result.audio_key)
    with pytest.raises(S3ArchiveError):
        archive.get_text(result.md_uri)


def test_check_bucket_missing_vs_auth_error() -> None:
    fake_s3 = _FakeBoto3S3Client(existing_buckets={"other-bucket"})
    archive = S3ArchiveClient(client=fake_s3, bucket="missing-bucket")
    assert archive.check_bucket() is False

    fake_s3.fail_head_with = _FakeClientError("403", 403, "Forbidden")
    with pytest.raises(S3ArchiveError, match="403"):
        archive.check_bucket()


def test_upload_voice_pair_missing_audio_raises(tmp_path: Path) -> None:
    fake_s3 = _FakeBoto3S3Client({"personal-memory"})
    archive = S3ArchiveClient(client=fake_s3, bucket="personal-memory")
    with pytest.raises(S3ArchiveError, match="Audio file not found"):
        archive.upload_voice_pair(
            md_text="hello",
            audio_path=tmp_path / "missing.ogg",
            recorded_at=datetime(2026, 10, 13, 10, 0, tzinfo=UTC),
            minute_token="tok1",
        )


def test_from_settings_missing_config_raises_without_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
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

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.s3_configured is False
    with pytest.raises(S3ArchiveError, match="S3_ENDPOINT"):
        S3ArchiveClient.from_settings(settings)
