/** @jest-environment jsdom */
import { useBotCommandResources } from '@/pages/Workspace/hooks/useBotCommandResources';
import { listActiveFlatResources } from '@/services/workspace/botCapabilitySetService';
import { bumpBotCapabilityVersion, useBotCapabilityVersionStore } from '@/stores/botCapabilityVersionStore';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/workspace/botCapabilitySetService', () => ({
  listActiveFlatResources: jest.fn(),
}));

const mockedList = jest.mocked(listActiveFlatResources);
const resources = (mcpKeys: string[]) => ({
  mcp: mcpKeys.map((key) => ({ key, name: key })),
  cli: [],
});

beforeEach(() => {
  mockedList.mockReset().mockResolvedValue(resources(['fresh']));
  useBotCapabilityVersionStore.setState({ versionByBot: {} });
});

it('在途去重:/mcp 请求未返回期间切入 /cli 复用同一次请求', async () => {
  let finish!: (value: ReturnType<typeof resources>) => void;
  mockedList.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  const { result } = renderHook(() => useBotCommandResources('bot', 'owner', 'scope'));
  let mcpRequest!: Promise<unknown>;
  act(() => { mcpRequest = result.current('mcp'); });
  const cliRequest = result.current('cli');
  await act(async () => { finish(resources(['slow'])); await mcpRequest; });
  expect(mockedList).toHaveBeenCalledTimes(1);
  await expect(cliRequest).resolves.toEqual([]);
});

it('每次打开即拉新:已返回后再打开不残留快照,重新发起请求', async () => {
  const { result } = renderHook(() => useBotCommandResources('bot', 'owner', 'scope'));
  await act(async () => { await result.current('mcp'); });
  await act(async () => { await result.current('mcp'); });
  expect(mockedList).toHaveBeenCalledTimes(2);
});

it('能力集 mutation bump 后 version 变更,下次打开重新拉取', async () => {
  const { result } = renderHook(() => useBotCommandResources('bot', 'owner', 'scope'));
  await act(async () => { await result.current('mcp'); });
  expect(mockedList).toHaveBeenCalledTimes(1);
  await act(async () => { bumpBotCapabilityVersion('bot'); });
  await act(async () => { await result.current('mcp'); });
  expect(mockedList).toHaveBeenCalledTimes(2);
});

it('无关 Bot 的 bump 不作废本 Bot 的在途共享', async () => {
  let resolveRequest!: (value: ReturnType<typeof resources>) => void;
  mockedList.mockImplementationOnce(() => new Promise((resolve) => { resolveRequest = resolve; }));
  const { result } = renderHook(() => useBotCommandResources('bot', 'owner', 'scope'));
  let mcp!: Promise<unknown>;
  let cli!: Promise<unknown>;
  act(() => { mcp = result.current('mcp'); });
  // 无关 bot 的 bump:version 键值未变、闭包未重建,在途请求仍共享、不重复发起。
  act(() => { bumpBotCapabilityVersion('other-bot'); });
  act(() => { cli = result.current('cli'); });
  expect(mockedList).toHaveBeenCalledTimes(1);
  await act(async () => { resolveRequest(resources(['shared'])); await mcp; await cli; });
  expect(mockedList).toHaveBeenCalledTimes(1);
});

it('本 Bot bump 后闭包重建,已下发请求作废、下次打开重新发起', async () => {
  const resolvers: Array<(value: ReturnType<typeof resources>) => void> = [];
  mockedList.mockImplementation(() => new Promise((resolve) => { resolvers.push(resolve); }));
  const { result } = renderHook(() => useBotCommandResources('bot', 'owner', 'scope'));
  let first!: Promise<unknown>;
  act(() => { first = result.current('mcp'); });
  expect(mockedList).toHaveBeenCalledTimes(1);
  act(() => { bumpBotCapabilityVersion('bot'); });
  let second!: Promise<unknown>;
  act(() => { second = result.current('mcp'); });
  expect(mockedList).toHaveBeenCalledTimes(2);
  await act(async () => {
    for (const resolve of resolvers) resolve(resources(['v2']));
    await first;
    await second;
  });
});

it('无 botId 或无 scope 时返回空列表且不请求', async () => {
  const { result } = renderHook(() => useBotCommandResources(undefined, 'owner', 'scope'));
  await expect(result.current('mcp')).resolves.toEqual([]);
  expect(mockedList).not.toHaveBeenCalled();
});
