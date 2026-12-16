import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { listBotSkillsByBot } from '@/services/backendApi/bots/botSkillController';
import { listActiveFlatResources } from '@/services/workspace/botCapabilitySetService';
import { botSkillService } from '@/services/workspace/botSkillService';

jest.mock('@/services/backendApi/bots/botEditorController', () => ({
  botEditorController: { listSkillSetResources: jest.fn() },
}));
jest.mock('@/services/backendApi/bots/botSkillController', () => ({ listBotSkillsByBot: jest.fn() }));
jest.mock('@/services/workspace/botSessionService', () => ({ resolveUserId: (id: string) => id }));

const bot = { realBotId: 'bot', ownerId: 'owner', botId: 'bot:owner', displayName: 'Bot', online: true, chatable: true };
const skill = (id: string) => ({ skill_id: id, name: id, active: true });
const list = jest.mocked(listBotSkillsByBot);
beforeEach(() => list.mockReset());

it('按 total 翻页，保留未激活技能并按 ID 去重，原查询不带 active', async () => {
  list.mockResolvedValueOnce({ data: { items: [skill('a'), skill('b')], total: 5 } } as never)
    .mockResolvedValueOnce({ data: { items: [skill('a'), { ...skill('c'), active: false }, skill('d')], total: 5 } } as never)
    .mockResolvedValueOnce({ data: { items: [] } } as never);
  const result = await botSkillService.listCommandSkills(bot, 'viewer');
  expect(result.ok && result.data.map((s) => s.skillId)).toEqual(['a', 'b', 'c', 'd']);
  expect(result.ok && result.data[2].active).toBe(false);
  expect(list).toHaveBeenNthCalledWith(2, 'bot', { page: 2, page_size: 100, user_id: 'viewer', owner_id: 'owner' });
  await botSkillService.listSkills(bot, 'viewer');
  expect(list.mock.calls[2][1]).not.toHaveProperty('active');
});

it('分页异常时有上限，不能把部分结果当成成功', async () => {
  list.mockResolvedValue({ data: { items: [skill('loop')], total: 999 } } as never);
  expect((await botSkillService.listCommandSkills(bot, 'viewer')).ok).toBe(false);
  expect(list).toHaveBeenCalledTimes(100);
});

it('total 大于已接收数但后续页意外为空时返回失败，不缓存不完整结果', async () => {
  list.mockResolvedValueOnce({ data: { items: [skill('a')], total: 3 } } as never)
    .mockResolvedValueOnce({ data: { items: [], total: 3 } } as never);
  expect((await botSkillService.listCommandSkills(bot, 'viewer')).ok).toBe(false);
  expect(list).toHaveBeenCalledTimes(2);
});

it('仅展开激活集，首项优先，兼容 CLI 旧字段', async () => {
  jest.mocked(botEditorController.listSkillSetResources).mockResolvedValue({ data: [
    { is_active: false, mcps: [{ server_code: 'hidden' }], clis: [{ code: 'hidden' }] },
    { is_active: true, mcps: [{ server_code: 'a', name: 'A', description: 'docs' }],
      clis: [{ cli_code: 'a', cli_name: 'Tool', cli_desc: 'run' }, { resource_code: 'b' }] },
    { is_active: true, mcps: [{ server_code: 'a' }, { server_code: 'c' }], clis: [{ code: 'a' }, { code: 'c' }, {}] },
  ] } as never);
  expect(await listActiveFlatResources('bot', 'owner')).toEqual({
    mcp: [{ key: 'a', name: 'A', description: 'docs' }, { key: 'c', name: 'c' }],
    cli: [{ key: 'a', name: 'Tool', description: 'run' }, { key: 'b', name: 'b' }, { key: 'c', name: 'c' }],
  });
  expect(botEditorController.listSkillSetResources).toHaveBeenCalledWith('bot', 'owner');
});
