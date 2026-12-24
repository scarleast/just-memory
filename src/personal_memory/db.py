"""SQLite governance store (WAL mode) for ingestion archive, memory links, and audit logs."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class IngestionRecord(BaseModel):
    """Durable archive row keyed uniquely by (owner, source_type, source_ref)."""

    id: str
    owner: str
    domain: str
    source_type: str
    source_ref: str
    content_hash: str
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    normalized_text: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: str = "active"
    recorded_at: str | None = None
    created_at: str
    updated_at: str


class MemoryLink(BaseModel):
    """Mapping from an archived ingestion record to a derived Hy-Memory ID."""

    id: str
    ingestion_record_id: str
    owner: str
    domain: str
    hy_memory_id: str
    content_preview: str = ""
    created_at: str


class AuditLogEntry(BaseModel):
    """Audit record for write, recall, correction, deletion, and replay operations."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = Field(default_factory=utc_now_iso)
    token_id: str
    action: str
    owner: str
    domains: list[str] = Field(default_factory=list)
    source_ref: str | None = None
    query_preview: str | None = None
    memory_ids: list[str] = Field(default_factory=list)
    status: str = "ok"
    latency_ms: float = 0.0


class GovernanceCounts(BaseModel):
    """Policy-scoped aggregate counts derived from active SQLite governance records."""

    active_records: int = 0
    linked_memories: int = 0
    by_domain: dict[str, int] = Field(default_factory=dict)
    by_source_type: dict[str, int] = Field(default_factory=dict)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ingestion_records (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    domain TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    recorded_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(owner, source_type, source_ref)
);

CREATE INDEX IF NOT EXISTS idx_ingestion_owner_status
    ON ingestion_records(owner, status);

CREATE INDEX IF NOT EXISTS idx_ingestion_owner_domain_status
    ON ingestion_records(owner, domain, status);

CREATE INDEX IF NOT EXISTS idx_ingestion_owner_source_type
    ON ingestion_records(owner, source_type, status);

CREATE INDEX IF NOT EXISTS idx_ingestion_raw_ref_url
    ON ingestion_records(json_extract(metadata_json, '$.raw_ref.url'));

CREATE INDEX IF NOT EXISTS idx_ingestion_raw_ref_token
    ON ingestion_records(json_extract(metadata_json, '$.raw_ref.doc_token'));

CREATE TABLE IF NOT EXISTS memory_links (
    id TEXT PRIMARY KEY,
    ingestion_record_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    domain TEXT NOT NULL,
    hy_memory_id TEXT NOT NULL,
    content_preview TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY(ingestion_record_id) REFERENCES ingestion_records(id) ON DELETE CASCADE,
    UNIQUE(owner, hy_memory_id)
);

CREATE INDEX IF NOT EXISTS idx_memory_links_ingestion
    ON memory_links(ingestion_record_id);

CREATE INDEX IF NOT EXISTS idx_memory_links_hy_id
    ON memory_links(hy_memory_id);

CREATE INDEX IF NOT EXISTS idx_memory_links_owner_domain
    ON memory_links(owner, domain);

CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    token_id TEXT NOT NULL,
    action TEXT NOT NULL,
    owner TEXT NOT NULL,
    domains_json TEXT NOT NULL DEFAULT '[]',
    source_ref TEXT,
    query_preview TEXT,
    memory_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    latency_ms REAL NOT NULL DEFAULT 0.0
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_owner_ts
    ON audit_logs(owner, timestamp);

CREATE INDEX IF NOT EXISTS idx_audit_logs_action_ts
    ON audit_logs(action, timestamp);
"""


class GovernanceStore:
    """Thread-safe SQLite WAL repository for governance metadata."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path_str = str(db_path)
        if self._db_path_str != ":memory:":
            Path(self._db_path_str).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path_str, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()
        self.init_schema()

    def _configure_connection(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            if self._db_path_str != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> GovernanceStore:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""

    # ------------------------------------------------------------------
    # Ingestion records
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_ingestion(row: sqlite3.Row) -> IngestionRecord:
        return IngestionRecord(
            id=row["id"],
            owner=row["owner"],
            domain=row["domain"],
            source_type=row["source_type"],
            source_ref=row["source_ref"],
            content_hash=row["content_hash"],
            raw_payload=json.loads(row["raw_payload_json"]),
            normalized_text=row["normalized_text"],
            metadata=json.loads(row["metadata_json"]),
            status=row["status"],
            recorded_at=row["recorded_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_ingestion_by_source(
        self,
        owner: str,
        source_type: str,
        source_ref: str,
    ) -> IngestionRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM ingestion_records
                WHERE owner = ? AND source_type = ? AND source_ref = ?
                """,
                (owner, source_type, source_ref),
            ).fetchone()
            return self._row_to_ingestion(row) if row else None

    def get_ingestion_by_id(self, record_id: str) -> IngestionRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ingestion_records WHERE id = ?",
                (record_id,),
            ).fetchone()
            return self._row_to_ingestion(row) if row else None

    def upsert_ingestion_record(
        self,
        *,
        owner: str,
        domain: str,
        source_type: str,
        source_ref: str,
        content_hash: str,
        raw_payload: dict[str, Any],
        normalized_text: str,
        metadata: dict[str, Any],
        recorded_at: str | None = None,
        status: str = "active",
    ) -> IngestionRecord:
        now = utc_now_iso()
        raw_payload_json = json.dumps(raw_payload, ensure_ascii=False, sort_keys=True)
        metadata_json = json.dumps(metadata, ensure_ascii=False, sort_keys=True)

        with self._lock:
            existing = self.get_ingestion_by_source(owner, source_type, source_ref)
            if existing is not None:
                self._conn.execute(
                    """
                    UPDATE ingestion_records
                    SET domain = ?,
                        content_hash = ?,
                        raw_payload_json = ?,
                        normalized_text = ?,
                        metadata_json = ?,
                        status = ?,
                        recorded_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        domain,
                        content_hash,
                        raw_payload_json,
                        normalized_text,
                        metadata_json,
                        status,
                        recorded_at,
                        now,
                        existing.id,
                    ),
                )
                self._conn.commit()
                updated = self.get_ingestion_by_id(existing.id)
                assert updated is not None
                return updated

            record_id = str(uuid.uuid4())
            self._conn.execute(
                """
                INSERT INTO ingestion_records (
                    id, owner, domain, source_type, source_ref, content_hash,
                    raw_payload_json, normalized_text, metadata_json, status,
                    recorded_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    owner,
                    domain,
                    source_type,
                    source_ref,
                    content_hash,
                    raw_payload_json,
                    normalized_text,
                    metadata_json,
                    status,
                    recorded_at,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            created = self.get_ingestion_by_id(record_id)
            assert created is not None
            return created

    def mark_ingestion_deleted(self, record_id: str) -> bool:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE ingestion_records
                SET status = 'deleted', updated_at = ?
                WHERE id = ?
                """,
                (now, record_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_ingestion_records(
        self,
        *,
        owner: str | None = None,
        domains: Sequence[str] | None = None,
        source_type: str | None = None,
        status: str | None = "active",
        limit: int = 100,
        offset: int = 0,
    ) -> list[IngestionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if owner is not None:
            clauses.append("owner = ?")
            params.append(owner)
        if domains:
            placeholders = ",".join("?" for _ in domains)
            clauses.append(f"domain IN ({placeholders})")
            params.extend(domains)
        if source_type is not None:
            clauses.append("source_type = ?")
            params.append(source_type)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT * FROM ingestion_records
            {where}
            ORDER BY COALESCE(recorded_at, created_at) ASC, created_at ASC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])

        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            return [self._row_to_ingestion(r) for r in rows]

    def find_ingestion_by_archive_uri(
        self,
        canonical_uri: str,
        canonical_key: str,
    ) -> list[IngestionRecord]:
        """Find active ingestion records referencing the given S3 URI or object key in raw_ref."""
        uri = str(canonical_uri or "").strip()
        key = str(canonical_key or "").strip().lstrip("/")
        if not uri and not key:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM ingestion_records
                WHERE status = 'active'
                  AND lower(coalesce(json_extract(metadata_json, '$.raw_ref.provider'), '')) = 's3'
                  AND (
                    json_extract(metadata_json, '$.raw_ref.url') = ?
                    OR json_extract(metadata_json, '$.raw_ref.doc_token') = ?
                  )
                ORDER BY updated_at DESC
                """,
                (uri, key),
            ).fetchall()
            return [self._row_to_ingestion(r) for r in rows]

    def list_active_domains(self, *, owner: str) -> list[str]:
        """Return distinct domains having active ingestion_records for an owner."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT DISTINCT domain FROM ingestion_records
                WHERE owner = ? AND status = 'active'
                ORDER BY domain ASC
                """,
                (owner,),
            ).fetchall()
            return [str(r["domain"]) for r in rows]

    def count_by_domain_and_source(
        self,
        *,
        owner: str,
        domains: Sequence[str],
    ) -> GovernanceCounts:
        """Compute active record and linked memory counts strictly within (owner, domains)."""
        allowed = [d.strip() for d in domains if d and d.strip()]
        if not allowed:
            return GovernanceCounts()

        placeholders = ",".join("?" for _ in allowed)
        params: list[Any] = [owner, *allowed]
        with self._lock:
            rec_row = self._conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM ingestion_records
                WHERE owner = ? AND status = 'active' AND domain IN ({placeholders})
                """,
                params,
            ).fetchone()
            active_records = int(rec_row["cnt"]) if rec_row else 0

            domain_rows = self._conn.execute(
                f"""
                SELECT l.domain AS domain, COUNT(*) AS cnt
                FROM memory_links l
                JOIN ingestion_records r ON l.ingestion_record_id = r.id
                WHERE l.owner = ? AND r.status = 'active' AND l.domain IN ({placeholders})
                GROUP BY l.domain
                ORDER BY l.domain ASC
                """,
                params,
            ).fetchall()
            by_domain = {str(r["domain"]): int(r["cnt"]) for r in domain_rows}

            source_rows = self._conn.execute(
                f"""
                SELECT r.source_type AS source_type, COUNT(*) AS cnt
                FROM memory_links l
                JOIN ingestion_records r ON l.ingestion_record_id = r.id
                WHERE l.owner = ? AND r.status = 'active' AND l.domain IN ({placeholders})
                GROUP BY r.source_type
                ORDER BY r.source_type ASC
                """,
                params,
            ).fetchall()
            by_source_type = {str(r["source_type"]): int(r["cnt"]) for r in source_rows}

        return GovernanceCounts(
            active_records=active_records,
            linked_memories=sum(by_domain.values()),
            by_domain=by_domain,
            by_source_type=by_source_type,
        )

    # ------------------------------------------------------------------
    # Memory links
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_link(row: sqlite3.Row) -> MemoryLink:
        return MemoryLink(
            id=row["id"],
            ingestion_record_id=row["ingestion_record_id"],
            owner=row["owner"],
            domain=row["domain"],
            hy_memory_id=row["hy_memory_id"],
            content_preview=row["content_preview"],
            created_at=row["created_at"],
        )

    def replace_memory_links(
        self,
        *,
        ingestion_record_id: str,
        owner: str,
        domain: str,
        memory_ids: Sequence[str],
        content_previews: dict[str, str] | None = None,
    ) -> list[MemoryLink]:
        now = utc_now_iso()
        previews = content_previews or {}
        deduped_ids: list[str] = []
        for mid in memory_ids:
            m = str(mid).strip()
            if m and m not in deduped_ids:
                deduped_ids.append(m)

        with self._lock:
            self._conn.execute(
                "DELETE FROM memory_links WHERE ingestion_record_id = ?",
                (ingestion_record_id,),
            )
            created: list[MemoryLink] = []
            for hy_id in deduped_ids:
                link_id = str(uuid.uuid4())
                preview = previews.get(hy_id, "")
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO memory_links (
                        id, ingestion_record_id, owner, domain, hy_memory_id, content_preview, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (link_id, ingestion_record_id, owner, domain, hy_id, preview, now),
                )
                created.append(
                    MemoryLink(
                        id=link_id,
                        ingestion_record_id=ingestion_record_id,
                        owner=owner,
                        domain=domain,
                        hy_memory_id=hy_id,
                        content_preview=preview,
                        created_at=now,
                    )
                )
            self._conn.commit()
            return created

    def get_links_for_ingestion(self, ingestion_record_id: str) -> list[MemoryLink]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_links WHERE ingestion_record_id = ? ORDER BY created_at ASC",
                (ingestion_record_id,),
            ).fetchall()
            return [self._row_to_link(r) for r in rows]

    def get_link_by_memory_id(self, hy_memory_id: str) -> MemoryLink | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_links WHERE hy_memory_id = ?",
                (hy_memory_id,),
            ).fetchone()
            return self._row_to_link(row) if row else None

    def get_links_by_memory_ids(self, hy_memory_ids: Sequence[str]) -> dict[str, MemoryLink]:
        ids = [str(mid) for mid in hy_memory_ids if str(mid).strip()]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_links WHERE hy_memory_id IN ({placeholders})",
                ids,
            ).fetchall()
            return {r["hy_memory_id"]: self._row_to_link(r) for r in rows}

    def delete_links_for_ingestion(self, ingestion_record_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT hy_memory_id FROM memory_links WHERE ingestion_record_id = ?",
                (ingestion_record_id,),
            ).fetchall()
            memory_ids = [r["hy_memory_id"] for r in rows]
            self._conn.execute(
                "DELETE FROM memory_links WHERE ingestion_record_id = ?",
                (ingestion_record_id,),
            )
            self._conn.commit()
            return memory_ids

    def delete_link_by_memory_id(self, hy_memory_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM memory_links WHERE hy_memory_id = ?",
                (hy_memory_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def update_link_preview(self, hy_memory_id: str, content_preview: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE memory_links SET content_preview = ? WHERE hy_memory_id = ?",
                (content_preview, hy_memory_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_memory_links(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
        source_type: str | None = None,
        source_ref: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[tuple[MemoryLink, IngestionRecord]]:
        clauses = ["l.owner = ?", "r.status = 'active'"]
        params: list[Any] = [owner]
        if domains:
            placeholders = ",".join("?" for _ in domains)
            clauses.append(f"l.domain IN ({placeholders})")
            params.extend(domains)
        if source_type is not None:
            clauses.append("r.source_type = ?")
            params.append(source_type)
        if source_ref is not None:
            clauses.append("r.source_ref = ?")
            params.append(source_ref)

        where = " AND ".join(clauses)
        query = f"""
            SELECT
                l.id AS l_id,
                l.ingestion_record_id AS l_ingestion_record_id,
                l.owner AS l_owner,
                l.domain AS l_domain,
                l.hy_memory_id AS l_hy_memory_id,
                l.content_preview AS l_content_preview,
                l.created_at AS l_created_at,
                r.id AS r_id,
                r.owner AS r_owner,
                r.domain AS r_domain,
                r.source_type AS r_source_type,
                r.source_ref AS r_source_ref,
                r.content_hash AS r_content_hash,
                r.raw_payload_json AS r_raw_payload_json,
                r.normalized_text AS r_normalized_text,
                r.metadata_json AS r_metadata_json,
                r.status AS r_status,
                r.recorded_at AS r_recorded_at,
                r.created_at AS r_created_at,
                r.updated_at AS r_updated_at
            FROM memory_links l
            JOIN ingestion_records r ON l.ingestion_record_id = r.id
            WHERE {where}
            ORDER BY COALESCE(r.recorded_at, l.created_at) DESC, l.created_at DESC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])

        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            results: list[tuple[MemoryLink, IngestionRecord]] = []
            for row in rows:
                link = MemoryLink(
                    id=row["l_id"],
                    ingestion_record_id=row["l_ingestion_record_id"],
                    owner=row["l_owner"],
                    domain=row["l_domain"],
                    hy_memory_id=row["l_hy_memory_id"],
                    content_preview=row["l_content_preview"],
                    created_at=row["l_created_at"],
                )
                record = IngestionRecord(
                    id=row["r_id"],
                    owner=row["r_owner"],
                    domain=row["r_domain"],
                    source_type=row["r_source_type"],
                    source_ref=row["r_source_ref"],
                    content_hash=row["r_content_hash"],
                    raw_payload=json.loads(row["r_raw_payload_json"]),
                    normalized_text=row["r_normalized_text"],
                    metadata=json.loads(row["r_metadata_json"]),
                    status=row["r_status"],
                    recorded_at=row["r_recorded_at"],
                    created_at=row["r_created_at"],
                    updated_at=row["r_updated_at"],
                )
                results.append((link, record))
            return results

    # ------------------------------------------------------------------
    # Audit logs
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_audit(row: sqlite3.Row) -> AuditLogEntry:
        return AuditLogEntry(
            id=row["id"],
            timestamp=row["timestamp"],
            token_id=row["token_id"],
            action=row["action"],
            owner=row["owner"],
            domains=json.loads(row["domains_json"]),
            source_ref=row["source_ref"],
            query_preview=row["query_preview"],
            memory_ids=json.loads(row["memory_ids_json"]),
            status=row["status"],
            latency_ms=float(row["latency_ms"]),
        )

    def write_audit_log(self, entry: AuditLogEntry) -> AuditLogEntry:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_logs (
                    id, timestamp, token_id, action, owner, domains_json,
                    source_ref, query_preview, memory_ids_json, status, latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.timestamp,
                    entry.token_id,
                    entry.action,
                    entry.owner,
                    json.dumps(entry.domains, ensure_ascii=False),
                    entry.source_ref,
                    entry.query_preview,
                    json.dumps(entry.memory_ids, ensure_ascii=False),
                    entry.status,
                    entry.latency_ms,
                ),
            )
            self._conn.commit()
            return entry

    def list_audit_logs(
        self,
        *,
        owner: str | None = None,
        action: str | None = None,
        limit: int = 100,
    ) -> list[AuditLogEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if owner is not None:
            clauses.append("owner = ?")
            params.append(owner)
        if action is not None:
            clauses.append("action = ?")
            params.append(action)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM audit_logs {where} ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            return [self._row_to_audit(r) for r in rows]
