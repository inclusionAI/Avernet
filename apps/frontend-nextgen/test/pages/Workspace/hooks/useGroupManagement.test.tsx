/** @jest-environment jsdom */
import type { GroupView } from '@/domain/collaboration';
import { useGroupManagement } from '@/pages/Workspace/hooks/useGroupManagement';
import { channelBindingService } from '@/services/workspace/channelBindingService';
import { groupService } from '@/services/workspace/groupService';
import { groupMemberService } from '@/services/workspace/groupMemberService';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { expect, it } from '@jest/globals';
import { act, renderHook, waitFor } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('@/services/workspace/channelBindingService');
jest.mock('@/services/workspace/groupService');
jest.mock('@/services/workspace/groupMemberService');
jest.mock('@/services/workspace/invitationService');
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const channelBinding = channelBindingService as unknown as Record<string, jest.Mock>;
const groupSvc = groupService as unknown as Record<string, jest.Mock>;

it('does not load dingtalk binding when advanced config is disabled', () => {
  renderHook(() => useGroupManagement('group-1', jest.fn(), false));

  expect(channelBinding.loadGroupDingTalkBinding).not.toHaveBeenCalled();
});

it('loads dingtalk binding when advanced config is enabled', async () => {
  channelBinding.loadGroupDingTalkBinding.mockResolvedValue({ ok: true, data: null });

  renderHook(() => useGroupManagement('group-1', jest.fn(), true));

  await waitFor(() => expect(channelBinding.loadGroupDingTalkBinding).toHaveBeenCalledWith('group-1'));
});

it('退出群成功后清掉该群选中：避免列表刷新纠正把筛选误切到「仅参与临时会话」', async () => {
  // 退出后群对当前身份不再可见；若选中仍指向它，refreshGroups 后 useSelectedGroupDetail
  // 会把「选中群不在 direct 列表」误判为深链临时视角场景 → membership 被错切 session_only。
  useWorkspaceStore.getState().resetWorkspace();
  useWorkspaceStore.getState().selectGroup('group-1');
  (groupMemberService.leaveGroup as unknown as jest.Mock).mockResolvedValue({ ok: true, data: null });

  const { result } = renderHook(() => useGroupManagement('group-1', jest.fn(), false));
  let ok = false;
  await act(async () => {
    ok = await result.current.leaveGroup('me');
  });

  expect(ok).toBe(true);
  expect(useWorkspaceStore.getState().selectedGroupId).toBeNull();
  expect(useWorkspaceStore.getState().membership).toBe('direct');
});

it('退出失败不清选中', async () => {
  useWorkspaceStore.getState().resetWorkspace();
  useWorkspaceStore.getState().selectGroup('group-1');
  (groupMemberService.leaveGroup as unknown as jest.Mock).mockResolvedValue({
    ok: false,
    error: { code: 'X', friendlyMessage: 'fail', canRetry: false },
  });

  const { result } = renderHook(() => useGroupManagement('group-1', jest.fn(), false));
  let ok = true;
  await act(async () => {
    ok = await result.current.leaveGroup('me');
  });

  expect(ok).toBe(false);
  expect(useWorkspaceStore.getState().selectedGroupId).toBe('group-1');
});

// ===== @Human 通知来源：updateGroup 写路径透传 =====

it('updateGroup 透传 humanMentionNotifyMode：成功后 await onMutated 且返回 DomainResult', async () => {
  groupSvc.updateGroup.mockResolvedValue({ ok: true, data: { groupId: 'group-1' } });
  const onMutated = jest.fn(async () => undefined);

  const { result } = renderHook(() => useGroupManagement('group-1', onMutated, false));
  let res: unknown;
  await act(async () => {
    res = await result.current.updateGroup({ humanMentionNotifyMode: 'none' });
  });

  expect(groupSvc.updateGroup).toHaveBeenCalledWith('group-1', { humanMentionNotifyMode: 'none' });
  expect(onMutated).toHaveBeenCalledTimes(1);
  expect(res).toEqual({ ok: true, data: { groupId: 'group-1' } });
});

it('updateGroup 失败：toast 报错、不触发 onMutated、返回 null（面板受控值回滚，仅重试可复写）', async () => {
  groupSvc.updateGroup.mockResolvedValue({
    ok: false,
    error: { code: 'GROUP_UPDATE_FAILED', friendlyMessage: '更新协作群失败，请稍后重试。', canRetry: false },
  });
  const onMutated = jest.fn(async () => undefined);

  const { result } = renderHook(() => useGroupManagement('group-1', onMutated, false));
  let res: unknown = 'unset';
  await act(async () => {
    res = await result.current.updateGroup({ humanMentionNotifyMode: 'driver_bot_only' });
  });

  expect(res).toBeNull();
  expect(onMutated).not.toHaveBeenCalled();
});

// ===== 公开群准入失败：只映射同群可见 Bot 名称 =====

const publicGroup = (participants: unknown[]) =>
  ({
    groupId: 'group-1',
    participants,
  }) as unknown as GroupView;

const admission = (blockingBotIds?: string[]) => ({
  ok: false as const,
  error: {
    code: 'NON_PUBLIC_PARTICIPANT',
    friendlyMessage: '有 Bot 暂不能在公开群中使用，请联系 Bot Owner 检查公开群授权。',
    canRetry: false,
    ...(blockingBotIds ? { blockingBotIds } : {}),
  },
});

it('公开群准入失败按同群可见 Bot 名称提示，且不写成功、不触发 onMutated', async () => {
  jest.clearAllMocks();
  groupSvc.updateGroup.mockResolvedValue(admission(['b:1', 'unknown:9']));
  const onMutated = jest.fn(async () => undefined);
  const group = publicGroup([
    { actorId: 'b:1', kind: 'bot', name: 'Alpha' },
    { actorId: 'b:2', kind: 'bot', name: 'Beta' },
    { actorId: 'h:1', kind: 'human', name: '人类' },
  ]);

  const { result } = renderHook(() => useGroupManagement('group-1', onMutated, false, group));
  let res: unknown;
  await act(async () => {
    res = await result.current.updateGroup({ visibility: 'public' });
  });

  expect(res).toBeNull();
  expect(onMutated).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.error).toHaveBeenCalledWith('Alpha 暂不能在公开群中使用，请联系 Bot Owner 检查公开群授权。');
});

it('缺少阻断详情或名称为空时使用通用文案，不展示其他 ID', async () => {
  jest.clearAllMocks();
  groupSvc.updateGroup.mockResolvedValue(admission(undefined));
  const group = publicGroup([
    { actorId: 'b:1', kind: 'bot', name: '' },
    { actorId: 'b:2', kind: 'bot', name: 'Beta' },
  ]);

  const { result } = renderHook(() => useGroupManagement('group-1', jest.fn(), false, group));
  await act(async () => {
    await result.current.updateGroup({ visibility: 'public' });
  });

  expect(toast.error).toHaveBeenCalledWith(
    '有 Bot 暂不能在公开群中使用，请联系 Bot Owner 检查公开群授权。',
  );
});

it('群对象不属于当前 groupId 时不借用其成员名单', async () => {
  jest.clearAllMocks();
  groupSvc.updateGroup.mockResolvedValue(admission(['b:1']));
  const group = { ...publicGroup([{ actorId: 'b:1', kind: 'bot', name: 'Alpha' }]), groupId: 'other-group' };

  const { result } = renderHook(() => useGroupManagement('group-1', jest.fn(), false, group));
  await act(async () => {
    await result.current.updateGroup({ visibility: 'public' });
  });

  expect(toast.error).toHaveBeenCalledWith(
    '有 Bot 暂不能在公开群中使用，请联系 Bot Owner 检查公开群授权。',
  );
  expect(toast.error).not.toHaveBeenCalledWith(
    expect.stringContaining('Alpha'),
  );
});
