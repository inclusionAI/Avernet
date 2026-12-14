import { withdrawFriendRequestWorkOrder } from '@/services/backendApi/admin/workOrderController';
import * as httpClient from '@/services/backendApi/httpClient';
import { beforeEach, expect, it, jest } from '@jest/globals';

jest.mock('@/services/backendApi/httpClient');

const backendRequest = (
  httpClient as unknown as { backendRequest: jest.Mock<(...args: any[]) => any> }
).backendRequest;

beforeEach(() => backendRequest.mockReset());

it('synchronizes the cancelled friend request through the Backend work-order endpoint', async () => {
  backendRequest.mockResolvedValue({ code: 200000, data: { withdrawn: true } });

  await withdrawFriendRequestWorkOrder('request/1', '900003');

  expect(backendRequest).toHaveBeenCalledWith(
    '/openapi/v1/bots/work-orders/friend-requests/request%2F1/cancel',
    { method: 'POST', params: { user_id: '900003' }, injectUserId: false },
  );
});
