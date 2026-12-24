"""Offline unit & integration tests for the operational Typer CLI."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from personal_memory import cli
from personal_memory.config import Settings
from personal_memory.db import GovernanceStore
from personal_memory.engine import EngineMemoryItem, FakeMemoryEngine
from personal_memory.memos_client import AsyncMemosClient
from personal_memory.s3_archive import S3ArchiveClient
from personal_memory.service import MemoryGateway

runner = CliRunner()


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "data",
        memos_base_url="https://memos.example.test",
        memos_api_token="memos-secret-token",
        memos_owner_id="user:scarleast",
    )
    settings.ensure_data_dirs()
    store = GovernanceStore(settings.sqlite_path)
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)

    def _fake_runtime(*, env_file: Path | None = None, data_dir: Path | None = None) -> cli.CLIRuntime:
        return cli.CLIRuntime(
            settings=settings,
            store=store,
            engine=engine,
            gateway=gateway,
            owns_resources=False,
        )

    monkeypatch.setattr(cli, "_build_cli_runtime", _fake_runtime)
    yield gateway, store, engine, settings
    store.close()


def _mock_memos_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/me":
            return httpx.Response(200, json={"user": {"name": "users/scarleast", "username": "scarleast"}})
        if request.url.path == "/api/memos":
            page_token = request.url.params.get("pageToken", "")
            if not page_token:
                return httpx.Response(
                    200,
                    json={
                        "memos": [
                            {
                                "name": "memos/m1",
                                "creator": "users/scarleast",
                                "content": "Decided to hike Fragrant Hills this Saturday.",
                                "state": "NORMAL",
                                "visibility": "PRIVATE",
                                "tags": ["hiking"],
                                "createTime": "2026-04-10T09:00:00Z",
                            },
                            {
                                "name": "memos/m-partner",
                                "creator": "users/partner",
                                "content": "Partner protected memo that must be skipped.",
                                "state": "NORMAL",
                                "visibility": "PROTECTED",
                            },
                        ],
                        "nextPageToken": "page-2",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "memos": [
                        {
                            "name": "memos/m2",
                            "creator": "users/scarleast",
                            "content": "Want to try Yunnan specialty coffee beans.",
                            "state": "NORMAL",
                            "visibility": "PROTECTED",
                            "tags": ["coffee"],
                            "createTime": "2026-04-11T10:00:00Z",
                        },
                        {
                            "name": "memos/m-archived",
                            "creator": "users/scarleast",
                            "content": "Old archived note.",
                            "state": "ARCHIVED",
                        },
                    ],
                    "nextPageToken": "",
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_cli_memos_backfill_and_idempotency(cli_env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli,
        "_build_memos_client",
        lambda base_url, token: AsyncMemosClient(base_url, token, transport=_mock_memos_transport()),
    )

    first = runner.invoke(cli.app, ["memos-backfill", "--owner", "user:scarleast"])
    assert first.exit_code == 0, first.output
    assert "authenticated_user=users/scarleast" in first.output
    assert "created=2 updated=0 unchanged=0 skipped=2" in first.output

    # Second run is idempotent
    second = runner.invoke(cli.app, ["memos-backfill", "--owner", "user:scarleast", "--json"])
    assert second.exit_code == 0, second.output
    data = json.loads(second.output)
    assert data == {
        "authenticated_user": "users/scarleast",
        "created": 0,
        "updated": 0,
        "unchanged": 2,
        "skipped": 2,
    }


def test_cli_list_search_update_delete_and_replay(cli_env, monkeypatch: pytest.MonkeyPatch) -> None:
    _, store, engine, _ = cli_env
    monkeypatch.setattr(
        cli,
        "_build_memos_client",
        lambda base_url, token: AsyncMemosClient(base_url, token, transport=_mock_memos_transport()),
    )

    # Seed two memos via backfill
    backfill = runner.invoke(cli.app, ["memos-backfill", "--owner", "user:scarleast"])
    assert backfill.exit_code == 0

    # List memories as JSON
    listed = runner.invoke(cli.app, ["list", "--owner", "user:scarleast", "--source-type", "memos", "--json"])
    assert listed.exit_code == 0, listed.output
    list_payload = json.loads(listed.output)
    assert list_payload["count"] == 2
    by_ref = {item["source_ref"]: item for item in list_payload["items"]}
    m1_id = by_ref["memos/m1"]["memory_id"]

    # Search memories via terminal output & JSON
    searched = runner.invoke(cli.app, ["search", "Yunnan coffee", "--owner", "user:scarleast", "--domain", "thought"])
    assert searched.exit_code == 0, searched.output
    assert "memos/m2" in searched.output

    # Update individual memory
    updated = runner.invoke(
        cli.app,
        ["update", m1_id, "--content", "Decided to jog at Olympic Forest Park instead.", "--owner", "user:scarleast"],
    )
    assert updated.exit_code == 0, updated.output
    assert "Olympic Forest Park" in updated.output

    # Delete individual memory via --memory-id
    del_one = runner.invoke(cli.app, ["delete", "--memory-id", m1_id, "--owner", "user:scarleast"])
    assert del_one.exit_code == 0, del_one.output
    assert "deleted=True" in del_one.output
    assert store.get_link_by_memory_id(m1_id) is None

    # Delete by source cascade
    del_src = runner.invoke(
        cli.app,
        ["delete", "--source-type", "memos", "--source-ref", "memos/m2", "--owner", "user:scarleast", "--json"],
    )
    assert del_src.exit_code == 0, del_src.output
    assert json.loads(del_src.output)["deleted"] is True

    # Simulate vector store wipe, then run replay --rebuild:
    # m1 is still active in ingestion_records, m2 was soft-deleted and must NOT be resurrected
    engine._items.clear()
    replayed = runner.invoke(cli.app, ["replay", "--rebuild", "--json"])
    assert replayed.exit_code == 0, replayed.output
    rep_data = json.loads(replayed.output)
    assert rep_data["processed"] == 1
    assert rep_data["succeeded"] == 1
    assert rep_data["failed"] == 0

    after_replay = runner.invoke(cli.app, ["list", "--owner", "user:scarleast", "--json"])
    assert after_replay.exit_code == 0
    items = json.loads(after_replay.output)["items"]
    assert len(items) == 1
    assert items[0]["source_ref"] == "memos/m1"


def test_cli_delete_argument_validation_errors(cli_env) -> None:
    # Neither memory_id nor source args
    none_given = runner.invoke(cli.app, ["delete"])
    assert none_given.exit_code == 2

    # Partial source args
    partial = runner.invoke(cli.app, ["delete", "--source-type", "memos"])
    assert partial.exit_code == 2

    # Both memory_id and source args
    both = runner.invoke(
        cli.app,
        ["delete", "mem_1", "--source-type", "memos", "--source-ref", "memos/m1"],
    )
    assert both.exit_code == 2

    # Deleting nonexistent memory_id exits 1
    missing = runner.invoke(cli.app, ["delete", "mem_does_not_exist"])
    assert missing.exit_code == 1


def test_cli_build_runtime_routes_hy_memory_logs_to_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEMORY_LOG_STREAM", raising=False)
    runtime = cli._build_cli_runtime(env_file=tmp_path / "nonexistent.env", data_dir=tmp_path / "data")
    try:
        assert os.environ.get("MEMORY_LOG_STREAM") == "stderr"
    finally:
        runtime.store.close()


class _FakeBotoError(Exception):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(f"{code} ({status})")
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class _FakeBotoBody:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)

    def read(self) -> bytes:
        return self._buf.read()

    def iter_chunks(self, chunk_size: int = 1024):
        while chunk := self._buf.read(chunk_size):
            yield chunk

    def close(self) -> None:
        self._buf.close()


class _FakeBotoS3Client:
    def __init__(self, *, bucket_exists: bool = True) -> None:
        self.bucket_exists = bucket_exists
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        if not self.bucket_exists:
            raise _FakeBotoError("NoSuchBucket", 404)
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def put_object(self, *, Bucket: str, Key: str, Body: Any, ContentType: str = "") -> dict[str, Any]:
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[(Bucket, Key)] = (data, ContentType)
        return {"ETag": '"fake"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        entry = self.objects.get((Bucket, Key))
        if entry is None:
            raise _FakeBotoError("NoSuchKey", 404)
        return {"Body": _FakeBotoBody(entry[0]), "ContentType": entry[1]}


def test_cli_s3_check_upload_voice_and_get(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_boto = _FakeBotoS3Client(bucket_exists=True)
    s3_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        s3_endpoint="https://s3.example.test",
        s3_bucket="personal-memory",
        s3_prefix="voice",
    )
    archive_client = S3ArchiveClient(client=fake_boto, bucket="personal-memory", prefix="voice")
    monkeypatch.setattr(cli, "_build_s3_client", lambda *, env_file=None: (s3_settings, archive_client))

    # 1. s3-check (--json and human)
    chk_json = runner.invoke(cli.app, ["s3-check", "--json"])
    assert chk_json.exit_code == 0, chk_json.output
    assert json.loads(chk_json.output) == {
        "ok": True,
        "bucket": "personal-memory",
        "endpoint": "https://s3.example.test",
        "prefix": "voice",
    }

    chk_human = runner.invoke(cli.app, ["s3-check"])
    assert chk_human.exit_code == 0, chk_human.output
    assert "ok=True bucket=personal-memory" in chk_human.output

    # 2. s3-upload-voice
    md_path = tmp_path / "archive.md"
    md_text = "# 近期个人待开展项目规划\n\n- 芃芃想要点阵闹钟\n- 沥泉科技资产梳理工具\n"
    md_path.write_text(md_text, encoding="utf-8")

    audio_path = tmp_path / "1760316540_demo.ogg"
    audio_bytes = b"OggS\x00\x02fake-opus-payload"
    audio_path.write_bytes(audio_bytes)

    up_res = runner.invoke(
        cli.app,
        [
            "s3-upload-voice",
            "--minute-token",
            "obcnldukz6bfwbf9d5x8ezor",
            "--recorded-at",
            "2026-10-13T08:49:00+08:00",
            "--md-file",
            str(md_path),
            "--audio-file",
            str(audio_path),
            "--json",
        ],
    )
    assert up_res.exit_code == 0, up_res.output
    up_data = json.loads(up_res.output)
    assert up_data["bucket"] == "personal-memory"
    assert up_data["md_key"] == "voice/2026/10/2026-10-13_084900_obcnldukz6bfwbf9d5x8ezor.md"
    assert up_data["md_uri"] == "s3://personal-memory/voice/2026/10/2026-10-13_084900_obcnldukz6bfwbf9d5x8ezor.md"
    assert up_data["audio_key"] == "voice/2026/10/2026-10-13_084900_obcnldukz6bfwbf9d5x8ezor.ogg"
    assert up_data["audio_uri"] == "s3://personal-memory/voice/2026/10/2026-10-13_084900_obcnldukz6bfwbf9d5x8ezor.ogg"
    assert up_data["md_size_bytes"] == len(md_text.encode("utf-8"))
    assert up_data["audio_size_bytes"] == len(audio_bytes)

    # 3. s3-get (stdout raw text & --json)
    get_text = runner.invoke(cli.app, ["s3-get", up_data["md_uri"]])
    assert get_text.exit_code == 0, get_text.output
    assert get_text.output == md_text

    get_json = runner.invoke(cli.app, ["s3-get", up_data["md_key"], "--json"])
    assert get_json.exit_code == 0, get_json.output
    assert json.loads(get_json.output) == {"key_or_uri": up_data["md_key"], "content": md_text}

    # 4. s3-get --output downloads binary audio object cleanly
    downloaded_audio = tmp_path / "downloaded" / "check.ogg"
    get_file = runner.invoke(cli.app, ["s3-get", up_data["audio_uri"], "-o", str(downloaded_audio), "--json"])
    assert get_file.exit_code == 0, get_file.output
    assert json.loads(get_file.output) == {"key_or_uri": up_data["audio_uri"], "output": str(downloaded_audio)}
    assert downloaded_audio.read_bytes() == audio_bytes


def test_cli_s3_error_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Unconfigured S3 exits non-zero with clear error
    for key in ("S3_ENDPOINT", "S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY"):
        monkeypatch.delenv(key, raising=False)
    unconfigured = runner.invoke(cli.app, ["s3-check", "--env-file", str(tmp_path / "missing.env")])
    assert unconfigured.exit_code == 1
    assert "not configured" in unconfigured.output

    # Missing bucket (404) exits non-zero
    fake_missing = _FakeBotoS3Client(bucket_exists=False)
    s3_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        s3_endpoint="https://s3.example.test",
        s3_bucket="missing-bucket",
        s3_prefix="voice",
    )
    archive_client = S3ArchiveClient(client=fake_missing, bucket="missing-bucket", prefix="voice")
    monkeypatch.setattr(cli, "_build_s3_client", lambda *, env_file=None: (s3_settings, archive_client))

    missing_bucket = runner.invoke(cli.app, ["s3-check"])
    assert missing_bucket.exit_code == 1
    assert "missing-bucket" in missing_bucket.output

    # Missing --md-file exits non-zero
    missing_md = runner.invoke(
        cli.app,
        [
            "s3-upload-voice",
            "--minute-token",
            "tok123",
            "--recorded-at",
            "2026-10-13T08:49:00+08:00",
            "--md-file",
            str(tmp_path / "nope.md"),
            "--audio-file",
            str(tmp_path / "nope.ogg"),
        ],
    )
    assert missing_md.exit_code == 1

    # Missing object key on s3-get exits non-zero
    missing_obj = runner.invoke(cli.app, ["s3-get", "s3://missing-bucket/voice/does-not-exist.md"])
    assert missing_obj.exit_code == 1


def test_cli_v1_1_cognition_observability_and_admin_commands(cli_env, tmp_path: Path) -> None:
    gateway, _, engine, _ = cli_env
    engine.set_profile(
        "user:scarleast",
        profile={"summary": "Personal builder"},
        basic_info=[{"memory_id": "l0_cli", "content": "Likes running"}],
    )

    # Seed one linked memory via gateway + one L6 schema node directly
    import asyncio

    from personal_memory.auth import TokenPolicy
    from personal_memory.service import IngestionInput

    pol = TokenPolicy.admin_local(owners=["user:scarleast"])
    res = asyncio.run(
        gateway.ingest(
            pol,
            IngestionInput(
                source_type="memos",
                source_ref="memos/cli-v11",
                text="Enjoy pour-over coffee and running.",
            ),
        )
    )
    mem_id = res.memory_ids[0]
    asyncio.run(gateway.update_memory(pol, memory_id=mem_id, content="Enjoy light-roast pour-over coffee."))
    engine.seed_item(
        EngineMemoryItem(
            memory_id="mem_cli_schema",
            content="Consistent morning coffee habit",
            owner="user:scarleast",
            domain="thought",
            layer="l6_schema",
            status="active",
            evolution=[{"event": "CREATE"}],
        )
    )

    # 1. Extended search flags
    adv_search = runner.invoke(
        cli.app,
        [
            "search",
            "coffee",
            "--owner",
            "user:scarleast",
            "--search-mode",
            "agentic",
            "--intention-limit",
            "2",
            "--created-after",
            "2020-01-01T00:00:00Z",
            "--layer",
            "l2_fact",
            "--no-rerank",
            "--json",
        ],
    )
    assert adv_search.exit_code == 0, adv_search.output
    assert len(json.loads(adv_search.output)["items"]) >= 1
    assert engine.last_search_kwargs["search_mode"] == "agentic"
    assert engine.last_search_kwargs["rerank"] is False

    # 2. Extended list flags (engine-layer path)
    adv_list = runner.invoke(
        cli.app,
        [
            "list",
            "--owner",
            "user:scarleast",
            "--layer",
            "l6_schema",
            "--status",
            "active",
            "--with-evolution",
            "--json",
        ],
    )
    assert adv_list.exit_code == 0, adv_list.output
    adv_list_data = json.loads(adv_list.output)
    assert adv_list_data["count"] == 1
    assert adv_list_data["items"][0]["layer"] == "l6_schema"

    # 3. profile, stats, history, recent-history
    prof = runner.invoke(cli.app, ["profile", "--owner", "user:scarleast", "--json"])
    assert prof.exit_code == 0, prof.output
    assert json.loads(prof.output)["profile"] == {"summary": "Personal builder"}

    st = runner.invoke(cli.app, ["stats", "--owner", "user:scarleast", "--json"])
    assert st.exit_code == 0, st.output
    assert json.loads(st.output)["active_records"] == 1

    hist = runner.invoke(cli.app, ["history", mem_id, "--json"])
    assert hist.exit_code == 0, hist.output
    assert [e["event"] for e in json.loads(hist.output)["entries"]] == ["ADD", "UPDATE"]

    assert runner.invoke(cli.app, ["history", "missing_mem_id"]).exit_code == 1

    rec = runner.invoke(cli.app, ["recent-history", "--owner", "user:scarleast", "--limit", "10", "--json"])
    assert rec.exit_code == 0, rec.output
    assert len(json.loads(rec.output)["entries"]) >= 2

    # 4. Preconditions fail cleanly with exit 1 in pro / graph disabled
    assert runner.invoke(cli.app, ["evolve", "--owner", "user:scarleast"]).exit_code == 1
    assert runner.invoke(cli.app, ["sweep", "--owner", "user:scarleast"]).exit_code == 1
    assert runner.invoke(cli.app, ["build-graph", "--owner", "user:scarleast"]).exit_code == 1

    # Enable ultra + graph -> evolve, sweep, build-graph succeed
    engine.mode = "ultra"
    engine.enable_graph = True
    ev = runner.invoke(
        cli.app,
        [
            "evolve",
            "--owner",
            "user:scarleast",
            "--domain",
            "thought",
            "--max-batches",
            "2",
            "--language",
            "zh-Hans",
            "--json",
        ],
    )
    assert ev.exit_code == 0, ev.output
    assert json.loads(ev.output)["success"] is True

    sw = runner.invoke(cli.app, ["sweep", "--owner", "user:scarleast", "--domain", "thought", "--json"])
    assert sw.exit_code == 0, sw.output
    assert json.loads(sw.output)["success"] is True

    bg = runner.invoke(cli.app, ["build-graph", "--owner", "user:scarleast", "--clear-first", "--json"])
    assert bg.exit_code == 0, bg.output
    assert json.loads(bg.output)["success"] is True

    # 5. CLI-only build-entity-store, export, and import round-trip (JSON & human output)
    bes = runner.invoke(
        cli.app,
        ["build-entity-store", "--owner", "user:scarleast", "--domain", "thought", "--rebuild", "--json"],
    )
    assert bes.exit_code == 0, bes.output
    bes_json = json.loads(bes.output)
    assert bes_json["domains"] == ["thought"]
    assert bes_json["results"][0]["memories_scanned"] >= 1

    bes_human = runner.invoke(
        cli.app,
        ["build-entity-store", "--owner", "user:scarleast", "--domain", "thought"],
    )
    assert bes_human.exit_code == 0, bes_human.output
    assert "memories_scanned=1" in bes_human.output
    assert "entities_indexed=1" in bes_human.output

    backup_file = tmp_path / "backup.json"
    exp = runner.invoke(cli.app, ["export", "--owner", "user:scarleast", "--output", str(backup_file), "--json"])
    assert exp.exit_code == 0, exp.output
    assert backup_file.is_file()
    exp_summary = json.loads(exp.output)
    assert exp_summary["count"] == 2

    # Clear engine and restore via import (--json and human output)
    engine._items.clear()
    imp = runner.invoke(cli.app, ["import", "--input", str(backup_file), "--owner", "user:scarleast", "--json"])
    assert imp.exit_code == 0, imp.output
    imp_summary = json.loads(imp.output)
    assert imp_summary["imported_count"] == 2
    assert "by_layer" in imp_summary
    assert "re_embedded" in imp_summary
    assert len(engine.items) == 2

    engine._items.clear()
    imp_human = runner.invoke(cli.app, ["import", "--input", str(backup_file), "--owner", "user:scarleast"])
    assert imp_human.exit_code == 0, imp_human.output
    assert "imported_count=2" in imp_human.output
    assert "re_embedded=0" in imp_human.output

    # Verify --help exposes all v1.1 commands
    help_res = runner.invoke(cli.app, ["--help"])
    assert help_res.exit_code == 0
    for cmd_name in (
        "profile",
        "evolve",
        "sweep",
        "stats",
        "history",
        "recent-history",
        "build-graph",
        "export",
        "import",
        "build-entity-store",
    ):
        assert cmd_name in help_res.output
