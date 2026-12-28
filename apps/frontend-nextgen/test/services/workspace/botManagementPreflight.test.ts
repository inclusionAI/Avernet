import { adminService } from '@/services/admin';
import { preflightBotManagement } from '@/services/workspace/botManagementPreflight';
import type { ChatBotView } from '@/services/workspace/botSessionService';
jest.mock('@/services/admin', () => ({ adminService: { listSpaces: jest.fn() } }));
const list = adminService.listSpaces as jest.Mock;
const bot = { displayName: '协作 Bot', spaceId: '12', spaceName: '测试团队' } as ChatBotView;
const page = (ids: number[], hasMore = false) => ({ data: {
  items: ids.map((spaceId) => ({ spaceId })), page: 1, pageSize: 100, hasMore,
} });
beforeEach(() => list.mockReset());
it('missing space explains assignment without a request', async () => {
  expect(await preflightBotManagement({ ...bot, spaceId: undefined })).toEqual({ message: expect.stringContaining('尚未分配') });
  expect(list).not.toHaveBeenCalled();
});
it('accessible space permits navigation', async () => {
  list.mockResolvedValue(page([12]));
  expect(await preflightBotManagement(bot)).toEqual({ spaceId: 12 });
  expect(list).toHaveBeenCalledWith({ page: 1, pageSize: 100, scope: 'accessible' });
});
it('checks later pages', async () => {
  list.mockResolvedValueOnce(page([1], true)).mockResolvedValueOnce(page([12]));
  expect(await preflightBotManagement(bot)).toEqual({ spaceId: 12 });
  expect(list).toHaveBeenLastCalledWith({ page: 2, pageSize: 100, scope: 'accessible' });
});
it('missing access explains collaboration does not grant space access', async () => {
  list.mockResolvedValue(page([1]));
  expect(await preflightBotManagement(bot)).toEqual({ message: expect.stringContaining('协作授权不会自动授予空间访问权限') });
});
it('request failure does not claim lack of permission', async () => {
  list.mockResolvedValue({ error: { message: 'network' } });
  expect(await preflightBotManagement(bot)).toEqual({ message: expect.stringContaining('稍后重试') });
});

it('missing space shows current Owner rather than the stable entity ID', async () => {
  const result = await preflightBotManagement({
    ...bot, spaceId: undefined, ownerId: 'old-entity', engineOwnerId: 'current-owner', ownerName: '负责人甲',
  });
  expect(result.message).toContain('负责人甲（current-owner）');
  expect(result.message).not.toContain('old-entity');
  expect(list).not.toHaveBeenCalled();
});
