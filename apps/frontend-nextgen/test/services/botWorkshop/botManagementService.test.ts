import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { createSpace, listSpaceMembers, listSpaces } from '@/services/backendApi/admin/spaceController';
import { botCollaborationController } from '@/services/backendApi/bots/botCollaborationController';
import { botManagementService, BotEditorRequestPendingError } from '@/services/botWorkshop/botManagementService';
import { mapBotDto } from '@/services/botWorkshop/botMapper';

jest.mock('@/services/backendApi/bots/botEditorController', () => ({
  botEditorController: { stealEditLock: jest.fn() },
}));
jest.mock('@/services/backendApi/admin/spaceController', () => ({
  listSpaces: jest.fn(),
  createSpace: jest.fn(),
  listSpaceMembers: jest.fn(),
}));
jest.mock('@/services/backendApi/bots/botCollaborationController', () => ({
  botCollaborationController: {
    add: jest.fn(),
    leave: jest.fn(),
    update: jest.fn(),
    requestAccess: jest.fn(),
    getEditorRequestPolicy: jest.fn(),
    updateEditorRequestPolicy: jest.fn(),
  },
}));
jest.mock('@/services/backendApi/bots/botController', () => ({ changeBotSpace: jest.fn() }));

const mockedListSpaces = listSpaces as jest.MockedFunction<typeof listSpaces>;
const mockedCreateSpace = createSpace as jest.MockedFunction<typeof createSpace>;

test('变更归属空间只查询当前用户可用空间', async () => {
  mockedListSpaces.mockResolvedValue({ data: { total: 0, items: [] } });

  await botManagementService.listSpaces('149608');

  expect(mockedListSpaces).toHaveBeenCalledWith({
    user_id: '149608',
    page_no: 1,
    page_size: 100,
    scope: 'accessible',
  });
});

test('创建团队后返回可用于迁移的空间', async () => {
  mockedCreateSpace.mockResolvedValue({ code: 201000, data: { space_id: 12, space_name: '研发团队', space_type: 'TEAM' } });

  await expect(botManagementService.createTeamSpace('研发团队', '149608')).resolves.toEqual({
    id: 12,
    name: '研发团队',
    type: 'TEAM',
  });
  expect(mockedCreateSpace).toHaveBeenCalledWith({ space_name: '研发团队' }, { user_id: '149608' });
});

test('添加协作者时同时提交姓名并使用写接口响应', async () => {
  const add = botCollaborationController.add as jest.Mock;
  add.mockResolvedValue({ code: 201000, data: { id: 7, user_id: '149608', user_name: '小明', role: 'member' } });

  await expect(botManagementService.addCollaborator('bot-1', '149608', '小明', 'member')).resolves.toEqual({
    id: 7,
    userId: '149608',
    name: '小明',
    role: 'member',
  });
  expect(add).toHaveBeenCalledWith('bot-1', '149608', '小明', 'member');
});

test('读取和更新协作者编辑权限申请自动通过策略', async () => {
  const getPolicy = botCollaborationController.getEditorRequestPolicy as jest.Mock;
  const updatePolicy = botCollaborationController.updateEditorRequestPolicy as jest.Mock;
  getPolicy.mockResolvedValue({ code: 200000, data: { auto_approve: true } });
  updatePolicy.mockResolvedValue({ code: 200000, data: { auto_approve: false } });

  await expect(botManagementService.getEditorRequestPolicy('bot-1')).resolves.toBe(true);
  await expect(botManagementService.updateEditorRequestPolicy('bot-1', false)).resolves.toBe(false);

  expect(getPolicy).toHaveBeenCalledWith('bot-1');
  expect(updatePolicy).toHaveBeenCalledWith('bot-1', false);
});

test('申请编辑权限时区分自动通过与待审批', async () => {
  const requestAccess = botCollaborationController.requestAccess as jest.Mock;
  requestAccess
    .mockResolvedValueOnce({
      code: 201000,
      data: { work_order_id: 11, work_order_no: 'WO-11', status: 'APPROVED' },
    })
    .mockResolvedValueOnce({
      code: 201000,
      data: { work_order_id: 12, work_order_no: 'WO-12', status: 'PENDING' },
    });
  const target = { id: 'bot-1', ownerId: 'owner-1' } as ReturnType<typeof mapBotDto>['item'];

  await expect(botManagementService.requestAccess(target, '需要共同编辑')).resolves.toEqual({
    status: 'approved',
    workOrderId: 11,
    workOrderNo: 'WO-11',
  });
  await expect(botManagementService.requestAccess(target, '请审批')).resolves.toEqual({
    status: 'pending',
    workOrderId: 12,
    workOrderNo: 'WO-12',
  });
});

test('授权候选仅查询 Bot 所属空间成员并保留姓名', async () => {
  const members = listSpaceMembers as jest.Mock;
  members.mockResolvedValue({
    code: 200000,
    data: { total: 1, items: [{ user_id: '1002', display_name: '小华', role: 'MEMBER' }] },
  });
  await expect(botManagementService.listSpaceMembers('145', '149608')).resolves.toEqual([
    { userId: '1002', name: '小华' },
  ]);
  expect(members).toHaveBeenCalledWith('145', { user_id: '149608', page_no: 1, page_size: 100 });
});

test('团队空间 Bot Owner 名称从空间成员补齐，缺失时由 UI 回退工号', async () => {
  const members = listSpaceMembers as jest.Mock;
  members.mockResolvedValue({ code: 200000, data: { total: 1, items: [{ user_id: '1002', display_name: '小华' }] } });
  const bot = mapBotDto({
    bot_id: 'team-1',
    bot_name: '团队空间 Bot',
    engine: 'openclaw',
    owner_entity_id: '1002',
    space: { space_id: '146', kind: 'team' },
  }).item;
  const items = await botManagementService.fillOwnerNames([bot], '149608');
  expect(items[0].ownerName).toBe('小华');
});

test('退出协作显式使用当前 Owner 并检查删除结果', async () => {
  const leave = jest.mocked(botCollaborationController.leave);
  const bot = mapBotDto({ bot_id: 'shared', owner_entity_id: 'new-owner', entity_id: 'old-entity' }).item;
  leave.mockResolvedValueOnce({ code: 200000, data: { deleted: true } });
  await botManagementService.leaveCollaboration(bot);
  expect(leave).toHaveBeenCalledWith('shared', 'new-owner');
  leave.mockResolvedValueOnce({ code: 200000, data: { deleted: false } });
  await expect(botManagementService.leaveCollaboration(bot)).rejects.toThrow('退出协作失败');
});

test('only the exact pending-request conflict becomes a business pending outcome', async () => {
  const target = { id: 'bot-1', ownerId: 'owner-1' } as ReturnType<typeof mapBotDto>['item'];
  const request = jest.mocked(botCollaborationController.requestAccess);
  useErrorNotifyStore.getState().reset();
  useErrorNotifyStore.getState().enqueue({ toastKey: 'pending-toast', message: 'pending' });
  useErrorNotifyStore.getState().enqueue({ toastKey: 'other-toast', message: 'other' });
  request.mockRejectedValueOnce(new BackendRequestError('pending', {
    status: 409, data: { code: 409201 }, apiPath: '/requests', toastKey: 'pending-toast',
  }));
  await expect(botManagementService.requestAccess(target, 'edit')).rejects.toBeInstanceOf(BotEditorRequestPendingError);
  expect(useErrorNotifyStore.getState().queue).toEqual([
    expect.objectContaining({ toastKey: 'pending-toast', cancelled: true }),
    expect.objectContaining({ toastKey: 'other-toast' }),
  ]);
  const failure = new BackendRequestError('forbidden', { status: 403, apiPath: '/requests' });
  request.mockRejectedValueOnce(failure);
  await expect(botManagementService.requestAccess(target, 'edit')).rejects.toBe(failure);
  expect(useErrorNotifyStore.getState().queue[1].cancelled).toBeUndefined();
  useErrorNotifyStore.getState().reset();
});
