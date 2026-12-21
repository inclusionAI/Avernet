# OpenClaw Engine — Community (Open-Source) Distribution

This is the open-source **community** build of the OpenClaw engine adapter: a
Python/FastAPI service that exposes a uniform WebSocket + HTTP surface and
translates it to an AI coding engine (claude_code, openclaw) over an
Anti-Corruption Layer. It ships **without** any internal (corp) code — the
`engine/corp/` tree is physically absent from this distribution, and the
community runtime imports zero corp modules.

This README is staged to the distribution root by
`scripts/build_community_dist.py` so the assembled community tree `uv sync`s and
builds standalone (the `pyproject.toml` here declares `readme = "README.md"`).

## Approval routing

OpenClaw chat consumers can request `strict_approval_binding=True`. While a
strict stream shares a gateway connection, approval events on that connection
must identify the run or an unambiguous session before fallback fields are
added. Conflicting or unidentified approvals are not broadcast. With no
strict consumer, existing routing is unchanged.

## Run it

See the full getting-started guide (both engines, config, troubleshooting):

- [`docs/quick-start.md`](../../docs/quick-start.md)
- 中文版：[`docs/quick-start.zh-CN.md`](../../docs/quick-start.zh-CN.md)

Quick start (claude_code, the out-of-the-box engine):

```bash
pip install .            # or: uv sync
# start the vendored gateway (community/claude_code_gateway), then:
CHAT_ENGINE=claude_code ENGINE_PROFILE=community python start.py --port 20003
```

See the [file upload error contract](docs/file-upload-api.md) for the
read-only filesystem response and compatibility guarantees.

### Chat error compatibility

OpenClaw-compatible OpenClaw/Hermes WebSocket chat errors expose nonempty
`payload.errorCode` and `payload.errorMessage` strings. Existing codes,
messages, event names and extension fields are preserved; missing runtime
codes use `UNAVAILABLE`. OpenClaw failed ACKs keep `error.code` and
`error.message` and do not emit an additional error event. There is no shared
error-code enum that clients must recognize. Normal, aborted and final events,
other engines, and existing retry/termination timing are unchanged.

### Session runtime observation

`GET /api/sessions/runtime/status?session_id=...` checks session history access
before reading process-local OpenClaw WebSocket and A2A run records. Both
transports expose the same run identity, start time, state and event sequence;
A2A tool, assistant and lifecycle events advance its existing kernel sequence,
even when replay buffering is exhausted. Queries do not execute or resume work.
An active run takes precedence over retained terminal records; multiple active
runs produce `AMBIGUOUS_RUN`. With only terminal records from both transports,
the most recently started observed run is returned. Terminal records expire
with their transport's existing retention policy (180 seconds).

Observation remains process-local: `NO_ACTIVE_RUN` is not proof that a session
has finished, and callers must retain their existing fallback for unavailable,
missing or ambiguous observations. Callers do not select a transport.

### Local Skill package publication

An Engine advertising `skills.local_package.parallel_targets.v1` allows
overlapping `POST /api/skills/local/apply` requests to distinct Skill names in
the same Bot layout. Publication and rollback operate within each target.
Callers still serialize writes to a single target and coordinate layout
changes. The capability does not provide remote fencing for a timed-out
request. An Engine exposing only `skills.local_package.apply.v1` supports
whole-package publication without advertising that concurrency contract.

### OpenClaw service Bot snapshots

The layout probe for a service build can accept a missing target for a
managed local Skill link in a prepared OpenClaw draft. It logs the link name
and leaves the draft untouched so the snapshot can preserve the link as-is.
A regular layout probe still reports the missing target as invalid. Layout
markers, shared Skill storage and mount evidence retain their usual checks.

### OpenClaw market CLI snapshots

Personal Bot and Draft ACLI operations install market tools in
`/opt/agentclaw/bin` and persist the runtime tree under `cli/draft/<engine>/`
on the Bot data mount. The adapter accepts a directory explicitly configured
with `AGENTCLAW_BOT_DATA_ROOT`. Otherwise it checks for a mount point at
`/opt/nfs/bot-data` and `/home/admin/nfs/bot-data` in order.
Bootloader restores the archive named by `cli-bundle.json`. Removing the last
market CLI writes an explicit empty pointer.

One file lock covers legacy market CLI migration, the ACLI operation and
snapshot publication. A write failure reports a failed operation and retains
the legacy NAS files for retry. The standard
`POST /api/cli/acli/uninstall` publishes the snapshot even when the requested
tool is already absent locally. A committed pointer ends the
legacy import, including when it describes an empty installation. The next
successful operation retires any residual market files on the legacy NAS.
A missing mount emits
`market_cli_bot_data_missing` and permits local ACLI operations. Published
instances use the snapshot selected by Bootloader.

`GET /api/cli/acli/tools` reports OpenClaw's runtime inventory by CLI code.
It lists the local Market ledger first, then executable entries in
`/opt/agentclaw-default/bin` (override with `ACLI_DEFAULT_BIN_DIR`), then the
legacy NAS Market ledger. Entries carry `source` (`market` or `default`).
The first entry for a CLI code takes precedence. The Adapter recognizes
executable symlinks and maps aliases such as `di` to `deepinsight-cli`.
The Default directory is read-only for the Adapter and outside the Market
snapshot root. A missing Default directory contributes an empty inventory.

### Personal DWS hosting

See the [hosting contract and recovery diagnostics](src/engine/community/core/dws_hosting/README.md#backlog-and-restart-recovery)
for bounded intake, deferred batches, restart barriers and SQLite compatibility.
This opt-in worker is separate from interactive chat and other engines.

## Layout

```
src/engine/community/    # api → core → plugin_api → kernel + community impls
  ├── api/               # FastAPI app, WS endpoints (/api/{engine}/ws)
  ├── di/                # composition root (community profile)
  ├── engines/           # claude_code + openclaw (WS clients + ACL)
  ├── plugins/           # transport leaves
  └── claude_code_gateway/  # vendored Node gateway for claude_code
```

## OpenClaw MCP configuration recovery

An interrupted write can leave MCP servers unavailable. OpenClaw atomically
replaces `mcporter.json` and keeps the previous valid object in
`mcporter.json.bak`. A malformed file is repaired from that snapshot on read.
Recovery can undo the latest change, including restoring a deleted server.
If neither file is valid, loading fails and leaves both files untouched.
A missing primary file still means a new configuration.

Protect both files as credentials. Serialize writers across processes because
atomic replacement prevents partial files but concurrent edits can still
overwrite each other.
