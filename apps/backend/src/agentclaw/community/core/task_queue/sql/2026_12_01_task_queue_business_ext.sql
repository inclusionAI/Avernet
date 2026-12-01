-- Add before deploying workers that read/write business_ext.
-- Existing rows remain NULL and begin a fresh scan; payload is never rewritten.
-- Apply once to existing tables only; fresh installs use 2026_09_06_task_queue.sql.
ALTER TABLE `ac_task_queue`
  ADD COLUMN `business_ext` text DEFAULT NULL
    COMMENT 'JSON business progress; NULL = no checkpoint' AFTER `payload`;
