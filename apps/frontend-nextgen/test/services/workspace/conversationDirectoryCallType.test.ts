/** @jest-environment jsdom */
import { collaborationCandidateService } from '@/services/workspace/collaborationCandidateService';
import { conversationService } from '@/services/workspace/conversationService';

// 只替换两个服务的目录方法，保留模块内的工具函数（如 splitBotId）真实实现。
jest.mock('@/services/workspace/botSessionService', () => {
  const actual = jest.requireActual('@/services/workspace/botSessionService');
  return {
    ...actual,
    botSessionService: {
      ...actual.botSessionService,
      listOwnedBotsWithMeta: jest.fn().mockResolvedValue({ ok: true, data: { bots: [], hasAgentCodingBots: false } }),
    },
  };
});
jest.mock('@/services/workspace/collaborationCandidateService', () => {
  const actual = jest.requireActual('@/services/workspace/collaborationCandidateService');
  return {
    ...actual,
    collaborationCandidateService: { ...actual.collaborationCandidateService, listFriends: jest.fn() },
  };
});

// 夹具只覆盖透传断言关心的字段，按既有测试的做法以 jest.Mock<any> 规避 DTO 全量类型。
const listFriends = collaborationCandidateService.listFriends as unknown as jest.Mock<any>;

const friendView = (overrides: Record<string, unknown> = {}) => ({
  id: 'friend:owner',
  name: 'Friend Bot',
  online: true,
  status: 'online',
  reachability: 'reachable',
  visibility: 'public',
  engine: 'openclaw',
  botType: 'personal',
  ...overrides,
});

beforeEach(() => {
  listFriends.mockReset();
});

test('friend Bot views in the conversation directory carry callType from the candidate view', async () => {
  listFriends.mockResolvedValue({
    ok: true,
    data: { items: [friendView({ callType: 'caller' }), friendView({ id: 'friend:plain' })] },
  });
  const result = await conversationService.listDirectory('human_u1');
  expect(result.ok).toBe(true);
  const byId = Object.fromEntries(result.ok ? result.data.friendBots.map((bot) => [bot.botId, bot.callType]) : []);
  expect(byId).toEqual({ 'friend:owner': 'caller', 'friend:plain': undefined });
});
