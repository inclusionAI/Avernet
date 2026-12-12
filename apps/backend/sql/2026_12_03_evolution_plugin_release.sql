-- Additive: no legacy rows are changed or treated as authorized CI releases.
CREATE TABLE IF NOT EXISTS ac_evolution_release (
  release_key VARCHAR(64) NOT NULL PRIMARY KEY,
  scope_key VARCHAR(64) NOT NULL,
  env VARCHAR(16) NOT NULL,
  avernet_tenant VARCHAR(64) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  payload JSON NOT NULL,
  INDEX ix_ac_evolution_release_scope_key (scope_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
