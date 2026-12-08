-- Opt-in collaboration DSL, 2026-12-08. MySQL 8 / OceanBase MySQL mode.
-- Apply ONCE after the existing context_collab Task + product-relational baselines.
-- Preflight actual columns/indexes first. No data conversion, DROP, or startup seed.
-- DDL may auto-commit. Stop on errors; inspect before resuming partially applied DDL.
-- Rollback closes DSL admissions but retains new readers, history and reconcile workers.
-- Every legacy execution_engine remains NULL. No Task table is recreated.

ALTER TABLE ac_context_collab_product_profile
  ADD COLUMN execution_engine VARCHAR(32) COLLATE utf8mb4_bin COMMENT 'DSL execution engine; NULL preserves legacy rows';

ALTER TABLE ac_context_collab_collet
  ADD COLUMN execution_engine VARCHAR(32) COMMENT 'DSL execution engine; NULL preserves legacy rows',
  ADD COLUMN execution_snapshot MEDIUMTEXT COMMENT 'DSL execution snapshot; NULL preserves legacy rows';

ALTER TABLE ac_context_collab_collet_rollout
  ADD COLUMN root_rollout_id BIGINT COMMENT 'DSL root rollout id; NULL preserves legacy rows',
  ADD COLUMN generation INTEGER COMMENT 'DSL generation; NULL preserves legacy rows';

ALTER TABLE ac_context_collab_stage_rollout
  ADD COLUMN node_key VARCHAR(512) COLLATE utf8mb4_bin COMMENT 'DSL node key; NULL preserves legacy rows',
  ADD COLUMN active_task_id VARCHAR(128) COLLATE utf8mb4_bin COMMENT 'DSL active task id; NULL preserves legacy rows';

ALTER TABLE ac_context_collab_task
  ADD COLUMN execution_engine VARCHAR(32) COMMENT 'DSL execution engine; NULL preserves legacy rows',
  ADD COLUMN collet_id BIGINT UNSIGNED COMMENT 'DSL collet id; NULL preserves legacy rows',
  ADD COLUMN collet_rollout_id BIGINT COMMENT 'DSL collet rollout id; NULL preserves legacy rows',
  ADD COLUMN stage_rollout_id BIGINT COMMENT 'DSL stage rollout id; NULL preserves legacy rows',
  ADD COLUMN predecessor_task_id VARCHAR(128) COMMENT 'DSL predecessor task id; NULL preserves legacy rows';

CREATE TABLE ac_context_collab_collaboration_template (
	id BIGINT NOT NULL COMMENT 'Collaboration id' AUTO_INCREMENT,
	origin VARCHAR(16) COLLATE utf8mb4_bin NOT NULL COMMENT 'Template source: system or product_custom',
	owner_product_key VARCHAR(128) COLLATE utf8mb4_bin NOT NULL COMMENT 'Empty for system; authorized product key for product_custom',
	template_key VARCHAR(128) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration template key',
	template_version VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'Immutable exact template version; never latest',
	name VARCHAR(256) NOT NULL COMMENT 'Collaboration name',
	description VARCHAR(2048) NOT NULL COMMENT 'Collaboration description',
	definition_schema VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration definition schema',
	dsl_language VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration dsl language',
	dsl_version INTEGER NOT NULL COMMENT 'Collaboration dsl version',
	dsl TEXT NOT NULL COMMENT 'Collaboration dsl',
	parameter_schema MEDIUMTEXT NOT NULL COMMENT 'Collaboration parameter schema',
	required_capabilities MEDIUMTEXT NOT NULL COMMENT 'Collaboration required capabilities',
	definition_digest VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'SHA256 of the complete canonical template definition',
	status VARCHAR(32) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration status',
	revision BIGINT NOT NULL COMMENT 'Collaboration revision',
	creator VARCHAR(1024) NOT NULL COMMENT 'Collaboration creator',
	modifier VARCHAR(1024) NOT NULL COMMENT 'Collaboration modifier',
	env VARCHAR(20) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration env',
	avernet_tenant VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration avernet tenant' DEFAULT 'teamclaw',
	gmt_create TIMESTAMP NOT NULL COMMENT 'Collaboration gmt create' DEFAULT now(),
	gmt_modified TIMESTAMP NOT NULL COMMENT 'Collaboration gmt modified' DEFAULT now(),
	PRIMARY KEY (id)
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_bin;

CREATE UNIQUE INDEX uk_cc_collab_template_version ON ac_context_collab_collaboration_template (avernet_tenant, env, origin, owner_product_key, template_key, template_version);
CREATE TABLE ac_context_collab_collet_dispatch (
	id BIGINT NOT NULL COMMENT 'Collaboration id' AUTO_INCREMENT,
	dispatch_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration dispatch id',
	execution_engine VARCHAR(32) COLLATE utf8mb4_bin NOT NULL COMMENT 'Independent execution authority: collaboration_dsl_v1',
	collet_id BIGINT UNSIGNED NOT NULL COMMENT 'Owning Collet primary key; unsigned to match its authority',
	collet_rollout_id BIGINT NOT NULL COMMENT 'Collaboration collet rollout id',
	stage_rollout_id BIGINT NOT NULL COMMENT 'Collaboration stage rollout id',
	task_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration task id',
	attempt_no INTEGER NOT NULL COMMENT 'Per-Task attempt ordinal including first execution, starting at 1',
	status VARCHAR(32) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration status',
	handoff_payload MEDIUMTEXT NOT NULL COMMENT 'Versioned immutable L4 TaskHandoffPayload JSON',
	rendered_instruction MEDIUMTEXT NOT NULL COMMENT 'Collaboration rendered instruction',
	payload_digest VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'SHA256 of the canonical immutable handoff',
	delivery_state MEDIUMTEXT NOT NULL COMMENT 'Versioned member delivery identities, real routes and receipts',
	lease_owner VARCHAR(128) COLLATE utf8mb4_bin COMMENT 'Collaboration lease owner',
	lease_until DATETIME COMMENT 'Claim expiry; expiration alone never authorizes resend',
	fence BIGINT NOT NULL COMMENT 'Monotonic claim token; stale provider results cannot advance replacements',
	error_info TEXT NOT NULL COMMENT 'Collaboration error info',
	env VARCHAR(20) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration env',
	avernet_tenant VARCHAR(64) COLLATE utf8mb4_bin NOT NULL COMMENT 'Collaboration avernet tenant' DEFAULT 'teamclaw',
	gmt_create TIMESTAMP NOT NULL COMMENT 'Collaboration gmt create' DEFAULT now(),
	gmt_modified TIMESTAMP NOT NULL COMMENT 'Collaboration gmt modified' DEFAULT now(),
	PRIMARY KEY (id)
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_bin;

CREATE INDEX idx_cc_dispatch_claim ON ac_context_collab_collet_dispatch (avernet_tenant, env, status, lease_until, id);
CREATE INDEX idx_cc_dispatch_stage ON ac_context_collab_collet_dispatch (avernet_tenant, env, stage_rollout_id, id);
CREATE UNIQUE INDEX uk_cc_dispatch_scope_id ON ac_context_collab_collet_dispatch (avernet_tenant, env, dispatch_id);
CREATE UNIQUE INDEX uk_cc_dispatch_task_attempt ON ac_context_collab_collet_dispatch (avernet_tenant, env, task_id, attempt_no);
CREATE INDEX idx_cc_rollout_root ON ac_context_collab_collet_rollout (avernet_tenant, env, collet_id, root_rollout_id, generation);
CREATE INDEX idx_cc_stage_node ON ac_context_collab_stage_rollout (avernet_tenant, env, collet_rollout_id, node_key);
CREATE INDEX idx_cc_task_predecessor ON ac_context_collab_task (avernet_tenant, env, predecessor_task_id);
CREATE INDEX idx_cc_task_scope_rollout ON ac_context_collab_task (avernet_tenant, env, collet_rollout_id, id);
CREATE INDEX idx_cc_task_scope_stage ON ac_context_collab_task (avernet_tenant, env, stage_rollout_id, id);
