import type { BotChannelInput } from '@/domain/botAdvancedConfig';
import { botBcnChannelService, type BcnBotBindingsDto } from '@/services/botWorkshop/botBcnChannelService';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export function useBotBcnChannels(botId: string, ownerId: string) {
  const [data, setData] = useState<BcnBotBindingsDto>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const sequence = useRef(0);
  const writing = useRef(false);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setLoading(true);
    setError('');
    try {
      const result = await botBcnChannelService.list(botId, ownerId);
      if (request === sequence.current) setData(result);
    } catch (cause) {
      if (request === sequence.current) setError(cause instanceof Error ? cause.message : '获取 BCN 绑定失败');
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [botId, ownerId]);
  useEffect(() => {
    setData(undefined);
    void load();
    return () => {
      sequence.current += 1;
    };
  }, [load]);
  const act = async (work: () => Promise<unknown>) => {
    if (writing.current) throw new Error('正在处理渠道操作，请稍候');
    writing.current = true;
    setPending(true);
    try {
      await work();
      toast.success('渠道操作成功');
      await load();
    } finally {
      writing.current = false;
      setPending(false);
    }
  };
  return {
    data,
    loading,
    error,
    pending,
    reload: load,
    create: (input: BotChannelInput) => act(() => botBcnChannelService.create(botId, ownerId, input)),
    remove: (id: string) => act(() => botBcnChannelService.remove(botId, ownerId, id)),
  };
}
