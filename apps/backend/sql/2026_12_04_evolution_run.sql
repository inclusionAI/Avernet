CREATE TABLE IF NOT EXISTS ac_evolution_run (
  id VARCHAR(32) NOT NULL PRIMARY KEY, scope VARCHAR(64) NOT NULL,
  submission VARCHAR(64) NOT NULL UNIQUE, fingerprint VARCHAR(64) NOT NULL,
  created BIGINT NOT NULL, deadline BIGINT NOT NULL,
  state VARCHAR(20) NOT NULL, fence VARCHAR(32) NOT NULL, payload JSON NOT NULL,
  INDEX ix_evolution_ready(scope,state,created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
