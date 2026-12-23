# Dormant Bot Auto-Governance Pipeline Refactor

## Ownership and Baseline

- **Owning module:** `apps/backend/src/agentclaw/community/core/bot_dormant/` (and `core/repository/implementations/bot/recycle.py`, `adapters/http/bot_dormant/router.py`, `di/modules/bot_dormant_module.py`)
- **Baseline:** `origin/dev` (`19c11db6cd`)
- **Contracts preserved:** No Plugin Protocol (`plugin_api/`) signatures changed; no DDL, table, column, or ORM column changes; shared `BotService.stop_bot` untouched; `/api/internal/dormant/mark-sent` contract unchanged.

## Problem

Production dormant governance runs a daily 03:00 scan that enqueues warnings into `ac_bot_dormant_notify_log` (`pending`), which an external sender bot pulls via `GET /api/internal/dormant/pending-notifications`, sends to DingTalk, and confirms via `POST /api/internal/dormant/mark-sent`. After a grace period (`M=3` days following `N=14` inactive days), bots are automatically recycled.

The previous implementation had multiple safety and correctness gaps:

1. Recycle cooldown queried `ac_bot_dormant_check_audit.warn_enqueued` rather than confirmed delivered warnings (`send_status='sent'`), allowing bots to be recycled even when notifications were never delivered.
2. Scheduled scans called synchronous `recycle()` directly, bypassing `RecycleBotService.submit()` and engine-owned async fastdisk backup policies, and enqueued recycle notifications *before* recycle succeeded.
3. Clock skew existed between Python naive UTC (`datetime.now(UTC).replace(tzinfo=None)`) and MySQL `func.now()` (local CST, UTC+8).
4. Same-day `dry_run=1` rows occupied the daily unique key and silently blocked real-scan notifications; old `pending` warns accumulated without expiry or deduplication; there was no grayscale push allowlist.
5. BaaS `/alive` received `(N + M) * 1440` minutes without `env`; `candidates.py` matched `DormantWhitelist` only by `(bot_id, entity_id)` without also covering legacy/offline `(bot_id, owner_id)` entries (both are now matched so post-handoff `entity_id` entries written by `WhitelistService.batch_add()` and owner-keyed entries remain protected); `scan_policy._as_bool` treated invalid strings as `False`; `process_run` mutated singleton `self._N`/`self._M`; manual `trigger-scan` did not share the distributed scan lock and read static DI `dry_run`; internal token resolution fell back to the public singlebox token even when a secret name was configured; obsolete `external_input` code remained active; `manual_ops` synthesized `days_inactive` from `gmt_create`.
6. Passport freeze failures during recycle left no persistent Bot marker or error audit, and bots stuck in `REACTIVATING` without a binding had no recovery path.

## Decisions

1. **Zero DDL / Schema Preservation:** All new state lives in existing `ac_common_config` (`bot_dormant/scan_policy` JSON) or `ac_bots.ext` JSON. No table/column/ORM field changes.
2. **Delivered-Warn Recycle Gate:** `_first_warn_dt()` queries `DormantNotifyLog` for `min(gmt_create)` where `notify_type='warn'`, `notify_source='internal_scan'`, `dry_run=0`, `send_status='sent'`, `gmt_create > last_active`, and `gmt_create >= policy.gate_effective_from`. `ac_bot_dormant_check_audit` is audit-only.
3. **Rollout Gate (`gate_effective_from`):** Stored as ISO-8601 string in `bot_dormant/scan_policy`. When missing or invalid, auto-recycle fails safe (logs warning, enqueues warn only, never recycles).
4. **Unified Naive UTC Clock & `dt` Alignment:** `utc_now_naive()` is the canonical clock for all dormant governance comparisons (`candidates.py` cutoff, `service.py` inactivity/cooldown, `internal_service.py` 24h stale TTL), `dt` generation (`effective_now.strftime("%Y%m%d")` in `service.py` and `notify_log.py`), and explicit `gmt_create` writes on `DormantNotifyLog` and `DormantCheckAudit`. `parse_dt()` normalizes timezone-aware ISO strings (`Z`, `+08:00`) to naive UTC. Boundary note: `apps/baas` (`_arca_paas_health_provider.py`, `_claude_code_alive_probe.py`, `bot/_service.py`) emits naive `last_session_time` in container/BaaS local time (CST in prod) and `ac_bots.gmt_create` defaults to DB `func.now()` (MySQL CST in prod, SQLite UTC in tests); that bounded <= 8h offset is negligible against multi-day (`N=14`) dormancy thresholds, historical `ac_bot_dormant_notify_log` rows written via MySQL `func.now()` before rollout are excluded by `gate_effective_from`, and callers filtering `/pending-notifications` by `dt` should either omit `dt` (default) or supply the UTC `YYYYMMDD` date matching `gmt_create`.
5. **Outbox Hygiene & Grayscale Allowlist:**
   - Enqueuing a warn cancels older `pending` warns for `(bot_id, owner_id)` (`superseded`); dry-run scans only cancel prior `dry_run=1` rows.
   - Same-day `dry_run=1` rows are upgraded in-place to `dry_run=0` / `pending` with refreshed content and `gmt_create` when a real scan runs; existing real rows remain idempotent.
   - `list_pending` marks pending `warn` rows older than 24h as `cancelled` (`stale`).
   - `push_scope` defaults to `"allowlist"`; an empty `push_allowlist_owners` returns `[]`. Only explicit `"all"` enables full rollout. Non-allowlisted rows remain `pending` and converge via supersede/24h TTL.
6. **Unified Recycle Execution:** Automated scans call `RecycleBotService.submit(..., source="dormant_bot_service", days_inactive=...)`. Sync path writes recycle notification only after `recycle()` succeeds; async path writes `action_taken='recycle_submitted'` on admission and defers both `recycled` audit (with scan `days_inactive`) and recycle notification to `RecycleRepository.finish()`. `manual_ops` writes `days_inactive=None`.
7. **Do Not Modify `BotService.stop_bot`:** Sync release failure captures `binding_id`/`device_id` before `stop_bot`, logs them at `ERROR`, and includes them in `RecycleReleaseFailed` and error audits for manual cleanup.
8. **Scan Lock & Lease Renewal:** Scheduled cron and manual `trigger-scan` share a database-backed distributed scan lock in `ac_bot_restart_lock` (`(__system__, dormant_scan)`, `SCAN_LOCK_TTL = 1800s`), renewed every `300s` via `BotRestartLockRepositoryProtocol.renew()` (atomic DB-clock `gmt_modified` heartbeat) with token-fenced stale reclaim via `get_if_stale(..., use_modified=True)` — zero DDL and no cache-side Lua dependency. `trigger-scan` resolves `is_dry_run()` before acquiring the lock, returns HTTP `409` if busy, and dispatches the scan on a dedicated daemon `threading.Thread` running `asyncio.run(...)` (matching `lifecycle.py` so sync DB/RPC calls never block FastAPI's event loop), releasing the lock immediately if thread startup fails.
9. **Remove `external_input` Processing:** Deleted `_process_external_inputs`, `_enqueue_external_*`, `DormantExternalInput`, `render_external_fallback`, and their tests. The underlying DB table is left untouched.
10. **Internal Token Fail-Closed:** When `SecretNamesConfig.dormant_internal_token` is non-empty, `None`, empty `secret_value`, or resolver errors all produce an empty token (HTTP 401). `_SINGLEBOX_FALLBACK_TOKEN` is only used when no secret name is configured.
11. **No Per-Run Recycle Cap:** Explicitly omitted per user decision.
12. **Passport Freeze Failure Observability Only:** On freeze failure (sync or async), the Bot still transitions to `RECYCLED`, records `ext["dormant_passport_freeze"]`, and writes an error audit (`PASSPORT_FREEZE_FAILED`). No automatic retry; the marker is cleared when activation unfreeze succeeds.
13. **Stale `REACTIVATING` Recovery with End-to-End Holder Fence:** `claim_activation` stamps `ext["dormant_reactivation"] = {"claimed_at": ..., "claim_id": uuid4().hex, "phase": "CLAIMED"}` and returns `(status, claimed, claim_id)`. After `REACTIVATING_CLAIM_LEASE_SECONDS = 900` (15 minutes) with `binding_id is None` and `phase != "STARTED"`, a subsequent activation reclaims with a fresh `claim_id` and re-dispatches background activation. `_reactivate_async` verifies live pre-start claim ownership (`verify_activation_claim`) before unfreezing Passport and before clearing freeze markers, and crosses an atomic row-locked fence (`begin_activation_start`, marking `phase = "STARTED"`) before calling `start_bot()` so an expired/superseded worker cannot initiate a duplicate allocation or overwrite a newer holder, and no reclaim can race an already-dispatched `start_bot()`. `activation_rollback(bot_id, owner_id, claim_id)` verifies `ext["dormant_reactivation"]["claim_id"] == claim_id` so an expired worker arriving late cannot freeze the new holder's Passport or revert the Bot to `RECYCLED`. Bots with an existing `binding_id` are never reclaimed.

## Validation and Delivery Status

- **Implementation:** Complete on local branch `feat/dormant-auto-governance` (not pushed, no PR opened).
- **Durable knowledge updated:** [bot_dormant README](../../src/agentclaw/community/core/bot_dormant/README.md).
- **Verification:** Unit, architecture, HTTP fast gate, and `bash scripts/ci_test.sh` run locally in `apps/backend/` (exact command results recorded in the delivery report).
- **Remaining gaps / risks:**
  - Production rollout requires setting `gate_effective_from` in `ac_common_config` (`bot_dormant/scan_policy`) to a UTC ISO timestamp at or after deployment, and configuring `push_scope` / `push_allowlist_owners`.
  - Bots already stuck in `REACTIVATING` *before* this change lack `ext["dormant_reactivation"]["claimed_at"]` and will not be auto-reclaimed (safe default; ops can inspect/recover them manually).
  - Enterprise (`agentclaw.corp`) integration and live singlebox/BaaS E2E were not executed in this isolated worktree.
