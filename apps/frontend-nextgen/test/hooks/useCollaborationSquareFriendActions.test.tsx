/** @jest-environment jsdom */
import type { PublicBot } from '@/domain/collaborationSquare/types';
import { useCollaborationSquareFriendActions } from '@/hooks/useCollaborationSquareFriendActions';
import { notifySuccess } from '@/components/ui/notify';
import { collaborationSquareBotService } from '@/services/collaborationSquare';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));
jest.mock('@/components/ui/notify', () => ({ notifyError: jest.fn(), notifySuccess: jest.fn() }));
jest.mock('@/stores/conversationStore', () => ({
  useConversationStore: { getState: () => ({ invalidateBotSessionList: jest.fn() }) },
}));
// 只替换 service 单例，保留真实 CollaborationSquareError 类（catch 分支的 instanceof 判定依赖它）。
jest.mock('@/services/collaborationSquare/publicDiscoveryRuntime', () => {
  const { CollaborationSquareError } = jest.requireActual('@/services/collaborationSquare/collaborationSquareError');
  return {
    CollaborationSquareError,
    collaborationSquareBotService: {
      requestBotFriendship: jest.fn(),
      cancelBotFriendRequest: jest.fn(),
      openBotConversation: jest.fn(),
    },
  };
});

const mockedRequestFriendship = collaborationSquareBotService.requestBotFriendship as unknown as jest.Mock;
const mockedCancelFriendRequest = collaborationSquareBotService.cancelBotFriendRequest as unknown as jest.Mock;
const mockedNotifySuccess = notifySuccess as unknown as jest.Mock;

const makeBot = (pendingFriendRequestId?: string): PublicBot => ({
  id: 'bot-uuid-1',
  name: '申请中 Bot',
  ownerName: 'Owner',
  description: '',
  capabilities: [],
  relationshipStatus: 'applying',
  ...(pendingFriendRequestId ? { pendingFriendRequestId } : {}),
});

const renderFriendActions = (updateBotRelationship: jest.Mock) =>
  renderHook(() =>
    useCollaborationSquareFriendActions({
      resource: 'bot',
      activeActor: { type: 'human', id: '900003' },
      humanBotContext: { actorId: 'human_900003', userId: '900003' },
      handleTargetInvalid: jest.fn(),
      busyKeys: [],
      setBusy: jest.fn(),
      updateBotRelationship,
    }),
  );

describe('useCollaborationSquareFriendActions 好友申请重试链', () => {
  beforeEach(() => {
    mockedRequestFriendship.mockReset();
    mockedCancelFriendRequest.mockReset();
    mockedRequestFriendship.mockResolvedValue({ status: 'friend' });
    mockedCancelFriendRequest.mockResolvedValue(undefined);
    mockedNotifySuccess.mockClear();
  });

  it('发起申请透传本次新建的申请单号给 updateBotRelationship', async () => {
    const updateBotRelationship = jest.fn();
    const { result } = renderFriendActions(updateBotRelationship);
    mockedRequestFriendship.mockResolvedValueOnce({ status: 'applying', pendingRequestId: 'req-first' });

    await act(async () => {
      result.current.primaryBotAction({ ...makeBot(), relationshipStatus: 'none' });
    });

    await waitFor(() => expect(updateBotRelationship).toHaveBeenCalledTimes(1));
    expect(updateBotRelationship).toHaveBeenCalledWith('bot-uuid-1', 'applying', 'req-first');
  });

  it('连续两次重试：第二次取消第一次写回的新单号，每次点击都新建申请单并重发通知', async () => {
    const updateBotRelationship = jest.fn();
    const { result } = renderFriendActions(updateBotRelationship);
    mockedRequestFriendship
      .mockResolvedValueOnce({ status: 'applying', pendingRequestId: 'req-new-1' })
      .mockResolvedValueOnce({ status: 'applying', pendingRequestId: 'req-new-2' });

    // 第一次重试：取消本地旧单 req-old，新建 req-new-1，新单号写回本地（store 更新）。
    await act(async () => {
      result.current.resubmitBotFriendRequest(makeBot('req-old'));
    });
    await waitFor(() => expect(updateBotRelationship).toHaveBeenCalledTimes(1));
    expect(mockedCancelFriendRequest).toHaveBeenCalledTimes(1);
    expect(mockedCancelFriendRequest).toHaveBeenCalledWith('req-old', '900003');
    expect(updateBotRelationship).toHaveBeenCalledWith('bot-uuid-1', 'applying', 'req-new-1');
    expect(mockedNotifySuccess).toHaveBeenCalledWith('已重新提交申请，可联系该 Bot Owner 及时处理');

    // 第二次重试（bot 为第一次写回后的本地态，单号已刷新为 req-new-1）：
    // 取消的必须是第一次重试返回的新单号，而非残留旧单；并再次新建申请单（req-new-2）。
    await act(async () => {
      result.current.resubmitBotFriendRequest(makeBot('req-new-1'));
    });
    await waitFor(() => expect(updateBotRelationship).toHaveBeenCalledTimes(2));
    expect(mockedRequestFriendship).toHaveBeenCalledTimes(2);
    expect(mockedCancelFriendRequest).toHaveBeenCalledTimes(2);
    expect(mockedCancelFriendRequest).toHaveBeenLastCalledWith('req-new-1', '900003');
    expect(updateBotRelationship).toHaveBeenLastCalledWith('bot-uuid-1', 'applying', 'req-new-2');
  });
});
