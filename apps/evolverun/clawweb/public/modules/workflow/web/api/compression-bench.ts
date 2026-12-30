import { useQuery } from "@tanstack/react-query";
import {
  asRecord,
  booleanValue,
  numeric,
  readCompressionEndpoint,
  stringValue,
  type CompressionDashboardParams,
} from "./compression-observability-model";
import { readCompressionArm, type CompressionArm } from "../../shared/compression-arm";

export type CompressionBenchRun = {
  runId: string;
  name?: string | null;
  experimentVersion?: string | null;
  targetType?: string | null;
  status?: string | null;
  model?: string | null;
  suite?: string | null;
  scene?: string | null;
  datasetName?: string | null;
  datasetVersion?: string | null;
  splitName?: string | null;
  description?: string | null;
  startedAt?: string | number | null;
  completedAt?: string | number | null;
  createdAt?: string | number | null;
  caseCount: number | null;
  metricCount: number | null;
  algorithmCount: number | null;
  tokenReduction: number | null;
  taskSuccess: number | null;
  recoverySuccess: number | null;
};

export type CompressionBenchCase = {
  caseId: string;
  runId?: string;
  caseIndex?: number | null;
  name?: string | null;
  status?: string | null;
  algorithmId?: string | null;
  algorithmVersion?: string | null;
  baselineAlgorithmId?: string | null;
  arm?: CompressionArm;
  rawSavedTokens?: number | null;
  netSavedTokens?: number | null;
  egressCollision?: boolean | null;
  protectedReceipt?: boolean | null;
  splitName?: string | null;
  topology?: string | null;
  schemaPattern?: string | null;
  toolArgumentShape?: string | null;
  faultMode?: string | null;
  retryCount?: number | null;
  budgetTokens?: number | null;
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  compressionRatio: number | null;
  durationMs: number | null;
  effectiveInPrompt?: boolean | null;
  wasCompressed?: boolean | null;
  fallback?: boolean | null;
  fallbackReason?: string | null;
  skipReason?: string | null;
  taskSuccess?: number | null;
  nextActionFidelity?: number | null;
  toolArgumentAccuracy?: number | null;
  schemaValidity?: number | null;
  recoverySuccess?: number | null;
  unsafeReplay?: number | null;
  restoreLatencyMs?: number | null;
  createdAt?: string | number | null;
};

export type CompressionBenchMetric = {
  metricId?: string;
  runId?: string;
  caseId?: string;
  metricLevel?: string | null;
  algorithmId?: string | null;
  baselineAlgorithmId?: string | null;
  metricName?: string | null;
  value: number | null;
  unit?: string | null;
  aggregation?: string | null;
  sampleCount?: number | null;
  ciLower?: number | null;
  ciUpper?: number | null;
  splitName?: string | null;
  dimensionKey?: string | null;
};

type BenchUnavailable = { available: false; reason: string };

export type CompressionBenchPage<T> =
  | BenchUnavailable
  | {
      available: true;
      rows: T[];
      hasMore: boolean;
    };

export type CompressionBenchDetail =
  | BenchUnavailable
  | {
      available: true;
      run: CompressionBenchRun;
      casePage: Extract<
        CompressionBenchPage<CompressionBenchCase>,
        { available: true }
      >;
      metricPage: Extract<
        CompressionBenchPage<CompressionBenchMetric>,
        { available: true }
      >;
      casePageSize: number;
      metricPageSize: number;
    };

function benchPayload(payload: unknown): Record<string, unknown> {
  const root = asRecord(payload);
  if (!root) throw new Error("上下文压缩实验响应格式无效");
  return { ...root, ...asRecord(root.data) };
}

function benchTimestamp(value: unknown): string | number | null {
  return typeof value === "string" || typeof value === "number" ? value : null;
}

function normalizeBenchRun(value: unknown): CompressionBenchRun | null {
  const raw = asRecord(value);
  const runId = stringValue(
    raw?.runId ??
      raw?.run_id ??
      raw?.benchRunId ??
      raw?.bench_run_id ??
      raw?.id,
  );
  if (!runId) return null;
  return {
    runId,
    name: stringValue(
      raw?.name ?? raw?.title ?? raw?.experimentName ?? raw?.experiment_name,
    ),
    experimentVersion: stringValue(
      raw?.experimentVersion ?? raw?.experiment_version,
    ),
    targetType: stringValue(raw?.targetType ?? raw?.target_type),
    status: stringValue(raw?.status ?? raw?.state),
    model: stringValue(raw?.model),
    suite: stringValue(raw?.suite),
    scene: stringValue(raw?.scene),
    datasetName: stringValue(raw?.datasetName ?? raw?.dataset_name),
    datasetVersion: stringValue(raw?.datasetVersion ?? raw?.dataset_version),
    splitName: stringValue(raw?.splitName ?? raw?.split_name),
    description: stringValue(raw?.description ?? raw?.remark ?? raw?.notes),
    startedAt: benchTimestamp(raw?.startedAt ?? raw?.started_at),
    completedAt: benchTimestamp(
      raw?.completedAt ??
        raw?.completed_at ??
        raw?.finishedAt ??
        raw?.finished_at,
    ),
    createdAt: benchTimestamp(
      raw?.createdAt ??
        raw?.created_at ??
        raw?.gmtCreate ??
        raw?.gmt_create ??
        raw?.submittedAt ??
        raw?.submitted_at,
    ),
    caseCount: numeric(
      raw?.caseCount ?? raw?.case_count ?? raw?.casesCount ?? raw?.cases_count,
    ),
    metricCount: numeric(raw?.metricCount ?? raw?.metric_count),
    algorithmCount: numeric(
      raw?.algorithmCount ??
        raw?.algorithm_count ??
        raw?.algorithmsCount ??
        raw?.algorithms_count,
    ),
    tokenReduction: numeric(raw?.tokenReduction ?? raw?.token_reduction),
    taskSuccess: numeric(raw?.taskSuccess ?? raw?.task_success),
    recoverySuccess: numeric(raw?.recoverySuccess ?? raw?.recovery_success),
  };
}

function normalizeBenchCase(value: unknown): CompressionBenchCase | null {
  const raw = asRecord(value);
  const caseId = stringValue(raw?.caseId ?? raw?.case_id ?? raw?.id);
  if (!caseId) return null;
  return {
    caseId,
    runId:
      stringValue(
        raw?.runId ?? raw?.run_id ?? raw?.benchRunId ?? raw?.bench_run_id,
      ) ?? undefined,
    caseIndex: numeric(raw?.caseIndex ?? raw?.case_index),
    name: stringValue(
      raw?.name ?? raw?.title ?? raw?.caseName ?? raw?.case_name,
    ),
    status: stringValue(raw?.status ?? raw?.state),
    algorithmId: stringValue(
      raw?.algorithmId ?? raw?.algorithm_id ?? raw?.algorithm,
    ),
    algorithmVersion: stringValue(
      raw?.algorithmVersion ?? raw?.algorithm_version,
    ),
    baselineAlgorithmId: stringValue(
      raw?.baselineAlgorithmId ?? raw?.baseline_algorithm_id,
    ),
    arm: readCompressionArm(raw?.arm),
    rawSavedTokens: numeric(raw?.rawSavedTokens ?? raw?.raw_saved_tokens),
    netSavedTokens: numeric(raw?.netSavedTokens ?? raw?.net_saved_tokens),
    egressCollision: booleanValue(
      raw?.egressCollision ??
        raw?.egress_collision ??
        raw?.collisionDetected ??
        raw?.collision_detected,
    ),
    protectedReceipt: booleanValue(
      raw?.protectedReceipt ?? raw?.protected_receipt,
    ),
    splitName: stringValue(raw?.splitName ?? raw?.split_name),
    topology: stringValue(raw?.topology),
    schemaPattern: stringValue(raw?.schemaPattern ?? raw?.schema_pattern),
    toolArgumentShape: stringValue(
      raw?.toolArgumentShape ?? raw?.tool_argument_shape,
    ),
    faultMode: stringValue(raw?.faultMode ?? raw?.fault_mode),
    retryCount: numeric(raw?.retryCount ?? raw?.retry_count),
    budgetTokens: numeric(raw?.budgetTokens ?? raw?.budget_tokens),
    inputTokens: numeric(
      raw?.inputTokens ??
        raw?.input_tokens ??
        raw?.tokensBefore ??
        raw?.tokens_before,
    ),
    outputTokens: numeric(
      raw?.outputTokens ??
        raw?.output_tokens ??
        raw?.tokensAfter ??
        raw?.tokens_after,
    ),
    savedTokens: numeric(
      raw?.savedTokens ??
        raw?.saved_tokens ??
        raw?.tokensSaved ??
        raw?.tokens_saved,
    ),
    compressionRatio: numeric(
      raw?.compressionRatio ?? raw?.compression_ratio ?? raw?.ratio,
    ),
    durationMs: numeric(
      raw?.durationMs ?? raw?.duration_ms ?? raw?.latencyMs ?? raw?.latency_ms,
    ),
    effectiveInPrompt: booleanValue(
      raw?.effectiveInPrompt ?? raw?.effective_in_prompt,
    ),
    wasCompressed: booleanValue(raw?.wasCompressed ?? raw?.was_compressed),
    fallback: booleanValue(
      raw?.fallback ?? raw?.isFallback ?? raw?.is_fallback,
    ),
    fallbackReason: stringValue(raw?.fallbackReason ?? raw?.fallback_reason),
    skipReason: stringValue(raw?.skipReason ?? raw?.skip_reason),
    taskSuccess: numeric(raw?.taskSuccess ?? raw?.task_success),
    nextActionFidelity: numeric(
      raw?.nextActionFidelity ?? raw?.next_action_fidelity,
    ),
    toolArgumentAccuracy: numeric(
      raw?.toolArgumentAccuracy ?? raw?.tool_argument_accuracy,
    ),
    schemaValidity: numeric(raw?.schemaValidity ?? raw?.schema_validity),
    recoverySuccess: numeric(raw?.recoverySuccess ?? raw?.recovery_success),
    unsafeReplay: numeric(raw?.unsafeReplay ?? raw?.unsafe_replay),
    restoreLatencyMs: numeric(raw?.restoreLatencyMs ?? raw?.restore_latency_ms),
    createdAt: benchTimestamp(
      raw?.createdAt ?? raw?.created_at ?? raw?.startedAt ?? raw?.started_at,
    ),
  };
}

function normalizeBenchMetric(value: unknown): CompressionBenchMetric | null {
  const raw = asRecord(value);
  if (!raw) return null;
  const metricName = stringValue(
    raw.metricName ?? raw.metric_name ?? raw.name ?? raw.key ?? raw.metric,
  );
  const valueNumber = numeric(
    raw.value ??
      raw.metricValue ??
      raw.metric_value ??
      raw.metricValueNumber ??
      raw.metric_value_number,
  );
  if (!metricName) return null;
  return {
    metricId: stringValue(raw.metricId ?? raw.metric_id ?? raw.id) ?? undefined,
    runId:
      stringValue(
        raw.runId ?? raw.run_id ?? raw.benchRunId ?? raw.bench_run_id,
      ) ?? undefined,
    caseId: stringValue(raw.caseId ?? raw.case_id) ?? undefined,
    metricLevel: stringValue(raw.metricLevel ?? raw.metric_level),
    algorithmId: stringValue(
      raw.algorithmId ?? raw.algorithm_id ?? raw.algorithm,
    ),
    baselineAlgorithmId: stringValue(
      raw.baselineAlgorithmId ?? raw.baseline_algorithm_id,
    ),
    metricName,
    value: valueNumber,
    unit: stringValue(raw.unit ?? raw.metricUnit ?? raw.metric_unit),
    aggregation: stringValue(raw.aggregation),
    sampleCount: numeric(raw.sampleCount ?? raw.sample_count),
    ciLower: numeric(raw.ciLower ?? raw.ci_lower),
    ciUpper: numeric(raw.ciUpper ?? raw.ci_upper),
    splitName: stringValue(raw.splitName ?? raw.split_name),
    dimensionKey: stringValue(raw.dimensionKey ?? raw.dimension_key),
  };
}

function benchPage<T>(
  rows: unknown,
  hasMore: unknown,
  normalize: (row: unknown) => T | null,
) {
  if (!Array.isArray(rows)) throw new Error("上下文压缩实验响应缺少记录列表");
  return {
    available: true as const,
    rows: rows.map(normalize).filter((row): row is T => row !== null),
    hasMore: hasMore === true,
    received: rows.length,
  };
}

const COMPRESSION_BENCH_POLL_INTERVAL = 2_000;

function compressionRunIsActive(status: string | null | undefined): boolean {
  return status === "pending" || status === "running";
}

function compressionListPolls(
  page: CompressionBenchPage<CompressionBenchRun> | undefined,
): boolean {
  return (
    page?.available === true &&
    page.rows.some((run) => compressionRunIsActive(run.status))
  );
}

export function useCompressionBench({
  from,
  to,
  offset,
  limit,
}: Pick<CompressionDashboardParams, "from" | "to"> & {
  offset: number;
  limit: number;
}) {
  return useQuery<CompressionBenchPage<CompressionBenchRun>>({
    queryKey: ["compression-bench-runs", from, to, offset, limit],
    queryFn: async () => {
      const unavailableReason = "当前部署未提供可用的上下文压缩实验列表";
      const query = new URLSearchParams({
        from: String(from),
        to: String(to),
        limit: String(limit),
        offset: String(offset),
      });
      const payload = benchPayload(
        await readCompressionEndpoint(
          `/api/bench/compression/runs?${query.toString()}`,
          unavailableReason,
        ),
      );
      if (payload.available === false)
        return {
          available: false,
          reason: stringValue(payload.reason) ?? unavailableReason,
        };
      return benchPage(payload.runs, payload.hasMore, normalizeBenchRun);
    },
    enabled: Number.isFinite(from) && Number.isFinite(to),
    refetchInterval: (query) =>
      compressionListPolls(query.state.data)
        ? COMPRESSION_BENCH_POLL_INTERVAL
        : false,
    staleTime: 30_000,
  });
}

export function useCompressionBenchDetail(runId: string | undefined) {
  return useQuery<CompressionBenchDetail>({
    queryKey: ["compression-bench-run", runId ?? null],
    queryFn: async () => {
      if (!runId) throw new Error("缺少实验运行 ID");
      const unavailableReason =
        "该实验不存在，或当前部署暂时无法提供实验详情。";
      const payload = benchPayload(
        await readCompressionEndpoint(
          `/api/bench/compression/runs/${encodeURIComponent(runId)}`,
          unavailableReason,
        ),
      );
      if (payload.available === false)
        return {
          available: false,
          reason: stringValue(payload.reason) ?? unavailableReason,
        };
      const run = normalizeBenchRun(payload.run);
      if (!run || run.runId !== runId)
        throw new Error("上下文压缩实验详情缺少匹配的运行记录");
      const casePage = benchPage(
        payload.cases,
        payload.casesHasMore,
        normalizeBenchCase,
      );
      const metricPage = benchPage(
        payload.metrics,
        payload.metricsHasMore,
        normalizeBenchMetric,
      );
      return {
        available: true,
        run,
        casePage,
        metricPage,
        // Use the raw counts when continuing the detail's first pages, even if
        // normalization filtered a row. The detail API owns the initial limits.
        casePageSize: casePage.received || 200,
        metricPageSize: metricPage.received || 500,
      };
    },
    enabled: Boolean(runId),
    refetchInterval: (query) =>
      query.state.data?.available === true &&
      compressionRunIsActive(query.state.data.run.status)
        ? COMPRESSION_BENCH_POLL_INTERVAL
        : false,
    staleTime: 30_000,
  });
}

function useCompressionBenchPage<T>(
  runId: string,
  part: "cases" | "metrics",
  offset: number,
  limit: number,
  normalize: (row: unknown) => T | null,
) {
  return useQuery<CompressionBenchPage<T>>({
    queryKey: ["compression-bench-run", runId, part, offset, limit],
    queryFn: async () => {
      const unavailableReason = "当前部署暂时无法提供这页实验记录。";
      const query = new URLSearchParams({
        offset: String(offset),
        limit: String(limit),
      });
      const payload = benchPayload(
        await readCompressionEndpoint(
          `/api/bench/compression/runs/${encodeURIComponent(runId)}/${part}?${query.toString()}`,
          unavailableReason,
        ),
      );
      if (payload.available === false)
        return {
          available: false,
          reason: stringValue(payload.reason) ?? unavailableReason,
        };
      return benchPage(payload[part], payload.hasMore, normalize);
    },
    enabled: offset > 0,
    staleTime: 30_000,
  });
}

export function useCompressionBenchCases(
  runId: string,
  offset: number,
  limit: number,
) {
  return useCompressionBenchPage(
    runId,
    "cases",
    offset,
    limit,
    normalizeBenchCase,
  );
}

export function useCompressionBenchMetrics(
  runId: string,
  offset: number,
  limit: number,
) {
  return useCompressionBenchPage(
    runId,
    "metrics",
    offset,
    limit,
    normalizeBenchMetric,
  );
}
