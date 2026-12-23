<div align="center">

<img src="docs/assets/didwhat.svg" alt="DidWhat" width="72" />

# DidWhat

**Your AI work, organized by project.**

**Native CLI · Native MCP** — one engine, four entry points: CLI, MCP, REST and Web.

Bring your coding conversations together. Review what happened, follow the evidence,<br />
and turn it into daily, weekly, monthly, quarterly and yearly reports.

[Native CLI](#cli) · [Native MCP](#mcp) · [v7 highlights](#v7-highlights) · [Our principles](#reporting-principles) · [Quick start](#quick-start) · [Documentation](#documentation)

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![CLI](https://img.shields.io/badge/CLI-native-111827)](#cli)
[![MCP](https://img.shields.io/badge/MCP-native-111827)](#mcp)
[![Local-first](https://img.shields.io/badge/Local--first-SQLite-0F766E)](#how-it-works)
[![License](https://img.shields.io/badge/License-MITNC--1.0-111827)](LICENSE)

English · [简体中文](README.zh-CN.md)

</div>

## Reporting principles

> **让干过的人知道你干了很多**
>
> Let people who have done the work see how much you accomplished: show the modules, scope, and diagnose → fix → verify loop.

> **让没干过的人知道你干的有多难**
>
> Help people who haven't done the work understand how difficult it was: explain constraints, root causes, and the value of the solution.

Group by project, combine related work into a few substantial items, and prioritize by delivery value. These principles guide report writing.

![DidWhat's weekly report workbench, with project sections, source evidence and editing controls](docs/assets/workbench.png)

<p align="center"><em>Review, edit and trace a project-first report. Shown with demo data.</em></p>

## Why DidWhat?

You work on the same project in Codex, DSH, Claude Code and other assistants. The work is connected; the conversation history isn't.

DidWhat brings those sessions into one work ledger. Pick a date, see the work by project, and generate a report from the conversations behind it. Add the reviews, meetings and other work that happened outside AI, then shape the final draft yourself.

Two workflows serve different needs: **self-review** helps you understand what actually moved forward; **reporting** makes the scope, results and difficulty clear to others.

## Features

- **CLI and MCP, native by design.** The terminal and your AI assistant call the shared engine directly for sync, queries, evidence and report generation, using the same project data and rules.
- **One ledger across assistants.** Discover local sessions, sync incrementally and reconcile linked conversations across sources.
- **Sources you can see and control.** A declarative registry adapts 9 session sources, surfaces 15 more harnesses as `detected_unadapted` when present, and lets you toggle adapted sources from Web, CLI, REST or MCP.
- **Projects, not chat tabs.** Group repositories and Git worktrees under stable project identities. Add rules for your own reporting structure.
- **Daily through yearly reports.** Process active project-days, not every calendar day. A first yearly report does not require a complete history of daily or monthly drafts.
- **Clean report formatting and flexible grouping.** Reports use numbered task lists (`1. 2. 3. 4.`) with one distinct task per item and no semicolon gluing. Grouping defaults to project and can switch to a three-level `date → project → 1. 2. 3. 4.` view.
- **See your model usage.** Track tokens, cache efficiency and project/model trends across assistants. Inspect DidWhat's own model tests, report calls and retries in a separate view.
- **Reuse finished work.** Persist facts, structured summaries and project drafts. Identical specifications need no new model calls; a style change reuses extraction, and a new day's material updates only its dependencies.
- **Recover only the gaps.** Read, copy and export completed projects while a job is incomplete. After a pause, cancellation or restart, explicitly resume only missing or invalid steps. Partial results are never a successful complete report.
- **Evidence one click away.** Follow each generated item back to its source conversation or confirmed daily snapshot.
- **A draft you can shape.** Edit Markdown, reorder projects, add offline notes or rewrite a single project. Copy Markdown or plain text.
- **Daily work that carries forward.** Confirm daily snapshots and reuse them in weekly reports, with completed, in-progress, blocked and planned work kept distinct.
- **Web and REST when you want them.** Review and edit in the browser, or connect your own automation through the REST API.
- **Incremental by design, compact by choice.** Reparse only changed sessions, keep one copy of source messages, exclude raw tool dumps from FTS, and run explicit storage checks or compaction when needed.
- **Markdown archive on demand.** Export sessions and saved reports to a deterministic local Markdown tree, with a manifest and index that stay incrementally in sync.
- **Optional daily pre-generation.** Let the running service sync and prepare a draft at your chosen time.

### Supported assistants

**9 adapted session sources:** Codex (default, `CODEX_HOME`, Cockpit-managed and configured extra instances), Claude Code, OpenCode, zCode, DSH, Pi, Antigravity CLI (`agy`), Antigravity App (`agy:app`), and Orca.

**15 detected but unadapted harnesses:** Kimi, Cursor, Windsurf, Cline, Roo Code, Gemini CLI, Aider, Zed, Kiro, CodeBuddy, Qoder, Trae, WorkBuddy, Grok CLI, and GitHub Copilot CLI. When present on disk, they are shown as `detected_unadapted` with a reason instead of being silently missed.

All adapted sources are enabled by default and can be disabled at any time. Source paths and formats are listed in the [reference](docs/REFERENCE.md#sources).

## v7 highlights

v7 focuses on source control, incremental work, storage footprint and a portable Markdown archive. Benchmarks below are synthetic local measurements with no model calls.

### Auto-discovery with full user control

- A declarative harness registry, inspired by `cc-switch`, `cockpit-tools` and `vercel-labs/skills`, describes source layouts, probes, defaults and unsupported reasons as data.
- The 9 adapted session sources above are discovered across platforms and enabled by default. Codex multi-instance setups include `CODEX_HOME`, Cockpit-managed instances and configured extra homes.
- The 15 unadapted harnesses are detected read-only and emitted as `detected_unadapted` with a `detected_reason`; unadapted sources never fail a sync and are not silently dropped.
- Toggle any adapted source without editing files:
  - **Web UI:** Sources & rules.
  - **CLI:** `didwhat sources enable <key>` / `didwhat sources disable <key>`.
  - **REST:** `PATCH /api/sources/{key}` with `{"enabled": true}` or `{"enabled": false}`.
  - **MCP:** `set_source_enabled` with `source_key` and `enabled`.
- Toggles persist in `config.toml` under `[sources] disabled`. Unknown keys and unadapted sources are rejected.

### O(Δ) incremental sync with full-sync equivalence

- **Per-session Drizzle aggregate fingerprinting.** OpenCode and zCode share a read-only adapter that builds per-session revisions from grouped message, part and tool-usage aggregates (no N+1 per-session queries), then decodes only changed sessions. Soft-delete (`time_deleted`) and hard-delete cursor reconciliation produce the same index state as a fresh full sync.
- **Single-pass JSONL parsing.** Changed JSONL transcripts are parsed once per record into objects, with an optional `orjson` fast path when installed and zero double-parse. Unchanged files are skipped by file revision; changes during reading fail explicitly.
- **Safe append-only delta primitive.** The delta reader validates `dev/ino/size/prefix SHA-256` plus a newline boundary, streams only the appended tail, and resets to a full file read on any identity, truncation, boundary or prefix mismatch.
- **Stale snapshot cleanup.** SQLite harness databases are read through private temporary snapshots, never opened in place. Stale `didwhat-source-*` snapshot directories older than one hour are cleaned automatically at sync start and by `didwhat compact`.
- **Synthetic benchmark:** on a 300-session OpenCode database, appending one message skipped 299 sessions, ran ~6.3× faster wall clock, and reduced DB write time to **26 ms vs 4,626 ms**.

### Smaller storage and disk hygiene (Schema v7)

- **One message store.** `session_messages` is now a compatibility VIEW over `source_messages`; the duplicate message table is eliminated while existing queries keep working.
- **Lean, stable FTS5.** `sessions_fts_map` assigns a stable FTS document ID to each session UID. The search index stores bounded readable text (user, assistant and event messages plus friction highlights, capped at 200,000 characters per session) and excludes raw multi-MB tool stdout dumps and system messages.
- **Synthetic storage benchmark:** 50 sessions × 5 tool dumps × 4 MiB each produced a **3.19× smaller database** and reduced FTS data from **184.6 MB to 5.9 KB**.
- **Read-only diagnosis.** `didwhat doctor` reports database and WAL size, free pages, table counts, largest messages, migration backups, stale snapshots, archive size and recommendations. On an up-to-date index it runs read-only without migrating, checkpointing or modifying user content; opening an older-schema index via the `didwhat` CLI migrates it first and creates a `.pre-v7.bak` backup.
- **Explicit compaction.** `didwhat compact` cleans stale source snapshots by default, runs FTS `optimize`, checkpoints/truncates the WAL and optionally runs SQLite `VACUUM`. Use `--no-clean-temp` or `--no-vacuum` to skip either part.

### One Markdown archive for everything

**Where are all my aggregated docs?** In `<data_dir>/archive/` by default, or wherever you point `[archive] dir` in `config.toml` or `--out`:

```text
<data_dir>/archive/
├── INDEX.md
├── manifest.json
├── sessions/<project>/<date>_<uid>.md
└── reports/*.md
```

- `didwhat export` writes the archive; `didwhat archive` inspects its current state, sources, counts and size. The Web UI and MCP (`export_archive` / `get_archive_info`) expose the same flow.
- `INDEX.md` links every session and saved report by project and by date. `manifest.json` records format version, selection signature, source inclusion/exclusion, content hashes and stable export keys.
- Session files carry frontmatter (UID, project, sources, dates, model, working directory, raw reference and `restore_cmd`) and fold huge tool outputs at 2,000 characters by default with a truncation note and a `didwhat show <uid>` pointer.
- Exports are strictly incremental and atomic: unchanged files are verified by content hash and skipped, moved/removed files are reconciled, and a no-op writes zero files. Repeated incremental mutations produce exported Markdown byte-for-byte identical to a fresh `--full` export.

## Quick start

### Native CLI / MCP: Python only

You need **Python 3.11+**. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
didwhat sources
didwhat sync
didwhat projects --date today --json
```

<details>
<summary><strong>Windows / PowerShell</strong></summary>

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\didwhat.exe sources
.\.venv\Scripts\didwhat.exe sync
.\.venv\Scripts\didwhat.exe projects --date today --json
```

</details>

The CLI runs independently; `didwhat mcp` connects an AI assistant directly to the core service. Both work without a browser, frontend build or Web server.

### Open the Web workbench

For the graphical workbench, add **Node.js with npm** and build the frontend:

```bash
cd web
npm ci
npm run build
cd ..
didwhat serve --no-sync
```

<details>
<summary><strong>Windows / PowerShell</strong></summary>

```powershell
cd web
npm ci
npm run build
cd ..
.\.venv\Scripts\didwhat.exe serve --no-sync
```

</details>

Open **[http://127.0.0.1:3890](http://127.0.0.1:3890)**.

1. Open **Settings (设置与映射)** and connect your report model.
2. Select a date, review the included sessions, and open the **Report workbench (汇报工作台)**.
3. Choose projects, add any offline notes, and generate your draft.

The `didwhat sync` command above imports your sessions. Click **Incremental sync (增量同步)** in the toolbar to update the ledger as you work, or run `didwhat export` to build the Markdown archive.

For a step-by-step walkthrough (Windows, Chinese), see the [中文操作手册](docs/USER_GUIDE.zh-CN.md).

## From a day's work to a weekly report

### Connect your model

In **Settings → Models and pre-generation**, choose **OpenAI-compatible Chat Completions** or **Anthropic Messages**. Enter the API base URL and the extraction/writing model IDs; one model can serve both stages.

Choose an environment-variable credential reference or DSH's existing local credential store. Enable evidence transmission, save, and test the connection. The index stays local; generation sends the selected report evidence to your configured provider.

For CLI-only setup, save model settings with `didwhat report-config --file provider.json`, then run `didwhat report-config --test`. See the [configuration example](docs/REFERENCE.md#configuration).

Model connections follow your proxy and certificate environment settings, accepting both `::1` and `[::1]` in `NO_PROXY` across CLI, MCP and Web.

### Model usage

Open **Model usage** to inspect tokens, cache reads and rankings by date, source, model and project. **DidWhat calls** shows model tests, report generation, single-project rewrites and retries separately. Use **Backfill history usage (补齐历史用量)** once to read existing logs, then keep usage current with incremental sync.

Native CLI: `didwhat usage --preset week --timezone Asia/Shanghai --json`. Native MCP: `get_model_usage`. Dated usage and undated cumulative session totals stay separate, and usage statistics never call a model.

### Review, write, confirm

Choose **Today**, **Yesterday**, or a custom date. In the report workbench, select projects and add offline work such as reviews, meetings or manual validation.

Generate the draft, open its evidence, and edit the wording. Use **Rewrite this project** for a focused revision; use **Copy plain text** for a message or **Copy Markdown** for a document. Reports use concise Chinese by default, with balanced, technical and executive styles.

Reports use numbered task lists (`1. 2. 3. 4.`) with one distinct task per item and no semicolon gluing. Grouping defaults to project, or switch to a three-level `date → project → 1. 2. 3. 4.` view.

Missing dates and source sync gaps appear in the workbench while available dated work continues into the report. Add project notes for missing work. Saved historical drafts remain readable, editable and exportable when today's evidence changes.

When the daily report is ready, **confirm its daily snapshots**. Select a week or date range to produce a weekly report: DidWhat reuses fresh confirmed snapshots and reads the remaining session evidence. Confirmed manual edits carry forward as the reviewed text.

An example report:

```markdown
# 工作日报 · 2026-12-10

## 一、DidWhat

1. 完成跨工具会话归并与日报/周报生成，工作事项可追溯到原始会话。
2. 修复日快照状态与完整分页，周报复用已确认记录并保留未完成事项。

## 二、Atlas API

1. 完成接口联调与回归验证，统一错误码和分页响应。
2. 【进行中】补充异常场景的边界测试，安排下一轮复验。
```

### Prepare a draft automatically

Enable **Daily pre-generation** in Settings and choose a time, timezone and style. While `didwhat serve` is running, it incrementally syncs and prepares one daily draft. Review and confirm it when you're ready.

### Longer periods and recovery

Choose this/last month, quarter or year, or retain a custom date range and explicitly select its report type. Current periods end today in the report timezone; previous periods are complete. Reuse is limited to the selected sources, projects, sessions and dates, preserving confirmed edits and cross-period risks or rollbacks.

When a budget runs out, copy/export **partial results**, inspect missing projects, explicitly adjust the limit, then review the continuation's historical cost and destination before confirming. A failed report read uses **Read draft again**, not regeneration. **Prepare period materials** creates facts and structured summaries without publishing a report or confirming a snapshot. Background extraction, idle preparation, period summaries and historical backfill are separately opt-in and off by default. See the [operator guide](docs/USER_GUIDE.zh-CN.md#4-生成周报复用日快照再补剩余素材) for the step-by-step recovery flow.

## Report Engine V2

Report Engine V2 is the default generation engine (`engine_v2 = true`). It plans only active project-days, freezes selected scope, source versions and snapshot versions, extracts scoped facts and structured summaries, and reuses them when the selection and supplier are unchanged. A style or writing-model change can reuse extraction; a new day only invalidates dependent summaries and drafts.

Partial project results persist independently, and an explicit resume fills only missing or invalid steps. Publication rechecks input versions, ownership and snapshot inventory; failed or partial work is never published as a complete report. Citations, manual revisions and explicit snapshot confirmation retain their existing contract.

For migration, backup and rollback guidance, see [Existing indexes](docs/REFERENCE.md#existing-indexes). Recovery follows the same contract: stop all DidWhat workers using the index, preserve the upgraded database with its WAL/SHM files, restore a pre-upgrade backup to a new path, and run the previous code version against it.

## CLI

**A native CLI for terminals and automation.** `didwhat` calls the core engine directly for source discovery/control, date/project filtering, incremental sync, evidence, reports, single-project rewriting, jobs, snapshots, archive export and storage maintenance. `--json` provides machine-readable results.

Use `didwhat` in the activated environment. On Windows, the repository's executable is `.\.venv\Scripts\didwhat.exe`.

```bash
# List, enable or disable discovered sources
didwhat sources
didwhat sources enable claude
didwhat sources disable opencode

# Discover and sync your assistants
didwhat sync

# Review today's work by project
didwhat projects --date today

# Check this week's model usage
didwhat usage --preset week --timezone Asia/Shanghai --json

# Search recent conversations
didwhat list --preset 7d --search "migration" --json

# Generate a daily report
didwhat report --date today --timezone Asia/Shanghai

# Generate last week's report
didwhat report --preset last_week --type weekly --timezone Asia/Shanghai

# Inspect this month's gaps, then write a monthly report
didwhat report --preset month --preflight --timezone Asia/Shanghai --json
didwhat report --preset month --type monthly --timezone Asia/Shanghai

# Read partial results and explicitly resume missing work
didwhat report-job JOB_ID --partial
didwhat report-job JOB_ID --resume-preview --json
didwhat report-job JOB_ID --retry

# Archive and storage usage
didwhat export [--full] [--out DIR] [--source S] [--all-sessions]
didwhat archive [--out DIR]
didwhat doctor [--out DIR]
didwhat compact [--no-clean-temp] [--no-vacuum]
```

Use `--json` for scripts, `--project-id` to select projects, `--exclude-project-id` to leave projects out, `--note` for offline work, and `--style balanced` (default), `--style tech` or `--style exec` to change emphasis. `--source` is repeatable on `sync` and `export`. More commands: [CLI reference](docs/REFERENCE.md#cli).

## MCP

**Native MCP for AI assistants.** The built-in server connects over stdio directly to the core service, exposing schema-defined tools for source control, queries, evidence, model usage, generation, editing, rewriting, snapshots, archive export and storage maintenance. CLI, MCP, REST and Web share project identities, report jobs, citations, source toggles and storage state.

The server command is `didwhat mcp`. For clients using JSON MCP configuration:

```json
{
  "mcpServers": {
    "didwhat": {
      "command": "didwhat",
      "args": ["mcp"]
    }
  }
}
```

Use the full executable path for `command`: `command -v didwhat` on macOS/Linux, or PowerShell's `(Resolve-Path .\.venv\Scripts\didwhat.exe).Path` on Windows.

Then ask your agent:

> “Show yesterday's work by project, then draft a report with source references.”
>
> “Use the confirmed daily snapshots to write this week's report.”

Tools cover session queries, dated evidence, report generation, editing, single-project rewriting, paged report/job history, snapshot confirmation and model usage (`get_model_usage`).

New v7 tools: `set_source_enabled` (persist a source toggle), `get_archive_info` and `export_archive` (inspect or update the Markdown archive), `storage_doctor` (read-only storage diagnostics), and `compact_storage` (clean stale snapshots, optimize FTS, checkpoint WAL and optionally VACUUM).

Generation returns a durable job; poll it and read the report, or use `wait: true`.

REST exposes the same new surfaces: `GET /api/sources`, `PATCH /api/sources/{key}`, `GET /api/archive`, `POST /api/archive/export`, `GET /api/storage/doctor` and `POST /api/storage/compact`.

See the [MCP and REST reference](docs/REFERENCE.md#mcp-and-rest) for tools and endpoints. Interactive REST docs are available at **[http://127.0.0.1:3890/docs](http://127.0.0.1:3890/docs)**.

## Web workbench

The web workbench is a local UI over the same service and data:

- **Sources & rules:** review all discovered sources, including `detected_unadapted` entries, toggle adapted sources, and manage project mapping rules.
- **Work review and report workbench:** choose dates, include or exclude sessions, add offline notes, generate or rewrite projects, inspect evidence, and copy Markdown or plain text.
- **Model usage:** inspect dated token/cache usage and separate DidWhat calls; backfill historical usage on demand.
- **Archive & storage:** inspect or export the Markdown archive, run read-only storage checks, and trigger compaction when you choose.
- **Settings:** configure providers and credentials, daily pre-generation and opt-in preprocessing.

Web, REST, MCP and CLI share project identities, report jobs, citations, source toggles and storage state.

## How it works

![DidWhat's flow from local assistant sessions through a unified ledger to project reports](docs/assets/workflow.svg)

Adapters read local JSONL logs and SQLite snapshots. Schema v7 stores source messages once in `source_messages` (with `session_messages` kept as a compatibility VIEW) and maintains a bounded FTS5 index through `sessions_fts_map`. The shared engine resolves project identities, reconciles linked sessions, and indexes source evidence in SQLite with full-text search.

The engine is independent of its interfaces. Native CLI and native MCP call the same Python service directly; Web and REST add graphical and HTTP entry points to that service.

Reporting freezes the selected scope, source versions and snapshot inventory before reading missing evidence. Valid extraction packets, facts, structured summaries and project drafts are saved immediately. Complete publication rechecks input versions, ownership and snapshots; citations, manual revisions and explicit snapshot confirmation retain their existing contract.

Evidence reading streams across pages into the configured model input budget. Defaults provide 100,000 input characters, 16,384 output tokens, a 2,000-call ceiling and a 180-second response wait; larger local models can use larger packets. [Configure your supplier](docs/REFERENCE.md#configuration).

The review view shows a session's full history; report evidence is scoped to the selected dates, timezone and inclusion choices. Drafts, snapshots, settings and the optional Markdown archive live locally with the index.

## Privacy and local-first

- **Read-only source access.** Adapters never write to Codex, Claude Code, OpenCode, zCode, DSH, Pi, Antigravity or Orca data. SQLite sources are copied to private temporary snapshots so WAL recovery and SHM creation never touch the originals; stale snapshots are cleaned up.
- **Local index and archive.** Sessions, projects, reports, snapshots, settings and the Markdown archive are stored on your machine. DidWhat has no hosted service or telemetry.
- **Network only when you ask.** Model calls happen only for configured provider tests, report generation/rewriting, or explicitly enabled preprocessing; the selected evidence is sent to the provider you configure. Local export, diagnosis, compaction, search and archive operations make no network or model calls.
- **Credentials stay references.** Provider credentials can be environment-variable references or DSH's local store; DidWhat's write-only credential store masks values in listings. Non-loopback HTTP binding requires `DIDWHAT_HTTP_TOKEN` and rejects untrusted Host/Origin headers.

## Documentation

- [Windows 操作手册（中文）](docs/USER_GUIDE.zh-CN.md) — start, sync, report, confirm and close.
- [Reference](docs/REFERENCE.md) — sources, CLI, MCP/REST, configuration and existing indexes.
- [Existing indexes](docs/REFERENCE.md#existing-indexes) — schema v7 migration, `.pre-v7.bak` backups and rollback.
- [简体中文 README](README.zh-CN.md).
- `didwhat --help` and `didwhat <command> --help` — command options.

## Contributing

New adapters, reporting improvements, bug reports and documentation contributions are welcome.

- **Engine and adapters:** [`src/didwhat`](src/didwhat).
- **Web workbench:** [`web/src`](web/src).
- **Backend regressions:** [`tests`](tests).
- **Frontend regressions:** [`web/tests`](web/tests).

Run the backend and frontend checks:

```bash
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
cd web
npm test
npm run build
```

On Windows, use `.\.venv\Scripts\python.exe` in place of `.venv/bin/python`.

For a bug report, include the harness, the operation, expected behavior and the relevant error. For a change, add a focused regression test and keep all four entry points aligned.

## License

DidWhat is licensed under the **MIT + NO CLAUDE License (MITNC-1.0)** (`LicenseRef-MITNC-1.0`). See [LICENSE](LICENSE) for the full text.

It grants standard MIT-style permissions to everyone except Anthropic, PBC and its affiliates, and excludes Anthropic's tools and automated systems from using the work. Because of this exclusion, DidWhat is source-available rather than OSI-approved open source.
