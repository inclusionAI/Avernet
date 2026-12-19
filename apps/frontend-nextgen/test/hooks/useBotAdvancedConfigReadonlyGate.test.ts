/**
 * @jest-environment jsdom
 */
// 不变式层契约测试(bot-detail-readonly-invariant 5.3,advanced 侧):editable=false 时
// 身份文档/渠道写路径(saveIdentityFile/createChannel/updateChannel/setChannelStatus/deleteChannel)
// 零发出且以 ReadonlyEditorError 拒绝;读路径(listIdentityFiles/listChannels/getIdentityFile)直通。
import { useBotAdvancedConfig } from '@/hooks/useBotAdvancedConfig';
import { botAdvancedConfigService } from '@/services/botWorkshop/botAdvancedConfigService';
import { ReadonlyEditorError } from '@/services/botWorkshop/editorReadonlyGate';
import { act, renderHook, waitFor } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botAdvancedConfigService', () => ({
  botAdvancedConfigService: {
    listIdentityFiles: jest.fn().mockResolvedValue([]),
    getIdentityFile: jest.fn().mockResolvedValue(''),
    listChannels: jest.fn().mockResolvedValue([]),
    saveIdentityFile: jest.fn().mockResolvedValue(undefined),
    createChannel: jest.fn().mockResolvedValue({}),
    updateChannel: jest.fn().mockResolvedValue({}),
    setChannelStatus: jest.fn().mockResolvedValue({}),
    deleteChannel: jest.fn().mockResolvedValue({}),
  },
}));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn(), warning: jest.fn() } }));

const service = botAdvancedConfigService as jest.Mocked<typeof botAdvancedConfigService>;

afterEach(() => jest.clearAllMocks());

it('editable=false:渠道与身份文档写路径被 gate 拒绝,读不受影响,不谎报成功', async () => {
  const { result } = renderHook(() =>
    useBotAdvancedConfig('bot-1', true, 'owner-1', true, true, 'draft', false),
  );
  await waitFor(() => expect(result.current.loading).toBe(false));

  await act(async () => {
    await expect(result.current.saveFile('identity', 'content')).rejects.toThrow(ReadonlyEditorError);
    await expect(result.current.createChannel({} as never)).rejects.toThrow(ReadonlyEditorError);
    await expect(result.current.updateChannel(1, {} as never)).rejects.toThrow(ReadonlyEditorError);
    await expect(result.current.toggleChannel({ id: 1 } as never)).rejects.toThrow(ReadonlyEditorError);
    await expect(result.current.deleteChannel(1)).rejects.toThrow(ReadonlyEditorError);
  });

  expect(service.saveIdentityFile).not.toHaveBeenCalled();
  expect(service.createChannel).not.toHaveBeenCalled();
  expect(service.updateChannel).not.toHaveBeenCalled();
  expect(service.setChannelStatus).not.toHaveBeenCalled();
  expect(service.deleteChannel).not.toHaveBeenCalled();
  // 读路径直通。
  expect(service.listIdentityFiles).toHaveBeenCalledWith('bot-1', 'owner-1', 'draft');
  expect(service.listChannels).toHaveBeenCalledWith('bot-1', 'owner-1');
  // 拒绝不产生成功 toast(act() 契约)。
  expect(toast.success).not.toHaveBeenCalled();
});

it('editable=true 对照:渠道写路径经闸口直通 service', async () => {
  const { result } = renderHook(() =>
    useBotAdvancedConfig('bot-1', true, 'owner-1', true, true, 'draft', true),
  );
  await waitFor(() => expect(result.current.loading).toBe(false));

  await act(async () => {
    await result.current.createChannel({} as never);
  });

  expect(service.createChannel).toHaveBeenCalledTimes(1);
});
