import type { AgentExecution } from "../common/agent-execution.js";
import type { AisArtifactContract } from "@avernet/clawevolve/server/services/ais/ais-artifact-contract";
import type { AgentRuntimeTargetSnapshot } from "../common/agent-tools/contracts.js";
import type { RecoveryResult } from "./contracts.js";
import type { AgentPlanAction } from "../common/agent-tools/contracts.js";
import type { RecoveryRequest } from "./contracts.js";

export type RecoveryLevel = "debug" | "approval" | "automatic";
export type RecoveryTaskStatus = "running" | "waiting_owner" | "waiting_effect" | "completed" | "failed" | "canceled";
export type RecoveryPhase = "assess" | "observe" | "plan" | "apply" | "verify";
export type RecoveryEffect = "recovered" | "not_recovered" | "unknown" | "not_intervened";
export const RECOVERY_COMPLETION_REASONS = ["user_continued", "target_unavailable", "owner_handoff", "mcp_permission_required", "no_recovery_needed", "owner_timeout", "insufficient_evidence"] as const;
export type RecoveryCompletionReason = typeof RECOVERY_COMPLETION_REASONS[number];
export type RecoveryInterventionStatus = "none" | "performed" | "unknown";
/** Reasons for a verified no-intervention outcome; absent on legacy reports. */
export const RECOVERY_NO_RECOVERY_REASONS = {
  policy_excluded: "故障仍存在，策略明确排除处理",
  policy_allowed_degradation: "存在缺项，策略允许降级交付",
  policy_allowed_nonblocking: "存在局部问题，策略允许保留",
  diagnosis_unfounded: "诊断所指故障不成立",
  self_recovered: "原故障已自行恢复",
} as const;
export type RecoveryNoRecoveryReason = keyof typeof RECOVERY_NO_RECOVERY_REASONS;
export const RECOVERY_SELF_RECOVERY_TIMINGS = {
  before_diagnosis: "诊断完成时已恢复",
  after_diagnosis_before_check: "诊断后、首次核查前已恢复",
  during_check: "核查期间恢复",
  unknown: "恢复时间未确认",
} as const;
export type RecoverySelfRecoveryTiming = keyof typeof RECOVERY_SELF_RECOVERY_TIMINGS;
export type RecoveryNoRecoveryClassification = {
  noRecoveryReason: RecoveryNoRecoveryReason;
  selfRecoveryTiming: RecoverySelfRecoveryTiming | null;
};

/** Owner-facing business handoff, separate from the full investigation report. */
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
export type RecoveryAssessment = {
  goals?: import("../repair-v2/outcomes.js").RepairGoals;
  assessment_review_id?: string;
  decision: "message" | "environment" | "observe" | "wait_cron" | "no_recovery_needed";
  summary: string;
  evidence_ids: string[];
  no_recovery_reason?: RecoveryNoRecoveryReason;
  self_recovery_timing?: RecoverySelfRecoveryTiming | null;
};
export type RecoveryEvidence = {
  evidence_id: string;
  tool_call_id: string;
  source: string;
  location: string;
  excerpt: string;
};
export type RecoveryJudgment = {
  goals?: import("../repair-v2/outcomes.js").RepairGoals;
  delivery: "confirmed" | "unconfirmed";
  response: "acted" | "replied" | "none" | "unknown";
  effect: RecoveryEffect;
  summary: string;
  evidence_ids: string[];
  no_recovery_reason?: RecoveryNoRecoveryReason;
  self_recovery_timing?: RecoverySelfRecoveryTiming | null;
};
/** Approved business action; concrete transport details are optional execution references. */
export type RecoveryPlanAction = Omit<AgentPlanAction, "type"> & { type?: AgentPlanAction["type"]; operationScope?: import("./action-scope.js").RecoveryActionScope };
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
  kind: "created" | "handbook" | "assessment" | "message" | "observation" | "plan" | "owner_decision" | "operation" | "waiting" | "resumed" | "execution" | "notification" | "result" | "annotation" | "termination";
  actor: "service" | "agent" | "owner";
  summary: string;
  payload: Record<string, unknown>;
};
export type RecoveryEffectWait = { firstAt: number; sinceAt: number; resumes: number };
export type RecoveryEffectResumeSlot = { firstExecutionNo: number; lastExecutionNo?: number };
export type RecoveryEffectResumeConfig = { id: number; version: number; concurrency: number } & import("./effect-resume.js").EffectResumePolicy;
export type RecoveryExecution = AgentExecution & {
  /** Persisted before the RPC boundary; unknown must never be inferred to mean not sent. */
  dispatchState?: 'not_sent' | 'unknown' | 'submitted';
  effectRecheck?: { requestId: string; phase: "observe" | "verify" } };
export type RecoveryEffectRecheckAck = { task_id: string; status: "accepted"; execution_id: string }
  | { task_id: string; status: "result_queued"; result_version: number };
/** Trusted context from Agent ticket verification; rechecked under the task lock. */
export type RecoveryReportSource = { executionId: string; ticketDigest: string; phase: RecoveryPhase };

export type RecoveryExecutionControl = Pick<RecoveryTaskState, "taskId" | "version" | "status" | "execution">;

export type RecoveryMaintenanceTask = Pick<RecoveryTaskState,
  "taskId" | "status" | "phase" | "controlPlaneEnvironment" | "observationDeadlineAt" | "effectWait" | "effectResumeSlot" | "execution" | "executionRetry" | "requiresFreshObservation"> & {
    compact: true;
    maintenanceKind?: import("./schedule.js").RecoveryMaintenanceKind;
    capacityState?: import("./schedule.js").RecoveryCapacityState;
    ownerDeadlineAt?: number | null;
    ownerCardExpiryUpdate?: import("./owner-wait.js").RecoveryOwnerCardExpiryUpdate;
    completionReason?: RecoveryCompletionReason;
    target?: import("./schedule.js").RecoveryScheduleTarget;
    publicBaseUrl?: string;
  };

export type RecoveryTaskState = {
  /** Present only for a frozen offline run; never grants live target access. */
  simulation?: import("./simulation.js").RecoverySimulation;
  schemaVersion: "session-recovery-task/v1";
  taskId: string;
  request: RecoveryRequest;
  level: RecoveryLevel;
  /** Frozen at admission; absent only on tasks created before quota support. */
  teamKey?: string;
  quotaPool?: import('./quota.js').RecoveryQuotaPool;
  status: RecoveryTaskStatus;
  /** Structured explanation of a verified no-intervention outcome, independent of effect. */
  noRecoveryReason?: RecoveryNoRecoveryReason;
  /** Separate timing dimension; NULL for reasons other than self_recovered. */
  selfRecoveryTiming?: RecoverySelfRecoveryTiming | null;
  /** Why assessment or recovery ended normally. The MCP reason is read-only legacy compatibility. */
  completionReason?: RecoveryCompletionReason;
  phase: RecoveryPhase;
  version: number;
  /** Absent on legacy tasks; never inferred from the target Bot environment. */
  controlPlaneEnvironment?: import("../common/task-control-plane.js").AgentControlPlaneEnvironment;
  /** Absent on legacy tasks; only true enables read-only sharing. */
  shared?: boolean;
  observationDeadlineAt: number | null;
  effectWait?: RecoveryEffectWait;
  /** Holds a shared dispatch slot until the AIS steps in this round have settled. */
  effectResumeSlot?: RecoveryEffectResumeSlot;
  /** Pre-intervention Cron observation; survives execution recovery, never extends itself. */
  cronWait?: { startedAt: number; deadlineAt: number };
  ownerDeadlineAt: number | null;
  ownerCardExpiryUpdate?: import("./owner-wait.js").RecoveryOwnerCardExpiryUpdate;
  /** Absent on legacy tasks and ordinary terminal Owner handoffs. */
  ownerRequest?: RecoveryOwnerRequest;
  plan: (RecoveryPlan & { digest: string; approvedAt: number | null }) | null;
  judgment: RecoveryJudgment | null;
  /** Agent-authored overall closeout summary; absent on legacy tasks or failed generation. */
  final_summary?: string;
  evidence: RecoveryEvidence[];
  delivery?: RecoveryResult;
  runtimeTarget?: AgentRuntimeTargetSnapshot;
  authorizationScopeDigest?: string;
  current?: { stepId: string };
  execution?: RecoveryExecution;
  executionNo?: number;
  /** Task-wide infrastructure failure budget; retryAt is zero while an attempt is active. */
  executionRetry?: { failures: number; retryAt: number; executionId?: string };
  aisExecution?: AisArtifactContract;
  requiresFreshObservation?: boolean;
};
export type RecoveryTaskResult = {
  event_id: string;
  task_id: string;
  result_version: number;
  status: "waiting_effect" | "completed" | "failed" | "canceled";
  phase: RecoveryPhase;
  waiting_reason: "effect" | null;
  completion_reason?: RecoveryCompletionReason;
  effect: RecoveryEffect;
  /** Whether any intervention is confirmed; independent of business recovery. Omitted by legacy senders. */
  intervention_status?: RecoveryInterventionStatus;
  result_text: string;
  evidence_ids: string[];
  delivery?: RecoveryResult["delivery"];
  evidence?: RecoveryEvidence[];
  error?: string | null;
};

export type RecoveryStoredTask = RecoveryTaskState & {
  /** Frozen credential reference; historical tasks use the Base deployment default. Never stores a secret value. */
  modelApiKeyRef?: string | null;
  /** Opt-in bootstrap-only audit references; absent from maintenance and mutation reads. */
  trajectoryIndexReads?: import("./bootstrap-evidence.js").TrajectoryIndexRead[];
  /** Transient facts from the existing read audit; never a claim of full session coverage. */
  sessionReadCoverage?: import("./session-read-coverage.js").SessionReadCoverage[];
  /** Transient bounds from controlled reads; excluded from config, artifacts and public projections. */
  noRecoveryReadFacts?: import("./no-recovery-evidence.js").NoRecoveryReadFact[];
  /** Transient projection of the complete tool ledger; never persisted or supplied by the Agent. */
  interventionStatus?: RecoveryInterventionStatus;
  /** Written only at task creation; absence means historical audit coverage cannot be proven. */
  interventionAuditComplete?: true;
  timeline: RecoveryTimelineEvent[];
};
/** A result snapshot is archived atomically with this transition; never stored in Task config. */
export type RecoveryTaskChange = RecoveryStoredTask & { resultToReport?: RecoveryTaskResult };

export type RecoveryEffectConfigCheck =
  | { environment: import("../common/task-control-plane.js").AgentControlPlaneEnvironment; config: RecoveryEffectResumeConfig }
  | { environment: import("../common/task-control-plane.js").AgentControlPlaneEnvironment; config: RecoveryEffectResumeConfig | null;
      recheck: { register: boolean; diagnosisVersion: number } };

export type RecoveryTaskDuplicate = Pick<RecoveryStoredTask, 'request' | 'simulation'>;

export type RecoveryMaintenancePolicy = { available: true; config: RecoveryEffectResumeConfig | null } | { available: false };

export interface RecoveryMaintenanceScan {
  next(): Promise<RecoveryMaintenanceTask[]>;
  beforeAction(taskId: string): Promise<boolean | void>;
  complete(taskId: string): Promise<void>;
  occupiedEffectSlots(): Promise<number>;
}

export type RecoveryTaskMutationContext = { ownerExpiryEnabled: boolean };
export type RecoveryTaskCommitCheck = { ownerWait: true; assertLease?: () => void };

export interface RecoveryTaskStore {
  openMaintenance?(environment: import("../common/task-control-plane.js").AgentControlPlaneEnvironment,
    jobEnded: (jobId: string) => Promise<boolean>, assertLease: () => void, policy: RecoveryMaintenancePolicy): Promise<RecoveryMaintenanceScan>;
  /** Database-only identity read; old external stores can retain their full find implementation. */
  findForDedup?(taskId: string): Promise<RecoveryTaskDuplicate | null>;
  listTasks?(query: import('./task-list.js').RecoveryTaskListQuery, ownerId: string,
    targets?: readonly import('./task-list.js').RecoveryTaskListTarget[]): Promise<import('./task-list.js').RecoveryTaskListPage>;
  reserveExecution?(task: RecoveryStoredTask, change: (current: RecoveryStoredTask) => RecoveryTaskChange,
    executionId: string, check?: RecoveryEffectConfigCheck): Promise<RecoveryStoredTask | null>;
  reconcileExecution?(taskId: string, jobEnded: (jobId: string) => Promise<boolean>): Promise<boolean>;
  create(value: RecoveryStoredTask, stepId: string): Promise<void>;
  /** Admission precedes preparation; returns false only for a matching existing task. */
  createPrepared?(value: RecoveryStoredTask, stepId: string, prepare: () => Promise<void>, signal?: AbortSignal): Promise<boolean>;
  find(taskId: string, options?: { forBootstrap?: boolean }): Promise<RecoveryStoredTask | null>;
  /** Row-locked execution control only; no phase reports or artifact hydration. Undefined means no write. */
  updateExecution(taskId: string, change: (current: RecoveryExecutionControl) => RecoveryExecution | undefined): Promise<RecoveryExecutionControl | null>;
  listForEvent(eventId: string, ownerId: string, isAdmin: boolean): Promise<RecoveryStoredTask[]>;
  update(taskId: string, expectedVersion: number, change: (current: RecoveryStoredTask, context: RecoveryTaskMutationContext) => RecoveryTaskChange,
    effectResumeClaim?: RecoveryEffectConfigCheck, check?: RecoveryTaskCommitCheck): Promise<RecoveryStoredTask | null>;
  /** Short, field-specific update of existing expired-card work; never hydrates or rewrites reports. */
  updateOwnerCardExpiry?(taskId: string, requestId: string,
    change: (current: import("./owner-wait.js").RecoveryOwnerCardExpiryUpdate | undefined) => import("./owner-wait.js").RecoveryOwnerCardExpiryUpdate | undefined): Promise<boolean>;
  claimRecheckDispatch?(stepId: string): Promise<boolean>;
  recordRecheckJob?(stepId: string, jobId: string, receipt: Record<string, string>): Promise<void>;
  latestDiagnosisEffect?(task: RecoveryStoredTask): Promise<{ version: number; effect: RecoveryEffect } | null>;
  effectResumeConfig?(environment: import("../common/task-control-plane.js").AgentControlPlaneEnvironment): Promise<RecoveryEffectResumeConfig | null>;
  claimEffectResumeDispatch?(stepId: string): Promise<boolean>;
  settleEffectResumeSlot?(taskId: string, slot: RecoveryEffectResumeSlot, jobEnded: (jobId: string) => Promise<boolean>): Promise<boolean>;
  /** Append a notification fact atomically without changing the Agent's business-state version. */
  appendNotification(taskId: string, event: RecoveryTimelineEvent): Promise<boolean>;
  /** Append the callback outcome without changing the Agent's business-state version. */
  appendResultOutcome(taskId: string, resultVersion: number, attempts: number, accepted: boolean): Promise<void>;
  listForMaintenance?(limit: number, afterTaskId?: string, environment?: import("../common/task-control-plane.js").AgentControlPlaneEnvironment): Promise<Array<RecoveryStoredTask | RecoveryMaintenanceTask>>;
}
