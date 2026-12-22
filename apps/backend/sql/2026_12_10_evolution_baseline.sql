-- Frozen Benchmark baselines and rolling active pointer per scope.
-- Dialect: OceanBase (MySQL mode); `GLOBAL` marks secondary indexes as global.
-- ORM: core/evolution_runs/baseline_orm.py (column-for-column parity test-pinned).
CREATE TABLE IF NOT EXISTS `ac_evolution_baseline` (
  `baseline_id`              varchar(64)  NOT NULL COMMENT '基线唯一标识（如 rsi-baseline-<ts>-<hex>）',
  `scope`                    varchar(64)  NOT NULL COMMENT 'Bot/项目作用域键（env/tenant/entity_id/bot_id 哈希）',
  `status`                   varchar(20)  NOT NULL COMMENT '基线状态: active/provisional/stale/retired',
  `source_run_id`            varchar(32)  NOT NULL COMMENT '产出该基线的 Run ID',
  `conditions_sha256`        varchar(64)  NOT NULL COMMENT '模型/题集/评测参数组合条件指纹 SHA-256',
  `target_revision`          varchar(128) DEFAULT NULL COMMENT '被测目标版本标识（如 Bot Genome revision_id 或主仓提交 SHA）',
  `target_meta`              json         DEFAULT NULL COMMENT '被测目标附加元数据（如多仓库 SHA 映射）',
  `bundle_sha256`            varchar(71)  DEFAULT NULL COMMENT '被测技能包整包内容哈希',
  `knowledge_overlay_sha256` varchar(71)  DEFAULT NULL COMMENT '被测 Knowledge overlay 组合哈希',
  `scheduled`                int(11)      NOT NULL COMMENT '计划评测总题数（固定分母）',
  `scored`                   int(11)      NOT NULL COMMENT '已完成判分题数',
  `resolved`                 int(11)      NOT NULL COMMENT '通过题数',
  `unknown`                  int(11)      NOT NULL COMMENT '未决或基础设施异常题数',
  `baseline_artifact_uri`    varchar(512) NOT NULL COMMENT '完整 baseline.json 在对象存储中的路径',
  `provisional_reason`       varchar(512) DEFAULT NULL COMMENT '处于 provisional 或 stale 状态的原因说明',
  `gmt_create`               timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `gmt_modified`             timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '修改时间',
  PRIMARY KEY (`baseline_id`),
  KEY `idx_evolution_baseline_scope_status` (`scope`, `status`, `gmt_create`) GLOBAL
) DEFAULT CHARSET = utf8mb4
  COMMENT = 'Bot Evolution Benchmark 基线与滚动生效版本表';
