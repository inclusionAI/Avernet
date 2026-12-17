// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  selectWorkflowInstanceRelease,
  type InstanceReleaseSelectionInput,
  type ServingProcessEvidence,
} from '../workflow-instance-release-selection.js';

const scope = { permissionId: '42', botId: 'bot-a', ownerId: 'owner-a', workflowId: 'workflow-a', env: 'pre' };
const previous = { botPublicationId: '18084', baasOnlinePublishId: '123487', workflowReleaseId: '903' };
const target = { botPublicationId: '18189', baasOnlinePublishId: '123533', workflowReleaseId: '904' };
const rollout = { scope, previous, target, bindingRevision: '5', phase: 'rolling' } as const;
const binding = {
  scope, canExecute: true, enabled: true, mode: 'lock', bindingRevision: '5',
  previousReleaseId: '903', primaryReleaseId: '904',
} as const;
const newProcess: ServingProcessEvidence = {
  scope, deviceId: 'device-a', generation: 'proc-2', stage: 'online', eligibility: 'admitted',
  botPublicationId: target.botPublicationId, baasOnlinePublishId: target.baasOnlinePublishId,
  rolloutOnlinePublishId: target.baasOnlinePublishId, bindingRevision: rollout.bindingRevision,
};
const oldProcess: ServingProcessEvidence = {
  ...newProcess, generation: 'proc-1', botPublicationId: previous.botPublicationId,
  baasOnlinePublishId: previous.baasOnlinePublishId,
};
const select = (updates: Partial<InstanceReleaseSelectionInput> = {}) => selectWorkflowInstanceRelease({
  binding, rollout, process: newProcess, ...updates,
});

const denied = (reason: string) => ({ kind: 'rejected', reason });

describe('instance release candidates (new runs only)', () => {
  it('selects V3 and V4 for different serving generations on the same device during one rollout', () => {
    expect(select({ process: oldProcess })).toEqual({ kind: 'candidate', workflowReleaseId: '903' });
    expect(select()).toEqual({ kind: 'candidate', workflowReleaseId: '904' });
  });

  it('stops selecting V3 as soon as the authoritative rollout starts draining old processes', () => {
    const draining = { ...rollout, phase: 'draining' } as const;
    expect(select({ rollout: draining, process: oldProcess })).toEqual(denied('OLD_PROCESS_RETIRED'));
    expect(select({ rollout: draining })).toEqual({ kind: 'candidate', workflowReleaseId: '904' });
  });

  it('does not treat a missing, completed, or rolling-back association as active', () => {
    for (const link of [null, { ...rollout, phase: 'closed' }, { ...rollout, phase: 'rolling_back' }] as const) {
      expect(select({ rollout: link })).toEqual(denied('ROLLOUT_NOT_ACTIVE'));
    }
  });

  it('requires the same physical grant and exact Bot, owner, workflow and environment', () => {
    for (const otherScope of [
      { ...scope, permissionId: '43' }, { ...scope, botId: 'BOT-A' }, { ...scope, ownerId: 'owner-b' },
      { ...scope, workflowId: 'workflow-b' }, { ...scope, env: 'prod' },
    ]) {
      expect(select({ rollout: { ...rollout, scope: otherScope } })).toEqual(denied('BINDING_MISMATCH'));
      expect(select({ process: { ...newProcess, scope: otherScope } })).toEqual(denied('PROCESS_NOT_ELIGIBLE'));
    }
  });

  it('does not bypass disabled, deleted, follow-mode, or revoked exact bindings', () => {
    for (const grant of [
      null, { ...binding, enabled: false }, { ...binding, canExecute: false }, { ...binding, mode: 'follow' },
    ] as const) expect(select({ binding: grant })).toEqual(denied('BINDING_NOT_EXECUTABLE'));
  });

  it('rejects a stale revision or changed release mapping instead of picking the latest release', () => {
    for (const grant of [
      { ...binding, bindingRevision: '6' }, { ...binding, previousReleaseId: null },
      { ...binding, previousReleaseId: '901' }, { ...binding, primaryReleaseId: '999' },
    ]) expect(select({ binding: grant })).toEqual(denied('BINDING_MISMATCH'));
  });

  it('does not confuse verify, restart, or a different rollout with the exact online operation', () => {
    for (const proof of [
      { ...newProcess, stage: 'verify' }, { ...newProcess, baasOnlinePublishId: '123525' },
      { ...newProcess, baasOnlinePublishId: '123534' }, { ...oldProcess, rolloutOnlinePublishId: '123487' },
      { ...newProcess, botPublicationId: previous.botPublicationId }, { ...newProcess, bindingRevision: '4' },
    ] as const) expect(select({ process: proof })).toEqual(denied('PROCESS_NOT_ELIGIBLE'));
  });

  it('does not admit without an eligible serving generation', () => {
    for (const proof of [
      null, { ...newProcess, generation: '' }, { ...newProcess, deviceId: '' },
      { ...newProcess, eligibility: 'not_admitted' }, { ...oldProcess, eligibility: 'not_admitted' },
    ] as const) expect(select({ process: proof })).toEqual(denied('PROCESS_NOT_ELIGIBLE'));
  });

  it('rejects malformed ACL scope from an owner-only row', () => {
    const ownerScope = { ...scope, botId: null } as unknown as typeof scope;
    expect(select({
      binding: { ...binding, scope: ownerScope }, rollout: { ...rollout, scope: ownerScope },
    })).toEqual(denied('BINDING_MISMATCH'));
  });

  it('distinguishes adjacent large physical ACL and release IDs', () => {
    const bigScope = { ...scope, permissionId: '9007199254740993' };
    const bigTarget = { ...target, workflowReleaseId: '9223372036854775807' };
    const bigPrevious = { ...previous, workflowReleaseId: '9223372036854775806' };
    const bigBinding = { ...binding, scope: bigScope, previousReleaseId: bigPrevious.workflowReleaseId,
      primaryReleaseId: bigTarget.workflowReleaseId };
    const bigRollout = { ...rollout, scope: bigScope, previous: bigPrevious, target: bigTarget };
    expect(select({ binding: bigBinding, rollout: bigRollout, process: { ...newProcess, scope: bigScope } }))
      .toEqual({ kind: 'candidate', workflowReleaseId: '9223372036854775807' });
    expect(select({ binding: bigBinding, rollout: bigRollout, process: {
      ...newProcess, scope: { ...bigScope, permissionId: '9007199254740992' },
    } })).toEqual(denied('PROCESS_NOT_ELIGIBLE'));
    expect(select({ binding: { ...bigBinding, primaryReleaseId: bigPrevious.workflowReleaseId }, rollout: bigRollout }))
      .toEqual(denied('BINDING_MISMATCH'));
  });

  it('does not coerce numeric or invalid decimal values into release IDs or revisions', () => {
    for (const invalid of [9007199254740992, '9223372036854775808', '904\n', '0904']) {
      const invalidId = invalid as unknown as string;
      expect(select({
        binding: { ...binding, primaryReleaseId: invalidId },
        rollout: { ...rollout, target: { ...target, workflowReleaseId: invalidId } },
      })).toEqual(denied('BINDING_MISMATCH'));
      expect(select({ binding: { ...binding, bindingRevision: invalidId }, rollout: { ...rollout, bindingRevision: invalidId } }))
        .toEqual(denied('BINDING_MISMATCH'));
    }
  });

  it('does not start a two-release switch from a degenerate mapping', () => {
    expect(select({ rollout: { ...rollout, target: previous } })).toEqual(denied('BINDING_MISMATCH'));
    expect(select({
      rollout: { ...rollout, target: { ...target, workflowReleaseId: '903' } },
      binding: { ...binding, primaryReleaseId: '903' },
    })).toEqual(denied('BINDING_MISMATCH'));
  });
});
