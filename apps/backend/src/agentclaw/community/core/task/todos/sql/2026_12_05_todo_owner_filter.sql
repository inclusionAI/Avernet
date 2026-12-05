-- Materialize the Todo owner projection used by the list column so the owner
-- filter can use an indexed equality/IN predicate instead of JSON substring
-- matching. The projection prefers the first human `todo_owner` binding and
-- falls back to `created_by`, mirroring TodoModel._owner_projection().
--
-- Rolling-deploy note: old writers keep inserting owner_user_id='' until every
-- instance runs the new code. Re-run 2026_12_05_todo_owner_filter_backfill.sql
-- after rollout to close that window; the list filter also has a transitional
-- fallback for empty values.

ALTER TABLE `ac_todo`
    ADD COLUMN `owner_user_id` varchar(256) NOT NULL DEFAULT ''
        COMMENT '负责人用户ID快照：todo_owner 人类参与者，缺省回退 created_by',
    ADD INDEX `idx_todo_space_owner`
        (`avernet_tenant`, `env`, `space_id`, `owner_user_id`, `gmt_create`, `id`);

UPDATE `ac_todo`
SET `owner_user_id` = COALESCE(
    NULLIF(
        CASE
            WHEN JSON_UNQUOTE(
                JSON_EXTRACT(
                    `participant_bindings_json`,
                    CONCAT(
                        '$[',
                        CAST(
                            SUBSTRING_INDEX(
                                SUBSTRING_INDEX(
                                    JSON_UNQUOTE(
                                        JSON_SEARCH(
                                            `participant_bindings_json`,
                                            'one',
                                            'todo_owner',
                                            NULL,
                                            '$[*].key'
                                        )
                                    ),
                                    '[',
                                    -1
                                ),
                                ']',
                                1
                            ),
                            UNSIGNED
                        ),
                        '].subject_type'
                    )
                )
            ) = 'human'
            THEN TRIM(
                JSON_UNQUOTE(
                    JSON_EXTRACT(
                        `participant_bindings_json`,
                        CONCAT(
                            '$[',
                            CAST(
                                SUBSTRING_INDEX(
                                    SUBSTRING_INDEX(
                                        JSON_UNQUOTE(
                                            JSON_SEARCH(
                                                `participant_bindings_json`,
                                                'one',
                                                'todo_owner',
                                                NULL,
                                                '$[*].key'
                                            )
                                        ),
                                        '[',
                                        -1
                                    ),
                                    ']',
                                    1
                                ),
                                UNSIGNED
                            ),
                            '].subject_id'
                        )
                    )
                )
            )
        END,
        ''
    ),
    `created_by`
);

UPDATE `ac_todo`
SET `owner_user_id` = `created_by`
WHERE `owner_user_id` = '';
