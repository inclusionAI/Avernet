WITH selectors AS ({selectors}),
legacy_intents AS ({legacy}),
history_keys AS (
    SELECT delivery_id FROM bcs_message_deliveries
    WHERE env = ? ORDER BY delivery_id LIMIT {probe_limit}
),
overflow AS (SELECT 1 AS exceeded FROM history_keys LIMIT 1 OFFSET {history_limit}),
eligible AS (
    SELECT delivery_id FROM history_keys WHERE NOT EXISTS (SELECT 1 FROM overflow)
    LIMIT {history_limit}
),
projected AS (
    SELECT d.delivery_id, state_version, updated_at_ms,
           CASE WHEN flow_kind = 'task' AND {leg} = 'dispatch'
                THEN LOWER(REPLACE({task_id}, '-', '')) ELSE {rejected} END AS identity_key,
           CASE WHEN flow_kind = 'task' AND {leg} IN ('dispatch', 'result')
                THEN LOWER(REPLACE({intent_id}, 'bcs_intent_', '')) END AS intent_key,
           {uncertain} AS uncertain_key,
           CASE WHEN {rejected} IS NOT NULL THEN created_at_ms >= ?
                ELSE terminal_at_ms IS NULL OR terminal_at_ms >= ?
                     OR (status = 'expired' AND may_have_been_sent = 1) END AS retained
    FROM eligible k LEFT JOIN bcs_message_deliveries d
      ON d.env = ? AND d.delivery_id = k.delivery_id AND d.flow_kind IN ('task', 'system')
    LIMIT {history_limit}
),
handle_keys AS (
    SELECT delivery_id, state_version, updated_at_ms, identity_key, retained,
           identity_key AS handle_key, 0 AS pending FROM projected WHERE identity_key IS NOT NULL
    UNION ALL
    SELECT delivery_id, state_version, updated_at_ms, identity_key, retained,
           intent_key, 0 FROM projected WHERE intent_key IS NOT NULL
    UNION ALL
    SELECT delivery_id, state_version, updated_at_ms, uncertain_key, 1,
           uncertain_key, 1 FROM projected WHERE uncertain_key IS NOT NULL
),
matched AS (
    SELECT k.*, s.prefix_key, MIN(pending) OVER (PARTITION BY s.prefix_key, handle_key) AS only_pending
    FROM handle_keys k JOIN selectors s ON k.handle_key >= s.prefix_key AND k.handle_key < s.upper_key
),
versions AS (
    SELECT matched.*, ROW_NUMBER() OVER (
        PARTITION BY prefix_key, pending, identity_key
        ORDER BY state_version DESC, updated_at_ms DESC, delivery_id
    ) AS version_rank
    FROM matched
    WHERE retained = 1 AND identity_key IS NOT NULL AND
          (pending = 0 OR (only_pending = 1 AND NOT EXISTS (
               SELECT 1 FROM legacy_intents WHERE intent = matched.handle_key)))
),
candidates AS (
    SELECT delivery_id, ROW_NUMBER() OVER (
        PARTITION BY prefix_key, pending ORDER BY identity_key
    ) AS candidate_rank
    FROM versions WHERE version_rank = 1
),
result_keys AS (
    SELECT DISTINCT delivery_id, 0 AS exceeded FROM candidates WHERE candidate_rank <= 2
    UNION ALL SELECT NULL, exceeded FROM overflow
)
SELECT d.*, k.exceeded AS history_exceeded FROM result_keys k
LEFT JOIN bcs_message_deliveries d ON d.env = ? AND d.delivery_id = k.delivery_id
