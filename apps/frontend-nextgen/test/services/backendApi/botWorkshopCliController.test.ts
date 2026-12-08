import { backendRequest } from '@/services/backendApi/httpClient';
import { botWorkshopCliController } from '@/services/backendApi/bots/botWorkshopCliController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));

const request = jest.mocked(backendRequest);

test('市场 CLI 可见性探测合并同一用户的请求，不复用其他用户的结果', async () => {
  request.mockResolvedValueOnce({ code: 200000, data: { visible: true } });
  expect(await Promise.all([
    botWorkshopCliController.getAvailability('user-1'),
    botWorkshopCliController.getAvailability('user-1'),
  ])).toEqual([true, true]);
  expect(await botWorkshopCliController.getAvailability('user-1')).toBe(true);
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith('/openapi/v1/bots/market/clis/availability', {
    method: 'GET',
    injectUserId: false,
    suppressErrorNotification: true,
  });

  request.mockResolvedValueOnce({ code: 200000, data: { visible: false } });
  expect(await botWorkshopCliController.getAvailability('user-2')).toBe(false);
  expect(request).toHaveBeenCalledTimes(2);
});

test('探测失败时隐藏市场 CLI，后续探测可以恢复', async () => {
  request.mockRejectedValueOnce(new Error('network error'));
  expect(await botWorkshopCliController.getAvailability('user-3')).toBe(false);
  request.mockResolvedValueOnce({ code: 200000, data: { visible: true } });
  expect(await botWorkshopCliController.getAvailability('user-3')).toBe(true);
});
