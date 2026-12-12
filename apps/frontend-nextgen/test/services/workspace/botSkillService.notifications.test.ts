import { botSkillService } from '@/services/workspace/botSkillService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';

jest.mock('@/services/workspace/botSessionService', () => ({
  resolveUserId: (userId: string) => userId,
}));

describe('技能查询错误通知的场景边界', () => {
  beforeEach(() => {
    useErrorNotifyStore.getState().reset();
    jest.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: false,
      status: 404,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ code: 404000, message: 'Not found', data: null }),
    } as Response);
  });

  afterEach(() => {
    jest.restoreAllMocks();
    useErrorNotifyStore.getState().reset();
  });

  it('任务能力探测遇到已删除 Bot 的 404 时返回失败，但不投递全局提示', async () => {
    const result = await botSkillService.hasTaskIntentSkillForBot({
      realBotId: 'bot-main',
      botUuid: 'bot-main:user-1',
      ownerId: 'user-1',
      currentUserId: 'user-1',
    });

    expect(result).toEqual({
      ok: false,
      error: expect.objectContaining({ code: 'BOT_SKILL_FAILED', friendlyMessage: 'Not found' }),
    });
    expect(globalThis.fetch).toHaveBeenCalledWith(
      expect.stringContaining('/openapi/v1/bots/bot-main/skills?'),
      expect.objectContaining({ method: 'GET' }),
    );
    expect(useErrorNotifyStore.getState().queue).toEqual([]);
  });

  it('主动查询技能列表遇到相同 404 时仍投递正常错误提示', async () => {
    const result = await botSkillService.listSkillsForBotId('bot-main', 'user-1', 'user-1');

    expect(result.ok).toBe(false);
    expect(useErrorNotifyStore.getState().queue).toEqual([
      expect.objectContaining({ message: 'Not found' }),
    ]);
  });
});
