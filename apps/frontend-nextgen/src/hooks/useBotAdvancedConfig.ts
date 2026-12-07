import type { BotChannel, BotChannelInput, BotIdentityFile } from '@/domain/botAdvancedConfig';
import type { BotRuntimeStage } from '@/domain/botWorkshop';
import { botAdvancedConfigService } from '@/services/botWorkshop/botAdvancedConfigService';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export function useBotAdvancedConfig(
  botId: string | null,
  enabled = true,
  ownerId?: string,
  markdown = true,
  channelsEnabled = true,
  runtimeStage: BotRuntimeStage = 'draft',
) {
  const [files, setFiles] = useState<BotIdentityFile[]>([]);
  const [channels, setChannels] = useState<BotChannel[]>([]);
  const [loading, setLoading] = useState(false);
  const [channelError, setChannelError] = useState('');
  const generation = useRef(0);
  const load = useCallback(async () => {
    if (!botId || !enabled) return;
    const current = ++generation.current;
    setLoading(true);
    setChannelError('');
    const [fileResult, channelResult] = await Promise.allSettled([
      markdown ? botAdvancedConfigService.listIdentityFiles(botId, ownerId, runtimeStage) : Promise.resolve([]),
      channelsEnabled ? botAdvancedConfigService.listChannels(botId, ownerId) : Promise.resolve([]),
    ]);
    if (current !== generation.current) return;
    setFiles(fileResult.status === 'fulfilled' ? fileResult.value : []);
    setChannels(channelResult.status === 'fulfilled' ? channelResult.value : []);
    if (channelResult.status === 'rejected') {
      setChannelError(channelResult.reason instanceof Error ? channelResult.reason.message : '获取渠道失败');
    }
    setLoading(false);
  }, [botId, enabled, ownerId, markdown, channelsEnabled, runtimeStage]);
  useEffect(() => {
    void load();
    return () => {
      generation.current += 1;
    };
  }, [load]);
  const act = useCallback(
    async (work: () => Promise<unknown>, message: string) => {
      try {
        await work();
        toast.success(message);
        await load();
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '操作失败');
        throw error;
      }
    },
    [load],
  );
  const getFile = useCallback(
    (type: string) => botAdvancedConfigService.getIdentityFile(botId!, type, ownerId, runtimeStage),
    [botId, ownerId, runtimeStage],
  );
  const saveFile = useCallback(
    (type: string, content: string) =>
      act(() => {
        if (runtimeStage !== 'draft') return Promise.reject(new Error('运行态身份文档仅支持查看，请在草稿态编辑'));
        return botAdvancedConfigService.saveIdentityFile(botId!, type, content, ownerId);
      }, '文档已保存'),
    [act, botId, ownerId, runtimeStage],
  );
  return {
    files,
    channels,
    loading,
    channelError,
    reload: load,
    getFile,
    saveFile,
    createChannel: (input: BotChannelInput) =>
      act(() => botAdvancedConfigService.createChannel(botId!, input, ownerId), '渠道已绑定'),
    updateChannel: (id: number, input: BotChannelInput) =>
      act(() => botAdvancedConfigService.updateChannel(botId!, id, input, ownerId), '渠道配置已更新'),
    toggleChannel: (channel: BotChannel) =>
      act(() => botAdvancedConfigService.setChannelStatus(botId!, channel, ownerId), '渠道状态已更新'),
    deleteChannel: (id: number) => act(() => botAdvancedConfigService.deleteChannel(botId!, id, ownerId), '渠道已删除'),
  };
}
