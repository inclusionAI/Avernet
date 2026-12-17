CREATE TABLE bcs_chat_dist_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  env TEXT NOT NULL,
  session_id TEXT NOT NULL,
  bot_uuid TEXT NOT NULL,
  dist_session_id TEXT NOT NULL,
  gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (env, session_id, bot_uuid)
);

ALTER TABLE bcs_chat_runs ADD COLUMN dist_task_id TEXT;
ALTER TABLE bcs_chat_runs ADD COLUMN dist_route TEXT;
CREATE UNIQUE INDEX uk_chat_dist_active ON bcs_chat_runs(env, bot_uuid, session_key)
  WHERE dist_route IS NOT NULL AND delivery_id IS NULL AND state IN ('pending','submitted','running');
