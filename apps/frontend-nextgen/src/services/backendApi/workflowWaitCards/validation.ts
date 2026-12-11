/** Fail closed on unknown JSON instead of rendering/submitting a plausible approval. */
export class WorkflowApprovalContractError extends Error {
  constructor(field: string) {
    super(`工作流审批字段 ${field} 无效`);
    this.name = 'WorkflowApprovalContractError';
  }
}

export function invalid(field: string): never {
  throw new WorkflowApprovalContractError(field);
}

export function record(value: unknown, field: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid(field);
  const prototype = Object.getPrototypeOf(value);
  // Native Response.json() can produce plain objects from another realm (e.g. Jest).
  // Compare the prototype chain shape, not identity with this realm's Object.prototype.
  if (prototype !== null && Object.getPrototypeOf(prototype) !== null) return invalid(field);
  return value as Record<string, unknown>;
}

export function text(value: unknown, field: string): string {
  return typeof value === 'string' ? value : invalid(field);
}

export function identifier(value: unknown, field: string): string {
  const result = text(value, field);
  return result.trim() ? result : invalid(field);
}

export function nullableText(value: unknown, field: string): string | null {
  return value === null ? null : text(value, field);
}

export function boolean(value: unknown, field: string): boolean {
  return typeof value === 'boolean' ? value : invalid(field);
}

export function enumeration<T extends string>(value: unknown, values: readonly T[], field: string): T {
  return typeof value === 'string' && values.includes(value as T) ? (value as T) : invalid(field);
}

export function list<T>(value: unknown, field: string, parse: (item: unknown, path: string) => T): T[] {
  if (!Array.isArray(value)) return invalid(field);
  return Array.from(value, (item, index) => parse(item, `${field}[${index}]`));
}

export function uniqueIds<T>(values: T[], key: (value: T) => string, field: string): T[] {
  if (new Set(values.map(key)).size !== values.length) return invalid(field);
  return values;
}

export function timestamp(value: unknown, field: string): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalid(field);
}

/** Reject parseInt-style truncation, rounding, query injection, and ambiguous spelling. */
export function approvalCardId(value: unknown): number {
  if (typeof value !== 'number' && (typeof value !== 'string' || !/^[1-9]\d*$/.test(value))) {
    return invalid('cardId');
  }
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : invalid('cardId');
}

/** Copy JSON data without invoking toJSON or silently losing unsupported values. */
function jsonValue(value: unknown, field: string, ancestors: Set<object>): unknown {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (!value || typeof value !== 'object' || ancestors.has(value)) return invalid(field);
  const next = new Set(ancestors).add(value);
  if (Array.isArray(value)) return Array.from(value, (item) => jsonValue(item, field, next));
  return Object.fromEntries(
    Object.entries(record(value, field)).map(([key, item]) => [key, jsonValue(item, field, next)]),
  );
}

export function jsonRecord(value: unknown, field: string): Record<string, unknown> {
  record(value, field);
  return jsonValue(value, field, new Set()) as Record<string, unknown>;
}
