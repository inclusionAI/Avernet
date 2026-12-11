import type { HumanWaitCard } from '@/domain/workflowWaitCards';
import { buildWorkflowHumanCommand, prepareWorkflowHumanCommand } from '@/services/workspace/workflowHumanCardBridge';

const card: HumanWaitCard = {
  version: 1,
  kind: 'human',
  flowId: 'flow-1',
  nodeId: 'human-node',
  title: '核对结果',
  markdown: '确认结果',
  sessionKey: 'session-1',
  waitId: 'wait-1',
  fields: [
    { name: 'count', label: '数量', type: 'number', required: true },
    { name: 'accepted', label: '是否接受', type: 'boolean', required: true },
    { name: 'name', label: '名称', type: 'string' },
  ],
  actions: [
    { action: 'confirm', label: '确认并继续' },
    { action: 'reject', label: '驳回', inputKeys: [], validateInputs: false },
  ],
};

function decode(command: string) {
  expect(command.startsWith('/workflow respond ')).toBe(true);
  const encoded = command.slice('/workflow respond '.length);
  expect(encoded).toMatch(/^[A-Za-z0-9_-]+$/);
  return JSON.parse(Buffer.from(encoded, 'base64url').toString('utf8'));
}

it('生成严格 respond 协议，保留 0/false、Unicode 和等待身份，不携带 session 或用户身份', () => {
  const command = buildWorkflowHumanCommand(
    card,
    'confirm',
    { count: '0', accepted: false, name: '中文😀' },
    '核对完成',
  );
  expect(decode(command)).toEqual({
    version: 1,
    flowId: 'flow-1',
    nodeId: 'human-node',
    waitId: 'wait-1',
    action: 'confirm',
    input: { count: 0, accepted: false, name: '中文😀' },
    note: '核对完成',
  });
});

it('只验证并提交当前 action 的 inputKeys，驳回不校验确认必填项', () => {
  expect(decode(buildWorkflowHumanCommand(card, 'reject', { count: 'bad' }, '需要修改')).input).toEqual({});
  const subset = { ...card, actions: [{ action: 'confirm' as const, label: '确认名称', inputKeys: ['name'] }] };
  expect(decode(buildWorkflowHumanCommand(subset, 'confirm', { name: 'A' }, '')).input).toEqual({ name: 'A' });
});

it('对缺失必填项、无效数字、布尔类型和越界选项给出错误', () => {
  expect(() => buildWorkflowHumanCommand(card, 'confirm', {}, '')).toThrow('数量');
  expect(() => buildWorkflowHumanCommand(card, 'confirm', { count: 'Infinity', accepted: true }, '')).toThrow('数量');
  expect(() => buildWorkflowHumanCommand(card, 'confirm', { count: 1, accepted: 'false' }, '')).toThrow('是否接受');
  const options = { ...card, fields: [{ name: 'name', label: '名称', type: 'string' as const, options: ['A'] }] };
  expect(() => buildWorkflowHumanCommand(options, 'confirm', { name: 'B' }, '')).toThrow('名称');
});

it('不接受未声明动作、无等待标识以及超过后端 base64url 长度限制的内容', () => {
  expect(() => buildWorkflowHumanCommand({ ...card, actions: [] }, 'confirm', {}, '')).toThrow();
  expect(() => buildWorkflowHumanCommand({ ...card, waitId: '' }, 'reject', {}, '')).toThrow();
  expect(() => buildWorkflowHumanCommand(card, 'reject', {}, '字'.repeat(6000))).toThrow(/过长/);
});

it('只向可证明为空的输入框填入，不调用 submit；focus 失败不重复制', async () => {
  const input = {
    getValue: () => '',
    insert: jest.fn(),
    focus: jest.fn(() => {
      throw new Error('focus');
    }),
  };
  const clipboard = { writeText: jest.fn() };
  expect(await prepareWorkflowHumanCommand('command', { getInputRef: () => input }, clipboard)).toBe('filled');
  expect(input.insert).toHaveBeenCalledWith('command');
  expect(clipboard.writeText).not.toHaveBeenCalled();
});

it.each(['已有草稿', ' '])('保留已有草稿 %p 并复制，不拼接/清空/自动发送', async (draft) => {
  const input = { getValue: () => draft, insert: jest.fn() };
  const clipboard = { writeText: jest.fn().mockResolvedValue(undefined) };
  expect(await prepareWorkflowHumanCommand('command', { getInputRef: () => input }, clipboard)).toBe('copied');
  expect(input.insert).not.toHaveBeenCalled();
  expect(clipboard.writeText).toHaveBeenCalledWith('command');
});

it('未知输入框状态或不可用 clipboard 时提供手动命令，不假装已复制', async () => {
  expect(await prepareWorkflowHumanCommand('command', {}, {})).toBe('manual');
  expect(
    await prepareWorkflowHumanCommand(
      'command',
      {
        getInputRef: () => {
          throw new Error('unavailable');
        },
      },
      {
        writeText: jest.fn().mockRejectedValue(new Error('denied')),
      },
    ),
  ).toBe('manual');
});

it('reject 未指定 validateInputs 时默认校验必填 schema，并保留有效的字段类型', () => {
  const reasonCard: HumanWaitCard = {
    ...card,
    fields: [{ name: 'reason', label: '驳回原因', type: 'string', required: true }, ...card.fields],
    actions: [{ action: 'reject', label: '说明并驳回' }],
  };
  expect(() => buildWorkflowHumanCommand(reasonCard, 'reject', { count: 0, accepted: false }, '')).toThrow('驳回原因');
  expect(
    decode(buildWorkflowHumanCommand(reasonCard, 'reject', { reason: '数据待核对', count: '0', accepted: false }, ''))
      .input,
  ).toEqual({ reason: '数据待核对', count: 0, accepted: false });
});

it('无字段的 reject 显式 validateInputs=false 时仍可准备命令', () => {
  const schemaless: HumanWaitCard = {
    ...card,
    fields: [],
    actions: [{ action: 'reject', label: '驳回', validateInputs: false }],
  };
  expect(decode(buildWorkflowHumanCommand(schemaless, 'reject', {}, '')).input).toEqual({});
});
