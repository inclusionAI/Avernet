-- 054_bot_policy_profile.sql — reserve a separate non-default slot for the
-- dedicated bot-policy permission profile.
--
-- Run this migration inside a write-stop window: the single atomic ALTER swaps
-- the unique key shape for permission_profiles. `bot_policy_slot` is a virtual
-- generated column; it is never supplied by business INSERTs and never appears
-- in JSON. It only participates in the unique key.
--
-- Pre-check before executing (also required for `bcs-admin migrate --emit-sql`
-- consumers; see migrations/README.md):
--   SELECT id FROM permission_profiles
--   WHERE CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) LIMIT 1;
-- Stop when this returns any row: a pre-existing bot_policy profile name is a
-- reserved-name conflict that must be resolved before the ALTER.
--
-- `bcs-admin migrate --apply` re-checks the live index/column shape through
-- the guarded needs_ddl path and records the version without replaying DDL
-- when the target shape is already present.
ALTER TABLE permission_profiles
  DROP INDEX uk_profile_bot_env_default,
  ADD COLUMN bot_policy_slot TINYINT GENERATED ALWAYS AS
    (CASE WHEN is_default=0 AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY)
          THEN 1 ELSE 0 END) VIRTUAL,
  ADD UNIQUE KEY uk_profile_bot_env_default(bot_id,env,is_default,status,bot_policy_slot);
