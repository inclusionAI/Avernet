-- 051_bot_policy_profile.sql — give the dedicated bot-policy profile its own
-- non-default unique slot.
--
-- Before this migration the partial unique index keys
-- (bot_id, env, is_default) WHERE status='active', so one Bot/env can carry at
-- most one non-default profile: a second non-default row (the bot_policy
-- profile) collides. The replacement keeps the published index name and adds a
-- deterministic slot expression: a non-default row named exactly 'bot_policy'
-- sorts into its own slot, while the default row and every other non-default
-- profile keep slot 0. The unique key therefore admits exactly one default,
-- one bot_policy, and one arbitrary other non-default profile per Bot/env.
--
-- The bot_policy_profile migration body runs in one SQLite transaction after
-- a guard SELECT rejects a pre-existing reserved-name row. Historical DDL is
-- frozen; only the new migration body is registered here.
DROP INDEX IF EXISTS uk_profile_bot_env_default;
CREATE UNIQUE INDEX uk_profile_bot_env_default ON permission_profiles(
  bot_id, env, is_default, CASE WHEN is_default=0 AND name='bot_policy' THEN 1 ELSE 0 END
) WHERE status='active';
