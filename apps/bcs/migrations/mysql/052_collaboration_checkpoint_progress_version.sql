ALTER TABLE bcs_collaboration_delivery_checkpoints
    ADD COLUMN progress_version BIGINT NOT NULL DEFAULT 0;
