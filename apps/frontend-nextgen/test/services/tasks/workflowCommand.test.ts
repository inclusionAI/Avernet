import { safeWorkflowCommandToken, workflowSendToken } from '@/services/tasks/workflowCommand';

describe('workflow command safety', () => {
  it('accepts the bounded grammar used by the menu API', () => {
    expect(safeWorkflowCommandToken('a')).toBe('a');
    expect(safeWorkflowCommandToken('A1._-')).toBe('A1._-');
  });

  it.each(['', "'", ' command', 'a b', '-start', 'a/'.repeat(128), "a'-danger", '中文'])(
    'rejects unsafe command %j',
    (value) => {
      expect(() => safeWorkflowCommandToken(value)).toThrow('工作流命令格式无效');
    },
  );

  it('prefers server command while preserving the canonical workflowId in selection state', () => {
    const selection = { workflowId: 'wf-support', command: 'support-command' };
    expect(workflowSendToken(selection)).toBe('support-command');
    expect(selection.workflowId).toBe('wf-support');
  });
});
