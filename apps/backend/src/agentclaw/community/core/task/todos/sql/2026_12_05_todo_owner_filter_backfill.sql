-- Post-rollout idempotent backfill for Todo owner_user_id.
-- Re-run after every writer instance is on the new code; safe to run multiple times.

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
