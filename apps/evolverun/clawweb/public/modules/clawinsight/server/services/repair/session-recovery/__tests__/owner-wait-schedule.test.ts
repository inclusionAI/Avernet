import { expect, it } from 'vitest';
import { nextRecoveryMaintenance } from '../schedule.js';
import { requestOwnerCooperation, confirmOwnerRequest } from '../owner-cooperation.js';
import { submitRecoveryPlan } from '../task-state.js';
import type { RecoveryTaskState } from '../task-contracts.js';

function task(): RecoveryTaskState {
  return { schemaVersion: 'session-recovery-task/v1', taskId: 'wait', status: 'running', phase: 'assess', version: 1,
    level: 'approval', observationDeadlineAt: null, ownerDeadlineAt: null, plan: null, judgment: null,
    evidence: [{ evidence_id: 'e1', tool_call_id: 'read', source: 'runtime_inspect', location: 'receipt', excerpt: 'Permission required' }],
    request: { event_id: 'event', delivery_key: 'delivery', diagnosis: 'Original operation could not continue', tc_fault_label: null,
      session_key: 'original', target: { entity_id: 'owner', bot_id: 'bot', env: 'prod', engine: 'OC' } } };
}

it('starts one 24-hour permission deadline and preserves it during scheduler refreshes', () => {
  const waiting = requestOwnerCooperation(task(), { reason: 'permission', summary: 'Permission needed',
    instructions: 'Grant the original permission', evidence_ids: ['e1'] }, 'request-1', 1000);
  expect(waiting.ownerDeadlineAt).toBe(86401000);
  expect(nextRecoveryMaintenance(waiting, 'free', null, null, 2000)).toEqual({ at: 86401000, kind: 'owner_expiry' });
  expect(nextRecoveryMaintenance(waiting, 'free', null, null, 86401001)).toEqual({ at: 86401001, kind: 'owner_expiry' });
  expect(waiting.ownerDeadlineAt).toBe(86401000);
  expect(confirmOwnerRequest(waiting, 'request-1', 'owner', 'Done', 3000)).toMatchObject({ status: 'running', ownerDeadlineAt: null });
});

it('starts the approval deadline when its plan is submitted, not when its Task was created', () => {
  const planned = submitRecoveryPlan({ ...task(), phase: 'plan' }, { summary: 'Restore original operation', basis: 'Confirmed fault',
    scope: 'Original target', verification: 'Original operation succeeds', actions: [], owner_cooperation: [] }, 5000);
  expect(planned).toMatchObject({ status: 'waiting_owner', phase: 'apply', ownerDeadlineAt: 86405000 });
});

it('keeps execution exit checks ahead of a later Owner deadline', () => {
  const value = { ...task(), status: 'waiting_owner' as const, ownerDeadlineAt: 86400000,
    execution: { executionId: 'exec', state: 'ended' } as RecoveryTaskState['execution'] };
  expect(nextRecoveryMaintenance(value, 'releasing', null, null, 1000)).toEqual({ at: 31000, kind: 'normal' });
  expect(nextRecoveryMaintenance(value, 'free', null, null, 32000)).toEqual({ at: 86400000, kind: 'owner_expiry' });
});

it('classifies terminal work as cleanup and retains every later obligation', () => {
  const value = { ...task(), status: 'canceled' as const, ownerDeadlineAt: 1,
    execution: { executionId: 'exec', state: 'ended' } as RecoveryTaskState['execution'],
    effectResumeSlot: { firstExecutionNo: 1, lastExecutionNo: 1 },
    ownerCardExpiryUpdate: { requestId: 'request', attempts: 1, nextAttemptAt: 20000 } };
  expect(nextRecoveryMaintenance(value, 'releasing', null, null, 1000)).toEqual({ at: 20000, kind: 'cleanup' });
  delete (value as Partial<typeof value>).ownerCardExpiryUpdate;
  expect(nextRecoveryMaintenance(value, 'releasing', null, null, 21000)).toEqual({ at: 51000, kind: 'cleanup' });
  expect(nextRecoveryMaintenance(value, 'free', null, null, 21000)).toEqual({ at: 51000, kind: 'cleanup' });
  delete (value as Partial<typeof value>).effectResumeSlot;
  expect(nextRecoveryMaintenance(value, 'free', null, null, 21000)).toBeNull();
});
