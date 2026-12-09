-- Separate Harness registration ownership from graph writer ownership.
-- This prevents graph saves from taking over the Harness patrol lease.
ALTER TABLE `task_info`
    ADD COLUMN `harness_owner` varchar(256) DEFAULT NULL COMMENT 'Harness patrol lease owner';
