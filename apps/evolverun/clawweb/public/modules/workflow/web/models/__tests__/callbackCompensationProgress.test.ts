import { describe, expect, it } from 'vitest';
import { callbackCompensationProgress } from '../callbackCompensationProgress';
import type { CallbackCompensationBatch, CallbackCompensationItemState } from '../callbackCompensationTypes';

function batch(states: CallbackCompensationItemState[], status: CallbackCompensationBatch['status'] = 'completed'): CallbackCompensationBatch {
  return {
    batchId: 'batch-progress', workflowId: 'workflow', environment: 'test', status,
    items: states.map((state, index) => ({
      itemId: `item-${index}`, flowId: `run-${index}`, state, auditPending: false,
    })),
    counts: { received: 999, sending: 999, auditPending: 999 },
  };
}

describe('callbackCompensationProgress', () => {
  it('uses actual page-local items, not potentially inconsistent aggregate counts', () => {
    const snapshot = batch(['queued', 'sending', 'received', 'failed', 'unknown', 'skipped'], 'running');
    snapshot.items[2].auditPending = true;
    expect(callbackCompensationProgress(snapshot)).toEqual({
      counts: { queued: 1, sending: 1, received: 1, failed: 1, unknown: 1, skipped: 1 },
      total: 6, terminal: 4, percent: 66,
      auditPending: 1, auditSettled: 3, auditPercent: 50,
      resolved: false, allReceived: false,
    });
  });

  it.each(['queued', 'sending'] as const)('does not count %s as terminal or audit-settled progress', (state) => {
    expect(callbackCompensationProgress(batch([state]))).toMatchObject({
      total: 1, terminal: 0, percent: 0, auditSettled: 0, auditPercent: 0,
      resolved: false, allReceived: false,
    });
  });

  it.each(['received', 'failed', 'unknown', 'skipped'] as const)('counts %s as terminal, not necessarily successful', (state) => {
    expect(callbackCompensationProgress(batch([state]))).toMatchObject({
      total: 1, terminal: 1, percent: 100, auditSettled: 1, auditPercent: 100,
      resolved: true, allReceived: state === 'received',
    });
  });

  it('keeps audit pending separate from already completed delivery outcomes', () => {
    const snapshot = batch(['received', 'unknown', 'skipped']);
    snapshot.items[0].auditPending = true;
    snapshot.items[1].auditPending = true;
    expect(callbackCompensationProgress(snapshot)).toMatchObject({
      terminal: 3, percent: 100, auditPending: 2, auditSettled: 1, auditPercent: 33,
      resolved: true, allReceived: false,
    });
    snapshot.items.forEach((item) => { item.auditPending = false; });
    expect(callbackCompensationProgress(snapshot)).toMatchObject({
      auditPending: 0, auditSettled: 3, auditPercent: 100, resolved: true, allReceived: false,
    });
  });

  it.each(['queued', 'running', 'stopped'] as const)('does not claim full success for a %s batch even if all items received', (status) => {
    expect(callbackCompensationProgress(batch(['received', 'received'], status)).allReceived).toBe(false);
  });

  it('allows full HTTP-receipt success only after all nonempty results and audit work resolve', () => {
    const snapshot = batch(['received', 'received']);
    snapshot.items[1].auditPending = true;
    expect(callbackCompensationProgress(snapshot).allReceived).toBe(false);
    snapshot.items[1].auditPending = false;
    expect(callbackCompensationProgress(snapshot)).toMatchObject({
      total: 2, terminal: 2, auditPending: 0, resolved: true, allReceived: true,
    });
  });

  it.each(['failed', 'unknown', 'skipped', 'queued', 'sending'] as const)('does not turn a received/%s mixture into success', (state) => {
    expect(callbackCompensationProgress(batch(['received', state])).allReceived).toBe(false);
  });

  it('keeps missing and empty snapshots at zero without manufacturing success', () => {
    for (const snapshot of [null, batch([])]) {
      expect(callbackCompensationProgress(snapshot)).toMatchObject({
        total: 0, terminal: 0, percent: 0, auditPending: 0, auditSettled: 0, auditPercent: 0, allReceived: false,
      });
    }
  });

  it('does not mutate the server snapshot or clear pending audit work', () => {
    const snapshot = batch(['received']);
    snapshot.items[0].auditPending = true;
    const original = structuredClone(snapshot);
    callbackCompensationProgress(snapshot);
    expect(snapshot).toEqual(original);
  });
});
