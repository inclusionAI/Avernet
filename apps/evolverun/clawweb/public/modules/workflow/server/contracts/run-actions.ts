import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';

/** Browser Service API. Principals and origins are supplied by a verified host. */
export type RunActionPrincipal = { actorId: string; isAdmin?: boolean };
export type RunActionRun = {
  flow_id: string; workflow_id: string; origin_bot_id: string | null; status: string;
};
export type RunActionCapabilities = {
  flowId: string; workflowId: string; canView: true;
  canAnalyze: boolean; canAutoHeal: boolean; canAutoHealRun: boolean;
  canRetry: boolean; canRerun: boolean; canDelete: boolean;
  /** Approval authority remains per-card canAct, never implied by admin status. */
  approvalPolicy: 'assigned-only';
  retryProtocol: 'run-id' | 'new-session-message' | 'legacy-chat' | null;
  reasons: Record<string, string>;
};
export interface RunActionPermissions {
  resolveRunViewScope(workflowId: string, actorId: string): Promise<RunViewScope>;
  hasExecutePermission(workflowId: string, actorId: string, botId?: string): Promise<boolean>;
  hasEditPermission(workflowId: string, actorId: string): Promise<boolean>;
}
export interface RunActionPolicyPorts {
  /** Must return the exact persisted ID, not an alias or collation-folded row. */
  readRun(flowId: string): Promise<RunActionRun | null>;
  permissions: RunActionPermissions;
  /** Metadata/DB reads only: do not prepare a message, resolve a sender, or dispatch. */
  canAnalyze(run: RunActionRun, actor: RunActionPrincipal, selection?: { botId?: string; botEnv?: string }): Promise<boolean>;
  diagnosisAvailable: boolean;
  /** Metadata only. Missing host recovery is never treated as legacy readiness. */
  recoveryCapabilities?(run: RunActionRun, actor: RunActionPrincipal): Promise<{
    canRetry: boolean; canRerun: boolean; retryProtocol: RunActionCapabilities['retryProtocol']; reason?: string;
  }>;
}
