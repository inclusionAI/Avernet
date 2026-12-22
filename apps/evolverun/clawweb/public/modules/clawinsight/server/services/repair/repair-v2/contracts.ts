import type { ExecutionRequest, ExecutionTask, ExecutionJudgment, RecoveryTermination } from "../common/execution-contracts.js";
import type { RepairGoals } from "./outcomes.js";
export type RepairRequest = ExecutionRequest & { description: string; diagnosis?: string; inputDigest: string };
export type RepairEffect = "recovered" | "not_recovered" | "unknown";
export type RepairJudgment = Pick<ExecutionJudgment, "delivery" | "response" | "summary" | "evidence_ids"> & {
  effect: RepairEffect;
  goals: RepairGoals;
};
export type RepairOutcome =
  | "processing"
  | "waiting_owner"
  | "unknown"
  | "resolved"
  | "no_action_needed"
  | "owner_handoff"
  | "user_continued"
  | "code_defect"
  | "need_more_info"
  | "unresolved"
  | "failed"
  | "canceled";
export interface RepairTask extends ExecutionTask {
  request: RepairRequest;
  level: "approval";
  controlPlaneEnvironment: "pre" | "prod";
  runtimeTarget: NonNullable<ExecutionTask["runtimeTarget"]>;
  current: { stepId: string };
  authorizationScopeDigest: string;
  judgment: RepairJudgment | null;
  resultVersion: number;
  final_summary?: string;
  termination?: RecoveryTermination;
  completionReason?: "unresolved" | "no_recovery_needed" | "owner_handoff" | "user_continued" | "insufficient_evidence";
}
