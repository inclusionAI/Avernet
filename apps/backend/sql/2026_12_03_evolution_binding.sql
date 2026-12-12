-- Isolated new control-plane store; no legacy binding or run is implicitly activated.
CREATE TABLE IF NOT EXISTS ac_evolution_binding (
  scope_key VARCHAR(64) NOT NULL PRIMARY KEY,
  etag VARCHAR(32) NOT NULL,
  updated_by VARCHAR(256) NOT NULL,
  payload JSON NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
