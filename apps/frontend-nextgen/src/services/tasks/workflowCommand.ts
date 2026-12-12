/**
 * Chat workflow command safety helpers.
 *
 * The executable-workflows API returns a menu-only command alias. The current
 * chat transport inserts that alias into a single-quoted `/task` instruction.
 * Before any insertion, frontend code must validate the alias with this narrow
 * grammar instead of relying on shell behavior.
 */
export const WORKFLOW_COMMAND_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$/;

export function isValidWorkflowCommand(value: string): boolean {
  return WORKFLOW_COMMAND_PATTERN.test(value);
}

/**
 * Return a token that is safe to place inside the existing single-quoted chat
 * instruction. Invalid aliases fail closed; callers must not silently fall back
 * to an unvalidated value.
 */
export function safeWorkflowCommandToken(value: string): string {
  if (!isValidWorkflowCommand(value)) {
    throw new Error('工作流命令格式无效');
  }
  return value;
}

/** Resolve the send token while preserving the canonical workflowId in UI state. */
export function workflowSendToken(workflow: { workflowId: string; command?: string }): string {
  const command = workflow.command?.trim();
  return safeWorkflowCommandToken(command || workflow.workflowId);
}
