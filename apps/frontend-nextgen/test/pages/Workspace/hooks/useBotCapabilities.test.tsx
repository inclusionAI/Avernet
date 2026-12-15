/** @jest-environment jsdom */
/** useBotCapabilities：/skill、/mcp 懒加载、60s 缓存复用与好友 Bot / 未就绪身份短路。 */
import { useBotCapabilities } from '@/pages/Workspace/hooks/useBotCapabilities';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { listFlatActiveMcps, listFlatActiveSkills } from '@/services/workspace/botCapabilitySetService';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/workspace/botCapabilitySetService', () => ({
  listFlatActiveSkills: jest.fn(),
  listFlatActiveMcps: jest.fn(),
}));
jest.mock('sonner');

const mockedSkills = listFlatActiveSkills as jest.Mock;
const mockedMcps = listFlatActiveMcps as jest.Mock;

const bot: ChatBotView = {
  botId: 'bot:owner',
  realBotId: 'bot',
  ownerId: 'owner',
  displayName: 'Bot',
  online: true,
  chatable: true,
};

describe('useBotCapabilities', () => {
  beforeEach(() => jest.clearAllMocks());

  it('loadSkills / loadMcps 各自请求并在 TTL 内复用同一结果', async () => {
    mockedSkills.mockResolvedValue({ items: [{ skillId: 's1', name: 'skill-a' }], failedSetCount: 0 });
    mockedMcps.mockResolvedValue({ items: [{ serverCode: 'mcp.a', name: 'mcp-a' }], failedSetCount: 0 });
    const { result } = renderHook(() => useBotCapabilities(bot, 'human'));

    await act(async () => {
      await expect(result.current.loadSkills()).resolves.toEqual([{ skillId: 's1', name: 'skill-a' }]);
    });
    await act(async () => {
      await expect(result.current.loadMcps()).resolves.toEqual([{ serverCode: 'mcp.a', name: 'mcp-a' }]);
    });
    await act(async () => {
      await result.current.loadSkills();
      await result.current.loadMcps();
    });

    expect(mockedSkills).toHaveBeenCalledTimes(1);
    expect(mockedMcps).toHaveBeenCalledTimes(1);
    expect(mockedSkills).toHaveBeenCalledWith('bot', 'owner');
  });

  it('好友 Bot 与未就绪身份不请求能力清单', async () => {
    const { result: friend } = renderHook(() => useBotCapabilities({ ...bot, isFriendBot: true }, 'human'));
    await act(async () => {
      await expect(friend.current.loadSkills()).resolves.toEqual([]);
      await expect(friend.current.loadMcps()).resolves.toEqual([]);
    });

    const { result: anonymous } = renderHook(() => useBotCapabilities(bot, null));
    await act(async () => {
      await expect(anonymous.current.loadSkills()).resolves.toEqual([]);
    });

    expect(mockedSkills).not.toHaveBeenCalled();
    expect(mockedMcps).not.toHaveBeenCalled();
  });
});
