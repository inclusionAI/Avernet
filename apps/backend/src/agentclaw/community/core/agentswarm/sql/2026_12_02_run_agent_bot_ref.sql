-- Which Bot each bot-referenced catalog entry of a run was exported from.
--
-- A run's roster is one of three forms: inline agents, stored definitions, or
-- existing Bots. ``ac_agent_swarm_run_agent_ref`` records the definition form
-- and cannot describe the third: a bot reference has no definition, and its
-- ``definition_id``/``definition_row_id`` are NOT NULL because every row it
-- writes has one.
--
-- So the bot form gets its own table rather than widening that one. The
-- migration policy refuses ``MODIFY`` — a column's nullability is a shape
-- rewrite, not an addition — and making two required columns permanently empty
-- for half the rows would be a column set that lies about which form it holds.
--
-- Same key as its sibling, for the same reason: provenance relates to the
-- **catalog entry** (``catalog_name`` joins to ``AgentSpec.name`` inside
-- ``ac_agent_swarm_run.agent_catalog``), one row per entry, written at submit.
-- Nothing here is added to the catalog snapshot, which is what keeps run
-- snapshots readable by releases that predate this capability.
--
-- Applied once out-of-band on prod OceanBase / pre; singlebox and tests build
-- it from the ORM model via Base.metadata.create_all. Forward-only and
-- additive: a release that predates the table never reads it.

CREATE TABLE IF NOT EXISTS `ac_agent_swarm_run_agent_bot_ref` (
    `id`            bigint(20)   NOT NULL AUTO_INCREMENT COMMENT 'PK',
    `run_id`        varchar(128) NOT NULL               COMMENT 'run that took the snapshot',
    `catalog_name`  varchar(128) NOT NULL               COMMENT 'AgentSpec.name; join key into agent_catalog',
    `source_bot_id` varchar(128) NOT NULL               COMMENT 'the Bot this entry was exported from',
    `source_owner_id` varchar(1024) NOT NULL            COMMENT 'the source Bot owner; a bot_id is not globally unique',
    `env`           varchar(20)  NOT NULL               COMMENT 'deployment env',
    `tenant`        varchar(64)  NOT NULL               COMMENT 'tenant',
    `is_deleted`    tinyint(1)   NOT NULL DEFAULT 0,
    `gmt_create`    timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    `gmt_modified`  timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_run_catalog_bot` (`env`,`tenant`,`run_id`,`catalog_name`),
    KEY `idx_prov_run_bot` (`env`,`tenant`,`run_id`)
) DEFAULT CHARSET = utf8mb4 COMMENT='RunAgentBotRef — which Bot one catalog entry was exported from';