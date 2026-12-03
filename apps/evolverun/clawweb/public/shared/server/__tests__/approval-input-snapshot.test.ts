import { describe, expect, it } from 'vitest';
import { captureApprovalInputSnapshot } from '../approval-input-snapshot.js';

describe('approval input snapshot capture', () => {
  it('distinguishes a missing run from a run with absent or invalid fields', () => {
    expect(captureApprovalInputSnapshot(undefined, 123)).toEqual({ params_json: null, input_json: null, input_snapshot_at: null });
    for (const source of [{ params_json: null, input_json: null }, { params_json: '{broken', input_json: '' }]) {
      expect(captureApprovalInputSnapshot(source, 123)).toEqual({ params_json: null, input_json: null, input_snapshot_at: 123 });
    }
  });
  it('captures both independent fields after sanitization without changing the source', () => {
    const source = { params_json: '{"ticketId":"TK-1","token":"hidden"}', input_json: '{"value":"business","_clawmind_state":{"value":"internal"}}' };
    const before = { ...source };
    expect(captureApprovalInputSnapshot(source, 456)).toEqual({
      params_json: '{"ticketId":"TK-1","token":"[REDACTED]"}', input_json: '{"value":"business"}', input_snapshot_at: 456,
    });
    expect(source).toEqual(before);
  });
});
