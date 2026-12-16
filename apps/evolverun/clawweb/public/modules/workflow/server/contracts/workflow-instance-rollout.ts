/** A rollout uses one physical grant, not an inherited or environment-insensitive ACL. */
export type WorkflowInstanceRolloutScope = Readonly<{
  permissionId: string;
  botId: string;
  ownerId: string;
  workflowId: string;
  env: string;
}>;

export type WorkflowInstanceRolloutBinding = Readonly<{
  scope: WorkflowInstanceRolloutScope;
  canExecute: boolean;
  enabled: boolean;
  mode: 'follow' | 'lock' | null;
  bindingRevision: string | null;
  previousReleaseId: string | null;
  primaryReleaseId: string | null;
}>;

/** New rollout IDs must preserve the full signed SQL BIGINT range. */
export const isRolloutDecimalId = (value: unknown): value is string => typeof value === 'string' &&
  /^[1-9]/.test(value) && !/\D/.test(value) &&
  (value.length < 19 || (value.length === 19 && value <= '9223372036854775807'));

export const isExactRolloutIdentifier = (value: unknown): value is string => typeof value === 'string' &&
  value.length > 0 && value === value.trim() && value !== '*';

export function isExactWorkflowInstanceRolloutScope(scope: WorkflowInstanceRolloutScope): boolean {
  return isRolloutDecimalId(scope.permissionId) &&
    [scope.botId, scope.ownerId, scope.workflowId, scope.env].every(isExactRolloutIdentifier);
}
