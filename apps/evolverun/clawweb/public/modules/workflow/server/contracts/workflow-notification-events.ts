/** Lifecycle events supported by the persisted notification and HTTP callback configs. */
export const WORKFLOW_NOTIFICATION_EVENTS = [
  "workflow_started", "node_started", "node_succeeded", "node_failed", "node_rejected", "node_skipped",
  "workflow_succeeded", "workflow_failed", "workflow_cancelled",
] as const;

export type WorkflowNotificationEvent = typeof WORKFLOW_NOTIFICATION_EVENTS[number];
const events = new Set<string>(WORKFLOW_NOTIFICATION_EVENTS);

export function isWorkflowNotificationEvent(value: unknown): value is WorkflowNotificationEvent {
  return typeof value === "string" && events.has(value);
}
