/** @jest-environment node */
import * as groupController from '@/services/backendApi/collaboration/collaborationGroupController';
import * as sessionController from '@/services/backendApi/collaboration/sessionController';
import { groupMemberService } from '@/services/workspace/groupMemberService';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

jest.mock('@/services/backendApi/collaboration/collaborationGroupController');
jest.mock('@/services/backendApi/collaboration/sessionController');

const gc = groupController as unknown as Record<string, jest.Mock<any>>;
const sc = sessionController as unknown as Record<string, jest.Mock<any>>;

const detail = {
  group_id: 'g1',
  version: 1,
  kind: 'normal',
  status: 'active',
  visibility: 'private',
  originator_actor_id: 'bot-1',
  participants: [{ actor_id: 'bot-1', actor_kind: 'bot', name: 'Alpha', role: 'driver', mode: 'auto' }],
  driver_bot_uuid: 'bot-1',
  collaboration: { strategy: 'chat', delivery_policy: { bot_final_delivery: 'send_to_driver' } },
  name: '群A',
  created_at: 1,
  updated_at: 2,
};

describe('groupMemberService', () => {
  beforeEach(() => {
    jest.resetAllMocks();
    gc.getGroup.mockResolvedValue({ code: 20000, message: '', request_id: 'r', data: detail });
    sc.listGroupSessions.mockResolvedValue({ code: 20000, data: { items: [], offset: 0, limit: 50, total: 0 } });
  });

  it('addMember posts participant then reloads group detail', async () => {
    gc.addGroupParticipant.mockResolvedValue({});
    const res = await groupMemberService.addMember('g1', 'bot-2');
    expect(gc.addGroupParticipant).toHaveBeenCalledWith('g1', 'bot-2');
    expect(res.ok).toBe(true);
    expect(res.ok && res.data.groupId).toBe('g1');
  });

  it('removeMember deletes participant then reloads group detail', async () => {
    gc.deleteGroupParticipant.mockResolvedValue({});
    const res = await groupMemberService.removeMember('g1', 'bot-2');
    expect(gc.deleteGroupParticipant).toHaveBeenCalledWith('g1', 'bot-2');
    expect(res.ok).toBe(true);
  });

  it('leaveGroup maps 409 to friendly conflict', async () => {
    gc.deleteGroupParticipant.mockRejectedValue({ status: 409 });
    const res = await groupMemberService.leaveGroup('g1', 'bot-2');
    expect(res.ok).toBe(false);
    expect(!res.ok && res.error.code).toBe('GROUP_CONFLICT');
  });

  // round-7 静默错误呈现族:错误语义不可再压平为「请稍后重试」,按状态透传语义化文案。
  it('addMember maps 403 to permission-denied semantics instead of generic retry copy', async () => {
    gc.addGroupParticipant.mockRejectedValue({ status: 403 });
    const res = await groupMemberService.addMember('g1', 'bot-2');
    expect(res.ok).toBe(false);
    expect(!res.ok && res.error.friendlyMessage).toBe('当前账号暂无权限执行该操作');
  });

  it('removeMember maps 404 to resource-gone semantics', async () => {
    gc.deleteGroupParticipant.mockRejectedValue({ status: 404 });
    const res = await groupMemberService.removeMember('g1', 'bot-2');
    expect(res.ok).toBe(false);
    expect(!res.ok && res.error.friendlyMessage).toBe('访问的资源不存在或已被移除');
  });

  it('leaveGroup keeps operation-specific fallback for status-less failures', async () => {
    gc.deleteGroupParticipant.mockRejectedValue(new Error('network'));
    const res = await groupMemberService.leaveGroup('g1', 'bot-2');
    expect(res.ok).toBe(false);
    expect(!res.ok && res.error.friendlyMessage).toBe('退出协作群失败，请稍后重试。');
  });
});

describe('public group admission failure', () => {
  const admission = (blocking: unknown, status = 409) => ({
    status,
    data: { data: { error_code: 'non_public_participant', details: { blocking_bot_ids: blocking } } },
  });

  it('addMember 只保留本次新增 actor 的阻断详情', async () => {
    gc.addGroupParticipant.mockRejectedValue(admission(['b:1', 'b:2']));
    const res = await groupMemberService.addMember('g1', 'b:2');
    expect(res).toMatchObject({
      ok: false,
      error: { code: 'NON_PUBLIC_PARTICIPANT', blockingBotIds: ['b:2'] },
    });
  });

  it('addMember 新增 actor 不在阻断名单时返回空数组（交给通用文案）', async () => {
    gc.addGroupParticipant.mockRejectedValue(admission(['b:1']));
    const res = await groupMemberService.addMember('g1', 'b:2');
    expect(res).toMatchObject({
      ok: false,
      error: { code: 'NON_PUBLIC_PARTICIPANT', blockingBotIds: [] },
    });
  });

  it('removeMember 保留后端阻断详情，不再被 409 约定吞掉', async () => {
    gc.deleteGroupParticipant.mockRejectedValue(admission(['b:1', 'b:1', 7]));
    const res = await groupMemberService.removeMember('g1', 'b:1');
    expect(res).toMatchObject({
      ok: false,
      error: { code: 'NON_PUBLIC_PARTICIPANT', blockingBotIds: ['b:1'] },
    });
  });

  it('leaveGroup 的普通 409 仍映射为 GROUP_CONFLICT', async () => {
    gc.deleteGroupParticipant.mockRejectedValue({ status: 409, data: { data: { error_code: 'group_version_conflict' } } });
    const res = await groupMemberService.leaveGroup('g1', 'b:2');
    expect(!res.ok && res.error.code).toBe('GROUP_CONFLICT');
  });
});
