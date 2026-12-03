import { sanitizeApprovalInputJson } from './approval-input.js';

export {
  APPROVAL_INPUT_JSON_MAX_BYTES, APPROVAL_INPUT_JSON_MAX_DEPTH, APPROVAL_INPUT_JSON_MAX_NODES,
  sanitizeApprovalInputJson as sanitizeApprovalSnapshotJson,
} from './approval-input.js';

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
