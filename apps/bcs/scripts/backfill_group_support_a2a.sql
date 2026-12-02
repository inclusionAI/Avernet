-- Operator-only cutover step, not a numbered migration. Bind the target env.
-- Run once with group writes paused, before administrators can change the switch.
-- Record completion per environment outside the database; never replay in live traffic.
UPDATE bcs_groups
SET support_a2a = 1
WHERE env = ? AND group_kind = 'normal' AND visibility = 'public' AND support_a2a = 0
  AND EXISTS (
    SELECT 1 FROM bcs_schema_migrations WHERE name = 'group_support_a2a'
      AND ((dialect = 'sqlite' AND version = 53 AND checksum = 'eba583769a44d1d97ee57371ac13136fbbbb04ac4606123d3b7aa1c61a72b1a2')
        OR (dialect = 'mysql' AND version = 56 AND checksum = '060923f6ed19bbf5962e99d1fdba539a7bf01f4d214a793406838620f83a7a30'))
  )
  AND NOT EXISTS (
    SELECT 1 FROM bcs_schema_migrations WHERE name = 'group_a2a_publication'
      AND ((dialect = 'sqlite' AND version = 52) OR (dialect = 'mysql' AND version = 55))
  );
