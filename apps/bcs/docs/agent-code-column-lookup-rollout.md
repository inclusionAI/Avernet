# `bcs_bots.agent_code` Column-Authoritative Lookup: Rollout & Backfill Runbook

## Summary of Contract Change

`bcs_bots.agent_code` is now the **sole authoritative** AgentPass identity column
for SQL identity lookup and registry reload paths in `bcs-bot-store`:

- `load_agent_registration` (`find_agent_registration`)
- `load_agent_bots` (`query_agent_bots`)
- `load_token_bot` (`lookup_bot_token` projection)
- `decode_registry_row` (`try_load_from_db` / `try_load_many_from_db` / cache-miss `get_agent_credentials`)

(`control_plane_record_from_row` in `control_plane.rs` retains its legacy
`bot_info.agent_code` display fallback for control-plane reads.)

Removing the legacy `OR (b.agent_code IS NULL AND JSON_UNQUOTE(JSON_EXTRACT(b.bot_info, '$.agent_code')) = ?)`
fallback and `COALESCE(b.is_deleted, 0)` / `COALESCE(b.actor_kind, 'bot')` wrappers
allows MySQL / OceanBase to use the existing `idx_agent_code` index directly instead
of falling back to a full table scan (on SQLite, the planner could previously use
`MULTI-INDEX OR`, so the full-scan elimination applies specifically to MySQL/OceanBase).

### Behavioral Implications

- **Unbackfilled JSON-only rows** (`agent_code IS NULL` with a non-empty string in
  `bot_info.$.agent_code`) are no longer matched by `find_agent_registration` or
  `query_agent_bots`, static-token lookups return an empty `agent_code`, and
  cache-miss `get_agent_credentials` returns `agent_code: None` until backfilled.
- **Mixed rows** (one column-populated row and one legacy JSON-only row sharing the
  same `agent_code`) resolve the column-populated row rather than returning `409 Conflict`.
  Two column-populated rows still return `409 Conflict`.
- **Non-destructive UPDATE preservation & INSERT serialization distinction**:
  - **Whole-document INSERT** (`save_to_db` INSERT branch): `BotInfo.agent_code` is
    annotated with `#[serde(default, skip_serializing_if = "Option::is_none")]`, so
    fresh INSERTs with `caps.agent_code == None` write SQL `NULL` to `bcs_bots.agent_code`
    and **omit** the `"agent_code"` key from the serialized `bot_info` JSON object
    (they do **not** write `"agent_code": null`).
  - **Conditional UPDATE** (`save_to_db` UPDATE branch, both with and without
    `session_token`): when `caps.agent_code == None`, `save_to_db` omits **both** the
    dedicated `agent_code = ?` column assignment and `$.agent_code` from `JSON_SET`
    (and `BotOnboarding::ensure_bot` also carries forward any existing `agent_code`
    binding), so repeated `POST /admin/bots/{bot_uuid}/ensure`, stale capability
    snapshots, or routine reconnect/save writes preserve both column and JSON in sync
    without clearing an already-backfilled column or overwriting legacy JSON before
    Step 2 backfill completes.
  - **MySQL vs OceanBase verification boundary**: native MySQL CI
    (`full_mysql_migration_chain_applies_and_preserves_history`) captures the exact
    SQL emitted by `PersistentBotRepo` for the `EXPLAIN` plan gate and verifies that
    conditional `JSON_SET` keeps `JSON_TYPE(bot_info) = 'OBJECT'` without stringifying
    or dropping sibling keys and reads back consistently. Because `bot_info_json_set`
    retains the legacy mixed-type `CASE ... THEN bot_info ELSE JSON_OBJECT() END`
    expression (migrating legacy non-Card paths is out of scope for this PR) and CI
    runs native MySQL rather than OceanBase, OceanBase-specific `CASE` coercion under
    conditional `JSON_SET` is not directly exercised in CI and should be spot-checked
    on staging/pre OceanBase (`JSON_TYPE(bot_info) = 'OBJECT'`) before prod rollout.
- **WS reconnect self-healing (unaffiliated Bots only)**: because `decode_registry_row`
  now returns `None` (with a `column_missing_legacy_json` warning) instead of falling
  back to `bot_info.agent_code`, `ws_dispatch::AgentCredentialBackfill` can self-heal
  **unaffiliated (non-Provider)** unbackfilled rows when the Bot reconnects with
  **both** a non-empty `agent_token` and a non-empty `agent_code_header`.
  **Provider-affiliated** unbackfilled rows (rows with `provider_id` or a
  `bcs_provider_bot_bindings` record) **cannot** self-heal via WS reconnect:
  `BotCore::save_to_storage` enforces `protect_provider_identity`, which rejects
  changing `saved.capabilities.agent_code` (`None`) to `Some(...)` with
  `Unauthorized("Provider Bot parent identity is immutable")`. All Provider-affiliated
  unbackfilled rows **must** be backfilled via Step 2 controlled SQL before deployment.
- **No DDL / migration is required**: `bcs_bots.agent_code`, `is_deleted NOT NULL DEFAULT 0`,
  and `actor_kind NOT NULL DEFAULT 'bot'` already exist in both schemas, along with
  `idx_agent_code` on MySQL/OceanBase (`migrations/mysql/001_init_schema.sql`) and
  `idx_bots_agent_code` on SQLite (`bcs-db-migrations/src/migrations/baseline.rs`).

---

## Step 1: Pre-Deployment Verification SQL (Mandatory Gate)

Run the following read-only checks on **every** target database and environment
(`prod`, `pre`, and any standalone deployments) **before** deploying the new BCS binary.

### 1A. MySQL / OceanBase

> **Important MySQL / OceanBase Pitfall (`JSON_UNQUOTE` of JSON `null` and invalid JSON)**
>
> On **whole-document INSERT**, `BotInfo.agent_code` uses
> `#[serde(default, skip_serializing_if = "Option::is_none")]`, so `None` omits the
> `"agent_code"` key from `bot_info` rather than writing JSON `null`. However,
> **historical UPDATE paths** (before conditional `JSON_SET` omitted `$.agent_code`
> on `None`) or legacy/external writers could still have stored `"agent_code": null`
> in `bot_info`.
> In MySQL / OceanBase:
> - `JSON_EXTRACT('{"agent_code": null}', '$.agent_code')` returns a JSON `null`
>   value, which is **SQL `IS NOT NULL`**.
> - `JSON_UNQUOTE(JSON_EXTRACT('{"agent_code": null}', '$.agent_code'))` returns
>   the 4-character string **`'null'`** (non-empty and SQL `IS NOT NULL`).
> - Calling `JSON_EXTRACT` on malformed/non-JSON `bot_info` text raises error 3141.
>
> Always guard with `JSON_VALID(bot_info)` and filter with
> `JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'`
> (and exclude `''` / `'null'`) so JSON `null` or corrupt rows are handled safely.

```sql
-- 1. Residual JSON-only rows that the old SQL fallback could match (MUST be 0 across all envs)
SELECT COUNT(*) AS residual_json_only_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND JSON_VALID(bot_info)
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('', 'null');

-- 2. Sanity check: non-NULL JSON_TYPE other than 'NULL' (MUST be 0)
SELECT COUNT(*) AS unexpected_json_type_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND JSON_VALID(bot_info)
  AND JSON_EXTRACT(bot_info, '$.agent_code') IS NOT NULL
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) != 'NULL';

-- 3. Column vs JSON value mismatches (informational: does not block rollout;
--    runtime lookup uses the dedicated column, and mismatches only affect
--    control-plane display fallback if column becomes NULL on rollback)
SELECT COUNT(*) AS col_json_mismatch_rows
FROM bcs_bots
WHERE agent_code IS NOT NULL
  AND JSON_VALID(bot_info)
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

### 1B. SQLite (Standalone / Local Mode)

SQLite uses `json_valid(bot_info)`, `json_type(bot_info, '$.agent_code') = 'text'`,
`json_extract(bot_info, '$.agent_code')`, and the baseline index name is
**`idx_bots_agent_code`** (not `idx_agent_code`):

```sql
-- 1. Residual JSON-only rows that the old SQL fallback could match (MUST be 0)
SELECT COUNT(*) AS residual_json_only_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND json_valid(bot_info) = 1
  AND json_type(bot_info, '$.agent_code') = 'text'
  AND json_extract(bot_info, '$.agent_code') NOT IN ('', 'null');

-- 2. Sanity check: non-NULL json_type other than 'null' (MUST be 0)
SELECT COUNT(*) AS unexpected_json_type_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND json_valid(bot_info) = 1
  AND json_type(bot_info, '$.agent_code') IS NOT NULL
  AND json_type(bot_info, '$.agent_code') != 'null';

-- 3. Column vs JSON value mismatches (informational: does not block rollout;
--    only affects control-plane display fallback if column != JSON)
SELECT COUNT(*) AS col_json_mismatch_rows
FROM bcs_bots
WHERE agent_code IS NOT NULL
  AND json_valid(bot_info) = 1
  AND json_type(bot_info, '$.agent_code') = 'text'
  AND json_extract(bot_info, '$.agent_code') != ''
  AND agent_code != json_extract(bot_info, '$.agent_code');

-- 4. Empty/literal-'null' column values & NOT NULL invariant checks (MUST be 0)
SELECT COUNT(*) AS bad_column_rows
FROM bcs_bots
WHERE agent_code IN ('', 'null')
   OR is_deleted IS NULL
   OR actor_kind IS NULL;

-- 5. Confirm idx_bots_agent_code exists on bcs_bots
PRAGMA index_list('bcs_bots');
-- Optional: inspect indexed columns
PRAGMA index_info('idx_bots_agent_code');
```

---

## Step 2: Backfill SQL (Only if Step 1 Count > 0)

If any environment reports `residual_json_only_rows > 0`, execute a reviewed
data-correction work order **before** deploying the new binary.

### 2A. MySQL / OceanBase

```sql
-- Preview affected rows first
SELECT id, env, bot_uuid, is_deleted, actor_kind,
       JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) AS target_agent_code
FROM bcs_bots
WHERE agent_code IS NULL
  AND JSON_VALID(bot_info)
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('', 'null');

-- Backfill dedicated column (idempotent)
-- For large tables, batch by primary key `id` window (e.g. 1,000–5,000 rows per
-- transaction) using `AND id >= <start_id> AND id < <end_id>` to avoid long row
-- locks and replication lag.
UPDATE bcs_bots
SET agent_code = JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))
WHERE agent_code IS NULL
  AND JSON_VALID(bot_info)
  AND JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
  AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('', 'null');
```

### 2B. SQLite (Standalone / Local Mode)

```sql
-- Preview affected rows first
SELECT id, env, bot_uuid, is_deleted, actor_kind,
       json_extract(bot_info, '$.agent_code') AS target_agent_code
FROM bcs_bots
WHERE agent_code IS NULL
  AND json_valid(bot_info) = 1
  AND json_type(bot_info, '$.agent_code') = 'text'
  AND json_extract(bot_info, '$.agent_code') NOT IN ('', 'null');

-- Backfill dedicated column (idempotent)
UPDATE bcs_bots
SET agent_code = json_extract(bot_info, '$.agent_code')
WHERE agent_code IS NULL
  AND json_valid(bot_info) = 1
  AND json_type(bot_info, '$.agent_code') = 'text'
  AND json_extract(bot_info, '$.agent_code') NOT IN ('', 'null');
```

Re-run Step 1 verification SQL and confirm `residual_json_only_rows = 0` before proceeding.

---

## Step 3: Post-Deployment Monitoring Checklist

After deploying the new BCS binary, monitor the following signals for at least 30 minutes:

1. **Query Plan & Latency (MySQL / OceanBase)**
   - Confirm the new `load_agent_bots` and `load_agent_registration` SQL IDs use
     `idx_agent_code` (no `FULL TABLE SCAN` / `PRIMARY` scan, no stale plan outline).
   - Watch specifically for **`idx_bot_a2a_refresh(env, is_deleted, bot_uuid)`**
     preempting `idx_agent_code` on `load_agent_bots` queries that carry
     `ORDER BY b.bot_uuid LIMIT N`: if optimizer statistics are stale or `agent_code`
     selectivity is misestimated, MySQL/OceanBase may choose `idx_bot_a2a_refresh` to
     satisfy the `ORDER BY` and scan large ranges of `bcs_bots`. Run `ANALYZE TABLE bcs_bots`
     if `idx_bot_a2a_refresh` appears in `EXPLAIN` instead of `idx_agent_code`.
   - Confirm `bcs-observability.log` latency for `load_agent_bots` drops to single-digit ms
     and per-execution scanned rows drop by >99%.
2. **Authentication & Lookup Error Rates**
   - `GET /api/v1/collaboration/bots/me` `registration_status = "unregistered"` ratio
     (watch for unexpected spikes indicating missed backfill).
   - **`403 Forbidden`** rate on `GET /api/v1/collaboration/bots/me` for AgentPass Actor
     resolution failures (`"Actor does not belong to this AgentPass"` or
     `"ActorRequired: parent AgentPass requires a Bot Actor"`, mapped from
     `ServiceError::Unauthorized` to `403` in `bcs-app-bot/src/bot_self.rs:81`).
   - **`401 Unauthorized`** rate on `GET /api/v1/collaboration/bots/me` for static-token
     authentication failures (mapped in `bcs-app-bot/src/bot_self.rs:60`) or invalid JWTs.
   - Static-token authentication responses with empty `agent_code` on AgentPass-bound Bots.
   - `bcs.log` warning count for `source="column_missing_legacy_json"` (expected: `0`).

---

## Step 4: Rollback / Revert Procedure

This change introduces **no database schema migration** and makes **no destructive writes**
(routine UPDATEs and repeated `POST /admin/bots/{bot_uuid}/ensure` calls with
`caps.agent_code == None` preserve both the dedicated `agent_code` column and
`bot_info.$.agent_code` in sync).
If an unexpected environment exhibits unbackfilled rows after rollout:

1. **Single-commit revert**: revert this PR's squashed commit (or roll back the BCS
   binary to the prior release) to immediately restore the legacy JSON fallback read path.
2. Complete Step 2 backfill on the affected environment and verify Step 1 returns `0`
   before re-deploying.
