-- Physical prerequisite of 052 on MySQL/InnoDB. Only the non-unique lookup
-- index uses prefixes (4 * (96 + 96 + 96 + 16 + 256) = 2240 bytes).
-- The full identities, primary key, data, and comparison predicates are unchanged.
-- Retained installations with a supported existing table are not rebuilt.
CREATE TABLE IF NOT EXISTS bcs_fsm_task_archives (
    archive_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    scope_tenant VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    scope_principal VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    group_id VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    sid VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    tid VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    round_generation BIGINT UNSIGNED NOT NULL,
    state VARCHAR(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    request_digest VARCHAR(71) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    result_digest VARCHAR(71) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    result_key VARCHAR(1024) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    commit_id VARCHAR(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin,
    archive_json LONGTEXT,
    budget_version BIGINT UNSIGNED,
    projection_digest VARCHAR(71) CHARACTER SET ascii COLLATE ascii_bin,
    measured_bytes BIGINT UNSIGNED NOT NULL DEFAULT 0,
    projection_fits TINYINT,
    proof_json LONGTEXT,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (archive_hash),
    KEY idx_fsm_task_archives_listing
        (scope_tenant(96), scope_principal(96), group_id(96), state, tid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
