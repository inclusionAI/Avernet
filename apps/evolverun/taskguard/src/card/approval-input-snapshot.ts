import { Buffer } from 'node:buffer';

/** Per-field MEDIUMTEXT UTF-8 budget, checked before parsing and after sanitization. */
export const APPROVAL_INPUT_JSON_MAX_BYTES = 16_777_215;
export const APPROVAL_INPUT_JSON_MAX_DEPTH = 64;
export const APPROVAL_INPUT_JSON_MAX_NODES = 16_384;

/**
 * Field-name matching ignores case and punctuation (api_key == apiKey == API-KEY).
 * Credential-like keys mask their WHOLE value, not just string leaves. This is
 * key-based hygiene, not a guarantee that arbitrary free text contains no secret.
 */
const credentialField = /password|passwd|secret|token|credential|authorization|cookie|apikey|privatekey|accesskey|sessionkey|clientkey|signingkey|encryptionkey|modelkey|authcode|authorizationcode|authticket|ssoticket|serviceticket|executionticket|rawticket|stepticket|workloadticket|bearer|^auth$|^authentication$|^pwd$|^passphrase$|^sshkey$|^jwt$|^pem$/;

/**
 * Sanitize source run input for an approval snapshot or authorized read, never runtime state. Every _clawmind_state
 * envelope is removed with its entire subtree at ANY depth; it is never unwrapped.
 * Known credential field values are replaced with "[REDACTED]" recursively.
 * Missing/non-string, invalid, oversized, non-finite, too-deep or too-many-node
 * input returns NULL per field. Valid JSON scalars/arrays/objects are preserved;
 * JSON null is the JSON string "null". No truncation or partial JSON is returned.
 */
export function sanitizeApprovalInputJson(raw: unknown): string | null {
  if (typeof raw !== 'string' || !raw.trim() || Buffer.byteLength(raw, 'utf8') > APPROVAL_INPUT_JSON_MAX_BYTES) return null;
  let remaining = APPROVAL_INPUT_JSON_MAX_NODES;
  // Validate the entire source tree before hiding any subtree. Redaction must
  // not allow credentials or runtime envelopes to bypass structure budgets.
  function validate(value: unknown, depth: number): void {
    if (depth > APPROVAL_INPUT_JSON_MAX_DEPTH || --remaining < 0) throw new Error('Approval input traversal limit');
    if (typeof value === 'number' && !Number.isFinite(value)) throw new Error('Non-finite JSON number');
    if (value && typeof value === 'object') {
      for (const item of Object.values(value)) validate(item, depth + 1);
    }
  }
  function redact(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(redact);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.entries(value).flatMap(([key, item]) => {
        const normalized = key.replace(/[^a-z0-9]/gi, '').toLowerCase();
        if (normalized === 'clawmindstate') return [];
        return [[key, credentialField.test(normalized) ? '[REDACTED]' : redact(item)]];
      }));
    }
    return value;
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    validate(parsed, 0);
    const json = JSON.stringify(redact(parsed));
    return Buffer.byteLength(json, 'utf8') <= APPROVAL_INPUT_JSON_MAX_BYTES ? json : null;
  } catch {
    return null;
  }
}

export { sanitizeApprovalInputJson as sanitizeApprovalSnapshotJson };

export type ApprovalInputSnapshot = {
  params_json: string | null;
  input_json: string | null;
  input_snapshot_at: number | null;
};

/** Capture only when creating a card. A missing source remains unknown; a query failure must be thrown by the caller. */
export function captureApprovalInputSnapshot(
  source: { params_json: unknown; input_json: unknown } | undefined,
  capturedAt: number,
): ApprovalInputSnapshot {
  return {
    params_json: source ? sanitizeApprovalInputJson(source.params_json) : null,
    input_json: source ? sanitizeApprovalInputJson(source.input_json) : null,
    input_snapshot_at: source ? capturedAt : null,
  };
}
