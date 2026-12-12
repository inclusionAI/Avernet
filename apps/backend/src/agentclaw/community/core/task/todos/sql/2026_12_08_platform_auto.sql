-- Apply once to existing installations before deploying writers/readers.
-- Historical Todos retain their manual execution selection; no runtime rewrite.
ALTER TABLE ac_todo
    ADD COLUMN mode VARCHAR(32) NOT NULL DEFAULT 'manual' COMMENT 'manual or platform_auto';
