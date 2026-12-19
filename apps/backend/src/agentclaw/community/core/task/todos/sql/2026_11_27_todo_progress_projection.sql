-- Persist five-minute incremental summaries for active Todo Product stages.

CREATE TABLE `ac_todo_progress_cursor` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `todo_id` varchar(64) NOT NULL,
  `stage_rollout_id` bigint NOT NULL,
  `stage_code` varchar(256) NOT NULL,
  `last_message_id` varchar(128) NOT NULL,
  `last_message_digest` varchar(64) NOT NULL,
  `previous_summary` text NOT NULL,
  `previous_ongoing` text NOT NULL,
  `last_seen_at` datetime NOT NULL,
  `env` varchar(20) NOT NULL,
  `avernet_tenant` varchar(64) NOT NULL DEFAULT 'teamclaw',
  `gmt_create` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `gmt_modified` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_todo_progress_cursor_scope` (`avernet_tenant`, `env`, `todo_id`, `stage_rollout_id`),
  KEY `idx_todo_progress_cursor_list` (`avernet_tenant`, `env`, `todo_id`, `stage_rollout_id`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Todo Product stage progress scan cursor';

CREATE TABLE `ac_todo_progress_step` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `progress_step_id` varchar(128) NOT NULL,
  `todo_id` varchar(64) NOT NULL,
  `stage_rollout_id` bigint NOT NULL,
  `stage_code` varchar(256) NOT NULL,
  `status` varchar(32) NOT NULL,
  `title` varchar(200) NOT NULL,
  `detail` text NOT NULL,
  `occurred_at` varchar(64) NOT NULL,
  `model_version` varchar(64) NOT NULL,
  `env` varchar(20) NOT NULL,
  `avernet_tenant` varchar(64) NOT NULL DEFAULT 'teamclaw',
  `gmt_create` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `gmt_modified` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_todo_progress_step_id` (`avernet_tenant`, `env`, `progress_step_id`),
  KEY `idx_todo_progress_step_list` (`avernet_tenant`, `env`, `todo_id`, `stage_rollout_id`, `gmt_create`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Incremental Todo Product progress sub-step';
