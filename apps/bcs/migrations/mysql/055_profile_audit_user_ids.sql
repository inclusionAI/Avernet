-- Provider Owner IDs may contain up to 128 bytes. Preserve the full operator
-- for both a first PATCH and subsequent writes. SQLite uses unbounded TEXT.
ALTER TABLE permission_profiles
  MODIFY COLUMN created_by VARCHAR(128) NOT NULL COMMENT '创建者（默认 profile 为 system）',
  MODIFY COLUMN updated_by VARCHAR(128) DEFAULT NULL COMMENT '最近修订者（NULL 表示无人改过）';
