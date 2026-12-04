import { describe, expect, it } from 'vitest';
import {
  AUDITED_RETRY_DAG_SCOPE_VERSION as dag, AUDITED_RETRY_LEAF_SCOPE_VERSION as leaf,
  deriveAuditedRetryScope, validateAuditedRetryAdmissionScope, validateAuditedRetryProgressScope,
} from '../audited-retry-dag-scope.js';

const node = (id: string, dependsOn: string[], type = 'cli-script') => ({ id, dependsOn, executor: { type } });
const basis = () => ({ version: dag, targetNodeId: 'target', workflowSnapshot: { nodes: [
  node('join', ['gate', 'agent']),
  node('gate', ['target', 'independent'], 'approval'),
  node('agent', ['target'], 'embedded-agent'),
  node('tail', ['gate']),
  node('upstream', []),
  node('target', ['upstream']),
  node('independent', []),
] } });
const ids = ['target', 'agent', 'gate', 'join', 'tail'];
const admission = () => ({
  workflowSnapshot: basis().workflowSnapshot, recoveryRetryTargetNodeId: 'target',
  recoveryRetryScope: { version: dag, nodeIds: [...ids] },
  activeNodes: [] as string[],
  nodeStates: Object.fromEntries([...ids.map(id => [id, { status: 'pending' }]),
    ['upstream', { status: 'succeeded' }], ['independent', { status: 'skipped' }]]),
});

describe('audited retry scope derivation', () => {
  it('filters the whole-snapshot topological order to the exact target closure', () => {
    const input = basis();
    const original = structuredClone(input);
    const scope = deriveAuditedRetryScope(input);
    expect(scope).toEqual({
      version: dag, targetNodeId: 'target', mutableNodeIds: ids, keptNodeIds: ['upstream', 'independent'],
      executorKindByNodeId: { target: 'cli-script', gate: 'approval', agent: 'embedded-agent', join: 'cli-script', tail: 'cli-script' },
    });
    expect(input).toEqual(original);
    expect(Object.isFrozen(scope.mutableNodeIds)).toBe(true);
  });

  it.each([
    ['duplicate node', [node('target', []), node('target', [])]],
    ['duplicate edge', [node('target', []), node('child', ['target', 'target'])]],
    ['missing dependency list', [{ id: 'target' }]],
    ['dangling edge', [node('target', ['missing'])]],
    ['case-alias edge', [node('target', []), node('child', ['TARGET'])]],
    ['self edge', [node('target', ['target'])]],
    ['target cycle', [node('target', ['child']), node('child', ['target'])]],
    ['kept cycle', [node('target', []), node('a', ['b']), node('b', ['a'])]],
    ['invalid edge value', [node('target', []), { ...node('child', []), dependsOn: [42] }]],
    ['empty roster', []],
  ])('rejects %s', (_name, nodes) => {
    expect(() => deriveAuditedRetryScope({ ...basis(), workflowSnapshot: { nodes } })).toThrow('invalid_graph');
  });

  it.each(['', '__proto__', 'constructor', 'prototype', 'toString', 'a b', 'a/b', 'test\n', 'x'.repeat(191)])('rejects unsafe node ID %j', unsafe => {
    expect(() => deriveAuditedRetryScope({ ...basis(), workflowSnapshot: { nodes: [node('target', []), node(unsafe, [])] } }))
      .toThrow('invalid_graph');
  });

  it.each(['TARGET', 'absent', '__proto__', null])('requires the exact registered target %j in the roster', targetNodeId => {
    expect(() => deriveAuditedRetryScope({ ...basis(), targetNodeId })).toThrow('invalid_target');
  });

  it.each(['collaboration', 'dynamic-template', 'loop-group', 'subworkflow', 'async-callback', 'card-web', null])(
    'does not qualify executor %j, even in a kept node', type => {
      const input = basis();
      input.workflowSnapshot.nodes[4].executor.type = type!;
      expect(() => deriveAuditedRetryScope(input)).toThrow('unsupported_executor');
    },
  );
});

const verifiedApprovalPaths = ['approved', 'reviewer', 'reviewTime', 'source', 'note', 'note.message', 'comment', 'detail', 'detail.reviews[0].decision'];
const unsupportedApprovalTemplates = [
  '{{sessionKey}}', '{{user.id}}', '{{input.approved}}', '{{params.approved}}', '{{nodeOutput.gate.approved}}',
  '{{workflowData.approved}}', '{{result}}', 'yes', 'approved={{result.approved}}',
  '{{result.approved}} {{result.note}}', ' {{result.approved}}', '{{result.approved}}\n',
  '{{result..approved}}', '{{result.sessionKey}}', '{{result.reviewer.id}}', '{{result.approved[0]}}',
  '{{result.detail[01]}}', '{{result.detail[-1]}}', '{{result.detail["approved"]}}',
  '{{result.__proto__.approved}}', '{{result.detail.constructor}}', '{{result.detail.toString}}', null, 7,
];

function staticAdmission(patch: (candidate: ReturnType<typeof node>) => object) {
  const base = basis();
  const workflowSnapshot = { nodes: base.workflowSnapshot.nodes.map(candidate => ({ ...candidate, ...patch(candidate) })) };
  const input = { ...base, workflowSnapshot };
  return () => validateAuditedRetryAdmissionScope({ ...input, checkpoint: { ...admission(), workflowSnapshot } });
}

describe('pinned DAG language gate', () => {
  it('keeps deterministic scalar branches and the full durable approval result projection', () => {
    const saveAs = Object.fromEntries(verifiedApprovalPaths.map((key, i) => [`workflowData.review.field${i}`, `{{result.${key}}}`]));
    const admit = staticAdmission(n => n.id === 'gate' ? { executor: { ...n.executor, saveAs } }
      : n.id === 'target' ? { onResult: { branches: [{ match: { review: true }, branchId: 'review' }] } } : {});
    expect(admit().mutableNodeIds).toEqual(ids);
  });

  it.each(['target', 'upstream'])('rejects any llmEvaluate before admission, even on %s', id => {
    for (const llmEvaluate of [{ condition: 'synthetic' }, false, null]) {
      expect(staticAdmission(n => n.id === id ? { onResult: { branches: [{ match: {}, llmEvaluate }] } } : {}))
        .toThrow('unsupported_static_feature');
      expect(staticAdmission(n => n.id === id ? { onResult: { llmEvaluate } } : {})).toThrow('unsupported_static_feature');
    }
  });

  it.each(unsupportedApprovalTemplates)('refuses unsupported approval template %j', template => {
    expect(staticAdmission(n => n.id === 'gate' ? { executor: { ...n.executor, saveAs: { 'workflowData.decision': template } } } : {}))
      .toThrow('unsupported_static_feature');
  });

  it.each([null, [], { 'workflowData.': '{{result.approved}}' }, { 'workflowData.__proto__.x': '{{result.detail}}' },
    { 'workflowData.detail': '{{result.detail}}', 'workflowData.detail.value': '{{result.approved}}' }].map(saveAs => ({ saveAs })))('rejects invalid destinations or maps %j', ({ saveAs }) => {
    expect(staticAdmission(n => n.id === 'gate' ? { executor: { ...n.executor, saveAs } } : {})).toThrow('unsupported_static_feature');
  });

  it('does not allow an unsafe kept approval or a prefix collision across approvals', () => {
    const approval = (saveAs: unknown) => ({ executor: { type: 'approval', saveAs } });
    expect(staticAdmission(n => n.id === 'upstream' ? approval({ 'workflowData.kept': '{{sessionKey}}' }) : {}))
      .toThrow('unsupported_static_feature');
    expect(staticAdmission(n => n.id === 'upstream' ? approval({ 'workflowData.review': '{{result.detail}}' })
      : n.id === 'gate' ? approval({ 'workflowData.review.approved': '{{result.approved}}' }) : {})).toThrow('unsupported_static_feature');
  });
});

describe('audited retry admitted scope', () => {
  it('accepts the exact manifest without treating a runtime approval delivery hint as the executor kind', () => {
    const checkpoint = admission();
    checkpoint.nodeStates.gate = { ...checkpoint.nodeStates.gate, ...{ executor: 'card-web', attempts: 1, executionId: 'synthetic' } };
    expect(validateAuditedRetryAdmissionScope({ ...basis(), checkpoint }).executorKindByNodeId.gate).toBe('approval');
  });

  it.each([
    undefined, null, { version: leaf, nodeIds: ids }, { version: 'owner-local-dag-v2', nodeIds: ids },
    { version: dag, nodeIds: ['target'] }, { version: dag, nodeIds: [...ids, 'independent'] },
    { version: dag, nodeIds: [...ids, 'tail'] }, { version: dag, nodeIds: ['target', 'gate', 'agent', 'join', 'tail'] },
    { version: dag, nodeIds: ids, extra: true },
  ])('rejects a noncanonical manifest %j', recoveryRetryScope => {
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint: { ...admission(), recoveryRetryScope } }))
      .toThrow('scope_manifest_conflict');
  });

  it.each([
    { target: null }, { agent: { status: 'succeeded' } }, { gate: { status: 'waiting' } },
    { upstream: { status: 'failed' } }, { independent: { status: 'pending' } }, { join: undefined },
    { extra: { status: 'skipped' } },
  ])('rejects invalid admitted node states %j', patch => {
    const checkpoint = admission();
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint: { ...checkpoint, nodeStates: { ...checkpoint.nodeStates, ...patch } } }))
      .toThrow('node_states_conflict');
  });

  it('rejects a same-size substituted roster, even when the substitute state is terminal', () => {
    const { independent: _missing, ...remaining } = admission().nodeStates;
    const checkpoint = { ...admission(), nodeStates: { ...remaining, other: { status: 'skipped' } } };
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint })).toThrow('node_states_conflict');
  });

  it('rejects changed dependencies with the same transitive closure, changed executor, and changed target', () => {
    const checkpoint = admission();
    checkpoint.workflowSnapshot.nodes[0].dependsOn.push('target');
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint })).toThrow('checkpoint_conflict');
    const altered = admission();
    altered.workflowSnapshot.nodes[1].executor.type = 'cli-script';
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint: altered })).toThrow('checkpoint_conflict');
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint: { ...admission(), recoveryRetryTargetNodeId: 'upstream' } }))
      .toThrow('checkpoint_conflict');
  });

  it.each([{ injectedNodes: [{ id: 'other' }] }, { runtimeNodeMeta: { ghost: {} } }, { subworkflowFanouts: [] }, { goalLoopState: {} }])(
    'rejects runtime extensions %j even without an expanded nodeStates roster', patch => {
      expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint: { ...admission(), ...patch } })).toThrow('checkpoint_conflict');
    },
  );

  it('keeps the manifestless CLI leaf version explicit and never falls back to it', () => {
    const { recoveryRetryScope: _noManifest, ...checkpoint } = admission();
    checkpoint.recoveryRetryTargetNodeId = 'tail';
    for (const id of ids) checkpoint.nodeStates[id].status = id === 'tail' ? 'pending' : 'succeeded';
    const input = { ...basis(), version: leaf, targetNodeId: 'tail', checkpoint };
    expect(validateAuditedRetryAdmissionScope(input).mutableNodeIds).toEqual(['tail']);
    expect(() => validateAuditedRetryAdmissionScope({ ...input, version: dag })).toThrow('scope_manifest_conflict');
    expect(() => validateAuditedRetryAdmissionScope({ ...input, version: undefined })).toThrow('unsupported_scope_version');
    expect(() => validateAuditedRetryAdmissionScope({ ...input, checkpoint: { ...checkpoint, recoveryRetryScope: { version: dag, nodeIds: ['tail'] } } }))
      .toThrow('scope_manifest_conflict');
    expect(() => deriveAuditedRetryScope({ ...basis(), version: leaf })).toThrow('invalid_target');
    expect(() => deriveAuditedRetryScope({ ...input, workflowSnapshot: { nodes: [node('tail', [], 'embedded-agent')] } })).toThrow('unsupported_executor');
  });
});

describe('audited retry scope during progress', () => {
  it('allows mutable state and active nodes to advance without authorizing their transitions', () => {
    const admittedCheckpoint = admission();
    const checkpoint = admission();
    checkpoint.nodeStates.target.status = 'succeeded';
    checkpoint.nodeStates.gate.status = 'waiting';
    checkpoint.activeNodes.push('gate');
    expect(validateAuditedRetryProgressScope({ ...basis(), admittedCheckpoint, checkpoint }).mutableNodeIds).toEqual(ids);
    expect(() => validateAuditedRetryAdmissionScope({ ...basis(), checkpoint: { ...admittedCheckpoint, activeNodes: ['target'] } }))
      .toThrow('active_nodes_conflict');
  });

  it.each([{ activeNodes: ['upstream'] }, { activeNodes: ['missing'] }, { activeNodes: ['agent', 'agent'] }, { activeNodes: undefined }])
  ('rejects invalid progress active list %j', ({ activeNodes }) => {
    expect(() => validateAuditedRetryProgressScope({ ...basis(), admittedCheckpoint: admission(), checkpoint: { ...admission(), activeNodes } }))
      .toThrow('active_nodes_conflict');
  });

  it('rejects even a terminal-to-terminal change to a kept outcome', () => {
    const checkpoint = admission();
    checkpoint.nodeStates.upstream.status = 'skipped';
    expect(() => validateAuditedRetryProgressScope({ ...basis(), admittedCheckpoint: admission(), checkpoint })).toThrow('node_states_conflict');
  });
});
