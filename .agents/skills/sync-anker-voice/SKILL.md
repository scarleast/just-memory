---
name: sync-anker-voice
description: >-
  Use this skill when the user asks to sync, import, archive, or analyze Anker 录音豆
  (Anker voice recorder) recordings from Feishu Minutes (飞书妙记) raw audio into
  MinIO/S3 paired archives (.md + .ogg) and the personal-memory MCP service
  (e.g. "同步安克录音豆", "同步最近录音", "把飞书妙记音频归档并写入个人记忆",
  "sync Anker voice recordings").
---

# Sync Anker Voice Recordings (Feishu Audio Relay -> MinIO/S3 Archive -> Personal Memory)

Incrementally discover Anker 录音豆 recordings using **Feishu Minutes (飞书妙记)**
strictly as a temporary raw-audio relay (zero reliance on paid Feishu transcription
DOCX exports), listen natively via `read_file` (`AudioOptions`), archive the
structured Markdown + original `.ogg` pair permanently in **MinIO/S3**, ingest
speaker-attributed cognitive memories into `personal-memory` via MCP (`jmemory:save`)
with S3 provenance pointers, and immediately delete temporary `/tmp` audio files.

## Prerequisites & CLI Resolution

1. **Resolve `lark-cli` safely** (guards against broken global/nvm symlinks):
   ```bash
   if command -v lark-cli >/dev/null 2>&1 && lark-cli --version >/dev/null 2>&1; then
     LARK_CLI=(lark-cli)
   else
     LARK_CLI=(npx --yes @larksuite/cli)
   fi
   ```
   - Always pass `--as user` and `--format json`.
   - Required user scopes: `minutes:minutes.search:read`, `minutes:minutes:readonly`, `minutes:minutes.media:export`.
   - If auth or scope errors occur, check `"${LARK_CLI[@]}" auth status` and follow `lark-shared` to re-authenticate before retrying.
2. **Resolve `personal-memory` CLI** (for S3 archive operations):
   - From `/home/weipeiru/projects/personal-memory`, use `uv run personal-memory ...` or `.venv/bin/personal-memory ...`.
   - Optional preflight check before syncing: `uv run personal-memory s3-check --json`.
3. **Confirm `personal-memory` MCP tools are available** (`jmemory:list`, `jmemory:save`, `jmemory:search`, `jmemory:update`, `jmemory:delete`, `jmemory:delete_by_source`, `jmemory:get_archive`, plus v1.1 `jmemory:profile`, `jmemory:evolve`, `jmemory:stats`, `jmemory:history`, `jmemory:recent_history`).
4. **Never print secrets** (Bearer tokens, `.env` values, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, or Feishu credentials).

## Workflow

### Step 1 — Resolve Current User `open_id` & Discover Recent Minutes

Dynamically resolve the authenticated user's `open_id` (never hardcode it):

```bash
USER_OPEN_ID="$("${LARK_CLI[@]}" auth status | python3 -c 'import json,sys; print(json.load(sys.stdin)["identities"]["user"]["openId"])')"
```

List recent Feishu Minutes owned by this user:

```bash
"${LARK_CLI[@]}" minutes +search \
  --as user \
  --owner-ids "${USER_OPEN_ID}" \
  --page-size 20 \
  --format json
```

For any target `minute_token` (or to verify exact title, URL, `create_time`, and `duration`), inspect metadata:

```bash
"${LARK_CLI[@]}" minutes minutes get \
  --as user \
  --params '{"minute_token":"<minute_token>"}' \
  --format json
```

Each recording's canonical idempotency key (`source_ref`) is:
`lark:minute:<minute_token>`

### Step 2 — Skip Already-Synced Recordings

Call MCP `jmemory:list`:
```json
{
  "source_type": "anker_voice",
  "limit": 200,
  "offset": 0
}
```
- Paginate with `offset` if `count == 200`.
- Collect all existing `items[].source_ref` values.
- Skip any Minute whose `lark:minute:<minute_token>` is already present, **unless** the user explicitly asks to force re-sync/re-analyze it.
- When many unsynced recordings exist and the user did not specify a count, confirm the candidate list or process the requested recent N items first.

### Step 3 — Download Raw Audio to `/tmp`

`lark-cli minutes +download` requires `--output-dir` to be a **relative path under CWD**. Always `cd /tmp` first so temporary audio lands cleanly in `/tmp/anker-sync-<minute_token>/`:

```bash
cd /tmp && "${LARK_CLI[@]}" minutes +download \
  --as user \
  --minute-tokens "<minute_token>" \
  --output-dir "./anker-sync-<minute_token>" \
  --overwrite \
  --format json
```

- Parse `data.saved_path` and `data.size_bytes` from stdout JSON.
- **Handle `2091003` gracefully**: If Feishu returns error `2091003` (Minute still processing), report that this recording is not ready for media export yet and skip it for retry later.
- Respect Feishu's 5 req/s rate limit when syncing multiple recordings sequentially.

### Step 4 — Inspect Duration, Timestamp & Listen Natively via `read_file`

1. **Inspect audio metadata via `ffprobe`**:
   ```bash
   ffprobe -v error \
     -show_entries format=format_name,duration,size,bit_rate \
     -show_entries stream=codec_type,codec_name,sample_rate,channels \
     -of json "<saved_path>"
   ```
2. **Extract exact `recorded_at` (ISO-8601 with timezone)**:
   - Anker 录音豆 uploads files named `<unix_sec>_<UUID>.ogg` (e.g. `1791852594_48B7AA20-....ogg`). If the basename starts with a 10-digit Unix timestamp, convert it to local ISO-8601 (e.g. `2026-10-13T08:49:54+08:00`) — this is the exact hardware recording start time.
   - Otherwise, fall back to `minute.create_time` (milliseconds) from `minutes minutes get`.
3. **Check native format compatibility**:
   - Anker recordings arrive as **Ogg Opus (`.ogg`)**, which `read_file` (`AudioOptions`) supports **natively** (along with `mp3`, `wav`, `m4a`, `aac`, `opus`, `flac`) with **zero transcoding**.
   - Only if a file uses an unsupported container (e.g. `.mp4`/`.webm` video container), extract audio first:
     ```bash
     ffmpeg -y -i "<saved_path>" -vn -c:a libopus -b:a 64k "/tmp/anker-sync-<minute_token>/audio.ogg"
     ```
4. **Listen natively with `read_file` (`AudioOptions`)**:
   - Hard tool limit: up to **30 minutes (`1800000 ms`) per window** and up to `100 MB` file size.
   - For recordings `<= 15 min`, read the entire audio in one call:
     `read_file(Path="<saved_path>", AudioOptions={"StartTime": 0, "EndTime": <duration_ms_ceil>})`
   - For recordings `> 15 min`, prefer sequential **`10–15 min` (`600000–900000 ms`) windows** (never exceeding `1800000 ms`) for higher fidelity when authoring the Markdown archive document, then synthesize one unified archive and payload.

### Step 5 — Apply Glossary & Produce Paired Artifacts (`archive.md` + `AnkerVoicePayload`)

Listening directly to voice gives accurate tone, proper nouns, and speaker separation. **Always apply the Personal Proper-Noun Glossary below** when transcribing/analyzing audio:

#### Personal Proper-Noun Glossary (个人专有名词词表)

Apply these exact canonical spellings whenever these names or organizations appear in audio:
- **`芃芃`** — 人名/朋友（避免误听写为「朋朋」「鹏鹏」）
- **`沥泉科技`** — 公司名（避免误听写为「立全科技」「利泉科技」「利泉/立全科技」）

Produce **two** paired artifacts from your listening notes:

#### Artifact A — Permanent Markdown Archive (`/tmp/anker-sync-<minute_token>/archive.md`)

Write a clean, human-readable Markdown document saved to `/tmp/anker-sync-<minute_token>/archive.md` containing:
- **Header metadata**: `title`, `recorded_at`, `recording_kind`, `duration_sec`, `minute_token`, `tags`
- **摘要 (Executive Summary)**: 1–3 crisp sentences
- **分段内容 (Speaker-Separated Timestamped Sections)**: chronological sections with `[MM:SS]` timestamps and explicit speaker labels (`[本人]` vs `[他人/<姓名>]`)
- **结论与待办 (Decisions & Todos)**: bulleted action items and decisions
- **关键原话 (Key Quotes)**: notable verbatim quotes

#### Artifact B — Validated `AnkerVoicePayload` JSON

Build a JSON object conforming strictly to `personal_memory.voice.AnkerVoicePayload`:
- **Required fields**:
  - `source_ref`: `"lark:minute:<minute_token>"`
  - `recorded_at`: ISO-8601 datetime with timezone (from filename Unix timestamp or Minute `create_time`)
  - `recording_kind`:
    - `"solo_memo"` — single speaker speaking aloud (monologue/brainstorming/reflection); leave `participants` and `other_points` empty.
    - `"dialogue"` — 2 distinct voices conversing.
    - `"meeting"` — 3+ voices or structured team discussion.
  - `title`: concise, accurate title.
  - `summary`: 1–3 clear sentences capturing the core substance.
- **Optional fields**:
  - `participants`: speaker list for `dialogue`/`meeting` (e.g. `["我", "同事A"]`); omit or `[]` for `solo_memo`.
  - `my_points`: **ONLY** the owner's own viewpoints, plans, feelings, judgments, and decisions.
  - `other_points`: **ONLY** other speakers' statements/opinions, explicitly prefixed with speaker label (e.g. `"同事A: ..."`). **Never** attribute another voice's opinions to `my_points`.
  - `decisions_and_todos`: concrete decisions and follow-up actions.
  - `key_quotes`: short, high-signal verbatim quotes heard in the audio.
  - `tags`: 2–6 concise topic tags (no leading `#`).
  - `raw_ref`: populated in Step 6/7 from the S3 upload result (`provider: "s3"`).

### Step 6 — Upload Paired `.md` + `.ogg` Archive to MinIO/S3

Upload `/tmp/anker-sync-<minute_token>/archive.md` and the downloaded `.ogg` file via the `personal-memory` CLI:

```bash
cd /home/weipeiru/projects/personal-memory && \
uv run personal-memory s3-upload-voice \
  --minute-token "<minute_token>" \
  --recorded-at "<recorded_at_iso>" \
  --md-file "/tmp/anker-sync-<minute_token>/archive.md" \
  --audio-file "<saved_ogg_path>" \
  --json
```
*(Or invoke `.venv/bin/personal-memory s3-upload-voice ...` directly.)*

Parse the returned `VoiceArchiveResult` JSON:
- `bucket` (e.g. `"personal-memory"`)
- `md_key` (e.g. `"voice/2026/10/2026-10-13_084954_<minute_token>.md"`)
- `md_uri` (e.g. `"s3://personal-memory/voice/2026/10/2026-10-13_084954_<minute_token>.md"`)
- `audio_key` (e.g. `"voice/2026/10/2026-10-13_084954_<minute_token>.ogg"`)
- `audio_uri` (e.g. `"s3://personal-memory/voice/2026/10/2026-10-13_084954_<minute_token>.ogg"`)

### Step 7 — Ingest via MCP & Immediately Clean Up `/tmp`

1. Call MCP `jmemory:save` with S3 `.md` in `voice_payload.raw_ref` and S3 `.ogg` + Minute info in `metadata`:
   ```json
   {
     "source_type": "anker_voice",
     "source_ref": "lark:minute:<minute_token>",
     "domain": "voice",
     "voice_payload": {
       "source_ref": "lark:minute:<minute_token>",
       "recorded_at": "<recorded_at_iso>",
       "recording_kind": "solo_memo",
       "title": "<title>",
       "summary": "<summary>",
       "my_points": ["..."],
       "decisions_and_todos": ["..."],
       "key_quotes": ["..."],
       "tags": ["..."],
       "raw_ref": {
         "provider": "s3",
         "doc_token": "<md_key>",
         "url": "<md_uri>"
       }
     },
     "metadata": {
       "audio_s3_key": "<audio_key>",
       "audio_s3_uri": "<audio_uri>",
       "s3_bucket": "<bucket>",
       "minute_token": "<minute_token>",
       "minute_url": "<minute_url>",
       "audio_format": "ogg/opus",
       "duration_sec": 698.54
     }
   }
   ```
2. Verify `status` is `"created"`, `"updated"`, or `"unchanged"`, `domain == "voice"`, and `memory_ids` is non-empty.
3. **Always delete the temporary working directory immediately** (even if upload/save fails, clean up before finishing):
   ```bash
   rm -rf "/tmp/anker-sync-<minute_token>"
   ```

### Step 8 — Concise Report

Present a compact summary table (without leaking secrets or dumping full verbatim transcripts):

| Title | Kind | Recorded At | Duration | Status | Memory IDs | S3 MD | S3 Audio |
|---|---|---|---|---|---|---|---|
| ... | `solo_memo` | `2026-10-13T08:49:54+08:00` | `11m38s` | `created` | `6` memories | `s3://.../....md` | `s3://.../....ogg` |

If any extracted memory needs adjustment, correct it with `jmemory:update(memory_id, content)` or remove it via `jmemory:delete(memory_id)` / `jmemory:delete_by_source(source_type="anker_voice", source_ref="lark:minute:<token>")`.

## Provenance Retrieval (回查归档)

Whenever a recalled voice memory needs verification against full context or original audio:

1. **Read the permanent Markdown archive cross-host via MCP (preferred for remote AGY)** — uses `raw_ref.url` (or `raw_ref.doc_token`) returned by `jmemory:search` / `jmemory:list` over HTTPS with server-side ownership verification and **no local CLI or S3 credentials required**:
   ```json
   {
     "uri": "<raw_ref.url>"
   }
   ```
   Call MCP tool `jmemory:get_archive(uri="<raw_ref.url>")` (or REST `GET /v1/archives/text?uri=<raw_ref.url>`).
2. **Local CLI alternative for Markdown** (when operating directly on the host with `.env` S3 credentials):
   ```bash
   cd /home/weipeiru/projects/personal-memory && \
   uv run personal-memory s3-get "<raw_ref.url>"
   ```
3. **Download the original `.ogg` audio via local CLI** (using `metadata.audio_s3_uri` or `metadata.audio_s3_key`) to listen to exact wording/tone via `read_file` (`AudioOptions`):
   ```bash
   cd /home/weipeiru/projects/personal-memory && \
   uv run personal-memory s3-get "<metadata.audio_s3_uri>" --output /tmp/check.ogg
   ```
   Remember to remove `/tmp/check.ogg` after listening: `rm -f /tmp/check.ogg`.
