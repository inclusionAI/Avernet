-- Apply once to existing installations before building platform-auto timelines.
ALTER TABLE ac_todo_stage_instance
    MODIFY COLUMN stage_key VARCHAR(256) NOT NULL COMMENT
    '模板阶段键；平台代理保存实际 DSL Stage 名';
ALTER TABLE ac_todo_progress_cursor
    MODIFY COLUMN stage_code VARCHAR(256) NOT NULL COMMENT
    '运行时阶段名；平台代理保存实际 DSL Stage 名';
ALTER TABLE ac_todo_progress_step
    MODIFY COLUMN stage_code VARCHAR(256) NOT NULL COMMENT
    '运行时阶段名；平台代理保存实际 DSL Stage 名';
