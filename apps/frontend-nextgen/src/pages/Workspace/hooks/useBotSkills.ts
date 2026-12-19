/** useBotSkills — 拉取当前 Bot 的 Skill 列表（供 /skill 命令子面板使用）。 */
import type { ChatBotView } from '@/services/workspace/botSessionService';
import type { BotSkillView } from '@/services/workspace/botSkillService';
import { botSkillService } from '@/services/workspace/botSkillService';
import { useBotCapabilityVersion } from '@/stores/botCapabilityVersionStore';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export interface UseBotSkillsResult {
  skills: BotSkillView[];
  isLoading: boolean;
  error?: string | null;
  loadSkills: (options?: { forceRefresh?: boolean }) => Promise<BotSkillView[]>;
}

export function useBotSkills(
  bot: ChatBotView | null,
  userId: string | null,
  autoLoad = true,
  scope?: string,
): UseBotSkillsResult {
  const [skills, setSkills] = useState<BotSkillView[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const loadedKeyRef = useRef<string | null>(null);
  // 能力集 mutation 信号并入 key:version 变更即 key 失配,旧请求结果按 currentKey 防护
  // 自然丢弃、下次调用重新发起(openspec link-capability-disable-to-chat-composer)。
  // 无任何时间/快照缓存——每次打开 /skill 子菜单都拉最新,仅保留 pending 在途去重。
  const capabilityVersion = useBotCapabilityVersion(bot?.realBotId);
  const key = JSON.stringify([bot?.realBotId, bot?.ownerId, bot?.runtimeStage, bot?.botType,
    bot?.engine, bot?.isTeamBot, bot?.isFriendBot, userId, scope ?? '', capabilityVersion]);
  const currentKey = useRef(key);
  currentKey.current = key;
  const pending = useRef<{ key: string; promise: Promise<BotSkillView[]> } | null>(null);
  useEffect(() => {
    currentKey.current = key;
    return () => { currentKey.current = ''; };
  }, [key]);

  // 注:REL 版的 60s TTL 缓存已被本提交移除——每次打开 /skill 子菜单都拉最新,
  // 签名上的 forceRefresh 保留只为兼容调用方,行为上恒为强刷(实现不再读取)。
  const loadSkills = useCallback(() => {
    if (!bot || bot.isFriendBot || !bot.chatable || !userId) return Promise.resolve([]);
    if (pending.current?.key === key) return pending.current.promise;
    setIsLoading(true);
    setError(null);
    const promise = botSkillService
      .listCommandSkills(bot, userId)
      .then((res) => {
        if (currentKey.current !== key) return [];
        if (res.ok) {
          setSkills(res.data);
          setError(null);
          return res.data;
        }
        setError(res.error.friendlyMessage);
        toast.error(res.error.friendlyMessage);
        return [];
      })
      .catch(() => {
        if (currentKey.current === key) {
          setError('技能列表加载失败');
          toast.error('技能列表加载失败');
        }
        return [];
      })
      .finally(() => {
        if (pending.current?.promise === promise) pending.current = null;
        if (currentKey.current === key) setIsLoading(false);
      });
    pending.current = { key, promise };
    return promise;
  }, [autoLoad, bot, key, userId]);

  useEffect(() => {
    if (loadedKeyRef.current === key) return;
    loadedKeyRef.current = key;
    setSkills([]);
    setIsLoading(false);
    setError(null);
    if (!bot || bot.isFriendBot || !userId) {
      setSkills([]);
      return;
    }
    if (!bot.chatable) {
      setSkills([]);
      return;
    }
    if (autoLoad) void loadSkills();
  }, [key, bot, userId, autoLoad, loadSkills]);

  return { skills, isLoading, error, loadSkills };
}
