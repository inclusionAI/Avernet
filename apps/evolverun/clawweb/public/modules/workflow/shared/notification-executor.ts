import { isNotificationRecipientTemplate } from "./notification-template.js";

/** Public notification authoring contract. No private engine package dependency. */
type NotificationUserTarget = { empId: string; name: string };
type NotificationGroupTarget = { conversationId: string; name: string };
type NotificationRecipients = { users?: NotificationUserTarget[] | string; groups?: NotificationGroupTarget[] | string };
export type NotificationExecutor = { type: "notification"; title: string; summary?: string;
  fields?: { label: string; value: string }[]; content?: string; recipients: NotificationRecipients };
class NotificationConfigError extends Error {
  constructor(readonly path: string, message: string) { super(message); }
}

/**
 * Pure, strict author-time normalization mirroring the engine notification v1 authoring contract.
 * Templates (including individual string fields) are deliberately not rendered
 * here: runtime must revalidate rendered recipients, required strings, and the
 * combined 1..100 target limit before deduplication or sending. No list is deduped,
 * trimmed, sorted, or otherwise changed at author time.
 */
export function normalizeNotificationExecutor(raw: unknown, path = "executor"): NotificationExecutor {
  function reject(at: string, message: string): never {
    throw new NotificationConfigError(at, message);
  }
  const record = (value: unknown, at: string, allowed: readonly string[]): Record<string, unknown> => {
    if (value === null || typeof value !== "object" || Array.isArray(value)
      || ![Object.prototype, null].includes(Object.getPrototypeOf(value))) {
      reject(at, "must be an object");
    }
    const obj = value as Record<string, unknown>;
    for (const key of Object.keys(obj)) {
      if (!allowed.includes(key)) reject(`${at}.${key}`, "unknown notification property");
    }
    return obj;
  };
  const string = (value: unknown, at: string, nonempty = false): string => {
    if (typeof value !== "string" || (nonempty && !value.trim())) {
      reject(at, nonempty ? "must be a non-empty string" : "must be a string");
    }
    return value as string;
  };
  const obj = record(raw, path, ["type", "title", "summary", "fields", "content", "recipients"]);
  if (obj.type !== "notification") reject(`${path}.type`, 'must be "notification"');
  const title = string(obj.title, `${path}.title`, true);
  const recipientsPath = `${path}.recipients`;
  const targets = record(obj.recipients, recipientsPath, ["users", "groups"]);
  const recipients: NotificationRecipients = {};
  let staticCount = 0;
  let deferred = false;
  for (const key of ["users", "groups"] as const) {
    if (!Object.hasOwn(targets, key)) continue;
    const value = targets[key];
    const at = `${recipientsPath}.${key}`;
    if (typeof value === "string") {
      if (!isNotificationRecipientTemplate(value)) {
        reject(at, "must be an array or one whole structured-value template supported by the runner");
      }
      recipients[key] = value;
      deferred = true;
      continue;
    }
    if (!Array.isArray(value)) reject(at, "must be an array or one whole structured-value template supported by the runner");
    staticCount += value.length;
    const idKey = key === "users" ? "empId" : "conversationId";
    const list = Array.from(value, (target, index) => {
      const targetPath = `${at}[${index}]`;
      const item = record(target, targetPath, [idKey, "name"]);
      return {
        [idKey]: string(item[idKey], `${targetPath}.${idKey}`, true),
        name: string(item.name, `${targetPath}.name`, true),
      };
    });
    if (key === "users") recipients.users = list as NotificationUserTarget[];
    else recipients.groups = list as NotificationGroupTarget[];
  }
  if (staticCount > 100) reject(recipientsPath, "combined static recipient lists must contain at most 100 targets");
  if (staticCount === 0 && !deferred) reject(recipientsPath, "must contain at least one recipient or a whole structured-value template (revalidated at runtime)");

  const result: NotificationExecutor = { type: "notification", title, recipients };
  for (const key of ["summary", "content"] as const) {
    if (Object.hasOwn(obj, key)) result[key] = string(obj[key], `${path}.${key}`);
  }
  if (Object.hasOwn(obj, "fields")) {
    if (!Array.isArray(obj.fields)) reject(`${path}.fields`, "must be an array");
    result.fields = Array.from(obj.fields, (field, index) => {
      const at = `${path}.fields[${index}]`;
      const item = record(field, at, ["label", "value"]);
      return { label: string(item.label, `${at}.label`, true), value: string(item.value, `${at}.value`) };
    });
  }
  return result;
}

/** Validate notifications at every authored node location without interpreting
 * arbitrary business data as a workflow or changing other executor contracts. */
export function validateWorkflowNotificationExecutors(
  raw: Record<string, unknown>, report: (path: string, message: string) => void,
): void {
  const isObject = (value: unknown): value is Record<string, unknown> =>
    value !== null && typeof value === "object" && !Array.isArray(value);
  const active = new Set<object>();
  function enter(value: object, path: string, depth: number): boolean {
    if (depth > 100 || active.has(value)) {
      report(path, "notification node traversal is cyclic or too deeply nested");
      return false;
    }
    active.add(value);
    return true;
  }
  function nodes(value: unknown, path: string, depth: number): void {
    if (!Array.isArray(value) || !enter(value, path, depth)) return;
    for (let index = 0; index < value.length; index++) {
      const node = value[index];
      if (!isObject(node)) continue;
      const nodePath = `${path}[${index}]`;
      const executor = isObject(node.executor) ? node.executor : undefined;
      const at = `${nodePath}.executor`;
      // Mirror the engine's loop selection: executor-form takes precedence;
      // otherwise a node-form loop executes node.body, not node.executor.
      if (executor?.type === "loop-group") {
        nodes(executor.body, `${at}.body`, depth + 1);
      } else if (node.type === "loop-group") {
        nodes(node.body, `${nodePath}.body`, depth + 1);
      } else if (executor?.type === "notification") {
        try { normalizeNotificationExecutor(executor, at); }
        catch (error) {
          if (!(error instanceof NotificationConfigError)) throw error;
          report(error.path, error.message);
        }
      } else if (executor?.type === "goal-loop" && isObject(executor.initialPlan)
        && executor.initialPlan.type === "spec") {
        workflow(executor.initialPlan.spec, `${at}.initialPlan.spec`, depth + 1);
      }
      // Unknown executor bodies and synthesize hints are opaque business data.
    }
    active.delete(value);
  }
  function workflow(value: unknown, path: string, depth: number): void {
    if (!isObject(value) || !enter(value, path || "workflow", depth)) return;
    const prefix = path ? `${path}.` : "";
    nodes(value.nodes, `${prefix}nodes`, depth + 1);
    if (isObject(value.nodeTemplates)) {
      for (const [name, template] of Object.entries(value.nodeTemplates)) {
        if (isObject(template)) nodes(template.body, `${prefix}nodeTemplates.${name}.body`, depth + 1);
      }
    }
    active.delete(value);
  }
  workflow(raw, "", 0);
}
