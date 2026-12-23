-- 051_bot_policy_profile.sql — one profile per name and status, as in MySQL.
-- Keep the index name so the legacy IF NOT EXISTS bootstrap cannot recreate
-- the old active-only key. The runner checks the reserved name in the same
-- transaction; duplicate names roll back the whole index swap.
DROP INDEX IF EXISTS uk_profile_bot_env_default;
CREATE UNIQUE INDEX uk_profile_bot_env_default ON permission_profiles(bot_id, env, name, status);
