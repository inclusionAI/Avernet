import { backendRequest } from '@/services/backendApi/httpClient';
import { botWorkshopCliController } from '@/services/backendApi/bots/botWorkshopCliController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));

const request = jest.mocked(backendRequest);

test('搜索 CLI 时直接请求市场列表', async () => {
  request.mockResolvedValueOnce({ code: 200000, data: { items: [] } });
  await botWorkshopCliController.searchMarket('example', 1);
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith('/openapi/v1/bots/market/clis', expect.objectContaining({ method: 'GET' }));
});
