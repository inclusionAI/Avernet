import {
  RunActionContractError, runActionId, runActionScope,
  type RunActionScope, type RunActionCapabilities, type RunActionBot, type RunAnalyzeInput, type RunDiagnoseInput,
  type RunAnalysisReceipt, type RunAnalysis, type RunAnalysisProgress, type RunDiagnosisReceipt,
  type RunDiagnosisResult, type RunDiagnosis, type RunRerunReceipt, type RunDeleteReceipt,
} from '@/domain/taskEscortParity/runActions';
import type { ApprovalPage } from '@/domain/approvalWorkbench';
import { parseApprovalPage } from '@/services/backendApi/approval/validators';
import { runActionsController, type RunActionsController } from '@/services/backendApi/harnessFlow/runActionsController';

function invalid(label: string): never { throw new RunActionContractError(`${label}不匹配或响应协议不完整`); }
function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) invalid('响应');
  return value as Record<string, unknown>;
}
function payload(value: unknown): Record<string, unknown> {
  const row = record(value);
  // These APIs return bare objects, not generic success/data envelopes or login HTML.
  if (row.ok === false || row.error !== undefined || row.success !== undefined || row.code !== undefined) invalid('操作回执');
  return row;
}
function text(value: unknown): string { if (typeof value !== 'string') invalid('文本'); return value; }
function id(value: unknown): string { return runActionId(value, '回包 ID'); }
function bool(value: unknown): boolean { if (typeof value !== 'boolean') invalid('权限'); return value; }
function number(value: unknown): number { if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) invalid('计数/时间'); return value; }
function array(value: unknown): unknown[] { if (!Array.isArray(value)) invalid('列表'); return value; }
function same(actual: unknown, expected: string): void { if (actual !== expected) invalid('身份或归属'); }
function optionalScope(row: Record<string, unknown>, scope: RunActionScope): void {
  for (const key of ['userId', 'user_id', 'actorId']) if (row[key] !== undefined) same(row[key], scope.userId);
  for (const key of ['flowId', 'runId', 'flow_id']) if (row[key] !== undefined) same(row[key], scope.runId);
  for (const key of ['workflowId', 'workflow_id']) if (row[key] !== undefined) same(row[key], scope.workflowId);
}
function nullableText(value: unknown): string | null { return value === null ? null : text(value); }
function optionalIds(row: Record<string, unknown>, keys: string[]): Record<string, string> {
  return Object.fromEntries(keys.filter(key => row[key] !== undefined).map(key => [key, id(row[key])]));
}
function confirmed(row: Record<string, unknown>, scope: RunActionScope): void {
  if (row.ok !== true) invalid('操作确认');
  optionalScope(row, scope);
}
function receipt<T>(raw: unknown, parse: (row: Record<string, unknown>) => T): T {
  // Catch validation only, never HTTP/auth/timeout/abort exceptions from the request itself.
  try { return parse(payload(raw)); }
  catch (error) {
    if (!(error instanceof RunActionContractError)) throw error;
    throw new RunActionContractError(error.message, { dispatched: true, data: raw });
  }
}
function capabilities(raw: unknown, scope: RunActionScope): RunActionCapabilities {
  const row = payload(raw);
  optionalScope(row, scope); same(row.flowId, scope.runId); same(row.workflowId, scope.workflowId);
  const reasons = Object.fromEntries(Object.entries(record(row.reasons)).map(([key, value]) => [key, text(value)]));
  // Exact wire name agreed with the backend. Never infer diagnosis from analysis or edit flags.
  const canDiagnose = bool(row.canAutoHeal);
  if (row.canDiagnose !== undefined && bool(row.canDiagnose) !== canDiagnose) invalid('诊断权限');
  if (reasons.autoHeal !== undefined) reasons.diagnose = reasons.autoHeal;
  const result = { flowId: scope.runId, workflowId: scope.workflowId, canView: bool(row.canView),
    canAnalyze: bool(row.canAnalyze), canDiagnose, canRerun: bool(row.canRerun), canDelete: bool(row.canDelete), reasons };
  if (!result.canView && (result.canAnalyze || result.canDiagnose || result.canRerun || result.canDelete)) invalid('权限范围');
  return result;
}
function analysis(row: Record<string, unknown>, scope: RunActionScope, analysisId?: string): RunAnalysis {
  optionalScope(row, scope); same(row.flowId, scope.runId); same(row.workflowId, scope.workflowId);
  const actual = id(row.analysisId); if (analysisId !== undefined) same(actual, analysisId);
  return { analysisId: actual, flowId: scope.runId, workflowId: scope.workflowId, status: id(row.status),
    evidenceStatus: nullableText(row.evidenceStatus), errorCode: row.errorCode === undefined ? null : nullableText(row.errorCode),
    facts: array(row.facts).map(text), inferences: array(row.inferences).map(text), unknowns: array(row.unknowns).map(text),
    diagnoses: array(row.diagnoses).map(record),
    ...(row.requestedAtMs === undefined ? {} : { requestedAtMs: number(row.requestedAtMs) }),
    ...(row.completedAtMs === undefined ? {} : { completedAtMs: row.completedAtMs === null ? null : number(row.completedAtMs) }) };
}
function diagnosisResult(raw: unknown, scope: RunActionScope, diagnosisId: string): RunDiagnosisResult {
  const row = payload(raw); confirmed(row, scope); same(row.workflowId, scope.workflowId); same(row.diagnosisId, diagnosisId);
  const fixedSpec = row.fixedSpec === null ? null : record(row.fixedSpec);
  if (fixedSpec) same(fixedSpec.id, scope.workflowId);
  return { ok: true, diagnosisId, workflowId: scope.workflowId, summary: text(row.summary), fixedYaml: text(row.fixedYaml), fixedSpec,
    errorChain: array(row.errorChain).map(value => { const r = record(value); return {
      nodeId: text(r.nodeId), nodeTitle: nullableText(r.nodeTitle), executorType: nullableText(r.executorType),
      errorText: nullableText(r.errorText), analysis: text(r.analysis),
    }; }),
    fixSuggestions: array(row.fixSuggestions).map(value => { const r = record(value); return {
      nodeId: text(r.nodeId), field: text(r.field), oldValue: text(r.oldValue), newValue: text(r.newValue), reason: text(r.reason),
    }; }),
    diff: array(row.diff).map(value => { const r = record(value);
      if (!['add', 'change', 'remove'].includes(String(r.type))) invalid('变更类型');
      return { type: r.type as 'add' | 'change' | 'remove', path: text(r.path),
        ...Object.fromEntries(['value', 'oldValue', 'newValue'].filter(key => r[key] !== undefined).map(key => [key, text(r[key])])) };
    }) };
}
const scopeKey = (scope: RunActionScope) => JSON.stringify([scope.userId, scope.workflowId, scope.runId]);

/** Only used before the mutation call; preserve transport/auth/notification metadata. */
function notDispatched(error: unknown): unknown {
  const phase = { dispatched: false, unknownOutcome: false };
  if (error && typeof error === 'object') {
    try { return Object.assign(error, phase); } catch { /* Frozen external errors need a metadata-preserving wrapper. */ }
  }
  return Object.assign(new Error(error instanceof Error ? error.message : '操作预检失败，未发送操作'),
    error && typeof error === 'object' ? error : {}, { cause: error }, phase);
}
/** Checked synchronously immediately before calling a mutation, never used to retract a sent command. */
type DispatchGuard = () => boolean;
function beforeDispatch(signal?: AbortSignal, isCurrent?: DispatchGuard) {
  try {
    signal?.throwIfAborted();
    if (isCurrent && !isCurrent()) throw new Error('操作范围已失效，未发送操作');
  } catch (error) { throw notDispatched(error); }
}

/** No global identity, retries or publish fallbacks. Every write re-reads exact-Run capabilities. */
export function createRunActionsService(api: RunActionsController = runActionsController) {
  // Optional receipt cross-check. Server-session scope echoes also permit reload-safe editor handoff.
  const diagnoses = new Map<string, string>();
  async function access(scope: RunActionScope, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const result = capabilities(await api.capabilities(scope, signal), scope);
    signal?.throwIfAborted();
    return result;
  }
  async function permit(scope: RunActionScope, key: 'canAnalyze' | 'canDiagnose' | 'canRerun' | 'canDelete', signal?: AbortSignal) {
    try {
      const result = await access(scope, signal);
      if (!result.canView || result[key] !== true) {
        throw Object.assign(new Error('403：当前运行操作未获授权，未发送操作'), { status: 403 });
      }
    } catch (error) { throw notDispatched(error); }
  }
  return {
    async capabilities(input: RunActionScope, signal?: AbortSignal) { return access(runActionScope(input), signal); },
    async eligibleBots(input: RunActionScope, signal?: AbortSignal): Promise<{ bots: RunActionBot[] }> {
      const scope = runActionScope(input); signal?.throwIfAborted();
      const row = payload(await api.eligibleBots(scope, signal)); optionalScope(row, scope);
      return { bots: array(row.bots).map(value => { const bot = record(value); return { botId: id(bot.botId),
        ...((bot.botName === null || bot.botName === undefined) ? {} : { botName: text(bot.botName) }), ...((bot.env === null || bot.env === undefined) ? {} : { env: id(bot.env) }) }; }) };
    },
    async analyze(inputScope: RunActionScope, input: RunAnalyzeInput = {}, signal?: AbortSignal, isCurrent?: DispatchGuard): Promise<RunAnalysisReceipt> {
      const scope = runActionScope(inputScope);
      const selection = { ...(input.botId === undefined ? {} : { botId: id(input.botId) }), ...(input.botEnv === undefined ? {} : { botEnv: id(input.botEnv) }) };
      await permit(scope, 'canAnalyze', signal);
      beforeDispatch(signal, isCurrent);
      return receipt(await api.analyze(scope, selection, signal), row => {
        confirmed(row, scope); same(row.flowId, scope.runId);
        const ids = optionalIds(row, ['analysisId', 'taskId', 'stepId']);
        if (!ids.analysisId && !(ids.taskId && ids.stepId)) invalid('分析回执');
        if (!['created', 'dispatching', 'dispatched', 'pending', 'queued', 'running', 'analyzing', 'completed'].includes(String(row.status))) invalid('分析受理状态');
        return { ok: true, flowId: scope.runId, status: id(row.status), ...ids,
          ...(row.duplicate === undefined ? {} : { duplicate: bool(row.duplicate) }),
          ...(row.diagnosisCount === undefined ? {} : { diagnosisCount: number(row.diagnosisCount) }),
          ...(row.suggestionCount === undefined ? {} : { suggestionCount: number(row.suggestionCount) }) };
      });
    },
    async analysisResult(input: RunActionScope, analysisId?: string, signal?: AbortSignal): Promise<{ analysis: RunAnalysis | null }> {
      const scope = runActionScope(input); if (analysisId !== undefined) id(analysisId); signal?.throwIfAborted();
      const row = payload(await api.analysisResult(scope, analysisId, signal)); optionalScope(row, scope);
      return { analysis: row.analysis === null ? null : analysis(record(row.analysis), scope, analysisId) };
    },
    async analysisProgress(input: RunActionScope, signal?: AbortSignal): Promise<RunAnalysisProgress> {
      const scope = runActionScope(input); signal?.throwIfAborted();
      const row = payload(await api.analysisProgress(scope, signal)); optionalScope(row, scope);
      const analysisId = row.analysisId === null ? null : id(row.analysisId), status = row.status === null ? null : id(row.status);
      if ((analysisId === null) !== (status === null) || analysisId === null && row.progress !== null) invalid('分析状态');
      const progress = row.progress === null ? null : { ...record(row.progress) };
      if (progress?.message !== undefined) text(progress.message);
      return { analysisId, status, ...optionalIds(row, ['taskId', 'stepId']), progress: progress as RunAnalysisProgress['progress'] };
    },
    async diagnose(inputScope: RunActionScope, input: RunDiagnoseInput = {}, signal?: AbortSignal, isCurrent?: DispatchGuard): Promise<RunDiagnosisReceipt> {
      const scope = runActionScope(inputScope), customPrompt = input.customPrompt;
      if (customPrompt !== undefined && (typeof customPrompt !== 'string' || customPrompt.length > 2000)) invalid('补充诊断要求');
      await permit(scope, 'canDiagnose', signal);
      beforeDispatch(signal, isCurrent);
      const result = receipt(await api.diagnose(scope, customPrompt === undefined ? {} : { customPrompt }, signal), row => {
        confirmed(row, scope); same(row.workflowId, scope.workflowId); same(row.flowId, scope.runId);
        if (row.status !== 'pending' || !['baas', 'llm'].includes(String(row.channel))) invalid('诊断回执');
        if (row.channel === 'baas') { id(row.messageId); id(row.sessionId); }
        return { ok: true as const, flowId: scope.runId, diagnosisId: id(row.diagnosisId), workflowId: scope.workflowId,
          // The llm fallback has no BaaS message/session, represented by empty strings on the wire.
          messageId: text(row.messageId), sessionId: text(row.sessionId), channel: row.channel as 'baas' | 'llm', status: 'pending' as const };
      });
      const prior = diagnoses.get(result.diagnosisId);
      if (prior !== undefined && prior !== scopeKey(scope)) throw new RunActionContractError('诊断 ID 归属冲突', { dispatched: true });
      diagnoses.set(result.diagnosisId, scopeKey(scope));
      return result;
    },
    async diagnosis(input: RunActionScope, diagnosisId: string, signal?: AbortSignal): Promise<RunDiagnosis> {
      const scope = runActionScope(input); id(diagnosisId); signal?.throwIfAborted();
      const bound = diagnoses.get(diagnosisId);
      if (bound !== undefined && bound !== scopeKey(scope)) invalid('诊断回执归属');
      // Server independently checks original principal plus current exact Run access on every poll.
      const row = record(await api.diagnosis(scope, diagnosisId, signal)); optionalScope(row, scope);
      // These echoes come from the server's stored session, not from a caller-supplied query.
      same(row.diagnosisId, diagnosisId); same(row.flowId, scope.runId); same(row.workflowId, scope.workflowId);
      const echoed = { diagnosisId, flowId: scope.runId, workflowId: scope.workflowId };
      if (!['pending', 'running', 'completed', 'failed'].includes(String(row.status)) || row.ok === false
        || row.success !== undefined || row.code !== undefined) invalid('诊断状态');
      if (row.status !== 'failed' && row.error !== undefined) invalid('诊断错误状态');
      if (row.status !== 'completed' && row.result !== undefined) invalid('未完成的诊断结果');
      if (row.status === 'completed') {
        if (row.error !== undefined) invalid('诊断结果');
        return { ...echoed, status: 'completed', result: diagnosisResult(row.result, scope, diagnosisId) };
      }
      return { ...echoed, status: row.status as 'pending' | 'running' | 'failed', ...(row.error === undefined ? {} : { error: text(row.error) }) };
    },
    async rerun(input: RunActionScope, signal?: AbortSignal, isCurrent?: DispatchGuard): Promise<RunRerunReceipt> {
      const scope = runActionScope(input); await permit(scope, 'canRerun', signal);
      beforeDispatch(signal, isCurrent);
      return receipt(await api.rerun(scope, signal), row => {
        confirmed(row, scope); same(row.flowId, scope.runId);
        if (row.outcome !== undefined && row.outcome !== 'sent') invalid('重跑派发结果');
        return { ok: true, flowId: scope.runId, requestId: id(row.requestId), messageId: id(row.messageId), sessionId: id(row.sessionId),
          newFlowId: row.newFlowId === null ? null : id(row.newFlowId), ...(row.outcome === undefined ? {} : { outcome: 'sent' }) };
      });
    },
    async deleteRun(input: RunActionScope, signal?: AbortSignal, isCurrent?: DispatchGuard): Promise<RunDeleteReceipt> {
      const scope = runActionScope(input); await permit(scope, 'canDelete', signal);
      beforeDispatch(signal, isCurrent);
      return receipt(await api.deleteRun(scope, signal), row => {
        optionalScope(row, scope); if (row.deleted !== true) invalid('删除回执'); const d = record(row.details);
        return { deleted: true, details: { nodes: number(d.nodes), events: number(d.events), metrics: number(d.metrics), alerts: number(d.alerts) } };
      });
    },
    async approvals(input: RunActionScope, signal?: AbortSignal, cursor?: string): Promise<ApprovalPage> {
      const scope = runActionScope(input); signal?.throwIfAborted();
      if (cursor !== undefined && (typeof cursor !== 'string' || !cursor || cursor.length > 256 || cursor !== cursor.trim())) invalid('审批游标');
      const raw = await api.approvals(scope, signal, cursor); optionalScope(record(raw), scope);
      // Existing workbench validators remain authoritative for status, per-card canAct and pagination.
      const page = parseApprovalPage(raw, { workflowId: scope.workflowId, role: 'approver', limit: 20, ...(cursor === undefined ? {} : { cursor }) });
      page.items.forEach(item => { same(item.workflowId, scope.workflowId); same(item.flowId, scope.runId); });
      return page;
    },
  };
}
export const runActionsService = createRunActionsService();
