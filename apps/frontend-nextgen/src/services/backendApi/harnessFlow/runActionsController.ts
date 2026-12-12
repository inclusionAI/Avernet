/** Same-origin wire protocol only. Scope, permissions and receipts are validated by Service. */
import { backendRequest } from '../httpClient';

export interface RunActionsScopeDto { userId: string; workflowId: string; runId: string }
export interface RunActionsAnalyzeDto { botId?: string; botEnv?: string }
export interface RunActionsDiagnoseDto { customPrompt?: string }
const BASE = '/openapi/v1/harnessflow/api';
const run = (id: string) => `/runs/${encodeURIComponent(id)}`;
const analysis = (id: string) => `/evolve${run(id)}`;
function send(path: string, method: 'GET' | 'POST' | 'DELETE', scope: RunActionsScopeDto,
  signal?: AbortSignal, params?: Record<string, unknown>, data?: unknown, recovery = false): Promise<unknown> {
  if (!scope.userId?.trim() || scope.userId !== scope.userId.trim() || /[\r\n]/.test(scope.userId)) throw new Error('缺少明确的用户身份');
  signal?.throwIfAborted();
  // The browser supplies Origin. Never manufacture it from location, Host or a query/header identity.
  // X-User-Id is explicit display context, not an authorization grant; the host verifies its principal.
  return backendRequest(`${BASE}${path}`, {
    method, injectUserId: false, retryOnTransient: false, suppressErrorNotification: true, signal,
    headers: { 'X-User-Id': scope.userId, ...(method === 'GET' ? {} : {
      'Content-Type': 'application/json', [recovery ? 'X-Run-Recovery-CSRF' : 'X-Run-Action-CSRF']: '1',
    }) },
    ...(params === undefined ? {} : { params }), ...(data === undefined ? {} : { data }),
  });
}
export const runActionsController = {
  capabilities: (scope: RunActionsScopeDto, signal?: AbortSignal) => send(`${run(scope.runId)}/action-capabilities`, 'GET', scope, signal),
  eligibleBots: (scope: RunActionsScopeDto, signal?: AbortSignal) => send('/evolve/runs/eligible-bots', 'GET', scope, signal, { workflowId: scope.workflowId }),
  analyze: (scope: RunActionsScopeDto, input: RunActionsAnalyzeDto, signal?: AbortSignal) =>
    send(`${analysis(scope.runId)}/analyze`, 'POST', scope, signal, undefined,
      { ...(input.botId === undefined ? {} : { botId: input.botId }), ...(input.botEnv === undefined ? {} : { botEnv: input.botEnv }) }),
  analysisResult: (scope: RunActionsScopeDto, analysisId?: string, signal?: AbortSignal) =>
    send(`${analysis(scope.runId)}/analysis-result`, 'GET', scope, signal, analysisId === undefined ? undefined : { analysisId }),
  analysisProgress: (scope: RunActionsScopeDto, signal?: AbortSignal) => send(`${analysis(scope.runId)}/analysis-progress`, 'GET', scope, signal),
  diagnose: (scope: RunActionsScopeDto, input: RunActionsDiagnoseDto, signal?: AbortSignal) =>
    send('/auto-heal/diagnose', 'POST', scope, signal, undefined,
      { flowId: scope.runId, ...(input.customPrompt === undefined ? {} : { customPrompt: input.customPrompt }) }),
  diagnosis: (scope: RunActionsScopeDto, diagnosisId: string, signal?: AbortSignal) =>
    send(`/auto-heal/diagnoses/${encodeURIComponent(diagnosisId)}`, 'GET', scope, signal),
  rerun: (scope: RunActionsScopeDto, signal?: AbortSignal) => send(`${run(scope.runId)}/rerun`, 'POST', scope, signal, undefined, {}, true),
  // Bodyless DELETE is intentional. Never add data:{} or user_id to its payload.
  deleteRun: (scope: RunActionsScopeDto, signal?: AbortSignal) => send(run(scope.runId), 'DELETE', scope, signal),
  approvals: (scope: RunActionsScopeDto, signal?: AbortSignal, cursor?: string) =>
    send('/approval/search', 'GET', scope, signal, { workflowId: scope.workflowId, flowId: scope.runId, role: 'approver', limit: 20,
      ...(cursor === undefined ? {} : { cursor }) }),
};
export type RunActionsController = typeof runActionsController;
