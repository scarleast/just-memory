# archive-retrieval Specification

## Purpose

Enables remote AI clients and applications to retrieve archived S3/MinIO text provenance documents over authenticated REST and MCP endpoints without distributing S3 credentials, strictly enforcing tenant ownership verification against the governance archive.

## Requirements

### Requirement: Ownership-verified cross-host S3 text archive retrieval
The system SHALL expose text archive retrieval via REST (`GET /v1/archives/text?uri=<s3_uri_or_key>`) and MCP (`memory_get_archive`), resolving the target object from the server's configured S3/MinIO archive. Before fetching from S3, the system SHALL verify that the canonicalized S3 URI or object key is referenced in an active ingestion archive record whose `owner` and `domain` are permitted by the caller's token `owners` and `read_domains`, and SHALL record an audit log entry.

#### Scenario: Authorized caller fetches owned Markdown archive by S3 URI or key
- **WHEN** a caller authorized for `(owner="user:scarleast", read_domains=["voice"])` calls `GET /v1/archives/text?uri=s3://personal-memory/voice/2026/10/sample.md` or MCP `memory_get_archive` for a URI linked to an active `user:scarleast` `voice` ingestion record
- **THEN** the system fetches the UTF-8 Markdown content from S3/MinIO, writes an audit log entry, and returns the document text with its resolved `uri`, `key`, `owner`, `domain`, and `source_ref`

#### Scenario: Arbitrary or unlinked S3 bucket key rejected
- **WHEN** an authenticated caller requests `GET /v1/archives/text?uri=s3://personal-memory/secrets/other.txt` or a key not linked to any active authorized ingestion record
- **THEN** the system rejects the request with HTTP 403 Forbidden (or HTTP 404 Not Found) without reading the object from S3/MinIO

#### Scenario: Cross-owner or unauthorized-domain archive URI rejected
- **WHEN** a caller authorized only for `owner = "user:a"` requests an S3 URI owned by `owner = "user:b"` or belonging to a domain outside the caller's `read_domains`
- **THEN** the system rejects the request with HTTP 403 Forbidden without contacting S3/MinIO

#### Scenario: Archive retrieval when S3 is not configured
- **WHEN** an authorized caller requests `GET /v1/archives/text` or MCP `memory_get_archive` on a deployment without S3/MinIO credentials configured
- **THEN** the system responds with HTTP 503 Service Unavailable (or a structured MCP error) explaining that S3 archive storage is not configured
