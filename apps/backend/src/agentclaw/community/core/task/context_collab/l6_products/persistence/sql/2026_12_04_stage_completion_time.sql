-- Persist the low-code completion event time on the product stage itself.
-- Todo state sync reads this value instead of the platform receive time.
ALTER TABLE `ac_context_collab_stage_rollout`
    ADD COLUMN `completed_at` datetime NULL
    COMMENT '低码完成事件时间（UTC）；报告未携带时为空'
    AFTER `artifacts`;
