ALTER TABLE bcs_groups ADD COLUMN support_a2a BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE bcs_groups SET support_a2a = 1 WHERE group_kind = 'normal' AND visibility = 'public';
