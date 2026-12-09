/** Data/contract errors are distinct from (and never replace) request-layer errors. */
export class ApprovalValidationError extends Error {
  constructor(public readonly path: string, reason: string) {
    super(`${path}: ${reason}`);
    this.name = 'ApprovalValidationError';
  }
}

export function invalidApproval(path: string, reason: string): never {
  throw new ApprovalValidationError(path, reason);
}

export function approvalRecord(value: unknown, path: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value) ||
      ![Object.prototype, null].includes(Object.getPrototypeOf(value))) {
    return invalidApproval(path, 'expected a plain object');
  }
  return value as Record<string, unknown>;
}

export function approvalString(value: unknown, path: string, nonempty = false): string {
  if (typeof value !== 'string' || (nonempty && !value.trim())) return invalidApproval(path, 'expected a string');
  return value;
}

export function approvalBoolean(value: unknown, path: string): boolean {
  if (typeof value !== 'boolean') return invalidApproval(path, 'expected a boolean');
  return value;
}

export function approvalEnum<const T extends string>(value: unknown, allowed: readonly T[], path: string): T {
  if (typeof value !== 'string' || !allowed.includes(value as T)) return invalidApproval(path, 'unsupported value');
  return value as T;
}

export function approvalArray<T>(value: unknown, path: string, parse: (item: unknown, path: string) => T): T[] {
  if (!Array.isArray(value)) return invalidApproval(path, 'expected an array');
  return value.map((item, index) => parse(item, `${path}[${index}]`));
}

export function approvalId(value: unknown, path = 'id'): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) return invalidApproval(path, 'expected a positive safe integer');
  return value;
}

export function approvalExactKeys(value: Record<string, unknown>, keys: readonly string[], path: string): void {
  for (const key of Object.keys(value)) if (!keys.includes(key)) invalidApproval(`${path}.${key}`, 'unexpected field');
}

export function approvalUnique(values: string[], path: string): void {
  if (new Set(values).size !== values.length) invalidApproval(path, 'duplicate identifier');
}

/** Browser-safe UTF-8 size, including replacement bytes for unpaired UTF-16 surrogates. */
export function approvalUtf8Bytes(text: string): number {
  let bytes = 0;
  for (const point of text) {
    const code = point.codePointAt(0)!;
    bytes += code <= 0x7f ? 1 : code <= 0x7ff ? 2 : code <= 0xffff ? 3 : 4;
  }
  return bytes;
}
