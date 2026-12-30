-- One-time MySQL/MariaDB expansion; apply before starting the new BaaS binary.
ALTER TABLE `baas_bot_qpm_config`
  ADD COLUMN `ingress_qpm` int(11) DEFAULT NULL COMMENT 'OpenAPI 入口每分钟请求数上限（NULL=未配置）';
