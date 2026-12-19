import type { BotDomain } from '@/domain/botWorkshop';
import { botEditLockService } from '@/services/botWorkshop/botEditLockService';
import { isTeamPersonalCollaborationBot } from '@/services/botWorkshop/botPolicy';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

type LockState = Awaited<ReturnType<typeof botEditLockService.read>>;

/** 持锁不授予权限。轮询/重获焦点检查撤权和抢锁，失败时保持只读。 */
export function usePersonalBotEditLock(bot: BotDomain | undefined, userId: string | undefined, requestedEditable: boolean) {
  const enabled = !!bot && !!userId && requestedEditable && isTeamPersonalCollaborationBot(bot);
  const key = enabled ? `${bot.id}:${bot.ownerId}:${bot.spaceId}:${userId}` : '';
  const [snapshot, setSnapshot] = useState<{ key: string; state?: LockState; error?: string }>();
  const generation = useRef(0);
  const currentKey = useRef(key);
  currentKey.current = key;
  const refresh = useCallback(async () => {
    if (!enabled || !bot || !userId) return;
    const request = ++generation.current;
    try {
      const state = await botEditLockService.read(bot, userId);
      if (request === generation.current && currentKey.current === key) setSnapshot({ key, state });
    } catch (error) {
      if (request === generation.current && currentKey.current === key) {
        setSnapshot({ key, error: error instanceof Error ? error.message : '编辑锁状态加载失败' });
      }
    }
  }, [enabled, key, bot, userId]);
  useEffect(() => {
    if (!enabled) return;
    void refresh();
    const interval = window.setInterval(() => void refresh(), 15_000);
    const focus = () => void refresh();
    window.addEventListener('focus', focus);
    return () => {
      ++generation.current;
      window.clearInterval(interval);
      window.removeEventListener('focus', focus);
    };
  }, [enabled, refresh]);
  const state = snapshot?.key === key ? snapshot.state : undefined;
  const blocked = enabled && (!state?.canEdit || (state.needLock && state.lock?.status !== 'mine'));
  return {
    enabled,
    blocked,
    loading: enabled && snapshot?.key !== key,
    error: snapshot?.key === key ? snapshot.error : undefined,
    state,
    refresh,
    claim: async () => {
      if (!bot || !state?.canEdit) return;
      try { await botEditLockService.claim({ ...bot, lock: state.lock }); }
      catch (error) {
        toast.error(error instanceof Error ? error.message : '编辑锁操作失败');
        throw error;
      } finally { await refresh(); }
    },
    release: async () => {
      if (!bot || !state?.canEdit) return;
      try { await botEditLockService.release(bot); }
      catch (error) {
        toast.error(error instanceof Error ? error.message : '编辑锁操作失败');
        throw error;
      } finally { await refresh(); }
    },
  };
}
