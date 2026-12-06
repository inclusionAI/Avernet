/** Transport-free contracts for explicit, exact-Run actions. No mutation implies publication. */
export interface RunActionScope {
  readonly userId: string;
  readonly workflowId: string;
  readonly runId: string;
}
export interface RunActionCapabilities {
  flowId: string;
  workflowId: string;
  canView: boolean;
  canAnalyze: boolean;
  /** Wire canAutoHeal means diagnosis only, not save, deploy or execution. */
  canDiagnose: boolean;
  canRerun: boolean;
  canDelete: boolean;
  reasons: Record<string, string>;
}
export interface RunActionBot { botId: string; botName?: string; env?: string }
export interface RunAnalyzeInput { botId?: string; botEnv?: string }
export interface RunDiagnoseInput { customPrompt?: string }
export interface RunAnalysisReceipt {
  ok: true;
  flowId: string;
  analysisId?: string;
  taskId?: string;
  stepId?: string;
  status: string;
  duplicate?: boolean;
  diagnosisCount?: number;
  suggestionCount?: number;
}
export interface RunAnalysis {
  analysisId: string;
  flowId: string;
  workflowId: string;
  status: string;
  evidenceStatus: string | null;
  requestedAtMs?: number;
  completedAtMs?: number | null;
  errorCode: string | null;
  facts: string[];
  inferences: string[];
  unknowns: string[];
  diagnoses: Record<string, unknown>[];
}
export interface RunAnalysisProgress {
  analysisId: string | null;
  status: string | null;
  taskId?: string;
  stepId?: string;
  progress: (Record<string, unknown> & { message?: string }) | null;
}
export interface RunDiagnosisReceipt {
  ok: true;
  flowId: string;
  diagnosisId: string;
  workflowId: string;
  messageId: string;
  sessionId: string;
  channel: 'baas' | 'llm';
  status: 'pending';
}
export interface RunDiagnosisResult {
  ok: true;
  diagnosisId: string;
  workflowId: string;
  summary: string;
  errorChain: Array<{ nodeId: string; nodeTitle: string | null; executorType: string | null; errorText: string | null; analysis: string }>;
  fixSuggestions: Array<{ nodeId: string; field: string; oldValue: string; newValue: string; reason: string }>;
  fixedYaml: string;
  /** An untrusted candidate, preserved for the controlled editor validation flow. */
  fixedSpec: Record<string, unknown> | null;
  diff: Array<{ type: 'add' | 'change' | 'remove'; path: string; value?: string; oldValue?: string; newValue?: string }>;
}
export interface RunDiagnosis {
  diagnosisId: string;
  flowId: string;
  workflowId: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  result?: RunDiagnosisResult;
  error?: string;
}
export interface RunRerunReceipt {
  ok: true;
  flowId: string;
  requestId: string;
  messageId: string;
  sessionId: string;
  outcome?: 'sent';
  /** Acceptance is not evidence of a new persisted Run. Never substitute messageId. */
  newFlowId: string | null;
}
export interface RunDeleteReceipt {
  deleted: true;
  details: { nodes: number; events: number; metrics: number; alerts: number };
}

/** Only protocol/locally rejected values use this error. HTTP/auth/abort errors pass through unchanged. */
export class RunActionContractError extends Error {
  readonly code = 'RUN_ACTION_CONTRACT_INVALID';
  readonly dispatched: boolean;
  readonly unknownOutcome: boolean;
  readonly status?: number;
  readonly data?: unknown;
  constructor(message: string, options: { dispatched?: boolean; data?: unknown } = {}) {
    super(message);
    this.name = 'RunActionContractError';
    this.dispatched = options.dispatched === true;
    this.unknownOutcome = this.dispatched;
    this.status = this.dispatched ? undefined : 409;
    this.data = options.data;
  }
}
export function runActionId(value: unknown, label = 'ID'): string {
  if (typeof value !== 'string' || !value.trim() || value !== value.trim() || value.length > 1024 ||
    /[\u0000-\u001f\u007f]/.test(value) || value === '.' || value === '..') {
    throw new RunActionContractError(`${label}无效，未发送操作`);
  }
  try { encodeURIComponent(value); } catch { throw new RunActionContractError(`${label}编码无效`); }
  return value;
}
/** Snapshot before awaiting so a caller cannot retarget an in-flight action by mutating its object. */
export function runActionScope(scope: RunActionScope): RunActionScope {
  return Object.freeze({ userId: runActionId(scope?.userId, '用户身份'),
    workflowId: runActionId(scope?.workflowId, '工作流'), runId: runActionId(scope?.runId, '运行') });
}
