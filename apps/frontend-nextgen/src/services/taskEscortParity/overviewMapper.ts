import { parseOverviewTimestamp } from '@/domain/taskEscortParity/overview';
import type {
  OverviewDetailedRun,
  OverviewNodeExecution,
  OverviewRun,
  OverviewRuns,
  OverviewWorkflow,
} from '@/domain/taskEscortParity/overviewTypes';
import { count, list, metric, record, requiredText, strings, text } from './overviewValidation';
import { displayRunText, nonblank, runLaunchField } from './runLaunchDetails';

export function mapOverviewRun(value: unknown): OverviewRun {
  const row = record(value);
  return {
    id: requiredText(row.flow_id, '运行 ID'),
    workflowId: requiredText(row.workflow_id, '工作流 ID'),
    workflowTitle: text(row.workflow_title),
    status: requiredText(row.status, '运行状态'),
    nodeCount: count(row.node_count),
    succeededCount: count(row.succeeded_count),
    failedCount: count(row.failed_count),
    startedAt: parseOverviewTimestamp(row.started_at),
    completedAt: parseOverviewTimestamp(row.completed_at),
    durationMs: metric(row.total_duration_ms),
    totalTokens: metric(row.total_token_usage),
    initiator: text(row.user_id) ?? text(row.triggered_by),
    botId: text(row.origin_bot_id),
    pluginVersion: text(row.plugin_version),
    version: row.workflow_version === -1 ? -1 : count(row.workflow_version),
    engine: text(row.engine),
    analysisStatus: text(row.evolution_analysis_status),
  };
}
export function mapOverviewDetailedRun(value: unknown): OverviewDetailedRun {
  const row = record(value);
  return {
    ...mapOverviewRun(row),
    launchInput: runLaunchField(row.input_json, false),
    launchParams: runLaunchField(row.params_json, true),
    parentRunId: nonblank(row.parent_flow_id),
    rootRunId: nonblank(row.root_flow_id),
    // Never parse credentials, derive from node context, or request client-side opt-in.
    deviceId: nonblank(row.device_id),
    botType: nonblank(row.bot_type),
    stage: nonblank(row.stage),
  };
}
export function mapOverviewRuns(value: unknown, workflowId: string): OverviewRuns {
  const response = record(value),
    total = count(response.total);
  if (total === null) throw new Error('运行总条数字段缺失或无效');
  const runs = list(response.runs).map(mapOverviewRun);
  if (runs.some((run) => run.workflowId !== workflowId)) throw new Error('运行列表不属于当前工作流');
  let statusCounts: Record<string, number> | null = null;
  if (response.statusCounts && typeof response.statusCounts === 'object' && !Array.isArray(response.statusCounts)) {
    const entries = Object.entries(response.statusCounts);
    if (entries.every(([, value]) => count(value) !== null))
      statusCounts = Object.fromEntries(entries) as Record<string, number>;
  }
  return { runs, total, statusCounts };
}
/** SQL integer PK; accept its lossless decimal representation from bigint-capable drivers. */
export function executionRowId(value: unknown): string | null {
  if (typeof value === 'string' && /^[1-9]\d*$/.test(value)) return value;
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? String(value) : null;
}
export function mapOverviewNode(value: unknown): OverviewNodeExecution {
  const row = record(value),
    nodeId = requiredText(row.node_id, '节点 ID'),
    attempt = count(row.attempt);
  return {
    id: executionRowId(row.id) ?? `${nodeId}:${attempt ?? 'unknown'}`,
    runId: requiredText(row.flow_id, '运行 ID'),
    nodeId,
    title: text(row.node_title),
    status: requiredText(row.status, '节点状态'),
    executor: text(row.executor_type),
    initiator: text(row.triggered_by),
    phase: text(row.phase),
    attempt,
    durationMs: metric(row.duration_ms),
    startedAt: parseOverviewTimestamp(row.started_at),
    completedAt: parseOverviewTimestamp(row.completed_at),
    input: displayRunText(row.input_json),
    output: displayRunText(row.output_json),
    error: displayRunText(row.error_text),
    tokens: displayRunText(row.token_usage_json),
    // No verified public system-context projection is available.
    context: null,
    prompt: displayRunText(row.resolved_prompt),
    progress: displayRunText(row.progress_message),
    sessionKey: text(row.embedded_session_key) ?? text(row.session_key),
    sessionId: text(row.session_id),
  };
}
export function mapOverviewWorkflow(value: unknown, workflowId: string): OverviewWorkflow {
  const row = record(value),
    id = requiredText(row.id, '工作流 ID');
  if (id !== workflowId) throw new Error('工作流规格不属于当前工作流');
  const nodes = list(row.nodes).map((value) => {
    const node = record(value),
      id = requiredText(node.id, '规格节点 ID');
    return {
      id,
      title: text(node.title) ?? id,
      executor: node.executor && typeof node.executor === 'object' ? text(record(node.executor).type) : null,
      dependsOn: strings(node.dependsOn),
    };
  });
  if (new Set(nodes.map((node) => node.id)).size !== nodes.length) throw new Error('工作流规格包含重复节点 ID');
  return { id, version: text(row.version), nodes };
}
