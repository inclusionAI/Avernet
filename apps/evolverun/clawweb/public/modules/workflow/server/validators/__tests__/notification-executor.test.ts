// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { normalizeWorkflowSpec } from '../../workflow.js';
import { normalizeWorkflowSpec as normalizeShared } from '../../../shared/workflow.js';
import { validateSpec, validateYaml } from '../workflow-validator.js';
import { normalizeNotificationExecutor } from '../notification-executor.js';
const executor = () => ({ type: 'notification', title: 'Notice {{params.title}}',
  recipients: { users: [{ empId: '123', name: 'Fixture' }], groups: [{ conversationId: 'cidFixture', name: 'Fixture group' }] },
});
const node = (value: unknown) => ({ id: 'notice', executor: value });
const spec = (value: unknown) => ({ id: 'fixture', nodes: [node(value)] });

describe('public notification save/validate authoring contract', () => {
  it('preserves valid people+group templates and optional omission', () => {
    const input = spec(executor());
    expect(validateSpec(input).valid).toBe(true);
    expect(normalizeWorkflowSpec(input).nodes[0].executor).toEqual(executor());
    expect(normalizeNotificationExecutor(executor())).not.toHaveProperty('summary');
    expect(normalizeNotificationExecutor(executor())).not.toHaveProperty('fields');
    expect(normalizeNotificationExecutor(executor())).not.toHaveProperty('content');
  });
  it('accepts array-valued whole templates but not concatenation/expression', () => {
    expect(validateSpec(spec({ ...executor(), recipients: { users: '{{nodeOutput.prepare.users}}', groups: '{{params.groups}}' } })).valid).toBe(true);
    for (const template of ['prefix {{params.users}}', '{{params.users}}{{params.groups}}', '{{params.users || []}}']) {
      expect(validateSpec(spec({ ...executor(), recipients: { users: template } })).valid).toBe(false);
    }
  });
  const invalids: [string, unknown][] = [
    ['approval properties', { ...executor(), approvers: [] }],
    ['approval policy', { ...executor(), approvalPolicy: 'all' }],
    ['delivery', { ...executor(), delivery: { primary: 'card-web' } }],
    ['empty recipient union', { ...executor(), recipients: {} }],
    ['both empty lists', { ...executor(), recipients: { users: [], groups: [] } }],
    ['null recipient', { ...executor(), recipients: { users: [null] } }],
    ['legacy alias', { ...executor(), recipients: { users: [{ userId: '123', name: 'Fixture' }] } }],
    ['missing name', { ...executor(), recipients: { users: [{ empId: '123' }] } }],
    ['blank title', { ...executor(), title: ' ' }],
    ['bad optional', { ...executor(), content: null }],
    ['bad field', { ...executor(), fields: [{ label: 'Result', value: 1 }] }],
    ['too many targets', { ...executor(), recipients: { users: Array.from({ length: 101 }, (_, i) => ({ empId: String(i), name: 'Fixture' })) } }],
  ];
  for (const [name, value] of invalids) it(`rejects ${name} in both author normalize and validation endpoints`, () => {
    expect(() => normalizeWorkflowSpec(spec(value))).toThrow();
    const result = validateSpec(spec(value));
    expect(result.valid).toBe(false);
    expect(result.normalizedSpec).toBeNull();
    expect(result.issues[0].path).toMatch(/^nodes\[0\]\.executor/);
  });
  it('validates notifications in nested loop bodies and templates', () => {
    const invalid = { ...executor(), approvers: [] };
    const loop = spec({ type: 'loop-group', body: [{ id: 'nested', executor: { type: 'loop-group', body: [node(invalid)] } }] });
    expect(validateSpec(loop).valid).toBe(false);
    expect(validateSpec(loop).issues[0].path).toContain('.body[0].executor.body[0].executor.approvers');
    const template = { ...spec({ type: 'done' }), nodeTemplates: { batch: { body: [node(invalid)] } } };
    expect(validateSpec(template).valid).toBe(false);
    expect(validateSpec(template).issues[0].path).toContain('nodeTemplates.batch.body[0].executor.approvers');
  });
  it('validates the executable body of node-form loops even with a noop executor', () => {
    const value = { id: 'fixture', nodes: [{ id: 'loop', type: 'loop-group',
      executor: { type: 'noop' }, body: [node({ ...executor(), approvers: [] })] }] };
    expect(validateSpec(value).valid).toBe(false);
    expect(validateSpec(value).issues[0].path).toBe('nodes[0].body[0].executor.approvers');
    expect(() => normalizeWorkflowSpec(value)).toThrow();
  });
  it('follows executor-form loop precedence without interpreting an unused node body', () => {
    const value = { id: 'fixture', nodes: [{ id: 'loop', type: 'loop-group',
      executor: { type: 'loop-group', body: [node(executor())] },
      body: [node({ ...executor(), approvers: [] })] }] };
    expect(validateSpec(value).valid).toBe(true);
  });
  it('validates goal-loop initial specs including their nested templates', () => {
    const invalid = { ...executor(), approvers: [] };
    for (const nested of [spec(invalid), {
      ...spec({ type: 'done' }), nodeTemplates: { batch: { body: [node(invalid)] } },
    }]) {
      const value = spec({ type: 'goal-loop', initialPlan: { type: 'spec', spec: nested } });
      expect(validateSpec(value).valid).toBe(false);
      expect(validateSpec(value).issues[0].path).toContain('.initialPlan.spec.');
      expect(() => normalizeWorkflowSpec(value)).toThrow();
    }
  });
  it('keeps synthesize-plan spec-like payloads opaque', () => {
    const value = spec({ type: 'goal-loop', initialPlan: {
      type: 'synthesize', spec: spec({ ...executor(), approvers: [] }),
    } });
    expect(validateSpec(value).valid).toBe(true);
  });
  it('bounds recursive executable workflow traversal and rejects cycles', () => {
    const cyclic = spec({ type: 'noop' });
    cyclic.nodes[0].executor = { type: 'goal-loop', initialPlan: { type: 'spec', spec: cyclic } };
    expect(validateSpec(cyclic).valid).toBe(false);
    let deep: ReturnType<typeof spec> = spec(executor());
    for (let i = 0; i < 102; i++) deep = spec({ type: 'goal-loop', initialPlan: { type: 'spec', spec: deep } });
    expect(validateSpec(deep).valid).toBe(false);
  });
  it('YAML validation refuses notification approval fields (not only direct JSON calls)', () => {
    const result = validateYaml('id: fixture\nnodes:\n  - id: notice\n    executor:\n      type: notification\n      title: Notice\n      recipients: {}\n      approvers: []\n');
    expect(result.valid).toBe(false);
    expect(result.issues[0].path).toContain('executor.approvers');
  });
  it('shares notification validation without restoring unrelated model-policy author restrictions', () => {
    expect(normalizeWorkflowSpec).toBe(normalizeShared);
    const value = { ...spec({ type: 'embedded-agent', model: 'existing/custom', thinkLevel: 'opaque', maxTokens: -1 }), nodeModelPolicyVersion: 'opaque' };
    expect(normalizeShared(value).nodes[0].executor).toEqual(value.nodes[0].executor);
    expect(normalizeShared(value).nodeModelPolicyVersion).toBe('opaque');
    expect(validateSpec(value).valid).toBe(true);
    const bad = spec({ ...executor(), recipients: Object.assign(Object.create({ inherited: true }), { users: '{{params.users}}' }) });
    expect(() => normalizeShared(bad)).toThrow('recipients');
    expect(validateSpec(bad).issues[0].path).toBe('nodes[0].executor.recipients');
  });
  it('collects paths for multiple raw notification nodes while keeping templates unchanged', () => {
    const value = { id: 'fixture', nodes: [node({ ...executor(), title: '' }), { id: 'second', executor: { ...executor(), recipients: {} } }] };
    expect(validateSpec(value).issues.map(issue => issue.path)).toEqual(['nodes[0].executor.title', 'nodes[1].executor.recipients']);
    const template = '\ufeff{{a[0].. | default: "}}\n';
    const good = spec({ ...executor(), recipients: { users: template } });
    expect(normalizeShared(good).nodes[0].executor.recipients).toEqual({ users: template });
  });
  it('does not reinterpret arbitrary business data or alter unknown executor compatibility', () => {
    const value = spec({ type: 'extension-v2', payload: { type: 'notification', recipients: {} },
      body: [node({ ...executor(), recipients: {}, approvers: [] })] });
    expect(validateSpec(value).valid).toBe(true);
    expect(normalizeWorkflowSpec(value).nodes[0].executor).toEqual(value.nodes[0].executor);
  });
});
