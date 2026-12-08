# AICoding alive check and idle classification

## Scope and evidence

Use this page when a Bot is reported `live` although no user is active, or is `idle`/`unknown` although it was used recently. Collect the selected `provider_type`, the checker `name` (`active_claude_code` for Arca), the raw checker response, the detection time window in minutes, and the same-Bot session/cron evidence. This page does not assert a root cause; the response fields and the target-revision source decide.

The Arca `active_claude_code` checker runs the stdlib-only probe in
[`_claude_code_alive_probe.py`](../../src/secbaas/community/core/service/health_check/paas/_claude_code_alive_probe.py) inside the sandbox. The probe source is base64-wrapped and executed with a bare `python3 -`; it must not import `secbaas` or `agentclaw`. The BaaS-side classification is
[`_determine_alive_status`](../../src/secbaas/community/core/service/health_check/bot/_service.py); the checker transport is in
[`_arca_paas_health_provider.py`](../../src/secbaas/community/core/service/health_check/paas/_arca_paas_health_provider.py).

## Activity signals

`lastSessionTime` is the maximum of two independent sources, both formatted in the sandbox local timezone as `YYYY-MM-DD HH:MM:SS`:

| Signal | Source in the sandbox | Notes |
| --- | --- | --- |
| `ccLatest` | newest mtime of `*.jsonl` under `/home/admin/.claude/projects` | Transcripts only reach this tree for engines that write them. |
| `dbLatest` | `max(sessions.updated_at)` where `session_kind='user'` in `/home/admin/.aicoding/sessions/sessions.sqlite3` | The Relay store aggregates Claude Code, codex and other engines. |

Do not use the `sessions.sqlite3` file mtime as a signal: in WAL mode, Relay startup and other system activity write `-wal`/`-shm` even when no user session changed. Query the table value instead. A missing, locked or unreadable database yields an empty `dbLatest` after a 2-second read-only timeout rather than failing the probe.

## Built-in cron exclusion

The probe reads `/home/admin/.aicoding/sessions/cron-tasks.json`. Enabled jobs whose name starts with a built-in prefix do not count toward `hasEnabledCron`; otherwise an always-present built-in job would keep the Bot `live` forever. The current prefixes are `MemoryOS` and `7*24小时自动生码`, defined as constants in the probe and maintained by the AICoding product side — verify them in the target revision before relying on this list.

Bound sessions of the `MemoryOS` family are additionally excluded from both activity signals. These jobs use an `agentTurn` + bound-session model and refresh the bound session at every schedule tick even when a run fails, and their bound workspace keeps producing claude transcripts; both sources would otherwise be polluted. Exclusion is double-keyed: the `boundSessionKey` is removed from the `sessions` query, and its session uuid is used to skip matching `*.jsonl` paths.

Codegen jobs (`7*24小时自动生码`) are excluded only from `hasEnabledCron`. Their products are not excluded: the locally-executing variant produces real sessions and transcripts and is genuine activity, while the lightweight dispatch variant produces nothing and goes idle naturally. User-created jobs are not on the built-in list, so any enabled user job counts as activity.

## Classification priority

For Arca, `_determine_alive_status` evaluates the checker response in this order:

1. `lastSessionTime` parses and is within `minutes` of now → `LIVE`.
2. Otherwise `hasEnabledCron` is true → `LIVE`.
3. Otherwise `lastSessionTime` parsed but is outside the window → `IDLE`.
4. Otherwise no valid time and no enabled cron → `UNKNOWN`.
5. Unhealthy checker → `ERROR`.

Non-Arca providers (for example K8s/Docker echo checkers) use container-liveness semantics: healthy → `LIVE`, unhealthy → `ERROR`; the session/cron fields do not apply.

`minutes` is passed to the checker constructor only for signature compatibility; the window comparison happens in `_determine_alive_status` from `lastSessionTime`, not inside the probe.

## Observability fields

The response keeps the protocol fields `lastSessionTime` and `hasEnabledCron` and adds fields for diagnosis only: `ccLatest`, `dbLatest`, `cronEnabledCount`, `builtinEnabledCount`, `builtinBoundExcluded`. Consumers must not treat these extra fields as part of the classification contract.

## Limits

- The probe is shipped inside the sandbox and runs under a 10-second command timeout; a nonzero exit is reported as an unhealthy check with stderr, not as an idle Bot.
- If `cron-tasks.json` is absent or malformed, the probe treats it as no jobs, so `hasEnabledCron` is false and built-in exclusions do not apply.
- Adding a new built-in recurring job without updating the prefix constants makes that Bot permanently `live`; this is the main recurring failure mode this page helps distinguish.
- The built-in list is a product-side convention, not a schema; confirm the constant set at the target revision instead of assuming this page is current.

## Evidence

- `community: src/secbaas/community/core/service/health_check/paas/_claude_code_alive_probe.py` — signal merge, built-in prefixes, exclusion and output fields.
- `community: src/secbaas/community/core/service/health_check/paas/_arca_paas_health_provider.py` — `ClaudeCodeActiveHealthChecker` base64 command and 10-second execution.
- `community: src/secbaas/community/core/service/health_check/bot/_service.py` — `_determine_alive_status` priority, Arca vs non-Arca branches.
- `community: tests/unit/core/service/health_check/paas/test_claude_code_active_checker.py` — scenario matrix: real user activity, no signal, MemoryOS bound-product exclusion, lightweight codegen, user-created job, MemoryOS name variants, disabled built-in, non-user session kinds, max-of-sources.