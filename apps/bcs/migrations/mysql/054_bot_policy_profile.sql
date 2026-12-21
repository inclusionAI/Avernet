-- 054_bot_policy_profile.sql — key profiles by name, not by the default flag.
--
-- Stop writers for this index swap. Keep the published index name.
--
-- External executors must check for reserved names and duplicate keys first
-- (see migrations/README.md). Use the same collation as the new index:
--   SELECT id FROM permission_profiles WHERE name='bot_policy' LIMIT 1;
-- Do not reinterpret an existing template as an owner policy.
ALTER TABLE permission_profiles
  DROP INDEX uk_profile_bot_env_default,
  ADD UNIQUE KEY uk_profile_bot_env_default (bot_id, env, name, status);
