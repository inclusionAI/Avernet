/** @jest-environment jsdom */
import { useBotCommandChips } from '@/pages/Workspace/hooks/useBotCommandChips';
import { useBotCommandResources } from '@/pages/Workspace/hooks/useBotCommandResources';
import { listActiveFlatResources } from '@/services/workspace/botCapabilitySetService';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';

jest.mock('@/services/workspace/botCapabilitySetService', () => ({ listActiveFlatResources: jest.fn() }));

it('多选去重、移除、发送和切换作用域，保留扩展头和文件上下文', () => {
  const { result, rerender } = renderHook((scope) => useBotCommandChips(scope), { initialProps: 's1' });
  const onSend = jest.fn();
  const composer = () => result.current.decorate({ header: 'KB', onSend });
  const skill = { kind: 'skill', id: '__skill__a', name: '代码解释' } as const;
  act(() => {
    result.current.select(skill);
    result.current.select(skill);
    result.current.select({ kind: 'cli', id: '__cli__b', name: 'remove' });
    result.current.select({ kind: 'mcp', id: '__mcp__a', name: '文档' });
    result.current.select({ kind: 'cli', id: '__cli__a', name: 'git' });
  });
  render(<>{composer().header}</>);
  expect(screen.getByText('KB')).toBeTruthy();
  expect(screen.getAllByRole('button')).toHaveLength(4);
  fireEvent.click(screen.getByRole('button', { name: '移除 /cli remove' }));
  const context = { commands: [], mentions: [], resolvedContent: 'quote <file-ref />' };
  act(() => composer().onSend('quote file', context));
  const prefix = '/代码解释 请使用 文档 MCP 进行： 请使用 git CLI 进行： ';
  expect(onSend).toHaveBeenCalledWith(prefix + 'quote file', { ...context, resolvedContent: prefix + context.resolvedContent });
  expect(composer().header).toBe('KB');
  act(() => result.current.select(skill));
  const stale = result.current.select;
  rerender('s2');
  act(() => stale(skill));
  expect(composer().header).toBe('KB');
});

it('懒加载、合并 MCP/CLI 请求、缓存过期、隔离作用域并允许失败后重试', async () => {
  const load = jest.mocked(listActiveFlatResources);
  load.mockResolvedValue({ mcp: [{ key: '1', name: 'M' }], cli: [] });
  const { result, rerender } = renderHook((scope) => useBotCommandResources('b', 'owner', scope), { initialProps: 's1' });
  expect(load).not.toHaveBeenCalled();
  expect(await Promise.all([result.current('mcp'), result.current('cli')])).toEqual([[{ key: '1', name: 'M' }], []]);
  await result.current('cli');
  expect(load).toHaveBeenCalledTimes(1);
  const now = Date.now();
  const clock = jest.spyOn(Date, 'now').mockReturnValue(now + 61000);
  try { await result.current('mcp'); } finally { clock.mockRestore(); }
  expect(load).toHaveBeenCalledTimes(2);
  rerender('s2');
  load.mockRejectedValueOnce(new Error('failed'));
  await expect(result.current('cli')).rejects.toThrow('failed');
  await result.current('cli');
  rerender('');
  await result.current('mcp');
  expect(load).toHaveBeenCalledTimes(4);
});
