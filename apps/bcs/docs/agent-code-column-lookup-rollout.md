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
    dedicated `agent_code = ?` column assignment and `$.agent_code` from `JSON_SET`.
    `POST /admin/bots/{bot_uuid}/ensure` omits the cached `agent_code` when
    registering the Bot. For ordinary unaffiliated Bots, this preserves a newer
    binding written by another node and leaves legacy JSON intact until Step 2.
    Provider identity checks still apply.
  - **MySQL vs OceanBase verification boundary**: native MySQL CI
    (`full_mysql_migration_chain_applies_and_preserves_history`) captures the exact
    SQL emitted by `PersistentBotRepo` for the `EXPLAIN` plan gate and verifies that
    conditional `JSON_SET` keeps `JSON_TYPE(bot_info) = 'OBJECT'` without stringifying
    or dropping sibling keys. Registry saves reuse the AgentCard builder from
    #4706. It selects object text (including legacy string-wrapped objects) in
    a text-only CASE and parses the result before JSON_SET. CI tests the shared
    SQL on MySQL. For an OceanBase staging check, save with identity omitted
    both with and without a session token, then verify the root is an OBJECT,
    the summary changed, and the column, JSON identity and private siblings
    match the pre-write snapshot.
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

Apply the same rules on both engines. Checks 1, 2 and 4 must return zero
before rollout. Check 3 reports differences for review. Check 5 must show
the named index on `agent_code`.

- SQL NULL permits backfill. An explicit empty column (`''`) is a legal
  registration value. Preserve it even if JSON contains an older code.
- Missing JSON keys, SQL NULL documents, JSON null and the empty JSON string
  represent no identity. Leave them alone. Check the JSON type before
  unquoting because MySQL renders JSON null as the text `null`.
- Only copy nonblank JSON strings into SQL NULL columns, byte for byte.
  Treat the exact lowercase string `"null"` as ambiguous. Never automatically
  copy it or a whitespace-only value. Check 2 blocks these legacy candidates,
  malformed JSON and unexpected identity types. Check 4 blocks ambiguous or
  blank nonempty columns. Verify ownership against the registration source
  and correct such rows under a reviewed work order before proceeding.
  For confirmed absence, remove the legacy key and use SQL NULL or the
  explicitly registered empty column. Never infer ownership by trimming.
- MySQL uses a whitespace character class and byte comparisons to avoid
  case folding and space padding. SQLite lists Unicode White_Space code
  points explicitly because its default trim removes only ordinary spaces.

### 1A. MySQL / OceanBase

```sql
-- 1. Residual JSON-only identities
SELECT COUNT(*) AS residual_json_only_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND CASE WHEN json_valid(bot_info) THEN
       JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
       AND hex(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))) <> hex('null')
       AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) REGEXP '[^[:space:]]'
      ELSE 0 END;

-- 2. Legacy candidates requiring manual review
SELECT COUNT(*) AS review_json_rows
FROM bcs_bots
WHERE agent_code IS NULL AND bot_info IS NOT NULL
  AND CASE WHEN json_valid(bot_info) THEN
       JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT IN ('STRING', 'NULL')
       OR (JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
           AND length(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))) > 0 AND (hex(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))) = hex('null')
         OR JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) NOT REGEXP '[^[:space:]]'))
      ELSE 1 END;

-- 3. Informational mismatches
SELECT COUNT(*) AS col_json_mismatch_rows
FROM bcs_bots
WHERE agent_code IS NOT NULL
  AND CASE WHEN json_valid(bot_info) THEN
       JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
       AND length(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))) > 0
       AND hex(agent_code) <> hex(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')))
      ELSE 0 END;

-- 4. Invalid dedicated values or broken schema invariants
SELECT COUNT(*) AS bad_column_rows
FROM bcs_bots
WHERE (length(agent_code) > 0 AND (hex(agent_code) = hex('null')
         OR agent_code NOT REGEXP '[^[:space:]]'))
   OR is_deleted IS NULL OR actor_kind IS NULL;

-- 5. Verify the index
SHOW INDEX FROM bcs_bots WHERE Key_name = 'idx_agent_code';
```

### 1B. SQLite

```sql
-- 1. Residual JSON-only identities
SELECT COUNT(*) AS residual_json_only_rows
FROM bcs_bots
WHERE agent_code IS NULL
  AND CASE WHEN json_valid(bot_info) THEN
       json_type(bot_info, '$.agent_code') = 'text'
       AND hex(json_extract(bot_info, '$.agent_code')) <> hex('null')
       AND trim(json_extract(bot_info, '$.agent_code'), char(9,10,11,12,13,32,133,160,5760,
          8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)) <> ''
      ELSE 0 END;

-- 2. Legacy candidates requiring manual review
SELECT COUNT(*) AS review_json_rows
FROM bcs_bots
WHERE agent_code IS NULL AND bot_info IS NOT NULL
  AND CASE WHEN json_valid(bot_info) THEN
       json_type(bot_info, '$.agent_code') NOT IN ('text', 'null')
       OR (json_type(bot_info, '$.agent_code') = 'text'
           AND length(json_extract(bot_info, '$.agent_code')) > 0 AND (hex(json_extract(bot_info, '$.agent_code')) = hex('null')
         OR trim(json_extract(bot_info, '$.agent_code'), char(9,10,11,12,13,32,133,160,5760,
          8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)) = ''))
      ELSE 1 END;

-- 3. Informational mismatches
SELECT COUNT(*) AS col_json_mismatch_rows
FROM bcs_bots
WHERE agent_code IS NOT NULL
  AND CASE WHEN json_valid(bot_info) THEN
       json_type(bot_info, '$.agent_code') = 'text'
       AND length(json_extract(bot_info, '$.agent_code')) > 0
       AND hex(agent_code) <> hex(json_extract(bot_info, '$.agent_code'))
      ELSE 0 END;

-- 4. Invalid dedicated values or broken schema invariants
SELECT COUNT(*) AS bad_column_rows
FROM bcs_bots
WHERE (length(agent_code) > 0 AND (hex(agent_code) = hex('null')
         OR trim(agent_code, char(9,10,11,12,13,32,133,160,5760,
          8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)) = ''))
   OR is_deleted IS NULL OR actor_kind IS NULL;

-- 5. Verify the index
PRAGMA index_info('idx_bots_agent_code');
```

## Step 2: Controlled backfill

After resolving checks 2 and 4, preview check 1 candidates. Obtain a reviewed
work order before applying the UPDATE. For large tables add the same primary
key window to preview and UPDATE (1,000–5,000 rows per transaction).

### 2A. MySQL / OceanBase

```sql
SELECT id, env, bot_uuid, is_deleted, actor_kind, JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) AS target_agent_code
FROM bcs_bots
WHERE agent_code IS NULL
  AND CASE WHEN json_valid(bot_info) THEN
       JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
       AND hex(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))) <> hex('null')
       AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) REGEXP '[^[:space:]]'
      ELSE 0 END;

UPDATE bcs_bots
SET agent_code = JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))
WHERE agent_code IS NULL
  AND CASE WHEN json_valid(bot_info) THEN
       JSON_TYPE(JSON_EXTRACT(bot_info, '$.agent_code')) = 'STRING'
       AND hex(JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code'))) <> hex('null')
       AND JSON_UNQUOTE(JSON_EXTRACT(bot_info, '$.agent_code')) REGEXP '[^[:space:]]'
      ELSE 0 END;
```

### 2B. SQLite

```sql
SELECT id, env, bot_uuid, is_deleted, actor_kind, json_extract(bot_info, '$.agent_code') AS target_agent_code
FROM bcs_bots
WHERE agent_code IS NULL
  AND CASE WHEN json_valid(bot_info) THEN
       json_type(bot_info, '$.agent_code') = 'text'
       AND hex(json_extract(bot_info, '$.agent_code')) <> hex('null')
       AND trim(json_extract(bot_info, '$.agent_code'), char(9,10,11,12,13,32,133,160,5760,
          8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)) <> ''
      ELSE 0 END;

UPDATE bcs_bots
SET agent_code = json_extract(bot_info, '$.agent_code')
WHERE agent_code IS NULL
  AND CASE WHEN json_valid(bot_info) THEN
       json_type(bot_info, '$.agent_code') = 'text'
       AND hex(json_extract(bot_info, '$.agent_code')) <> hex('null')
       AND trim(json_extract(bot_info, '$.agent_code'), char(9,10,11,12,13,32,133,160,5760,
          8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)) <> ''
      ELSE 0 END;
```

Re-run all Step 1 checks before deploying. A second UPDATE must affect zero rows.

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
