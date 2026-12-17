CREATE TABLE bcs_chat_dist_sessions (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  env VARCHAR(64) NOT NULL,
  session_id VARCHAR(128) NOT NULL,
  bot_uuid VARCHAR(128) NOT NULL,
  dist_session_id VARCHAR(256) NOT NULL,
  gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_chat_dist_session (env, session_id, bot_uuid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

ALTER TABLE bcs_chat_runs
  ADD COLUMN dist_task_id VARCHAR(256) COLLATE utf8mb4_0900_bin NULL,
  ADD COLUMN dist_route TEXT COLLATE utf8mb4_0900_bin NULL,
  ADD UNIQUE KEY uk_chat_dist_active (
    (env COLLATE utf8mb4_0900_bin),
    (bot_uuid COLLATE utf8mb4_0900_bin),
    (CASE WHEN dist_route IS NOT NULL AND delivery_id IS NULL AND state IN ('pending','submitted','running')
      THEN session_key COLLATE utf8mb4_0900_bin END)
  );
