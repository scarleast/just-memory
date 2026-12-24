"""Unit tests for db.py (SQLite WAL governance store)."""

from __future__ import annotations

from pathlib import Path

from personal_memory.db import AuditLogEntry, GovernanceStore


def test_sqlite_wal_mode_and_upsert_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    with GovernanceStore(db_path) as store:
        assert store.journal_mode() == "wal"

        rec1 = store.upsert_ingestion_record(
            owner="user:a",
            domain="thought",
            source_type="memos",
            source_ref="memos/123",
            content_hash="hash-v1",
            raw_payload={"content": "hello"},
            normalized_text="hello",
            metadata={"tags": ["t1"]},
            recorded_at="2026-01-01T10:00:00+00:00",
        )
        assert rec1.status == "active"

        # Same (owner, source_type, source_ref) updates in place preserving record id
        rec2 = store.upsert_ingestion_record(
            owner="user:a",
            domain="work",
            source_type="memos",
            source_ref="memos/123",
            content_hash="hash-v2",
            raw_payload={"content": "hello v2"},
            normalized_text="hello v2",
            metadata={"tags": ["t1", "t2"]},
            recorded_at="2026-01-01T10:00:00+00:00",
        )
        assert rec2.id == rec1.id
        assert rec2.domain == "work"
        assert rec2.content_hash == "hash-v2"

        # Different owner with same source_ref creates distinct row
        rec_b = store.upsert_ingestion_record(
            owner="user:b",
            domain="thought",
            source_type="memos",
            source_ref="memos/123",
            content_hash="hash-b",
            raw_payload={"content": "other"},
            normalized_text="other",
            metadata={},
        )
        assert rec_b.id != rec1.id
        assert store.get_ingestion_by_source("user:a", "memos", "memos/123") is not None
        assert store.get_ingestion_by_source("user:b", "memos", "memos/123") is not None


def test_memory_links_cascade_and_audit_logs(tmp_path: Path) -> None:
    with GovernanceStore(tmp_path / "app.db") as store:
        rec = store.upsert_ingestion_record(
            owner="user:a",
            domain="voice",
            source_type="anker_voice",
            source_ref="lark:doc_1",
            content_hash="h1",
            raw_payload={"title": "Sync"},
            normalized_text="Normalized voice text",
            metadata={"raw_ref": {"provider": "lark", "doc_token": "doc_1"}},
            recorded_at="2026-02-01T08:00:00+00:00",
        )

        links = store.replace_memory_links(
            ingestion_record_id=rec.id,
            owner="user:a",
            domain="voice",
            memory_ids=["hy-1", "hy-2"],
            content_previews={"hy-1": "Fact one", "hy-2": "Fact two"},
        )
        assert [lnk.hy_memory_id for lnk in links] == ["hy-1", "hy-2"]
        assert store.get_link_by_memory_id("hy-1") is not None
        assert set(store.get_links_by_memory_ids(["hy-1", "hy-2", "missing"]).keys()) == {"hy-1", "hy-2"}

        listed = store.list_memory_links(owner="user:a", domains=["voice"], source_type="anker_voice")
        assert len(listed) == 2
        assert listed[0][1].source_ref == "lark:doc_1"

        # Replace with new IDs clears old links
        store.replace_memory_links(
            ingestion_record_id=rec.id,
            owner="user:a",
            domain="voice",
            memory_ids=["hy-3"],
            content_previews={"hy-3": "Updated fact"},
        )
        assert store.get_link_by_memory_id("hy-1") is None
        assert store.get_link_by_memory_id("hy-3") is not None

        removed_ids = store.delete_links_for_ingestion(rec.id)
        assert removed_ids == ["hy-3"]
        assert store.mark_ingestion_deleted(rec.id) is True
        assert store.list_ingestion_records(owner="user:a", status="active") == []

        # Audit log persistence
        entry = store.write_audit_log(
            AuditLogEntry(
                token_id="agy-a",
                action="search",
                owner="user:a",
                domains=["thought", "voice"],
                query_preview="coffee preference",
                memory_ids=["hy-3"],
                status="ok",
                latency_ms=12.5,
            )
        )
        logs = store.list_audit_logs(owner="user:a", action="search")
        assert len(logs) == 1
        assert logs[0].id == entry.id
        assert logs[0].memory_ids == ["hy-3"]
        assert logs[0].domains == ["thought", "voice"]


def test_archive_uri_lookup_and_domain_source_counts(tmp_path: Path) -> None:
    with GovernanceStore(tmp_path / "app.db") as store:
        voice_uri = "s3://personal-memory/voice/2026/10/sample.md"
        voice_key = "voice/2026/10/sample.md"
        rec_voice = store.upsert_ingestion_record(
            owner="user:a",
            domain="voice",
            source_type="anker_voice",
            source_ref="lark:minute:m1",
            content_hash="hv1",
            raw_payload={"title": "Voice 1"},
            normalized_text="Voice text",
            metadata={"raw_ref": {"provider": "s3", "doc_token": voice_key, "url": voice_uri}},
        )
        store.replace_memory_links(
            ingestion_record_id=rec_voice.id,
            owner="user:a",
            domain="voice",
            memory_ids=["m-v1", "m-v2"],
        )

        rec_thought = store.upsert_ingestion_record(
            owner="user:a",
            domain="thought",
            source_type="memos",
            source_ref="memos/1",
            content_hash="ht1",
            raw_payload={"text": "Memo 1"},
            normalized_text="Memo 1",
            metadata={},
        )
        store.replace_memory_links(
            ingestion_record_id=rec_thought.id,
            owner="user:a",
            domain="thought",
            memory_ids=["m-t1"],
        )

        rec_secret = store.upsert_ingestion_record(
            owner="user:a",
            domain="finance",
            source_type="manual",
            source_ref="fin/1",
            content_hash="hf1",
            raw_payload={"text": "Secret"},
            normalized_text="Secret",
            metadata={},
        )
        store.replace_memory_links(
            ingestion_record_id=rec_secret.id,
            owner="user:a",
            domain="finance",
            memory_ids=["m-f1"],
        )

        # Lookup by full URI and by bare key matches active record
        by_uri = store.find_ingestion_by_archive_uri(voice_uri, "other")
        assert [r.id for r in by_uri] == [rec_voice.id]
        by_key = store.find_ingestion_by_archive_uri("s3://other/x", voice_key)
        assert [r.id for r in by_key] == [rec_voice.id]

        # Domain-scoped counts exclude unauthorized 'finance' domain
        counts = store.count_by_domain_and_source(owner="user:a", domains=["thought", "voice"])
        assert counts.active_records == 2
        assert counts.linked_memories == 3
        assert counts.by_domain == {"thought": 1, "voice": 2}
        assert counts.by_source_type == {"anker_voice": 2, "memos": 1}

        # Deleted record is no longer returned by archive URI lookup
        store.mark_ingestion_deleted(rec_voice.id)
        assert store.find_ingestion_by_archive_uri(voice_uri, voice_key) == []

