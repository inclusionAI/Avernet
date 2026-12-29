# `bcs_bots.agent_code` Column-Authoritative Lookup: Rollout & Backfill Runbook

## Summary of Contract Change

`bcs_bots.agent_code` is now the **sole authoritative** AgentPass identity column
for SQL reads in `bcs-bot-store`:

- `load_agent_registration` (`find_agent_registration`)
- `load_agent_bots` (`query_agent_bots`)
- `load_token_bot` (`lookup_bot_token` projection)
- `decode_registry_row` (`try_load_from_db` / `try_load_many_from_db`)

Removing the legacy `OR (b.agent_code IS NULL AND JSON_UNQUOTE(JSON_EXTRACT(b.bot_info, '$.agent_code')) = ?)`
fallback and `COALESCE(b.is_deleted, 0)` / `COALESCE(b.actor_kind, 'bot')` wrappers
allows MySQL / OceanBase to use the existing `idx_agent_code` index directly instead
of falling back to a full table scan (on SQLite, the planner could previously use
`MULTI-INDEX OR`, so the full-scan elimination applies specifically to MySQL/OceanBase).

### Behavioral Implications

- **Unbackfilled JSON-only rows** (`agent_code IS NULL` with a non-empty string in
  `bot_info.$.agent_code`) are no longer matched by `find_agent_registration` or
  `query_agent_bots`, and static-token lookups return an empty `agent_code` until
  backfilled.
- **Mixed rows** (one column-populated row and one legacy JSON-only row sharing the
  same `agent_code`) resolve the column-populated row rather than returning `409 Conflict`.
  Two column-populated rows still return `409 Conflict`.
- **WS reconnect self-healing**: because `decode_registry_row` now returns `None`
  (with a `column_missing_legacy_json` warning) instead of falling back to
  `bot_info.agent_code`, `ws_dispatch::AgentCredentialBackfill` will no longer skip
  writing when an unbackfilled Bot reconnects with an `agent_code` header; it will
  persist the dedicated column automatically.
- **No DDL / migration is required**: `bcs_bots.agent_code`, `idx_agent_code`,
  `is_deleted NOT NULL DEFAULT 0`, and `actor_kind NOT NULL DEFAULT 'bot'` already
  exist in `migrations/mysql/001_init_schema.sql`.

---

## Step 1: Pre-Deployment Verification SQL (Mandatory Gate)

Run the following read-only checks on **every** target database and environment
(`prod`, `pre`, and any standalone deployments) **before** deploying the new BCS binary.

> **Important MySQL / OceanBase Pitfall (`JSON_UNQUOTE` of JSON `null`)**
>
> Rust's `BotInfo { agent_code: None }` serializes `"agent_code": null` in `bot_info`.
> In MySQL / OceanBase:
> - `JSON_EXTRACT('{"agent_code": null}', '$.agent_code')` returns a JSON `null`
>   value, which is **SQL `IS NOT NULL`**.
> - `JSON_UNQUOTE(JSON_EXTRACT('{"agent_code": null}', '$.agent_code'))` returns
>   the 4-character string **`'null'`** (non-empty and SQL `IS NOT NULL`).
>
> Always filter with `JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'`
> (and exclude `''` / `'null'`) so JSON `null` rows are not miscounted as JSON-only Bots.

```sql
-- 1. Residual JSON-only rows that the old SQL fallback could match (MUST be 0 across all envs)
SELECT COUNT(*) AS residual_json_only_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('', 'null');

-- 2. Sanity check: non-NULL JSON_TYPE other than 'NULL' (MUST be 0)
SELECT COUNT(*) AS unexpected_json_type_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND JSON_EXTRACT(bot_info, '$.agent_code') IS NOT NULL
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) != 'NULL';

-- 3. Column vs JSON value mismatches (MUST be 0)
SELECT COUNT(*) AS col_json_mismatch_rows
FROM bcs_bots
WHERE agent_code IS NOT NULL
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) != ''
  AND agent_code != JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'));

-- 4. Empty/literal-'null' column values & NOT NULL invariant checks (MUST be 0)
SELECT COUNT(*) AS bad_column_rows
FROM bcs_bots
WHERE agent_code IN ('', 'null')
   OR is_deleted IS NULL
   OR actor_kind IS NULL;

-- 5. Confirm idx_agent_code exists on bcs_bots
SHOW INDEX FROM bcs_bots WHERE Key_name = 'idx_agent_code';
```

Note: Rows where `bot_info` is a double-encoded JSON string (`JSON_TYPE(bot_info) = 'STRING'`)
already evaluated to SQL `NULL` under `JSON_EXTRACT(b.bot_info, '$.agent_code')` in the
previous SQL and are not affected by removing the fallback.

---

## Step 2: Backfill SQL (Only if Step 1 Count > 0)

If any environment reports `residual_json_only_rows > 0`, execute a reviewed
data-correction work order **before** deploying the new binary:

```sql
-- Preview affected rows first
SELECT id, env, bot_uuid, is_deleted, actor_kind,
       JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) AS target_agent_code
FROM bcs_bots
WHERE agent_code IS NULL
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('', 'null');

-- Backfill dedicated column (idempotent)
UPDATE bcs_bots
SET agent_code = JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))
WHERE agent_code IS NULL
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('', 'null');
```

Re-run Step 1 verification SQL and confirm `residual_json_only_rows = 0` before proceeding.

---

## Step 3: Post-Deployment Monitoring Checklist

After deploying the new BCS binary, monitor the following signals for at least 30 minutes:

1. **Query Plan & Latency (MySQL / OceanBase)**
   - Confirm the new `load_agent_bots` and `load_agent_registration` SQL IDs use
     `idx_agent_code` (no `FULL TABLE SCAN` / `PRIMARY` scan, no stale plan outline).
   - Confirm `bcs-observability.log` latency for `load_agent_bots` drops to single-digit ms
     and per-execution scanned rows drop by >99%.
2. **Authentication & Lookup Error Rates**
   - `GET /api/v1/collaboration/bots/me` `registration_status = "unregistered"` ratio
     (watch for unexpected spikes indicating missed backfill).
   - `401 Unauthorized` rate for `"Actor does not belong to this AgentPass"` or
     `"ActorRequired: parent AgentPass requires a Bot Actor"`.
   - Static-token authentication responses with empty `agent_code` on AgentPass-bound Bots.
   - `bcs.log` warning count for `source="column_missing_legacy_json"` (expected: `0`).

---

## Step 4: Rollback / Revert Procedure

This change introduces **no database schema migration** and makes **no destructive writes**.
If an unexpected environment exhibits unbackfilled rows after rollout:

1. **Single-commit revert**: revert this PR's squashed commit (or roll back the BCS
   binary to the prior release) to immediately restore the legacy JSON fallback read path.
2. Complete Step 2 backfill on the affected environment and verify Step 1 returns `0`
   before re-deploying.
