-- Install before enabling Entry registration. No historical backfill.
CREATE TABLE IF NOT EXISTS task_collet_binding (
  id BIGINT NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw' COMMENT '数据隔离租户标识',
  env VARCHAR(32) NOT NULL COMMENT '运行环境',
  executor_app VARCHAR(32) NOT NULL COMMENT '负责任务执行与状态同步的应用标识',
  task_id VARCHAR(128) NOT NULL COMMENT '用户目标对应的产品任务ID',
  round_no INT NOT NULL COMMENT '任务执行轮次，从1开始',
  request_key VARCHAR(64) NOT NULL COMMENT '任务登记请求的幂等键',
  intent_digest VARCHAR(64) NOT NULL COMMENT '登记意图摘要，用于校验重复请求的一致性',
  collet_id BIGINT UNSIGNED NULL COMMENT '协作执行实例ID，实例创建前为空',
  revision BIGINT NOT NULL DEFAULT 0 COMMENT '已同步至任务图的协作执行实例版本号',
  active BOOLEAN NOT NULL DEFAULT TRUE COMMENT '是否为当前有效绑定',
  wake_key VARCHAR(64) NULL COMMENT '原会话唤醒消息的幂等键',
  wake_sent BOOLEAN NOT NULL DEFAULT FALSE COMMENT '原会话唤醒消息是否已成功投递',
  lease_until BIGINT NOT NULL DEFAULT 0 COMMENT '唤醒投递租约到期时间，Unix秒时间戳，0表示无租约',
  gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '记录创建时间',
  gmt_modify TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '记录最后修改时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_task_collet_request (avernet_tenant, env, request_key),
  UNIQUE KEY uk_task_collet_owner (avernet_tenant, env, collet_id),
  UNIQUE KEY uk_task_collet_round (task_id, round_no),
  KEY idx_task_collet_active (avernet_tenant, env, executor_app, active, id)
) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='产品任务与协作执行实例绑定表';
