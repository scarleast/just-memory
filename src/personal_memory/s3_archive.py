"""MinIO / S3 paired voice archive (.md transcript/analysis + raw audio) client."""

from __future__ import annotations

import mimetypes
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from personal_memory.config import Settings

_TOKEN_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_EXT_SAFE_RE = re.compile(r"^\.[A-Za-z0-9]{1,10}$")

_AUDIO_MIME_OVERRIDES: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
}


class S3ArchiveError(RuntimeError):
    """Raised when S3/MinIO configuration or object operations fail."""


class VoiceArchiveResult(BaseModel):
    """Metadata returned after archiving a paired .md + audio voice recording."""

    bucket: str
    md_key: str
    md_uri: str
    audio_key: str
    audio_uri: str
    md_size_bytes: int
    audio_size_bytes: int


def _coerce_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        raise ValueError("recorded_at must not be empty")
    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    return datetime.fromisoformat(iso_candidate)


def _sanitize_token(minute_token: str) -> str:
    cleaned = _TOKEN_SAFE_RE.sub("_", str(minute_token).strip()).strip("._-")
    cleaned = cleaned.replace("..", "_")
    if not cleaned:
        raise ValueError("minute_token must contain at least one alphanumeric character")
    return cleaned


def _normalize_audio_ext(audio_ext: str) -> str:
    ext = str(audio_ext or ".ogg").strip().lower()
    if not ext:
        ext = ".ogg"
    if not ext.startswith("."):
        ext = f".{ext}"
    if not _EXT_SAFE_RE.match(ext):
        raise ValueError(f"Invalid audio file extension: {audio_ext!r}")
    return ext


def _guess_audio_content_type(audio_ext: str) -> str:
    ext = audio_ext.lower()
    if ext in _AUDIO_MIME_OVERRIDES:
        return _AUDIO_MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(f"recording{ext}")
    return guessed or "application/octet-stream"


def build_voice_object_keys(
    *,
    prefix: str,
    recorded_at: datetime | str,
    minute_token: str,
    audio_ext: str = ".ogg",
) -> tuple[str, str]:
    """Build deterministic S3 object keys for a paired Markdown + audio voice archive.

    Format:
      <prefix>/YYYY/MM/YYYY-MM-DD_HHMMSS_<minute_token>.md
      <prefix>/YYYY/MM/YYYY-MM-DD_HHMMSS_<minute_token><audio_ext>
    """
    dt = _coerce_datetime(recorded_at)
    safe_token = _sanitize_token(minute_token)
    ext = _normalize_audio_ext(audio_ext)
    clean_prefix = str(prefix or "").strip().strip("/")

    date_dir = dt.strftime("%Y/%m")
    stem = f"{dt.strftime('%Y-%m-%d_%H%M%S')}_{safe_token}"
    base = f"{clean_prefix}/{date_dir}/{stem}" if clean_prefix else f"{date_dir}/{stem}"
    return f"{base}.md", f"{base}{ext}"


def parse_s3_uri(key_or_uri: str, default_bucket: str) -> tuple[str, str]:
    """Parse either `s3://bucket/key` or a bare object `key` into `(bucket, key)`."""
    raw = str(key_or_uri or "").strip()
    if not raw:
        raise ValueError("S3 key or URI must not be empty")

    if raw.startswith("s3://"):
        remainder = raw[len("s3://") :]
        if "/" not in remainder:
            raise ValueError(f"Invalid S3 URI (missing object key): {raw!r}")
        bucket, key = remainder.split("/", 1)
        bucket = bucket.strip()
        key = key.lstrip("/")
        if not bucket or not key:
            raise ValueError(f"Invalid S3 URI (empty bucket or key): {raw!r}")
        return bucket, key

    bucket = str(default_bucket or "").strip()
    key = raw.lstrip("/")
    if not bucket:
        raise ValueError("default_bucket is required when passing a bare S3 object key")
    if not key:
        raise ValueError("S3 object key must not be empty")
    return bucket, key


def _extract_error_code(exc: Exception) -> tuple[str, int | None]:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        err = response.get("Error") or {}
        meta = response.get("ResponseMetadata") or {}
        code = str(err.get("Code") or "")
        status = meta.get("HTTPStatusCode")
        return code, int(status) if isinstance(status, int) else None
    return "", None


class S3ArchiveClient:
    """Thin S3/MinIO client for paired voice `.md` + audio archival and retrieval."""

    def __init__(
        self,
        *,
        client: Any,
        bucket: str,
        prefix: str = "voice",
    ) -> None:
        clean_bucket = str(bucket or "").strip()
        if not clean_bucket:
            raise S3ArchiveError("S3 bucket name must not be empty")
        self._client = client
        self._bucket = clean_bucket
        self._prefix = str(prefix or "").strip().strip("/")

    @property
    def bucket(self) -> str:
        return self._bucket

    @property
    def prefix(self) -> str:
        return self._prefix

    @classmethod
    def from_settings(cls, settings: Settings) -> S3ArchiveClient:
        """Build a boto3-backed S3ArchiveClient from Settings (never logs credentials)."""
        missing: list[str] = []
        if not settings.s3_endpoint:
            missing.append("S3_ENDPOINT")
        if not settings.s3_bucket.strip():
            missing.append("S3_BUCKET")
        if not settings.s3_access_key.get_secret_value().strip():
            missing.append("S3_ACCESS_KEY")
        if not settings.s3_secret_key.get_secret_value().strip():
            missing.append("S3_SECRET_KEY")
        if missing:
            raise S3ArchiveError(
                f"S3 archive is not configured; missing required settings: {', '.join(missing)}"
            )

        import boto3
        from botocore.config import Config

        boto_config = Config(
            s3={"addressing_style": settings.s3_addressing_style},
            signature_version="s3v4",
            retries={"max_attempts": 3, "mode": "standard"},
        )
        client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            region_name=settings.s3_region or "us-east-1",
            aws_access_key_id=settings.s3_access_key.get_secret_value(),
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
            config=boto_config,
        )
        return cls(client=client, bucket=settings.s3_bucket.strip(), prefix=settings.s3_prefix)

    def check_bucket(self) -> bool:
        """Return True if the configured bucket exists and is accessible, False on 404.

        Raises S3ArchiveError on authentication, SSL, or network failures.
        """
        try:
            self._client.head_bucket(Bucket=self._bucket)
            return True
        except Exception as exc:
            code, status = _extract_error_code(exc)
            if status == 404 or code in {"404", "NoSuchBucket", "NotFound"}:
                return False
            raise S3ArchiveError(
                f"Failed to check S3 bucket '{self._bucket}' "
                f"(status={status}, code={code or type(exc).__name__}): {exc}"
            ) from exc

    def put_text(
        self,
        *,
        key_or_uri: str,
        text: str,
        content_type: str = "text/plain; charset=utf-8",
    ) -> str:
        """Upload UTF-8 text to an S3 key or URI and return its canonical `s3://` URI."""
        bucket, key = parse_s3_uri(key_or_uri, self._bucket)
        body = text.encode("utf-8")
        try:
            self._client.put_object(
                Bucket=bucket,
                Key=key,
                Body=body,
                ContentType=content_type,
            )
        except Exception as exc:
            code, status = _extract_error_code(exc)
            raise S3ArchiveError(
                f"Failed to upload text object 's3://{bucket}/{key}' "
                f"(status={status}, code={code or type(exc).__name__}): {exc}"
            ) from exc
        return f"s3://{bucket}/{key}"

    def upload_voice_pair(
        self,
        *,
        md_text: str,
        audio_path: Path | str,
        recorded_at: datetime | str,
        minute_token: str,
    ) -> VoiceArchiveResult:
        """Upload paired Markdown document and raw audio file for an Anker voice recording."""
        audio_file = Path(audio_path)
        if not audio_file.is_file():
            raise S3ArchiveError(f"Audio file not found: {audio_file}")

        audio_ext = _normalize_audio_ext(audio_file.suffix or ".ogg")
        md_key, audio_key = build_voice_object_keys(
            prefix=self._prefix,
            recorded_at=recorded_at,
            minute_token=minute_token,
            audio_ext=audio_ext,
        )

        md_bytes = md_text.encode("utf-8")
        audio_mime = _guess_audio_content_type(audio_ext)
        audio_size = audio_file.stat().st_size

        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=md_key,
                Body=md_bytes,
                ContentType="text/markdown; charset=utf-8",
            )
            with audio_file.open("rb") as fh:
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=audio_key,
                    Body=fh,
                    ContentType=audio_mime,
                )
        except Exception as exc:
            code, status = _extract_error_code(exc)
            raise S3ArchiveError(
                f"Failed to upload voice archive pair to bucket '{self._bucket}' "
                f"(status={status}, code={code or type(exc).__name__}): {exc}"
            ) from exc

        return VoiceArchiveResult(
            bucket=self._bucket,
            md_key=md_key,
            md_uri=f"s3://{self._bucket}/{md_key}",
            audio_key=audio_key,
            audio_uri=f"s3://{self._bucket}/{audio_key}",
            md_size_bytes=len(md_bytes),
            audio_size_bytes=audio_size,
        )

    def get_text(self, key_or_uri: str, *, encoding: str = "utf-8") -> str:
        """Fetch an S3 object as decoded text."""
        bucket, key = parse_s3_uri(key_or_uri, self._bucket)
        try:
            resp = self._client.get_object(Bucket=bucket, Key=key)
            body = resp["Body"]
            raw = body.read()
            if hasattr(body, "close"):
                body.close()
        except Exception as exc:
            code, status = _extract_error_code(exc)
            raise S3ArchiveError(
                f"Failed to read text object 's3://{bucket}/{key}' "
                f"(status={status}, code={code or type(exc).__name__}): {exc}"
            ) from exc
        if isinstance(raw, str):
            return raw
        return bytes(raw).decode(encoding)

    def download_file(self, key_or_uri: str, dest_path: Path | str) -> Path:
        """Download an S3 object to a local file path (creating parent directories)."""
        bucket, key = parse_s3_uri(key_or_uri, self._bucket)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            resp = self._client.get_object(Bucket=bucket, Key=key)
            body = resp["Body"]
            with dest.open("wb") as out:
                if hasattr(body, "iter_chunks"):
                    for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                        if chunk:
                            out.write(chunk)
                else:
                    data = body.read()
                    out.write(data.encode("utf-8") if isinstance(data, str) else bytes(data))
            if hasattr(body, "close"):
                body.close()
        except Exception as exc:
            code, status = _extract_error_code(exc)
            raise S3ArchiveError(
                f"Failed to download object 's3://{bucket}/{key}' to '{dest}' "
                f"(status={status}, code={code or type(exc).__name__}): {exc}"
            ) from exc
        return dest

    def delete_object(self, key_or_uri: str) -> None:
        """Delete an S3 object by key or `s3://` URI."""
        bucket, key = parse_s3_uri(key_or_uri, self._bucket)
        try:
            self._client.delete_object(Bucket=bucket, Key=key)
        except Exception as exc:
            code, status = _extract_error_code(exc)
            raise S3ArchiveError(
                f"Failed to delete object 's3://{bucket}/{key}' "
                f"(status={status}, code={code or type(exc).__name__}): {exc}"
            ) from exc
