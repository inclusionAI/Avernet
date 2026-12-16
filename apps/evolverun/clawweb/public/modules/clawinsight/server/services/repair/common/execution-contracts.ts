import type { AgentExecution } from "./agent-execution.js";
import type { AisArtifactContract } from "@avernet/clawevolve/server/services/ais/ais-artifact-contract";
import type { AgentRuntimeTargetSnapshot } from "./agent-tools/contracts.js";
import type { AgentPlanAction } from "./agent-tools/contracts.js";
import type { BotRuntimeIdentity } from "@avernet/clawweb-shared/server/services/bot-runtime";
export type { MessageReceipt as DeliveryReceipt } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { MessageReceipt as DeliveryReceipt } from "@avernet/clawweb-shared/server/services/bot-runtime";
export type RecoveryActor = { userId: string; isAdmin: boolean };
/** Optional after-hook; implementations must isolate notification failures from business work. */
export interface RecoveryActionNotifier {
  after(input: {
    taskId: string;
    eventId: string;
    kind: "message" | "plan" | "execution" | "result" | "owner_card_sent";
  }): void;
}
/** Read-only projection of existing auxiliary Steps; never contains workload credentials. */
export type RecoveryTermination = { status: "remote_stopped" | "remote_stop_failed" | "stop_pending"; aisJobId: string | null };
export type RecoveryExecutionView = {
  executionId: string;
  attempt: number;
  effectRecheckRequestId?: string;
  status: string;
  jobId: string | null;
  jobUrl: string | null;
  termination?: RecoveryTermination;
};
export type RecoveryResult = {
  event_id: string;
  delivery: {
    delivery_key: string;
    status: DeliveryReceipt["status"];
    result_text: string;
    result_payload?: Record<string, string | number>;
    started_at_ms: number;
    finished_at_ms: number;
    error: string | null;
  };
};
export type RecoveryLevel = "debug" | "approval" | "automatic";
export type RecoveryTaskStatus = "running" | "waiting_owner" | "waiting_effect" | "completed" | "failed" | "canceled";
export type RecoveryPhase = "assess" | "observe" | "plan" | "apply" | "verify";
export type RecoveryEffect = "recovered" | "not_recovered" | "unknown" | "not_intervened";
export type RecoveryOwnerHandoffContent = { summary: string; instructions: string; reason?: "owner_material_needed" };
/** Owner processing receipt; neither environment approval nor proof of recovery. */
export type RecoveryOwnerRequestInput = {
  reason: "permission";
  summary: string;
  instructions: string;
  evidence_ids: string[];
};
export type RecoveryOwnerRequest = RecoveryOwnerRequestInput & {
  requestId: string;
  revision: number;
  status: "pending" | "confirmed" | "expired";
  resumePhase: RecoveryPhase;
  createdAtMs: number;
  feedback?: { userId: string; text: string; atMs: number };
};
export type RecoveryEvidence = {
  evidence_id: string;
  tool_call_id: string;
  source: string;
  location: string;
  excerpt: string;
};
/** Approved business action; concrete transport details are optional execution references. */
export type RecoveryPlanAction = Omit<AgentPlanAction, "type"> & {
  type?: AgentPlanAction["type"];
  operationScope?: import("./action-scope.js").RecoveryActionScope;
};
export type RecoveryPlan = {
  summary: string;
  basis: string;
  scope: string;
  verification: string;
  actions: RecoveryPlanAction[];
  owner_cooperation: Array<{ request: string; basis: string }>;
};
export type RecoveryTimelineEvent = {
  event_id: string;
  at_ms: number;
  kind:
    | "created"
    | "handbook"
    | "assessment"
    | "message"
    | "observation"
    | "plan"
    | "owner_decision"
    | "operation"
    | "waiting"
    | "resumed"
    | "execution"
    | "notification"
    | "result"
    | "annotation"
    | "termination";
  actor: "service" | "agent" | "owner";
  summary: string;
  payload: Record<string, unknown>;
};
export type RecoveryEffectWait = { firstAt: number; sinceAt: number; resumes: number };
export type RecoveryEffectResumeSlot = { firstExecutionNo: number; lastExecutionNo?: number };
export type RecoveryExecution = AgentExecution & {
  /** Persisted before the RPC boundary; unknown must never be inferred to mean not sent. */
  dispatchState?: "not_sent" | "unknown" | "submitted";
  effectRecheck?: { requestId: string; phase: "observe" | "verify" };
};
export type RecoveryReportSource = { executionId: string; ticketDigest: string; phase: RecoveryPhase };

export type RecoveryExecutionControl = Pick<ExecutionTask, "taskId" | "version" | "status" | "execution">;

export type RecoverySimulationCutoff =
  | { messageId: string; traceId?: never; observationId?: never }
  | { traceId: string; observationId?: string; messageId?: never };
export type RecoverySimulation = {
  batchId: string;
  cutoffAtMs: number;
  cutoffNode: RecoverySimulationCutoff;
  inputDigest: string;
};

export type ExecutionRequest = {
  event_id: string;
  delivery_key: string;
  session_key: string;
  session_id?: string;
  fault_at_ms?: number;
  trace_id?: string;
  target: {
    bot_id: string;
    entity_id: string;
    env: "pre" | "prod";
    engine: "OC" | "CC" | "TE";
    runtime_identity?: BotRuntimeIdentity;
  };
};
export type ExecutionJudgment = {
  delivery?: "confirmed" | "unconfirmed";
  response?: "acted" | "replied" | "none" | "unknown";
  effect: RecoveryEffect;
  summary: string;
  evidence_ids: string[];
};
export interface ExecutionTask {
  taskId: string;
  request: ExecutionRequest;
  status: RecoveryTaskStatus;
  phase: RecoveryPhase;
  level: RecoveryLevel;
  version: number;
  timeline: RecoveryTimelineEvent[];
  evidence: RecoveryEvidence[];
  controlPlaneEnvironment?: import("./task-control-plane.js").AgentControlPlaneEnvironment;
  simulation?: RecoverySimulation;
  effectResumeSlot?: RecoveryEffectResumeSlot;
  effectWait?: RecoveryEffectWait;
  observationDeadlineAt: number | null;
  ownerDeadlineAt: number | null;
  ownerRequest?: RecoveryOwnerRequest;
  judgment: ExecutionJudgment | null;
  plan: (RecoveryPlan & { digest: string; approvedAt: number | null }) | null;
  cronWait?: { startedAt: number; deadlineAt: number };
  delivery?: RecoveryResult;
  runtimeTarget?: AgentRuntimeTargetSnapshot;
  authorizationScopeDigest?: string;
  current?: { stepId: string };
  execution?: RecoveryExecution;
  executionNo?: number;
  executionRetry?: { failures: number; retryAt: number; executionId?: string };
  aisExecution?: AisArtifactContract;
  requiresFreshObservation?: boolean;
  sessionReadCoverage?: import("./session-read-coverage.js").SessionReadCoverage[];
}
export interface ExecutionStore<T extends ExecutionTask, Check = never, Policy = never> {
  find(taskId: string, options?: { forBootstrap?: boolean }): Promise<T | null>;
  update(taskId: string, version: number, change: (current: T) => T, check?: Check): Promise<T | null>;
  updateExecution(
    taskId: string,
    change: (current: RecoveryExecutionControl) => RecoveryExecution | undefined,
  ): Promise<RecoveryExecutionControl | null>;
  reconcileExecution?(taskId: string, jobEnded: (id: string) => Promise<boolean>): Promise<boolean>;
  readonly reservesExecutionStep?: boolean;
  reserveExecution?(task: T, change: (task: T) => T, executionId: string, check?: Check): Promise<T | null>;
  effectResumeConfig?(environment: import("./task-control-plane.js").AgentControlPlaneEnvironment): Promise<Policy | null>;
  claimEffectResumeDispatch?(stepId: string): Promise<boolean>;
  claimRecheckDispatch?(stepId: string): Promise<boolean>;
  recordRecheckJob?(stepId: string, jobId: string, receipt: Record<string, string>): Promise<void>;
}
