-- Provision before installing the run recovery launch-origin writer.
-- No backfill: historical origin routing fields are mutable.
ALTER TABLE flow_runs ADD COLUMN launch_origin_json TEXT NULL DEFAULT NULL COMMENT 'Original Bot and session from trusted engine registration; no credentials';
