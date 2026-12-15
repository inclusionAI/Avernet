/** useBotCapabilities —— /skill、/mcp 命令面板消费的已激活能力清单（2.0 重构）。
 *
 * 数据源统一为 skill-sets/resources 同源接口，按 is_active 过滤后扁平展开；
 * 用户侧不再感知能力集分组。两个命令各自懒加载（进子面板才请求），
 * 60s 内复用结果，Bot / 身份切换即失效，好友 Bot 与不可会话 Bot 短路为空。
 */
import type { ChatBotView } from '@/services/workspace/botSessionService';
import {
  listFlatActiveMcps,
  listFlatActiveSkills,
  type FlatMcpView,
  type FlatSkillView,
} from '@/services/workspace/botCapabilitySetService';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export type BotCapabilitySkillView = FlatSkillView;
export type BotCapabilityMcpView = FlatMcpView;

export interface UseBotCapabilitiesResult {
  loadSkills: () => Promise<BotCapabilitySkillView[]>;
  loadMcps: () => Promise<BotCapabilityMcpView[]>;
  isLoadingSkills: boolean;
  isLoadingMcps: boolean;
}

interface CacheEntry<T> {
  key: string;
  items: T[];
  expiresAt: number;
}

const CACHE_TTL_MS = 60_000;

export function useBotCapabilities(
  bot: ChatBotView | null,
  userId: string | null,
): UseBotCapabilitiesResult {
  const [isLoadingSkills, setIsLoadingSkills] = useState(false);
  const [isLoadingMcps, setIsLoadingMcps] = useState(false);

  // Bot / 身份变化时作废缓存，避免旧 Bot 的能力跨会话泄漏。
  const key = JSON.stringify([
    bot?.realBotId,
    bot?.ownerId,
    bot?.runtimeStage,
    bot?.botType,
    bot?.engine,
    bot?.isTeamBot,
    bot?.isFriendBot,
    userId,
  ]);
  const currentKey = useRef(key);
  currentKey.current = key;

  const skillsCache = useRef<CacheEntry<BotCapabilitySkillView> | null>(null);
  const mcpsCache = useRef<CacheEntry<BotCapabilityMcpView> | null>(null);
  const skillsPending = useRef<{ key: string; promise: Promise<BotCapabilitySkillView[]> } | null>(null);
  const mcpsPending = useRef<{ key: string; promise: Promise<BotCapabilityMcpView[]> } | null>(null);

  useEffect(() => {
    skillsCache.current = null;
    mcpsCache.current = null;
    skillsPending.current = null;
    mcpsPending.current = null;
    setIsLoadingSkills(false);
    setIsLoadingMcps(false);
  }, [key]);

  const canLoad = !!bot && !bot.isFriendBot && bot.chatable && !!userId && !!bot.realBotId;

  const loadSkills = useCallback((): Promise<BotCapabilitySkillView[]> => {
    if (!canLoad || !bot) return Promise.resolve([]);
    if (skillsPending.current?.key === key) return skillsPending.current.promise;
    const cached = skillsCache.current;
    if (cached?.key === key && cached.expiresAt > Date.now()) return Promise.resolve(cached.items);

    setIsLoadingSkills(true);
    const promise = listFlatActiveSkills(bot.realBotId, bot.ownerId)
      .then(({ items, failedSetCount }) => {
        if (currentKey.current !== key) return [];
        if (failedSetCount > 0) toast.warning('部分能力集加载失败，清单可能不完整');
        skillsCache.current = { key, items, expiresAt: Date.now() + CACHE_TTL_MS };
        return items;
      })
      .catch(() => {
        toast.error('技能列表加载失败');
        return [];
      })
      .finally(() => {
        if (skillsPending.current?.promise === promise) skillsPending.current = null;
        if (currentKey.current === key) setIsLoadingSkills(false);
      });
    skillsPending.current = { key, promise };
    return promise;
  }, [bot, canLoad, key]);

  const loadMcps = useCallback((): Promise<BotCapabilityMcpView[]> => {
    if (!canLoad || !bot) return Promise.resolve([]);
    if (mcpsPending.current?.key === key) return mcpsPending.current.promise;
    const cached = mcpsCache.current;
    if (cached?.key === key && cached.expiresAt > Date.now()) return Promise.resolve(cached.items);

    setIsLoadingMcps(true);
    const promise = listFlatActiveMcps(bot.realBotId, bot.ownerId)
      .then(({ items }) => {
        if (currentKey.current !== key) return [];
        mcpsCache.current = { key, items, expiresAt: Date.now() + CACHE_TTL_MS };
        return items;
      })
      .catch(() => {
        toast.error('MCP 列表加载失败');
        return [];
      })
      .finally(() => {
        if (mcpsPending.current?.promise === promise) mcpsPending.current = null;
        if (currentKey.current === key) setIsLoadingMcps(false);
      });
    mcpsPending.current = { key, promise };
    return promise;
  }, [bot, canLoad, key]);

  return { loadSkills, loadMcps, isLoadingSkills, isLoadingMcps };
}
