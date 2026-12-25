-- Local-only standalone compatible subset for offline development. Not a migration for existing tables.
CREATE TABLE IF NOT EXISTS cm_context_compression_bench_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, bench_run_id TEXT NOT NULL UNIQUE,
  experiment_name TEXT NOT NULL, experiment_version TEXT NOT NULL, target_type TEXT NOT NULL,
  status TEXT NOT NULL, model TEXT, suite TEXT, scene TEXT, dataset_name TEXT, dataset_version TEXT,
  split_name TEXT, clawmind_version TEXT, compiler_version TEXT, code_version TEXT, config_digest TEXT,
  dataset_digest TEXT, random_seed INTEGER, algorithm_set_json TEXT, run_config_json TEXT,
  summary_json TEXT, error_text TEXT, triggered_by TEXT, owner_user_id TEXT, started_at INTEGER, completed_at INTEGER,
  gmt_create INTEGER NOT NULL DEFAULT (unixepoch()), gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE INDEX IF NOT EXISTS idx_cc_bench_status ON cm_context_compression_bench_runs(status);
CREATE TABLE IF NOT EXISTS cm_context_compression_cases (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL UNIQUE,
  bench_run_id TEXT NOT NULL, case_index INTEGER NOT NULL, instance_id TEXT, flow_id TEXT, workflow_id TEXT,
  status TEXT NOT NULL, algorithm_id TEXT NOT NULL, algorithm_version TEXT, baseline_algorithm_id TEXT,
  split_name TEXT NOT NULL, topology TEXT, schema_pattern TEXT, tool_argument_shape TEXT, fault_mode TEXT,
  retry_count INTEGER, budget_tokens INTEGER, input_tokens INTEGER, output_tokens INTEGER, saved_tokens INTEGER,
  compression_ratio REAL, duration_ms REAL, effective_in_prompt INTEGER, was_compressed INTEGER, fallback INTEGER,
  fallback_reason TEXT, skip_reason TEXT, task_success INTEGER, next_action_fidelity REAL, tool_argument_accuracy REAL,
  schema_validity REAL, recovery_success REAL, unsafe_replay INTEGER, restore_latency_ms REAL, started_at INTEGER,
  completed_at INTEGER, source_digest TEXT, result_digest TEXT, metrics_json TEXT, metadata_json TEXT,
  gmt_create INTEGER NOT NULL DEFAULT (unixepoch()), gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()),
  UNIQUE(bench_run_id, case_index)
);
CREATE TABLE IF NOT EXISTS cm_context_compression_metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT, metric_id TEXT NOT NULL UNIQUE, bench_run_id TEXT NOT NULL, case_id TEXT,
  metric_level TEXT NOT NULL, metric_name TEXT NOT NULL, metric_unit TEXT, aggregation TEXT, metric_value REAL,
  sample_count INTEGER, ci_lower REAL, ci_upper REAL, algorithm_id TEXT, baseline_algorithm_id TEXT, split_name TEXT,
  dimension_key TEXT, dimension_json TEXT, gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
  gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE INDEX IF NOT EXISTS idx_cc_metric_run ON cm_context_compression_metrics(bench_run_id);
