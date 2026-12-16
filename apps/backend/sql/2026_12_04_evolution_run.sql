-- Offline evolution run and single current stage journal.
-- Dialect: OceanBase (MySQL mode); `GLOBAL` marks secondary indexes as global.
-- ORM: core/evolution_runs/orm.py (the two must agree column for column; test-pinned).
CREATE TABLE IF NOT EXISTS `ac_evolution_run` (
  `id`             varchar(32) NOT NULL COMMENT 'Run 唯一标识（uuid4 hex）',
  `scope`          varchar(64) NOT NULL COMMENT 'Bot 作用域键（env/tenant/entity_id/bot_id 哈希）',
  `submission`     varchar(64) NOT NULL COMMENT '幂等提交键（scope/operator/request_key 哈希）',
  `fingerprint`    varchar(64) NOT NULL COMMENT '提交请求体指纹哈希',
  `created`        bigint(20)  NOT NULL COMMENT '创建时间戳（Unix 秒）',
  `deadline`       bigint(20)  NOT NULL COMMENT '硬超时截止时间戳（Unix 秒）',
  `state`          varchar(20) NOT NULL COMMENT '运行状态: queued/running/committing/completed/failed/cancelled/expired',
  `fence`          varchar(32) NOT NULL COMMENT '乐观锁防重令牌（uuid4 hex）',
  `payload`        json        NOT NULL COMMENT 'Run 快照、阶段事件、候选与人工审批 JSON',
  `gmt_create`     timestamp   NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `gmt_modified`   timestamp   NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '修改时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_evolution_run_submission` (`submission`) GLOBAL,
  KEY `idx_evolution_run_ready` (`scope`, `state`, `created`) GLOBAL
) DEFAULT CHARSET = utf8mb4
  COMMENT = 'Bot Evolution 离线运行与当前阶段状态表';
