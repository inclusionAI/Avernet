-- Apply before deploying readers or writers of reference runtime notices.
ALTER TABLE ac_skill_center_reference_item
  ADD COLUMN runtime_notice_code VARCHAR(128) NULL;
