import type { IDatabase } from "@avernet/clawweb-shared/server/db";

export type ContextCompressionBenchRunRow = {
  id: number;
  bench_run_id: string;
  experiment_name: string;
  experiment_version: string;
  target_type: string;
  status: string;
  model: string | null;
  suite: string | null;
  scene: string | null;
  dataset_name: string | null;
  dataset_version: string | null;
  split_name: string | null;
  clawmind_version: string | null;
  compiler_version: string | null;
  code_version: string | null;
  config_digest: string | null;
  dataset_digest: string | null;
  random_seed: number | null;
  algorithm_set_json: string | null;
  run_config_json: string | null;
  summary_json: string | null;
  error_text: string | null;
  triggered_by: string | null;
  owner_user_id: string;
  started_at: number | null;
  completed_at: number | null;
  gmt_create: number | string;
  gmt_modified: number | string;
  case_count?: number;
  metric_count?: number;
  algorithm_count?: number;
  token_reduction?: number | null;
  task_success?: number | null;
  recovery_success?: number | null;
};

export type ContextCompressionCaseRow = {
  id: number;
  case_id: string;
  bench_run_id: string;
  case_index: number;
  instance_id: string | null;
  flow_id: string | null;
  workflow_id: string | null;
  status: string;
  algorithm_id: string;
  algorithm_version: string | null;
  baseline_algorithm_id: string | null;
  split_name: string;
  topology: string | null;
  schema_pattern: string | null;
  tool_argument_shape: string | null;
  fault_mode: string | null;
  retry_count: number | null;
  budget_tokens: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  saved_tokens: number | null;
  compression_ratio: number | null;
  duration_ms: number | null;
  effective_in_prompt: number | null;
  was_compressed: number | null;
  fallback: number | null;
  fallback_reason: string | null;
  skip_reason: string | null;
  task_success: number | null;
  next_action_fidelity: number | null;
  tool_argument_accuracy: number | null;
  schema_validity: number | null;
  recovery_success: number | null;
  unsafe_replay: number | null;
  restore_latency_ms: number | null;
  source_digest: string | null;
  result_digest: string | null;
  metrics_json: string | null;
  metadata_json: string | null;
  started_at: number | null;
  completed_at: number | null;
};

export type ContextCompressionMetricRow = {
  id: number;
  metric_id: string;
  bench_run_id: string;
  case_id: string | null;
  metric_level: string;
  metric_name: string;
  metric_unit: string | null;
  aggregation: string | null;
  metric_value: number | null;
  sample_count: number | null;
  ci_lower: number | null;
  ci_upper: number | null;
  algorithm_id: string | null;
  baseline_algorithm_id: string | null;
  split_name: string | null;
  dimension_key: string | null;
  dimension_json: string | null;
};

export type ContextCompressionBenchRunDetail = {
  run: ContextCompressionBenchRunRow;
  cases: ContextCompressionCaseRow[];
  metrics: ContextCompressionMetricRow[];
};

const RUN_COLUMNS = `id, bench_run_id, experiment_name, experiment_version, target_type, status,
  model, suite, scene, dataset_name, dataset_version, split_name, clawmind_version,
  compiler_version, code_version, config_digest, dataset_digest, random_seed,
  algorithm_set_json, run_config_json, summary_json, error_text, triggered_by,
  owner_user_id, started_at, completed_at, gmt_create, gmt_modified`;
const CASE_COLUMNS = `id, case_id, bench_run_id, case_index, instance_id, flow_id, workflow_id,
  status, algorithm_id, algorithm_version, baseline_algorithm_id, split_name, topology,
  schema_pattern, tool_argument_shape, fault_mode, retry_count, budget_tokens,
  input_tokens, output_tokens, saved_tokens, compression_ratio, duration_ms,
  effective_in_prompt, was_compressed, fallback, fallback_reason, skip_reason,
  task_success, next_action_fidelity, tool_argument_accuracy, schema_validity,
  recovery_success, unsafe_replay, restore_latency_ms, source_digest, result_digest,
  metrics_json, metadata_json, started_at, completed_at`;
const METRIC_COLUMNS = `id, metric_id, bench_run_id, case_id, metric_level, metric_name,
  metric_unit, aggregation, metric_value, sample_count, ci_lower, ci_upper,
  algorithm_id, baseline_algorithm_id, split_name, dimension_key, dimension_json`;

function boundedLimit(value: unknown, fallback = 50, max = 200): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) return fallback;
  return Math.min(Math.floor(parsed), max);
}

function boundedOffset(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.min(Math.floor(parsed), 100_000);
}

function optionalText(value: unknown, max = 191): string | undefined {
  if (typeof value !== "string") return undefined;
  const text = value.trim();
  if (!text || text.length > max || /[\u0000-\u001f\u007f]/u.test(text)) return undefined;
  return text;
}

function parseJson(value: string | null): unknown {
  if (!value) return null;
  try { return JSON.parse(value); } catch { return null; }
}

export function isContextCompressionSchemaMissing(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /no such table|doesn't exist|does not exist|unknown table|table .*not found/i.test(message);
}

export class ContextCompressionBenchRepository {
  constructor(private readonly db: IDatabase) {}

  async listRuns(filters: {
    status?: string;
    datasetName?: string;
    model?: string;
    workflowId?: string;
    startedFrom?: number;
    startedTo?: number;
    limit?: number;
    offset?: number;
  } = {}): Promise<{ runs: ContextCompressionBenchRunRow[]; hasMore: boolean }> {
    const conditions: string[] = [];
    const params: unknown[] = [];
    const status = optionalText(filters.status, 32);
    const datasetName = optionalText(filters.datasetName);
    const model = optionalText(filters.model);
    if (status) { conditions.push("r.status = ?"); params.push(status); }
    if (datasetName) { conditions.push("r.dataset_name = ?"); params.push(datasetName); }
    if (model) { conditions.push("r.model = ?"); params.push(model); }
    if (filters.workflowId) {
      conditions.push("EXISTS (SELECT 1 FROM cm_context_compression_cases wf_case WHERE wf_case.bench_run_id = r.bench_run_id AND wf_case.workflow_id = ?)");
      params.push(filters.workflowId);
    }
    if (filters.startedFrom !== undefined) { conditions.push("r.started_at >= ?"); params.push(filters.startedFrom); }
    if (filters.startedTo !== undefined) { conditions.push("r.started_at <= ?"); params.push(filters.startedTo); }
    const where = conditions.length > 0 ? `WHERE ${conditions.join(" AND ")}` : "";
    const limit = boundedLimit(filters.limit);
    const offset = boundedOffset(filters.offset);
    const rows = await this.db.query<ContextCompressionBenchRunRow>(
      `SELECT ${RUN_COLUMNS},
         (SELECT COUNT(*) FROM cm_context_compression_cases c WHERE c.bench_run_id = r.bench_run_id) AS case_count,
         (SELECT COUNT(*) FROM cm_context_compression_metrics m WHERE m.bench_run_id = r.bench_run_id) AS metric_count,
         (SELECT COUNT(DISTINCT c.algorithm_id) FROM cm_context_compression_cases c WHERE c.bench_run_id = r.bench_run_id) AS algorithm_count,
         (SELECT AVG(CASE WHEN c.input_tokens > 0 THEN 1 - (c.output_tokens / c.input_tokens) END)
            FROM cm_context_compression_cases c WHERE c.bench_run_id = r.bench_run_id) AS token_reduction,
         (SELECT AVG(c.task_success) FROM cm_context_compression_cases c WHERE c.bench_run_id = r.bench_run_id) AS task_success,
         (SELECT AVG(c.recovery_success) FROM cm_context_compression_cases c WHERE c.bench_run_id = r.bench_run_id) AS recovery_success
       FROM cm_context_compression_bench_runs r ${where}
       ORDER BY COALESCE(r.started_at, r.id) DESC, r.id DESC LIMIT ? OFFSET ?`,
      [...params, limit + 1, offset],
    );
    return { runs: rows.slice(0, limit), hasMore: rows.length > limit };
  }

  async findRun(benchRunId: string): Promise<ContextCompressionBenchRunRow | null> {
    const rows = await this.db.query<ContextCompressionBenchRunRow>(
      `SELECT ${RUN_COLUMNS} FROM cm_context_compression_bench_runs WHERE bench_run_id = ? LIMIT 1`,
      [benchRunId],
    );
    return rows[0] ?? null;
  }

  async listCases(benchRunId: string, filters: { algorithmId?: string; splitName?: string; limit?: number; offset?: number } = {}): Promise<{ cases: ContextCompressionCaseRow[]; hasMore: boolean }> {
    const conditions = ["bench_run_id = ?"];
    const params: unknown[] = [benchRunId];
    const algorithmId = optionalText(filters.algorithmId, 96);
    const splitName = optionalText(filters.splitName, 32);
    if (algorithmId) { conditions.push("algorithm_id = ?"); params.push(algorithmId); }
    if (splitName) { conditions.push("split_name = ?"); params.push(splitName); }
    const limit = boundedLimit(filters.limit, 100, 500);
    const offset = boundedOffset(filters.offset);
    const rows = await this.db.query<ContextCompressionCaseRow>(
      `SELECT ${CASE_COLUMNS} FROM cm_context_compression_cases
       WHERE ${conditions.join(" AND ")} ORDER BY case_index ASC, id ASC LIMIT ? OFFSET ?`,
      [...params, limit + 1, offset],
    );
    return { cases: rows.slice(0, limit), hasMore: rows.length > limit };
  }

  async listMetrics(benchRunId: string, filters: { algorithmId?: string; metricName?: string; limit?: number; offset?: number } = {}): Promise<{ metrics: ContextCompressionMetricRow[]; hasMore: boolean }> {
    const conditions = ["bench_run_id = ?"];
    const params: unknown[] = [benchRunId];
    const algorithmId = optionalText(filters.algorithmId, 96);
    const metricName = optionalText(filters.metricName, 96);
    if (algorithmId) { conditions.push("algorithm_id = ?"); params.push(algorithmId); }
    if (metricName) { conditions.push("metric_name = ?"); params.push(metricName); }
    const limit = boundedLimit(filters.limit, 200, 1_000);
    const offset = boundedOffset(filters.offset);
    const rows = await this.db.query<ContextCompressionMetricRow>(
      `SELECT ${METRIC_COLUMNS} FROM cm_context_compression_metrics
       WHERE ${conditions.join(" AND ")} ORDER BY metric_name ASC, algorithm_id ASC, id ASC LIMIT ? OFFSET ?`,
      [...params, limit + 1, offset],
    );
    return { metrics: rows.slice(0, limit), hasMore: rows.length > limit };
  }

  async getDetail(benchRunId: string, options: { caseLimit?: number; metricLimit?: number } = {}): Promise<ContextCompressionBenchRunDetail | null> {
    const run = await this.findRun(benchRunId);
    if (!run) return null;
    const [cases, metrics] = await Promise.all([
      this.listCases(benchRunId, { limit: options.caseLimit ?? 200 }),
      this.listMetrics(benchRunId, { limit: options.metricLimit ?? 500 }),
    ]);
    return { run, cases: cases.cases, metrics: metrics.metrics };
  }

  static parseJson(value: string | null): unknown { return parseJson(value); }
}
