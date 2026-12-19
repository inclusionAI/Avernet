/** @jest-environment jsdom */
import { emptyChannelInput } from '@/components/BotWorkshop/Editor/ChannelFormModal';
import { useBotBcnChannels } from '@/hooks/useBotBcnChannels';
import { botBcnChannelService, type BcnBotBindingsDto } from '@/services/botWorkshop/botBcnChannelService';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botBcnChannelService', () => ({
  botBcnChannelService: { list: jest.fn(), create: jest.fn(), remove: jest.fn() },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const empty: BcnBotBindingsDto = { items: [], target_id: 'bot:owner', callback_url: '' };

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(botBcnChannelService.list).mockResolvedValue(empty);
});

test('加载、写后刷新和删除始终传真实 Owner', async () => {
  const { result } = renderHook(() => useBotBcnChannels('bot', 'owner'));
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(botBcnChannelService.list).toHaveBeenCalledWith('bot', 'owner');
  await act(async () => {
    await result.current.remove('binding');
  });
  expect(botBcnChannelService.remove).toHaveBeenCalledWith('bot', 'owner', 'binding');
  expect(botBcnChannelService.list).toHaveBeenCalledTimes(2);
});

test('加载错误保留为错误，不伪装成暂无配置，并允许重试', async () => {
  jest.mocked(botBcnChannelService.list).mockRejectedValueOnce(new Error('BCN unavailable'));
  const { result } = renderHook(() => useBotBcnChannels('bot', 'owner'));
  await waitFor(() => expect(result.current.error).toBe('BCN unavailable'));
  await act(async () => {
    await result.current.reload();
  });
  expect(result.current.error).toBe('');
  expect(result.current.data).toEqual(empty);
});

test('切换 Bot 后丢弃之前未完成的查询结果', async () => {
  let resolveOld!: (value: BcnBotBindingsDto) => void;
  jest.mocked(botBcnChannelService.list).mockReturnValueOnce(
    new Promise((resolve) => {
      resolveOld = resolve;
    }),
  );
  const { result, rerender } = renderHook(({ id }) => useBotBcnChannels(id, 'owner'), { initialProps: { id: 'old' } });
  rerender({ id: 'new' });
  await waitFor(() => expect(result.current.loading).toBe(false));
  await act(async () => {
    resolveOld({ ...empty, target_id: 'old:owner' });
  });
  expect(result.current.data?.target_id).toBe('bot:owner');
});

test('创建中的重复提交被阻止', async () => {
  let finish!: () => void;
  jest.mocked(botBcnChannelService.create).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = () => resolve({ code: 201000 });
    }),
  );
  const { result } = renderHook(() => useBotBcnChannels('bot', 'owner'));
  await waitFor(() => expect(result.current.loading).toBe(false));
  let pending!: Promise<void>;
  act(() => {
    pending = result.current.create({ ...emptyChannelInput, bindingMode: 'bcn_gateway' });
  });
  await expect(result.current.create(emptyChannelInput)).rejects.toThrow('正在处理');
  expect(botBcnChannelService.create).toHaveBeenCalledTimes(1);
  await act(async () => {
    finish();
    await pending;
  });
});
