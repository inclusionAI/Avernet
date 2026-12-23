/** @jest-environment jsdom */
import { act, renderHook } from '@testing-library/react';
import { useBotWorkshopDetail } from '@/hooks/useBotWorkshopDetail';
import { botWorkshopService, type BotDomain } from '@/services/botWorkshop';

jest.mock('@/services/botWorkshop', () => ({ botWorkshopService: { detail: jest.fn() } }));
jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));

const bot = { id: 'draft', serviceMode: 'service', rawPublishStatus: 'DRAFT', rawStatus: 'PENDING' } as BotDomain;

afterEach(() => { jest.useRealTimers(); jest.clearAllMocks(); });

test('草稿过渡态静默轮询真实详情，ACTIVE 后停止轮询', async () => {
  jest.useFakeTimers();
  jest.mocked(botWorkshopService.detail).mockResolvedValueOnce(bot).mockResolvedValue({ ...bot, rawStatus: 'ACTIVE' });
  const { result } = renderHook(() => useBotWorkshopDetail('draft', true));
  await act(async () => {});
  expect(result.current.loading).toBe(false);
  expect(result.current.bot?.rawStatus).toBe('PENDING');
  await act(async () => { jest.advanceTimersByTime(5000); });
  expect(result.current.loading).toBe(false);
  expect(result.current.bot?.rawStatus).toBe('ACTIVE');
  const count = jest.mocked(botWorkshopService.detail).mock.calls.length;
  await act(async () => { jest.advanceTimersByTime(15000); });
  expect(botWorkshopService.detail).toHaveBeenCalledTimes(count);
});
