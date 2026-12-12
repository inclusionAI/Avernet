-- One-time MySQL/MariaDB expansion; apply before starting the new BaaS binary.
-- Concurrency accounting is keyed by (bot_id, lifecycle_stage): draft/verify get
-- independent buckets, online/eval/all/unknown share the online bucket.
ALTER TABLE `baas_bot_run_queue`
  ADD COLUMN `lifecycle_stage` varchar(16) NOT NULL DEFAULT 'online'
    COMMENT '并发记账阶段：draft/verify/online',
  ADD KEY `idx_status_env_bot_stage_created`
    (`status`, `env`, `bot_id`, `lifecycle_stage`, `gmt_create`);
