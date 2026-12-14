import { parseWorkflowWaitCard } from '@/domain/workflowWaitCards';

const base = { version: 1, flowId: 'flow-1', nodeId: 'review', title: '最终结果审批' };
const human = {
  ...base,
  kind: 'human',
  sessionKey: 'session-1',
  waitId: 'wait-1',
  markdown: '请核对本次结果',
  fields: [{ name: 'approved', label: '是否确认', type: 'boolean', options: [true, false] }],
  actions: [
    { action: 'confirm', label: '确认' },
    { action: 'reject', label: '退回', inputKeys: [], validateInputs: false },
  ],
};

describe('workflow wait card boundary', () => {
  it('reads an approval reference without deriving identity from its title', () => {
    expect(parseWorkflowWaitCard(JSON.stringify({ ...base, kind: 'approval', approvalCardId: 14597 }))).toEqual({
      ...base,
      kind: 'approval',
      approvalCardId: 14597,
    });
  });

  it('preserves typed human inputs and the real wait identity', () => {
    expect(parseWorkflowWaitCard(human)).toEqual(human);
  });

  it.each([0, -1, 1.5, '14597', Number.MAX_SAFE_INTEGER + 1])('rejects invalid approval id %s', (approvalCardId) => {
    expect(() => parseWorkflowWaitCard({ ...base, kind: 'approval', approvalCardId })).toThrow();
  });

  it.each([
    { ...human, version: 2 },
    { ...human, flowId: '' },
    { ...human, waitId: '' },
    { ...human, sessionKey: '' },
    { ...human, actions: [{ action: 'execute', label: '执行' }] },
    { ...human, actions: [{ action: 'confirm', label: '确认', inputKeys: ['unknown'] }] },
    { ...human, fields: [{ name: '__proto__', label: 'unsafe', type: 'string' }] },
    { ...human, fields: [{ name: 'answer', label: '答案', type: 'boolean', options: ['true'] }] },
    { ...human, fields: [{ name: 'answer', label: '答案', type: 'object' }] },
  ])('rejects malformed or unrepresentable human data', (payload) => {
    expect(() => parseWorkflowWaitCard(payload)).toThrow();
  });

  it('does not accept a bare unbound human action', () => {
    expect(() => parseWorkflowWaitCard({ ...base, kind: 'human' })).toThrow();
  });

  it('rejects excessive payloads and malformed JSON without interpreting them as commands', () => {
    expect(() => parseWorkflowWaitCard('not-json')).toThrow();
    expect(() => parseWorkflowWaitCard({ ...human, markdown: 'x'.repeat(33000) })).toThrow();
  });
});
