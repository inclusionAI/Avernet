-- Todo workbench lists are ordered by business update time, newest first.
-- The covering indexes keep space-scoped and status-filtered pagination
-- efficient while the primary key provides a stable secondary order.

ALTER TABLE `ac_todo`
  ADD INDEX `idx_todo_space_updated`
    (`avernet_tenant`, `env`, `space_id`, `gmt_modified`, `id`);

ALTER TABLE `ac_todo`
  ADD INDEX `idx_todo_space_status_updated`
    (`avernet_tenant`, `env`, `space_id`, `status`, `gmt_modified`, `id`);
