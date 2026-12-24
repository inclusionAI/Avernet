-- One follow relation per (tenant, env, Todo, user). Owner attribution stays in
-- ac_todo.participant_bindings_json; this table stores only follower identity.
CREATE TABLE IF NOT EXISTS `ac_todo_follower` (
    `id`                  bigint(20)   NOT NULL AUTO_INCREMENT COMMENT '内部主键',
    `avernet_tenant`      varchar(64)  NOT NULL DEFAULT 'teamclaw' COMMENT '租户分区',
    `env`                 varchar(20)  NOT NULL COMMENT '环境分区',
    `todo_id`             varchar(64)  NOT NULL COMMENT '被关注的待办标识',
    `user_id`             varchar(256) NOT NULL COMMENT '关注人唯一身份',
    `user_name_snapshot`  varchar(256) DEFAULT NULL COMMENT '关注人姓名快照',
    `origin`              varchar(32)  NOT NULL COMMENT 'manual/dima_creator/dima_participant/owner',
    `status`              varchar(16)  NOT NULL COMMENT 'active/canceled',
    `created_by`          varchar(256) NOT NULL COMMENT '创建该关注关系的操作者',
    `gmt_create`          timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    `gmt_modified`        timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_todo_follower_tenant_env_todo_user` (`avernet_tenant`, `env`, `todo_id`, `user_id`),
    KEY `idx_todo_follower_user` (`avernet_tenant`, `env`, `user_id`, `status`, `gmt_modified`, `id`),
    KEY `idx_todo_follower_todo` (`avernet_tenant`, `env`, `todo_id`, `status`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='待办关注者关系表';
