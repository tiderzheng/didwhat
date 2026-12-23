# DidWhat reference

[Home](../README.md) · [中文操作手册](USER_GUIDE.zh-CN.md)

## Sources

DidWhat discovers default directories, environment-selected homes and configured extra instances. Adapted harnesses are enabled by default when present; a declarative catalog also reports tools detected on disk but not yet adapted.

| Assistant | Source key(s) | Default location | Indexed data |
| --- | --- | --- | --- |
| Codex | `codex:default`, `codex:env`, `codex:<instance>` | `~/.codex/`, `CODEX_HOME`, Cockpit instance registry, `[[sources.extra_codex_homes]]` | `state_5.sqlite`, `state_4.sqlite` or `state.sqlite`; session and archived JSONL/zstd logs |
| Claude Code | `claude` | `~/.claude/projects/`, `CLAUDE_CONFIG_DIR` | Project JSONL sessions |
| OpenCode | `opencode` | `~/.local/share/opencode/opencode.db` (or `XDG_DATA_HOME`) | SQLite messages, parts and tool events |
| zCode | `zcode` | `~/.zcode/cli/db/db.sqlite` | SQLite messages and tool usage |
| DSH | `dsh` | `~/.dsh/` | v4 session logs and project cache |
| Pi | `pi` | `~/.pi/agent/sessions/`, `PI_CODING_AGENT_DIR` | JSONL sessions |
| Antigravity CLI | `agy` | `~/.gemini/antigravity-cli/` | Conversation databases under `conversations/` and brain metadata |
| Antigravity App | `agy:app` | `~/.gemini/antigravity/` | Conversation databases under `conversations/` and brain metadata |
| Orca | `orca` | OS application-data directory | Agent sessions, orchestration records and native-session links |

Use `didwhat sources --json` for the actual discovered paths and sync status. The Web Settings page shows the same inventory. Antigravity CLI (`agy`) and Antigravity App (`agy:app`) share the `agy` adapter and tool name; both require a `conversations/` directory. A directory containing only `brain/` artifacts is reported as `unsupported` with the reason `Brain artifacts without conversation databases provide no session evidence`.

### Enabling and disabling sources

Adapted sources can be toggled from the CLI, REST API or MCP, and the choice is persisted in `config.toml` under `[sources].disabled`:

```bash
didwhat sources
didwhat sources --json
didwhat sources disable <key>
didwhat sources enable <key>
```

`<key>` accepts a canonical source key or an adapted tool name (case-insensitively). Disabling a tool (for example `didwhat sources disable codex`) disables all of its instances; disabling an instance (for example `codex:default` or `agy:app`) disables only that instance. An instance cannot be enabled while its parent tool is disabled (`codex:default` requires `codex`; `agy:app` requires `agy`). Disabling a source affects later syncs and does not delete already indexed evidence; re-enabling resumes incremental sync. Unadapted catalog entries cannot be toggled (`not adapted`), and unknown keys fail with `Unknown source`; CLI errors exit with status 2.

Toggling rewrites `[sources].disabled` as a sorted lowercase list (using the canonical target key or tool), normalizing any mixed-case entries already present in `config.toml` while preserving the other configuration sections and keys. Requested keys/tool names are matched case-insensitively.

- REST: `PATCH /api/sources/{key}` with JSON body `{"enabled": true}` or `{"enabled": false}`; returns `{"ok": true, "source": {...}}`. Unadapted or unknown keys return HTTP 400.
- MCP: `set_source_enabled` with `source_key` (string) and `enabled` (boolean); returns the same `{"ok": true, "source": {...}}` shape and reports invalid keys as tool errors.

### Detected-but-unadapted catalog

Fifteen additional tools are probed read-only and emitted only when a default path or a `[sources.overrides]` path exists on disk. They carry `adapted=false`, `enabled=false`, `status_hint="detected_unadapted"` and `last_status="detected_unadapted"`, with `detected_reason` such as `Found <label> directory` (or the configured override path). `didwhat sources` prints them as `UNADAPTED` with the reason; sync marks them `unadapted` without creating an adapter or failing.

| Key | Default probe path(s) |
| --- | --- |
| `kimi` | `~/.kimi` |
| `cursor` | `~/.cursor` |
| `windsurf` | `~/.codeium/windsurf`, `<roaming>/Windsurf` |
| `cline` | `<roaming>/Code/User/globalStorage/saoudrizwan.claude-dev`, `<roaming>/Code - Insiders/User/globalStorage/saoudrizwan.claude-dev`, `<roaming>/VSCodium/User/globalStorage/saoudrizwan.claude-dev`, `<roaming>/vscode/globalStorage/saoudrizwan.claude-dev`, `~/.cline` |
| `roo` | `<roaming>/Code/User/globalStorage/rooveterinaryinc.roo-cline`, `<roaming>/Code - Insiders/User/globalStorage/rooveterinaryinc.roo-cline`, `<roaming>/VSCodium/User/globalStorage/rooveterinaryinc.roo-cline`, `<roaming>/vscode/globalStorage/rooveterinaryinc.roo-cline`, `~/.roo` |
| `gemini-cli` | `~/.gemini/tmp`, `~/.gemini/chats` |
| `aider` | `~/.aider`, `~/.aider.conf.yml` |
| `zed` | `<local>/Zed`, `<roaming>/Zed` |
| `kiro` | `~/.kiro` |
| `codebuddy` | `~/.codebuddy` |
| `qoder` | `~/.qoder` |
| `trae` | `~/.trae`, `<roaming>/Trae`, `<roaming>/Trae CN` |
| `workbuddy` | `~/.workbuddy` |
| `grok-cli` | `~/.grok` |
| `copilot-cli` | `~/.copilot` |

`<roaming>` and `<local>` mean the platform roaming and local application-data directories respectively. A `[sources.overrides]` entry for a catalog key replaces its default probe list with the configured path.

Source filters match tool and instance names exactly (case-insensitively): `codex` selects all Codex instances; `codex:default` selects only the default instance; `codex:work` does not match `work2`. The shared service restricts provenance before choosing a transcript or deduplicating linked native/Orca sessions. Evidence previews, model inputs, scoped snapshots and usage statistics use this same selection rule.

Sync commits each acknowledged source item together with its cursor/revision. If a later item fails, earlier committed items remain; the failed item rolls back. `upserted` / `merged` count committed writes, while `attempted_upserted` includes attempted batches. A partly committed source returns `partial`. Reports use the committed evidence and show source failures as coverage warnings. `checked_items`, `skipped_items`, `collect_ms`, `resolve_ms` and `write_ms` show incremental work and phase timings. An item can be a session, file or database depending on the adapter.

If a Codex transcript temporarily disappears while metadata remains, the index retains its last transcript and usage and marks coverage incomplete. Restoring the unchanged file and running normal incremental sync recovers the evidence; parser revision 2 also repairs the old metadata-only cursor state. An explicitly requested missing or disabled source sets `input_complete=false` and produces a coverage warning, even when old indexed evidence remains usable. Unrequested, uninstalled tools are not blanket failures. An explicit empty sync source list is rejected rather than expanded to all sources.

### OpenCode and zCode incremental sync

OpenCode and zCode share one read-only Drizzle adapter. Sync fingerprints the whole SQLite database (main, WAL, journal and header bytes) and skips the source when unchanged. Inside a changed database, each `session:<id>` item is fingerprinted from its session row plus grouped aggregates computed with at most three `GROUP BY session_id` queries: `message` count/max `time_created`, `part` count/max `time_created` when present, and zCode `tool_usage` count/error/retry sums. Unchanged sessions are skipped without loading their messages or parts, and only changed sessions are parsed (no N+1 per-session queries).

Soft deletes (`session.time_deleted` set) record a deleted revision and remove that session's provenance; a repeated sync skips the already-handled deletion. Hard deletes (row physically absent) are detected by comparing the source's `session:%` cursor list with the sessions present in the snapshot; missing items use the same durable provenance deletion hook and their cursor row is removed. Incremental soft- and hard-delete results match a fresh full sync.

### JSONL and snapshot hygiene

JSONL readers stream plain or zstd logs up to 1 GiB after decompression, with a 64 MiB individual-record ceiling; blank lines are skipped, the final record need not have a trailing newline, and invalid UTF-8/JSON or size limits raise a `SourceReadError` naming the path (and record line where applicable) so the item's cursor/revision is not acknowledged. `iter_jsonl_objects` parses each record exactly once (optional `orjson` acceleration when installed, standard-library `json` otherwise); `iter_jsonl` remains the line-string compatibility reader. Evidence reading pages are combined into full model-budget packets rather than separate model calls.

`iter_jsonl_delta(path, offset, prefix_sha256, dev, ino, ...)` validates a plain JSONL tail cursor and streams only newly appended records via `JsonlDeltaResult(reset, records, new_offset, prefix_sha256, dev, ino)`. It returns `reset=True` on device/inode mismatch, truncation, a non-newline offset boundary, a prefix-hash mismatch over the first up-to-4096 bytes, or a compressed file, so the caller re-parses only that file from the start rather than rescanning the whole source; a file that changes while the delta is read raises `SourceReadError`.

SQLite sources are never opened in place: `open_sqlite_readonly` copies the database plus committed WAL frames into a private `didwhat-source-*` temporary directory under the system temp `didwhat-source-snapshots` directory (or the adapter's configured snapshot directory), verifies the source revision stayed stable throughout the copy, and removes the snapshot when the connection closes. `cleanup_stale_snapshots(snapshot_dir, max_age_seconds=3600)` removes only `didwhat-source-*` directories older than one hour; sync runs it at startup, and `doctor`/`compact` report or clean stale snapshots. Unrelated paths and fresh snapshots are left untouched.

## CLI

All commands accept the global `--db` option **before** the subcommand:

```bash
didwhat --db /data/didwhat/didwhat.db sync
```

### Review and evidence

```bash
didwhat sources --json
didwhat sync
didwhat projects --date today
didwhat projects --preset last_week
didwhat list --preset 7d --search "migration" --json
didwhat evidence --preset week --timezone Asia/Shanghai --json
```

For transcript inspection, use `didwhat show SESSION_UID --json`, replacing `SESSION_UID` with a full UID or unique prefix returned by `list`. Continue with the returned `next_offset` / `next_char_offset`, using `--offset` / `--char-offset`; `--source-id` selects a source transcript.

The review view selects whole sessions that were active in the period. Its counters cover the whole session. `evidence` filters to included messages/events timestamped inside the requested calendar dates and timezone. Undated material is returned separately as context.

Report evidence and generation resolve `today`, `yesterday` and range aliases in the requested report timezone. Project/session review retains its host-local calendar. The Web's shared date shortcuts also retain that local review calendar; explicit report dates are interpreted in the selected report timezone.

`total_message_count` includes both dated evidence and undated context. `input_complete` describes raw source coverage, not permission to generate. `evidence_issues` lists affected sessions with project/source identities, dated/undated counts and incomplete-transcript flags; it is available even when the evidence text is paged.

The Web project/coverage preview uses `GET /api/report-evidence?metadata_only=true`: it returns counts, selected provenance and input revisions without source TEXT. The default evidence request still returns paged text. Full raw material is read only when its workbench details section opens. Report preflight (`--preflight`, `preflight_report`, `/api/reports/preflight`) uses version indexes for prepared evidence; an unverified legacy tool result is checked once before deciding whether its facts or draft can be reused.

### Sources, archive and storage hygiene

```bash
didwhat sources
didwhat sources disable <key>
didwhat sources enable <key>
didwhat archive
didwhat archive --out ~/didwhat-archive --json
didwhat export
didwhat export --full --out ~/didwhat-archive --source codex --source pi
didwhat export --all-sessions
didwhat doctor
didwhat compact
didwhat compact --no-clean-temp --no-vacuum --json
```

`didwhat sources [--json] [enable|disable <key>]` lists discovered sources or toggles an adapted source. `didwhat archive [--out DIR] [--json]` inspects the archive without modifying it. `didwhat export [--full] [--out DIR] [--source S]... [--all-sessions] [--json]` exports sessions and saved reports: `--source` is repeatable and accepts a tool or `tool:instance`; by default only sessions marked `included_in_report` are exported, and `--all-sessions` includes the rest. `--full` rewrites every archive file and removes didwhat-generated orphan Markdown only when an existing manifest is valid, preserving user files. `didwhat doctor [--out DIR] [--json]` diagnoses storage and archive footprint without writing to an up-to-date database; `didwhat compact [--no-clean-temp] [--no-vacuum] [--json]` cleans stale source snapshots, optimizes FTS, checkpoints/truncates WAL and optionally VACUUMs the index. `didwhat sync` prints the archive directory and whether `INDEX.md` is present.

### Reports and snapshots

```bash
didwhat report --date today --timezone Asia/Shanghai --sync
didwhat report --preset last_week --type weekly --timezone Asia/Shanghai
didwhat report --preset month --type monthly --timezone Asia/Shanghai
didwhat report --preset last_quarter --type quarterly --timezone Asia/Shanghai
didwhat report --preset year --type yearly --timezone Asia/Shanghai --preflight --json
didwhat report --preset year --type yearly --timezone Asia/Shanghai --preprocess --json
didwhat reports --json
didwhat snapshots --timezone Asia/Shanghai --json
didwhat report-job --json
```

Report options:

- `--project-id ID` — select a project; repeat for several projects.
- `--exclude-project-id ID` — include the period's work except these projects; repeat for several exclusions. Use either positive selection or exclusions.
- `--project-order ID` — set a preferred project order; repeat for each ID.
- `--note 'PROJECT_ID=TEXT'` — add offline work to a selected project.
- `--style balanced|tech|exec` — choose emphasis.
- `--source` / `--search` — scope the input.
- `--sync` — incrementally sync before generation.
- `--allow-incomplete` — retained for existing callers; coverage gaps no longer block dated evidence.
- `--json` — return saved report data, IDs, revisions and citations.
- `--type daily|weekly|monthly|quarterly|yearly` — explicitly select the expression period; it does not expand custom dates.
- `--preflight` — inspect active project-days, scope, reusable facts/drafts and estimated calls without a model request.
- `--preprocess` — explicitly prepare missing versioned facts and structured summaries without publishing a report or confirming snapshots.

Natural presets are `month`/`this_month`, `last_month`, `quarter`/`this_quarter`, `last_quarter`, `year`/`this_year`, and `last_year`, in addition to existing daily/weekly presets. Current periods end today in the requested timezone; previous periods are complete Gregorian periods. Omitted type retains daily for a single day and weekly for an existing multi-day/custom request. Only a single-day daily report can be confirmed as daily snapshots.

V2 plans only active project-days, freezes selected sources/sessions and snapshot versions, then reads missing evidence. Valid facts, structured period summaries and project drafts persist across service restarts. Identical specifications reuse drafts without extraction/writing calls; style/writing-model changes reuse extraction, while a new day's material invalidates only related dependencies. Extraction identity includes the selected session title/context; changing it refreshes the affected machine materials, while unchanged human-confirmed daily evidence remains authoritative. A new non-idempotent submission still creates an independent user draft. Summaries cover exact evidence sets, never a clipped wider Markdown report. Confirmed manual edits/deletions and current work states, including later rollback, carry forward with citations.

Large projects use short reference-group handles during synthesis. Validated groups persist with their child identities, coverage and versioned state history; final items expand locally to every original fact/reference. Small neighboring active days share bounded, stable calendar-quarter packets; a day needing several packets retains its independent packets. A default-window single packet still writes directly. Runtime context limits or truncated JSON use the same reference tree: successful halves remain cached, and continuation computes only missing parent steps, under the unchanged 12-item and full-citation checks. An oversized synthesized item is an explicit checkpoint-preserving gap, never truncated.

Prepared raw-fact inputs get an actual packet-based `writing_plan` in preflight. The range estimates compact model output and retries, not a higher authorization. Known insufficient cold-writing budgets fail before the first write; checkpoints remain reusable.

Read a saved draft with `didwhat reports --show REPORT_ID`. Historical drafts remain readable, editable and exportable when their current evidence is stale or temporarily unverifiable; `stale` and `freshness_error` show that state. Rewriting and snapshot confirmation require fresh evidence. After reviewing a daily draft, confirm its snapshots with `didwhat save-snapshot REPORT_ID --revision REVISION`. Use the ID and current revision returned by the saved report.

Reports use dated source messages, fresh confirmed snapshots and project notes. Missing dates, partial transcripts and source sync failures do not block other usable work. Undated messages are excluded from fact extraction; sessions without reportable facts produce no project section unless supported by other sessions, snapshots or notes. A selection with no reportable evidence returns `no_reportable_evidence`.

Weekly generation captures candidate snapshot contents and versions before material selection, then uses that captured set throughout the job. Adding or reconfirming a selected snapshot during generation rejects the commit as stale input; changes to unselected projects do not invalidate it. A snapshot from a broader source/search scope cannot inject its manual text into a narrowly scoped report.

Explicit execution status and exit codes take precedence over incidental error text. A failed command cannot independently support a completed-work claim; a successful command printing example errors remains successful. Legacy false tool-error flags are normalized within the selected sources/messages/dates before fact, summary, draft or snapshot reuse. All long-message fragments inherit the full envelope's status. Healthy checks persist by source, sequence, content version, metadata and parser revision; current ingestion prepares them without rereading unchanged tool TEXT. Correction changes evidence versions and freshness, but preserves historical draft text and snapshot revisions for review. The `facts-v8` extraction version also invalidates older derived extraction caches without rewriting saved report text.

New drafts record `execution_revision=tool-envelope-v1`. Older V2 drafts without that verification revision cannot use the revision-only freshness shortcut; their scoped evidence is checked first. Legacy v1 manifests use the same tool status rules. An unsupported old completion becomes stale and cannot be confirmed or sent for rewriting; reading it keeps the saved text and makes no model call. Parser changes must advance `EXECUTION_REVISION` so persisted healthy checks and old-draft verification refresh together.

`policy_revision=scoped-facts-tickets-v4` identifies corrected scope, human-decision, mixed-reference and ticket/timeline semantics. Rewriting a manual edit retains its provenance; confirmed deletion never becomes raw machine work again. Stale confirmed edits retain historical user text and structured `review_issues` by project/date/snapshot revision, consistently on draft, summary and resume hits; reconfirmation clears the issue. When a confirmed edit contains evidence that left the current selection, preflight returns `requires_snapshot_confirmation=true` / `state=snapshot_reconfirmation`; generation and preprocessing stop that project with `snapshot_scope_changed` before sending its old text. Regenerate and confirm that day's report using the current selection, then continue. History and still-selected trusted facts remain available.

Evidence replacement matches source, sequence, version and span, not equal quote text. Mixed old/new references are refined using only the exact new cited spans; the original fact package remains intact. An unaccounted new span produces `mixed_reference_gap`, rather than losing a rollback or restoring a deleted conclusion. ASCII ticket-ID boundaries work beside Chinese characters; distinct IDs do not merge just because their modules match. Snapshot dates use their reporting timezone, with retained source/sequence positions to order later same-source observations; raw timestamp ties also use same-source sequence. Unordered cross-source/unknown-time conflicts remain explicit. Affected old summaries/drafts/resume results are checked under this policy; unchanged trusted facts and compatible old machine drafts remain reusable, and saved historical text/revisions are retained. Locally verified recovery outputs keep their original model identity instead of becoming a new model's cache entry.

Coverage gaps remain in `input_complete`, `warnings` and `evidence_issues`. They appear in the Web workbench and JSON responses, not the report Markdown. Plain CLI output sends notices to stderr so stdout can be saved as a report. The MCP/REST `allow_incomplete` argument is also retained for compatibility and is no longer required.

Rewrite one project with `didwhat rewrite-report REPORT_ID --project-id PROJECT_ID --revision REVISION --instruction "突出结果和实际难点"`. The Web UI, MCP `update_report` and REST PATCH also support direct Markdown edits and project ordering.

Renaming alone does not alter saved historical report text or snapshots. An explicit project rewrite uses the current display name in the request and new revision, without re-extracting its evidence or changing other drafts.

### Jobs

Generation and rewriting are durable jobs. CLI generation waits for its own job; MCP and REST return a job by default.

Report and job histories accept date range, timezone, source and search filters before pagination. The default page has 100 records; `--limit` supports 1–1,000 and `--offset` selects a later page. JSON returns `total`, `has_more` and `next_offset`; the Web workbench reads all pages.

```bash
didwhat reports --from 2026-11-30 --to 2026-12-06 --timezone Asia/Shanghai --json
didwhat report-job --from 2026-11-30 --to 2026-12-06 --timezone Asia/Shanghai --limit 100 --offset 0 --json
```

`didwhat report-job JOB_ID --json` reads progress. `--cancel` requests cancellation; `--pause` preserves safe checkpoints using the existing `interrupted` terminal state. `--projects`, `--steps`, `--partial`, `--diagnostics` and `--resume-preview` read durable results without generating anything. `--retry` explicitly creates a new job in the same chain and supplements missing/invalid steps. Add repeated `--retry-project-id ID` to retry selected missing projects; `--rewrite-all` is a separate full-rewrite choice.

```bash
didwhat report-job JOB_ID --partial
didwhat report-job JOB_ID --resume-preview --json
didwhat report-config --max-calls 20
didwhat report-job JOB_ID --retry --retry-project-id PROJECT_ID
```

The preview reports historical sends, uncertain results that may have been billed, the current limit, reusable projects and destinations for stages that can send: rewriting checks writing; preprocessing checks extraction; generation checks both, including independent providers and engine changes. A changed protocol/base URL requires `approve_destination_change=true` and `expected_destinations` copied from that preview. The CLI equivalent is `--approve-destination-change --expected-destinations '<preview destinations JSON>'`. REST, MCP and CLI require these explicit targets even when sharing the same service process; a boolean alone returns an actionable reconfirmation error. Unchanged-destination legacy requests remain usable. Direct Python callers retain their local last-preview compatibility; external previews cannot replace that local approval. A later destination change rejects the approval or stops before sending; Web checkbox approval is cleared on preview changes. Increasing a limit never invalidates existing facts. Automatic retries/splits and background work share their job's budget; a preempted background job requeues as the same job without a fresh budget. Cancellation does not automatically resume, and changing background execution controls does not recreate its unchanged work.

Every engine/task rejects explicit empty, duplicate or out-of-scope retry IDs before sending. Omission retains the original scope. V2 project subsets constrain both generation and preprocessing; unselected valid results remain usable and missing projects remain resumable, so a partial retry is not labelled fully complete. Legacy generation does not support subset retry and rejects it rather than silently expanding the scope. A rewrite accepts only its original target project.

Repeating continuation after a lost response returns its existing queued/running job. If that chain already completed, the preview identifies `completed_job_id`/`completed_report_id`; continuation reads that result without another job or saved report. A genuinely new full rewrite uses an independent generation request. Unselected missing-project choices do not carry silently into a later default retry.

Project outcomes are `written`, `no_facts`, `material_gap`, `failed`, `stale` or pending. Valid completed projects can be read/copied/exported while other projects fail. A partial export is explicitly labelled, has `can_confirm=false`, and is not a successful complete report. Only complete publication returns a formal `report_id`. Parent states remain `queued/running/succeeded/failed/cancelled/interrupted`; CLI synchronous generation remains nonzero when incomplete. A successful report-read failure only needs another GET/read by the existing ID.

V2 terminal `progress.calls` counts actual sends, including failures/retries; `calls_reserved` separately identifies pre-send reservations when a failure occurs. A proxy/setup failure before send has zero sends and a `not_sent` receipt. The legacy engine retains its attempted-call progress count. A sent request whose result is lost is `uncertain`, not zero usage. `/diagnostics` exports counters and receipt states without source text, prompts, credentials or complete responses; normal job diagnostics retain their existing bounded, credential-redacted model excerpts.

A successful job's report can be read again without another model call. REST submissions can use `Idempotency-Key` to recover the original job when a response is lost. Keep the same key and request body for that replay.

Running jobs have an independent heartbeat during sync, extraction and writing, renewed within bulk source writes as well. Progress includes `heartbeat_at_ms`, per-source sync counts and `provider_retries`. Cancellation and loss of ownership prevent later writes and report commits. Ctrl+C ends the CLI's synchronous job as cancelled.

After a successful pre-generation sync, the job saves a `sync_checkpoint`. An explicit retry validates that checkpoint against source selection/configuration, statuses and committed cursor revisions. If unchanged, it skips sync and sets `sync_reused=true`; otherwise it syncs again. `recovery.resume_stage=validate_sync` means a checkpoint is available for validation. Failed sync proceeds with committed evidence and records `sync_errors`, without saving a successful checkpoint. Old jobs without checkpoints retain their original sync behavior. A new generation request with `--sync` requests a new scan.

A transient connection/timeout error or retryable HTTP status (408/409/429/5xx/529, respecting `x-should-retry` and `Retry-After`) is retried up to twice with exponential backoff and jitter. Model responses are parsed across thinking tags, flexible Markdown code fences, trailing prose (last valid JSON object), and trailing commas; lossless schema normalization fills empty-when-absent optional fields (`result`, `difficulty`, `modules`), strips unknown extra keys, and normalizes shorthand `evidence`/`fact_ids` without fabricating core fields or relaxing completion evidence. A `model_invalid_json` response gets one format-correction attempt, and a schema/citation/completion validation error (`model_schema`, `invalid_citation`, `undated_fact`, `unsupported_completion`, `invalid_fact_reference`, `unsupported_report_completion`) gets one targeted correction attempt carrying the field-level error list and valid ID hints. All retries stay within the job's configured `max_calls` ceiling. Multi-event packets hitting context limits (`provider_context_limit`) or dense output-token limits automatically split in half (`packet_splits`).

`progress.json_retries`, `progress.validation_retries`, and `progress.packet_splits` record automatic recoveries. `progress.json_failure` and `progress.validation_failure` retain field/parse errors, model, call number, and a credential-redacted response excerpt of up to 4,096 characters. Web jobs show counts and expandable diagnostics; CLI/MCP/REST expose them through job-read interfaces.

If correction still fails, the job returns the original error category and keeps completed extraction. Explicit retry reuses valid caches. Refusal and auth errors do not trigger retries. Extraction can optionally run concurrently (`concurrency: 1..8`, default `1`) while preserving deterministic fact order.

### Runtime identity

```bash
didwhat runtime --json
```

This returns the actual `build_id`, Python executable, `code_path`, `db_path` and capabilities without a model call. The CLI command reads configuration without opening or migrating the index. MCP provides `get_runtime_info`; `/api/health` returns the same identity. Executed jobs retain their worker's `runtime`, so an agent can distinguish a stale process or another installation from the current implementation.

## Material pool and spread planning

Import and planning accept optional selections: omitted or `null` means the documented default-all selection; an explicit `[]` is an error. Composition, marking and deletion require nonempty selections. A missing ID rejects the entire operation before writes or model calls, with `missing_ids` in the error details.

Report import validates every candidate before writing. A paragraph/item longer than 4,000 characters or containing NUL returns `invalid_import`; no candidates from that import are stored. Split a long edited paragraph with blank lines before retrying. Repeated successful imports remain idempotent. Imported `source_date` retains its existing meaning: the report range's start date, including for weekly reports.

The Web composes with `mark_reported=false`. After clipboard success it marks only the returned `item_ids` and `report_date`. Clipboard failure preserves the full manual-copy preview and pending state. If marking alone fails, the retry only marks and does not copy again. Other callers retain explicit composition with `mark_reported=true`.

Planning uses the writing provider, checks the current outbound permission and configured call/input ceilings before every attempt, and records returned usage for successful and failed calls. Its input limit includes the complete serialized material JSON plus system/correction prompts. It rejects oversized global plans rather than truncating or partially sending them. Changes to provider selection take effect on the next planning operation.

Plans store each input item's monotonic `revision` in `item_revisions`. Application checks all revisions inside one write transaction before updating any item. Changed, deleted or unversioned inputs return HTTP 409 / `plan_conflict` with `conflicts`; nothing is applied. Reapplying a successful plan returns `already_applied=true`, `applied_items=0` and preserves later edits. Planned dates do not redefine source dates or work statuses.

Use MCP `apply_backlog_plan` with `{ "plan_id": "..." }`, REST `POST /api/report-backlog/plans/{plan_id}/apply`, or `didwhat backlog apply-plan PLAN_ID`. Old unapplied plans without input revisions remain readable but must be regenerated before application.

## Model usage

```bash
didwhat usage --preset week --timezone Asia/Shanghai --json
didwhat usage --preset last_week --model qwen --timezone Asia/Shanghai --json
didwhat usage --scope reports --date today --timezone Asia/Shanghai --json
didwhat usage --all --json
```

The **Model usage (模型用量)** tab shows overview cards, daily/monthly token trends, tool/stage distribution, sortable model ranking and project filters. `--source` selects a tool or `tool:instance`; `--project-id` selects a stable project. The default CLI/MCP period is seven calendar days. `--all` / `all_time` explicitly selects all dates. Statistics read the local index and do not call a model or price API.

Codex, Claude Code, DSH, Pi, OpenCode and zCode provide response-level records where their logs expose usage. Canonical linked conversations choose one measured source, so Orca/native mirrors are not added twice. Input includes cached reads/writes; cache counts are subsets of input, and the cache percentage is weighted by measured input. Total tokens include the known normalized input/output counts and any additional reported tokens. Complete input/output counts provide their sum when a total is not supplied. Missing fields are nullable; no transcript-length token estimate is used.

`scope=sessions` counts timestamped usage inside the selected calendar dates/timezone, including sessions excluded from reporting. `unallocated` retains session counters and undated usage outside the dated total. Once response records are collected, legacy counters are not added to them. Initial **Collect historical usage (补齐历史用量)** runs full sync only for the six measured tools; later normal sync collects new activity. The button is not offered repeatedly for already-collected sources with no finer telemetry.

`scope=reports` covers DidWhat's model connection tests, extraction, writing, project rewrites and material spread planning (`stage=plan`). Calendar dates follow request start time. Attempts are recorded when the provider completion returns or errors, independently of draft commit; cache hits and readbacks do not create calls. Failed JSON and retries retain returned token usage. Failure counts describe individual provider completions; later citation/schema validation stays in job state. Requested model IDs remain distinct from provider aliases.

Historical draft responses are backfilled once using completion dates. Old rewrites without saved call times appear in `unallocated_report_usage`; unfinished old jobs' call-budget counts appear in `historical_job_attempts`. Neither is assigned invented per-call dates. Trends use complete-total records for their stacked components; partial input-only values remain in the model table. Long ranges are bucketed by month without truncating records.

MCP: `get_model_usage` accepts `date`, `date_from`, `date_to`, `preset`, `timezone`, `scope`, `source`, `model`, `project_id`, `all_time`. REST: `GET /api/model-usage` uses the same query fields.

## Unified Archive

DidWhat can export a deterministic local Markdown mirror of indexed sessions and saved reports. Export reads only local SQLite tables, makes no model or network calls, and writes files atomically.

- CLI: `didwhat archive [--out DIR] [--json]` and `didwhat export [--full] [--out DIR] [--source S]... [--all-sessions] [--json]`.
- Config: `[archive] dir = "/path/to/archive"` in `config.toml`. A relative `dir` is resolved against DidWhat's data directory (the directory containing `config.toml`); empty, blank or non-string values are rejected. The default is `<data_dir>/archive`, i.e. `~/.didwhat/archive` by default. `--out` / `output_dir` overrides the configured directory.
- REST: `GET /api/archive?output_dir=DIR` and `POST /api/archive/export` with `{full, output_dir, sources, included_only}`.
- MCP: `get_archive_info` (`output_dir`) and `export_archive` (`full`, `output_dir`, `sources`, `included_only`).
- Archive path validation rejects an archive path that is a regular file, or a `sessions`/`reports` path that exists as a non-directory (HTTP 400 / CLI exit 2).

Output layout:

- `INDEX.md` — format version, summary counts, included/excluded harnesses, sessions grouped by project and date, and saved reports with links.
- `manifest.json` — `format_version` (1), optional `last_export_at_ms`, `selection_signature` (`source_keys`, `included_only`, `max_tool_output_chars`), `sources_included`/`sources_excluded`, and per-session/report `export_key`, `content_hash`, `rel_path` and metadata.
- `sessions/<project-slug>-<project_id8>/<primary_date>_<uid12>.md` — frontmatter includes `uid`, `project`, `project_id`, `sources`, `dates`, `model`, `cwd`, `git_repo`, `git_branch`, `raw_ref` and `restore_cmd: didwhat show <uid>`; the transcript follows. System messages are omitted; user, assistant and event messages are rendered.
- `reports/<date-label>_<report_type>_<report_id8>.md` — frontmatter plus saved Markdown (falling back to `content_md`).
- Path components are sanitized deterministically for Windows, macOS and Linux (NFC, illegal characters, reserved names and length limits).

Incremental behavior:

- Default export (without `--full`) skips a file when the manifest entry has the same `export_key`, `rel_path` and verified content hash and the file exists. Changed/new documents are written atomically, stale manifest-listed files from renames, moves or deletions are removed, and empty directories are pruned.
- `--full` (Python/REST/MCP `full=True`) rewrites every document. For orphan safety, it removes orphan `.md` files only when the prior manifest is valid (`format_version` matches and `last_export_at_ms` is an integer) and the file carries the DidWhat frontmatter prefix (`---\nuid: ` for sessions, `---\nreport_id: ` for reports); user notes and files without that marker are preserved. Without a valid manifest, unmanifested Markdown is left untouched. A failed stale-file unlink aborts with an error and keeps the manifest entry.
- Incremental and full exports produce byte-identical Markdown files and identical manifest contents for the same index state, excluding the `last_export_at_ms` timestamp.
- Tool output folding: tool messages render as `### Tool: <name> · status: call|ok|error` fenced blocks truncated to `max_tool_output_chars` (default 2,000 characters; a Python API option, not a CLI flag). Truncated blocks state the shown/total character counts and point to `didwhat show <uid>`; the full output remains in the local index. Reports are exported alongside sessions; by default only sessions with `included_in_report=1` are exported.
- An explicit empty source selection (`sources: []` in REST/MCP or the Python API) is rejected rather than expanded to all sources.

## Storage and disk hygiene (schema v7)

Schema v7 stores each message once in `source_messages` and keeps `session_messages` as a compatibility VIEW:

```sql
CREATE VIEW session_messages AS
SELECT m.rowid AS id, s.uid AS session_uid, m.seq, m.role, m.content,
       m.timestamp_ms, m.tool_name, m.is_error, m.meta_json
FROM sessions s
JOIN source_messages m ON m.source_id = s.transcript_source_id
```

- `sessions.transcript_source_id` (indexed by `idx_sessions_transcript`) selects the authoritative transcript provenance. `migrate_v7` fills it from `meta_json.transcript_source_id` and converts an old physical `session_messages` table into the view.
- `sessions_fts_map(doc_id INTEGER PRIMARY KEY AUTOINCREMENT, uid UNIQUE REFERENCES sessions(uid) ON DELETE CASCADE)` stabilizes FTS rowids. `sessions_fts` is a lean FTS5 table (`uid UNINDEXED`, `title`, `project_name`, `first_user_prompt`, `summary`, `body_text`). `body_text` indexes only `source_messages` roles `user`, `assistant` and `event` plus friction highlights, bounded to 200,000 characters per session; raw `tool` dumps and `system` messages are excluded from search but remain stored in `source_messages` for `show` and export. `sessions_fts_map` is maintained on insert, update, project rename/override, merge and delete.
- Opening an older index migrates it to v7 using SQLite's backup API without overwriting an existing backup: v6 gets `DATABASE.pre-v7.bak`, v5 gets `DATABASE.pre-v6.bak`, v2–v4 get `DATABASE.pre-v5.bak` and v1 gets `DATABASE.pre-v2.bak`. Migration makes no model calls and preserves sessions, reports, snapshots, aliases, rules, pool items, settings and usage.
- `didwhat doctor [--out DIR] [--json]` (`GET /api/storage/doctor`, MCP `storage_doctor`) performs read-only diagnostics: DB/WAL size, page and freelist counts, schema version, counts for `sessions`, `session_provenance`, `source_messages`, `sessions_fts_map`, `report_materials` and `report_facts`, top message byte sizes without content, `*.bak` backups, stale source snapshots, archive size and recommendations. On a settled up-to-date database it never migrates, checkpoints or creates WAL/SHM sidecars. Because the CLI builds the normal service before running diagnostics, opening an older-schema index through the CLI can trigger the usual automatic migration and `.pre-v*.bak` backup first; back up before opening a legacy index.
- `didwhat compact [--no-clean-temp] [--no-vacuum] [--json]` (`POST /api/storage/compact`, MCP `compact_storage`) removes stale `didwhat-source-*` temp snapshot directories older than 3,600 seconds, optimizes FTS, checkpoints the WAL with `TRUNCATE`, and (unless `--no-vacuum` / `vacuum=false`) runs `VACUUM`, then checkpoints again. It returns before/after footprint, reclaimed bytes, cleaned snapshot count, `vacuumed` and `wal_checkpointed`. Migration backups (`*.bak`) are never deleted automatically.
- Recommendations cover older schema versions, reclaimable free pages, stale snapshots, backup review, WAL over 32 MiB, large tool outputs excluded from FTS, or a healthy-storage message. `compact` opens the index normally, so it can trigger the normal migration of an old index.

## MCP and REST

The stdio entry point is `didwhat mcp`. To select a particular index, use `didwhat --db DATABASE_PATH mcp`.

### MCP tools

- **Sources, archive and storage:** `list_sources`, `set_source_enabled`, `get_archive_info`, `export_archive`, `storage_doctor`, `compact_storage`.
- **Review and usage:** `sync_sessions`, `list_projects`, `query_sessions`, `get_session_detail`, `get_report_evidence`, `get_model_usage`.
- **Curation:** `set_session_included`, `upsert_project_rule`, `list_project_rules`.
- **Reports:** `generate_report`, `get_report`, `list_reports`, `update_report`, `rewrite_report`, `simplify_report`.
- **Jobs:** `list_report_jobs`, `get_report_job`, `cancel_report_job`, `pause_report_job`, `preview_report_resume`, `retry_report_job`, `get_report_job_projects`, `get_report_job_steps`, `export_partial_report`, `get_report_diagnostics`.
- **Preparation and facts:** `preflight_report`, `preprocess_report`, `get_report_preprocessing`, `get_report_facts`, `get_report_dependents`.
- **Snapshots:** `save_snapshot`, `list_snapshots`, `get_snapshot`.
- **Material Pool & AI Spread Planner:** `list_backlog_items`, `import_report_to_backlog`, `mark_backlog_items`, `delete_backlog_items`, `compose_backlog_markdown`, `plan_backlog_spread`, `apply_backlog_plan`.
- **Providers & Settings:** `list_report_providers`, `switch_report_provider`, `get_report_settings`, `get_runtime_info`.

Example `generate_report` arguments:

```json
{
  "preset": "week",
  "timezone": "Asia/Shanghai",
  "report_type": "weekly",
  "style": "balanced",
  "wait": true
}
```

Snapshot lists, evidence and report/job histories are paged. Continue until `has_more=false`; keep selection and input revision unchanged across evidence pages. Character offsets count Unicode code points.

`generate_report` supports exact `project_ids` or `excluded_project_ids`. Omit both to include all reportable projects. The generation service reads complete fresh snapshots directly: a failed Web snapshot-list preview does not lose unseen projects or block generation. Explicit exclusions apply to those projects too.

`generate_report`, `preflight_report` and `preprocess_report` share selection fields: dates/preset, timezone, report type/style, project selection/exclusions/order, source/search, notes, sync and `expected_input_revision`. Generation/preprocessing support `wait=true`; preflight never sends. An explicit empty project list is rejected. Resume uses the original fixed dates, not a newly interpreted relative preset.

### REST routes

Run `didwhat serve`; interactive schemas are at `/docs`.

```text
GET     /api/health
GET     /api/sources
PATCH   /api/sources/{key}
POST    /api/sync
GET     /api/archive
POST    /api/archive/export
GET     /api/storage/doctor
POST    /api/storage/compact
GET     /api/projects
GET     /api/sessions
GET/PATCH /api/sessions/{uid}
GET     /api/report-evidence
POST    /api/projects/rename
GET/POST /api/rules
DELETE  /api/rules/{rule_id}

GET/PUT /api/report-settings
POST    /api/report-settings/test
GET     /api/report-projects
GET     /api/report-providers
PUT     /api/report-providers/{provider_id}
DELETE  /api/report-providers/{provider_id}
POST    /api/report-providers/probe-models
POST    /api/report-providers/select
POST    /api/reports/generate
POST    /api/reports/preflight
POST    /api/reports/preprocess
GET     /api/report-preprocessing
GET     /api/report-jobs
GET     /api/report-jobs/{job_id}
POST    /api/report-jobs/{job_id}/cancel
POST    /api/report-jobs/{job_id}/retry
POST    /api/report-jobs/{job_id}/pause
GET     /api/report-jobs/{job_id}/resume-preview
GET     /api/report-jobs/{job_id}/projects
GET     /api/report-jobs/{job_id}/steps
GET     /api/report-jobs/{job_id}/partial
GET     /api/report-jobs/{job_id}/diagnostics
GET     /api/report-facts?project_id=...&material_key=...
GET     /api/report-materials/{material_key}/dependents
GET     /api/reports
GET/PATCH /api/reports/{report_id}
POST    /api/reports/{report_id}/rewrite
POST    /api/reports/{report_id}/simplify
POST    /api/reports/{report_id}/snapshots
GET     /api/snapshots
GET     /api/snapshots/{snapshot_id}

GET/POST /api/report-backlog
POST    /api/report-backlog/import-report
PATCH   /api/report-backlog/{item_id}
POST    /api/report-backlog/batch
POST    /api/report-backlog/delete
POST    /api/report-backlog/compose
POST    /api/report-backlog/plan
POST    /api/report-backlog/plans/{plan_id}/apply
```

HTTP MCP is available at `POST /mcp`. Non-loopback API binding uses `DIDWHAT_HTTP_TOKEN`; clients send `Authorization: Bearer TOKEN`. The browser workbench uses the loopback address.

## Configuration

The default index is `~/.didwhat/didwhat.db`. Select another location with `DIDWHAT_HOME`, `DIDWHAT_DB` or `--db`.

`~/.didwhat/config.toml` configures the server and source discovery:

```toml
[server]
host = "127.0.0.1"
port = 3890

[sources]
disabled = []

[sources.overrides]
opencode = "/data/opencode"

[[sources.extra_codex_homes]]
name = "work"
path = "/data/codex-work"

[archive]
dir = "/data/didwhat-archive"
```

Supplier settings saved in the selected index take precedence. Until saved there, the service reads `[reports]` from `config.toml`, then applies general defaults to omitted fields.

DidWhat supports **DSH-style multi-provider management** (`providers` registry keyed by permanent lowercase Provider IDs such as `gateway`, `my-relay`, `ollama`):
- Each provider stores its own `display_name`, `protocol` (`openai` or `anthropic`), `base_url`, protocol compatibility options, credential source (`didwhat_credentials`, `environment`, or `dsh_credentials`), `api_key_env` reference name, and ordered `models[]` list.
- `didwhat_credentials` stores API keys in `~/.didwhat/.credentials.yaml` (write-only, `0600` on POSIX, DSH-style masked previews only, falling back to environment variable `api_key_env` when no stored entry exists).
- Extraction (`extraction_provider` / `extraction_model`) and writing (`writing_provider` / `writing_model`) can share one provider or route to two different providers, switching immediately on the next generation without restarting.
- CLI management: `didwhat providers list`, `didwhat providers add <id> --protocol ... --base-url ... --model ... [--api-key-stdin] [--use both|extraction|writing]`, `didwhat providers use <id> [--model ...] [--slot ...]`, `didwhat providers probe <id>`, `didwhat providers test <id>`, `didwhat providers remove <id>`.
- REST endpoints: `GET /api/report-providers`, `PUT /api/report-providers/{provider_id}`, `DELETE /api/report-providers/{provider_id}`, `POST /api/report-providers/probe-models`, `POST /api/report-providers/select`.
- MCP tools: `list_report_providers` and `switch_report_provider`.
- Legacy single-provider flat configuration remains 100% compatible (`didwhat report-config --file provider.json` or flags `--provider`, `--model`, `--concurrency`, etc.).

Malformed TOML or consumed server/source configuration fields report the configuration path. They do not silently reset to defaults.

For a CLI-only setup, create `provider.json` with your provider's base URL and model IDs:

```json
{
  "allow_outbound": true,
  "protocol": "openai",
  "base_url": "https://api.example.com/v1",
  "api_key_env": "DIDWHAT_LLM_API_KEY",
  "extraction_model": "your-model-id",
  "writing_model": "your-model-id"
}
```

Make `DIDWHAT_LLM_API_KEY` available in the process environment, then run:

```bash
didwhat report-config --file provider.json
didwhat report-config --test
```

Choose OpenAI-compatible Chat Completions or Anthropic Messages, an API base URL, extraction/writing model IDs and a credential reference. DSH integration uses `credential_source: "dsh_credentials"` with the existing reference name. `DSH_HOME` or the `dsh_home` setting selects a custom DSH directory.

Supply a base URL or the matching full `/chat/completions` or `/messages` endpoint; matching endpoints are normalized automatically. Protocol options include `anthropic_version` and `openai_token_parameter`. Public suppliers use HTTPS. Explicit localhost/private LAN IPs may use HTTP and an empty `api_key_env` when that service requires no key. A selected credential reference must resolve.

Budget settings are available in Web Settings:

| Setting | General default | High-context gateway example | Maximum |
| --- | ---: | ---: | ---: |
| `input_chars` | 100,000 | 500,000 | 1,000,000 |
| `output_tokens` | 16,384 | 32,768 | 128,000 |
| `max_calls` | 2,000 | 2,000 | 10,000 |
| `timeout_seconds` | 180 | 600 | 1,800 |
| `concurrency` | 1 | 3 | 8 |

For reports and spread planning, `input_chars` counts the complete serialized JSON plus system/correction prompts, not context-window tokens. No provider-independent token/context-window capacity is inferred. Oversized evidence and facts split losslessly with original sequence/offset identities. Context/output failures save the split plan and validated child results, so explicit recovery does not repeat the failed wide request. Every send uses the stricter initial/current authorization and budget; revoking permission prevents further sends. `timeout_seconds` is the response-operation wait, not a total-generation deadline; connection wait is at most 15 seconds. Limits are ceilings, not targets. Saved budgets remain unchanged until explicitly saved again. Raising only `max_calls`, or changing timeout/concurrency, preserves valid facts.

Report style usually combines work into 3–5 themes per project. Structural bounds allow 64 extracted facts per packet, 12 written items with up to 2,000 characters each, and 50,000 characters per manually edited project; the style prompt, rather than an abrupt text cutoff, keeps reports concise.

### Proxy and certificate environments

Model requests use `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY` and the system proxy settings discovered by Python. DidWhat accepts both `::1` and `[::1]` as IPv6 bypass hosts, including bracketed host/port rules. Full URL rules such as `http://[::1]:8080` retain their scheme and port. The client-local map preserves HTTPX's scheme priority, domain matching, proxy authentication and SOCKS support without rewriting process environment variables. `SSL_CERT_FILE` and `SSL_CERT_DIR` remain active for direct and proxied connections.

An invalid proxy URL or bypass entry returns `provider_proxy_configuration` before any model request, naming the affected setting without exposing its value. Correct that worker's launch environment or system proxy setting, restart the worker, then retry the original job. A worker reporting the old `Invalid port: ':1]'` error needs this build; check `capabilities.proxy_environment=client_local_ipv6` with `runtime --json`, MCP `get_runtime_info` or `/api/health`.

### Daily pre-generation

Configure `schedule.enabled`, `schedule.time`, `schedule.timezone` and `schedule.style` in Settings. `didwhat serve` runs the scheduler; `didwhat schedule --run` runs it without the Web UI. `didwhat schedule --once` runs a due job once.

### Opt-in fact/summary preprocessing

`engine_v2` defaults to `true`; `allow_outbound` and all `preprocessing` switches default to `false`. The five switches are `after_sync`, `idle`, `daily_summary`, `weekly_summary` and `history_backfill`. Enabled background work requires nonempty stable `project_ids`; scope also includes `source`, `timezone`, optional backfill `date_from/date_to`, `start_time/end_time` (default `00:00`/`23:59`), `daily_max_calls` (100) and `concurrency` (1). It only dispatches while the service is running and the authorization/window remain valid. Jobs pause/cancel/resume through the same controls. Foreground jobs take priority at packet boundaries. Background work neither publishes reports nor confirms snapshots, edits user drafts or marks pool items reported. Daily draft scheduling remains a separate setting.

Closing backfill revokes its historical range even when idle preparation stays on; narrowing its dates stops an out-of-range queued job. Current daily budget is checked after reservation as well as before dispatch. `daily_calls` reports actual sends; `daily_reserved` is temporary reserved capacity, not billed usage.

No automatic fallback model is selected. A provider/model change uses the existing explicit selection mechanism and, when resuming to a changed destination, explicit destination approval.

### Project grouping

Git worktrees share the main repository's identity. For your own grouping, use Web Settings → Project grouping rules, or `didwhat map-project --pattern /work/platform --match-type path_prefix --project "Platform"`.

Names are display labels. Use project IDs when names are ambiguous. Renaming a project to an existing unique name merges those project identities. Session inclusion choices are persistent; generation's project selection applies to that request.

## Existing indexes

Indexes migrate on opening to schema v7. A v1 index retains `DATABASE.pre-v2.bak`; versions 2–4 retain `DATABASE.pre-v5.bak`; v5 gets `DATABASE.pre-v6.bak`; v6 gets `DATABASE.pre-v7.bak`, using SQLite's backup API without overwriting an existing backup. V7 converts `session_messages` to a compatibility VIEW over `source_messages`, adds `sessions.transcript_source_id` with `idx_sessions_transcript`, adds `sessions_fts_map`, and rebuilds the lean `sessions_fts` (excluding raw tool dumps). Earlier V6 added source/message versions, structured materials/facts/dependencies, project/step checkpoints and call receipts. Old source versions are filled only for selected sources/dates when needed. Migration does not invoke models or automatically backfill all history. Existing IDs, revisions, reports, snapshots, mappings, inclusion choices, pool data, settings and usage remain intact. Corrected evidence can change freshness without rewriting historical text.

DDL runs only during initialization/migration, using transaction-safe statements. Business reads do not commit the caller's outer transaction. Failed v7 migration rolls back its schema/data changes and leaves the backup available. Newer unsupported schema versions are rejected. The diagnostics function (`disk_hygiene.diagnose_storage`) reports a legacy schema without migrating it, but the CLI constructs the normal service first, so opening an old index through `didwhat doctor` can trigger the normal migration and `.pre-v*.bak` backup before diagnostics; back up first.

Prefer same-version rollback with `engine_v2=false`: legacy daily/weekly generation remains available and all V2 history remains readable. Long-period generation/preprocessing then returns `engine_v2_disabled`; re-enabling V2 reuses its stored results. Disable opt-in background work before fallback. Do not run the old executable directly against schema v7. Restore a pre-upgrade backup into a new path and retain the upgraded index/new report exports separately.

For recovery, stop all DidWhat workers using that index. Preserve the upgraded database and its WAL/SHM files; do not copy a live SQLite main file alone. Use SQLite's backup API to restore the pre-upgrade backup into a **new database path**, then run the previous code version with `--db` pointing to that recovered database. For example, if migration produced `didwhat.db.pre-v7.bak`, restore it to a new path such as `/data/didwhat-recovered/didwhat.db`, verify that copy with the previous version, and keep the upgraded `didwhat.db` and its WAL/SHM files separately. Starting the current code on the recovered copy will migrate it again.

For indexes created before complete source evidence was stored, run `didwhat sync --full` to rebuild history. Existing UIDs, inclusion choices and project rules carry forward. Legacy daily summaries are retained; generate and confirm current daily drafts to reuse them as weekly material.

## Packaging

Build the Web UI before creating a wheel:

```bash
cd web
npm ci
npm run build
cd ..
python -m pip wheel --no-deps . --wheel-dir dist
```

The Web build copies assets into Python package data. Normal wheel installations serve those assets through `didwhat serve`.
